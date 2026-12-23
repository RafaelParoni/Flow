"""
Windows boot-time / Winlogon helper service for Flow (stdlib + ctypes only).

Allows Flow's input worker to start BEFORE user logon (on the Windows lock screen)
and run with SYSTEM privileges so it can interact with UAC prompts, Task Manager,
and other elevated windows (bypassing UIPI).

Linux/macOS are not affected by this module; they would use systemd+uinput or
LaunchDaemon+CGEvent respectively.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys
import time
from typing import Optional

TASK_NAME = "FlowBootService"
CREATE_NO_WINDOW = 0x08000000

# Win32 constants for Winlogon / elevated desktop process launch
TOKEN_ALL_ACCESS = 0x000F01FF
SecurityIdentification = 2
TokenPrimary = 1
TokenSessionId = 12
NORMAL_PRIORITY_CLASS = 0x00000020
CREATE_UNICODE_ENVIRONMENT = 0x00000400
DESKTOP_READOBJECTS = 0x0001
UOI_NAME = 2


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


def is_admin() -> bool:
    """Return True if the current process has Administrator / SYSTEM privileges."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _get_launch_command(extra_args: str) -> str:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}" {extra_args}'
    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else python_exe
    main_script = (Path(__file__).resolve().parent.parent / "main.py").resolve()
    return f'"{exe}" "{main_script}" {extra_args}'


def install_boot_service() -> tuple[bool, str]:
    """
    Register a Windows Scheduled Task running as NT AUTHORITY\\SYSTEM at boot
    (ONSTART) with highest privileges so Flow runs on the lock screen.
    """
    if sys.platform != "win32":
        return False, "Disponível apenas no Windows."
    cmd_tr = _get_launch_command("--boot-service")
    args = [
        "schtasks",
        "/Create",
        "/TN",
        TASK_NAME,
        "/TR",
        cmd_tr,
        "/SC",
        "ONSTART",
        "/RU",
        "SYSTEM",
        "/RL",
        "HIGHEST",
        "/F",
    ]
    try:
        res = subprocess.run(
            args,
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=20,
        )
        if res.returncode == 0:
            return True, "Serviço de boot instalado com sucesso."
        return False, (res.stderr or res.stdout or "Falha ao registrar tarefa.").strip()
    except OSError as exc:
        return False, str(exc)


def uninstall_boot_service() -> bool:
    """Remove the FlowBootService scheduled task."""
    if sys.platform != "win32":
        return False
    try:
        res = subprocess.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=20,
        )
        return res.returncode == 0
    except OSError:
        return False


def get_active_input_desktop_name() -> str:
    """Return 'winlogon', 'default', or '' for the current active input desktop."""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    hdesk = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if not hdesk:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        if user32.GetUserObjectInformationW(hdesk, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value.strip().lower()
        return ""
    finally:
        user32.CloseDesktop(hdesk)


def _spawn_in_console_desktop(desktop_name: str, extra_args: str) -> Optional[int]:
    """
    Launch a SYSTEM child process inside the active console session on the
    specified desktop ('winsta0\\winlogon' or 'winsta0\\default').
    """
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    session_id = kernel32.WTSGetActiveConsoleSessionId()
    if session_id == 0xFFFFFFFF:
        return None

    h_proc = kernel32.GetCurrentProcess()
    h_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(h_proc, TOKEN_ALL_ACCESS, ctypes.byref(h_token)):
        return None

    h_dup = wintypes.HANDLE()
    try:
        if not advapi32.DuplicateTokenEx(
            h_token,
            TOKEN_ALL_ACCESS,
            None,
            SecurityIdentification,
            TokenPrimary,
            ctypes.byref(h_dup),
        ):
            return None

        sess = wintypes.DWORD(session_id)
        advapi32.SetTokenInformation(h_dup, TokenSessionId, ctypes.byref(sess), ctypes.sizeof(sess))

        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        si.lpDesktop = f"winsta0\\{desktop_name}"
        pi = PROCESS_INFORMATION()

        cmd_buf = ctypes.create_unicode_buffer(_get_launch_command(extra_args))
        flags = NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT
        ok = advapi32.CreateProcessAsUserW(
            h_dup,
            None,
            cmd_buf,
            None,
            None,
            False,
            flags,
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            return None
        kernel32.CloseHandle(pi.hThread)
        pid = int(pi.dwProcessId)
        kernel32.CloseHandle(pi.hProcess)
        return pid
    finally:
        if h_dup:
            kernel32.CloseHandle(h_dup)
        if h_token:
            kernel32.CloseHandle(h_token)


def _is_pid_running(pid: Optional[int]) -> bool:
    if not pid:
        return False
    kernel32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        if kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return False
    finally:
        kernel32.CloseHandle(h)


def _terminate_pid(pid: Optional[int]) -> None:
    if not pid:
        return
    kernel32 = ctypes.windll.kernel32
    PROCESS_TERMINATE = 0x0001
    h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if h:
        try:
            kernel32.TerminateProcess(h, 0)
        finally:
            kernel32.CloseHandle(h)


def run_boot_service_loop() -> int:
    """
    Runs at boot as NT AUTHORITY\\SYSTEM.
    Watches the active input desktop and keeps a privileged input worker running
    on Winlogon (lock screen / UAC) or Default (elevated desktop).
    """
    from flow.config import load_shared_config

    worker_pid: Optional[int] = None
    worker_desktop = ""

    try:
        while True:
            cfg = load_shared_config()
            if not cfg.enable_inputs or not cfg.auto_start_service:
                if _is_pid_running(worker_pid):
                    _terminate_pid(worker_pid)
                worker_pid = None
                worker_desktop = ""
                time.sleep(2.0)
                continue

            desk = get_active_input_desktop_name()
            if desk not in ("winlogon", "default"):
                desk = "winlogon"

            if not _is_pid_running(worker_pid) or worker_desktop != desk:
                if _is_pid_running(worker_pid):
                    _terminate_pid(worker_pid)
                    time.sleep(0.2)
                worker_pid = _spawn_in_console_desktop(desk, f"--input-worker --desktop {desk}")
                worker_desktop = desk

            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        if _is_pid_running(worker_pid):
            _terminate_pid(worker_pid)
    return 0


def run_input_worker() -> int:
    """Headless Input-only worker running as SYSTEM inside Winlogon or Default desktop."""
    from flow.config import load_shared_config
    from flow.input_kvm import InputClient, InputHost

    cfg = load_shared_config()
    if cfg.role == "host":
        comp = InputHost(
            input_port=cfg.input_port,
            layout_grid=cfg.input_grid,
            host_name=cfg.pc_name,
            hotkeys=cfg.hotkeys,
        )
        comp.start()
    else:
        host_ip = cfg.host_ip.strip()
        if not host_ip:
            return 0
        comp = InputClient(host_ip=host_ip, input_port=cfg.input_port)
        comp.hostname = cfg.pc_name
        comp.start()

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        comp.stop()
    return 0
