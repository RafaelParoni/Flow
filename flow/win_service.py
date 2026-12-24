"""
Windows boot-time / Winlogon helper for Flow (stdlib + ctypes only).

- FlowBootService: Task Scheduler task (BootTrigger, NT AUTHORITY\\SYSTEM, HIGH priority,
  no battery/time limits, auto-restart) that keeps a privileged Input worker running on
  the Winlogon secure desktop (lock screen, login screen and UAC prompts).
- FlowLogon: Task Scheduler task (LogonTrigger, highest privileges, HIGH priority) that
  opens the Flow GUI right at logon WITHOUT a UAC prompt. Windows silently skips
  elevated (requireAdministrator) apps registered in HKCU\\...\\Run, so a task is required.

Linux/macOS are not affected by this module.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Optional
from xml.sax.saxutils import escape as xml_escape

TASK_NAME = "FlowBootService"
LOGON_TASK_NAME = "FlowLogon"
CREATE_NO_WINDOW = 0x08000000

TOKEN_ALL_ACCESS = 0x000F01FF
SecurityImpersonation = 2
TokenPrimary = 1
TokenSessionId = 12
TokenUIAccess = 26
HIGH_PRIORITY_CLASS = 0x00000080
CREATE_UNICODE_ENVIRONMENT = 0x00000400
DESKTOP_READOBJECTS = 0x0001
UOI_NAME = 2
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.OpenInputDesktop.restype = wintypes.HANDLE
    _user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    _user32.CloseDesktop.restype = wintypes.BOOL
    _user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetUserObjectInformationW.restype = wintypes.BOOL

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.SetPriorityClass.restype = wintypes.BOOL
    _kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    _kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    _advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _advapi32.SetTokenInformation.restype = wintypes.BOOL
    _advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION),
    ]
    _advapi32.CreateProcessAsUserW.restype = wintypes.BOOL


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _log_path() -> Path:
    base = Path(os.environ.get("PROGRAMDATA") or tempfile.gettempdir()) / "Flow"
    return base / "boot_service.log"


def _svc_log(msg: str) -> None:
    try:
        p = _log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except OSError:
        pass


def is_admin() -> bool:
    """Return True if the current process has Administrator / SYSTEM privileges."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def set_high_priority() -> None:
    """Raise the current process to HIGH_PRIORITY_CLASS."""
    if sys.platform != "win32":
        return
    try:
        _kernel32.SetPriorityClass(_kernel32.GetCurrentProcess(), HIGH_PRIORITY_CLASS)
    except Exception:
        pass


def _exec_parts(extra_args: str) -> tuple[str, str, str]:
    """Return (command, arguments, working_dir) to launch Flow (frozen exe or python)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return str(exe), extra_args.strip(), str(exe.parent)
    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else python_exe
    main_script = (Path(__file__).resolve().parent.parent / "main.py").resolve()
    return str(exe), f'"{main_script}" {extra_args}'.strip(), str(main_script.parent)


def _get_launch_command(extra_args: str) -> str:
    cmd, args, _ = _exec_parts(extra_args)
    return f'"{cmd}" {args}'.strip()


_SETTINGS_XML = """
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>1</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>"""


def _build_task_xml(trigger_xml: str, principal_xml: str, extra_args: str, description: str) -> str:
    cmd, args, workdir = _exec_parts(extra_args)
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        f"  <RegistrationInfo><Description>{xml_escape(description)}</Description></RegistrationInfo>\n"
        f"  <Triggers>{trigger_xml}</Triggers>\n"
        f"  <Principals>{principal_xml}</Principals>"
        f"{_SETTINGS_XML}\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{xml_escape(cmd)}</Command>\n"
        f"      <Arguments>{xml_escape(args)}</Arguments>\n"
        f"      <WorkingDirectory>{xml_escape(workdir)}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def _create_task_from_xml(task_name: str, xml: str) -> tuple[bool, str]:
    tmp = Path(tempfile.gettempdir()) / f"{task_name}_{os.getpid()}.xml"
    try:
        tmp.write_text(xml, encoding="utf-16")
        res = subprocess.run(
            ["schtasks", "/Create", "/TN", task_name, "/XML", str(tmp), "/F"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=20,
        )
        if res.returncode == 0:
            return True, f"Tarefa '{task_name}' registrada."
        return False, (res.stderr or res.stdout or "Falha ao registrar tarefa.").strip()
    except OSError as exc:
        return False, str(exc)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _delete_task(task_name: str) -> bool:
    try:
        res = subprocess.run(
            ["schtasks", "/Delete", "/TN", task_name, "/F"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=20,
        )
        return res.returncode == 0
    except OSError:
        return False


def _current_user_id() -> str:
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    return f"{domain}\\{user}" if domain and user else user


# --------------------------------------------------------------------------- #
# Task registration
# --------------------------------------------------------------------------- #
def install_boot_service() -> tuple[bool, str]:
    """BootTrigger task as SYSTEM, HIGH priority, no time/battery limits, auto-restart."""
    if sys.platform != "win32":
        return False, "Disponível apenas no Windows."
    xml = _build_task_xml(
        trigger_xml="<BootTrigger><Enabled>true</Enabled></BootTrigger>",
        principal_xml=(
            '<Principal id="Author"><UserId>S-1-5-18</UserId>'
            "<RunLevel>HighestAvailable</RunLevel></Principal>"
        ),
        extra_args="--boot-service",
        description="Flow - entrada de mouse/teclado na tela de bloqueio (SYSTEM)",
    )
    ok, msg = _create_task_from_xml(TASK_NAME, xml)
    _svc_log(f"install_boot_service: {ok} {msg}")
    return ok, msg


def install_logon_task() -> tuple[bool, str]:
    """LogonTrigger task for the current user, highest privileges, HIGH priority, no UAC prompt."""
    if sys.platform != "win32":
        return False, "Disponível apenas no Windows."
    user_id = xml_escape(_current_user_id())
    xml = _build_task_xml(
        trigger_xml=f"<LogonTrigger><Enabled>true</Enabled><UserId>{user_id}</UserId></LogonTrigger>",
        principal_xml=(
            f'<Principal id="Author"><UserId>{user_id}</UserId>'
            "<LogonType>InteractiveToken</LogonType>"
            "<RunLevel>HighestAvailable</RunLevel></Principal>"
        ),
        extra_args="",
        description="Flow - abre o Flow no login com privilégios elevados",
    )
    return _create_task_from_xml(LOGON_TASK_NAME, xml)


def register_startup_tasks() -> bool:
    """Register both FlowBootService and FlowLogon. Returns True if the logon task exists."""
    boot_ok, _ = install_boot_service()
    logon_ok, msg = install_logon_task()
    _svc_log(f"register_startup_tasks: boot={boot_ok} logon={logon_ok} {msg}")
    return logon_ok


def unregister_startup_tasks() -> None:
    _delete_task(TASK_NAME)
    _delete_task(LOGON_TASK_NAME)


def uninstall_boot_service() -> bool:
    return _delete_task(TASK_NAME)


# --------------------------------------------------------------------------- #
# Desktop detection
# --------------------------------------------------------------------------- #
def get_active_input_desktop_name() -> str:
    """Return the active input desktop name ('default', 'winlogon', ...) or '' if inaccessible."""
    if sys.platform != "win32":
        return "default"
    hdesk = _user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if not hdesk:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        if _user32.GetUserObjectInformationW(hdesk, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value.strip().lower()
        return ""
    finally:
        _user32.CloseDesktop(hdesk)


def is_input_desktop_locked() -> bool:
    """True when the user session is NOT on its normal desktop (lock screen, login, UAC)."""
    if sys.platform != "win32":
        return False
    return get_active_input_desktop_name() != "default"


# --------------------------------------------------------------------------- #
# Process helpers (SYSTEM side)
# --------------------------------------------------------------------------- #
def _spawn_in_console_desktop(desktop_name: str, extra_args: str) -> Optional[int]:
    """Launch a HIGH-priority SYSTEM child inside the active console session on winsta0\\<desktop>."""
    session_id = _kernel32.WTSGetActiveConsoleSessionId()
    if session_id == 0xFFFFFFFF:
        return None

    h_token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), TOKEN_ALL_ACCESS, ctypes.byref(h_token)):
        _svc_log(f"OpenProcessToken falhou: {ctypes.get_last_error()}")
        return None

    h_dup = wintypes.HANDLE()
    try:
        if not _advapi32.DuplicateTokenEx(
            h_token, TOKEN_ALL_ACCESS, None, SecurityImpersonation, TokenPrimary, ctypes.byref(h_dup)
        ):
            _svc_log(f"DuplicateTokenEx falhou: {ctypes.get_last_error()}")
            return None

        sess = wintypes.DWORD(session_id)
        _advapi32.SetTokenInformation(h_dup, TokenSessionId, ctypes.byref(sess), ctypes.sizeof(sess))

        # Habilita UIAccess=1 no token SYSTEM para atravessar UIPI na tela de senha (LogonUI.exe)
        ui_access = wintypes.DWORD(1)
        if not _advapi32.SetTokenInformation(
            h_dup, TokenUIAccess, ctypes.byref(ui_access), ctypes.sizeof(ui_access)
        ):
            _svc_log(f"Aviso: TokenUIAccess=1 falhou (erro {ctypes.get_last_error()}).")

        desktop_buf = ctypes.create_unicode_buffer(f"winsta0\\{desktop_name}")
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        si.lpDesktop = ctypes.cast(desktop_buf, wintypes.LPWSTR)
        pi = PROCESS_INFORMATION()

        _cmd, _args, workdir = _exec_parts(extra_args)
        cmd_buf = ctypes.create_unicode_buffer(_get_launch_command(extra_args))
        flags = HIGH_PRIORITY_CLASS | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT
        ok = _advapi32.CreateProcessAsUserW(
            h_dup, None, cmd_buf, None, None, False, flags, None, workdir,
            ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            _svc_log(f"CreateProcessAsUserW falhou ({desktop_name}): {ctypes.get_last_error()}")
            return None
        _kernel32.CloseHandle(pi.hThread)
        pid = int(pi.dwProcessId)
        _kernel32.CloseHandle(pi.hProcess)
        _svc_log(f"Worker iniciado no desktop '{desktop_name}' (pid {pid}, sessão {session_id}).")
        return pid
    finally:
        if h_dup:
            _kernel32.CloseHandle(h_dup)
        if h_token:
            _kernel32.CloseHandle(h_token)


def _is_pid_running(pid: Optional[int]) -> bool:
    if not pid:
        return False
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        if _kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return False
    finally:
        _kernel32.CloseHandle(h)


def _terminate_pid(pid: Optional[int]) -> None:
    if not pid:
        return
    h = _kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if h:
        try:
            _kernel32.TerminateProcess(h, 0)
        finally:
            _kernel32.CloseHandle(h)


# --------------------------------------------------------------------------- #
# Entry points
# --------------------------------------------------------------------------- #
def run_boot_service_loop() -> int:
    """
    Runs at boot in Session 0 as NT AUTHORITY\\SYSTEM (HIGH priority).

    IMPORTANT: Session 0 cannot call OpenInputDesktop() to inspect Session 1's lock
    screen! Instead, this daemon keeps ONE lightweight SYSTEM worker alive inside
    the active console session on 'winsta0\\winlogon'. That worker runs inside the
    console session, so IT accurately detects Winlogon vs Default and only connects
    to the Host while the lock screen / login screen / UAC prompt is active.
    """
    from flow.config import load_shared_config

    set_high_priority()
    _svc_log("FlowBootService iniciado (Session 0).")

    worker_pid: Optional[int] = None
    worker_session: Optional[int] = None
    last_state = ""

    try:
        while True:
            cfg = load_shared_config()
            wanted = cfg.enable_inputs and cfg.role == "client" and bool(cfg.host_ip.strip())
            session_id = int(_kernel32.WTSGetActiveConsoleSessionId())
            valid_session = session_id != 0xFFFFFFFF

            state = f"wanted={wanted} session={session_id} role={cfg.role} host={cfg.host_ip or '-'}"
            if state != last_state:
                _svc_log(f"Estado: {state}")
                last_state = state

            if not wanted or not valid_session:
                if _is_pid_running(worker_pid):
                    _terminate_pid(worker_pid)
                    _svc_log("Worker winlogon encerrado (Input desativado ou sem sessão ativa).")
                worker_pid = None
                worker_session = None
            elif not _is_pid_running(worker_pid) or worker_session != session_id:
                if _is_pid_running(worker_pid):
                    _terminate_pid(worker_pid)
                    time.sleep(0.15)
                worker_pid = _spawn_in_console_desktop("winlogon", "--input-worker --desktop winlogon")
                worker_session = session_id if worker_pid else None

            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        if _is_pid_running(worker_pid):
            _terminate_pid(worker_pid)
    return 0


def run_input_worker() -> int:
    """
    Headless Input-only worker running as SYSTEM on the Winlogon desktop inside the
    active console session. Only connects to the Host while the secure desktop
    (lock screen / login / password / UAC) is active; disconnects cleanly on Default
    so it never conflicts with the user's normal Flow GUI.
    """
    from flow.config import load_shared_config
    from flow.input_kvm import InputClient

    set_high_priority()
    _svc_log("InputWorker iniciado no desktop winlogon.")

    comp: Optional[InputClient] = None
    active_host_key: tuple[str, int] = ("", 0)
    last_desk = ""

    try:
        while True:
            cfg = load_shared_config()
            host_ip = cfg.host_ip.strip()
            wanted = cfg.enable_inputs and cfg.role == "client" and bool(host_ip)
            desk = get_active_input_desktop_name()
            if desk != last_desk:
                _svc_log(f"InputWorker desktop ativo: '{desk or '(inacessível)'}' (wanted={wanted})")
                last_desk = desk

            # Running inside winsta0\winlogon: when the user unlocks to 'default', stop
            # InputClient so the GUI owns Input. When on 'winlogon' (or screen-saver /
            # password / UAC), keep InputClient connected and active.
            should_connect = wanted and desk != "default"
            target_key = (host_ip, cfg.input_port)

            if should_connect:
                if comp is None or active_host_key != target_key:
                    if comp is not None:
                        comp.stop()
                    comp = InputClient(
                        host_ip=host_ip,
                        input_port=cfg.input_port,
                        pause_on_lock_screen=False,
                    )
                    comp.hostname = cfg.pc_name
                    comp.start()
                    active_host_key = target_key
                    _svc_log(f"InputWorker conectado -> {host_ip}:{cfg.input_port}")
            else:
                if comp is not None:
                    comp.stop()
                    comp = None
                    active_host_key = ("", 0)
                    _svc_log("InputWorker pausado (desktop normal ativo).")

            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        if comp is not None:
            comp.stop()
    return 0
