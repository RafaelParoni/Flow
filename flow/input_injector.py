"""
Injetor nativo de mouse e teclado para Windows (arquitetura estilo Input Leap / Barrier).

Recursos:
- Movimento absoluto via ``SendInput`` com
  ``MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK``, normalizado
  (0..65535) sobre a área de trabalho virtual inteira (todos os monitores).
- Movimento relativo opcional (``MOUSEEVENTF_MOVE`` sem ``ABSOLUTE``) para apps/jogos que
  capturam o mouse.
- Rotina de "wake-up" do cursor nativo + keepalive que consulta ``GetCursorInfo`` e
  reacorda o ponteiro se o Windows o esconder.
- Fallback para máquinas sem mouse físico: liga o MouseKeys (``SPI_SETMOUSEKEYS``) enquanto o
  cursor está nesta tela — a mesma técnica de ``MSWindowsScreen::updateForceShowCursor`` do
  Barrier/Input Leap — e restaura a configuração original ao sair.
- Thread dedicada de alta prioridade, fila sem bloqueio, coalescência de movimentos e envio
  em lote (um único ``SendInput`` por lote, preservando a ordem mouse/teclado).
- Backend plugável: ``SendInputBackend`` (padrão) ou um driver HID virtual (``VirtualHidBackend``).

Teste manual:  python -m flow.input_injector --mousekeys always
"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
from typing import Optional, Protocol

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --------------------------------------------------------------------------- #
# Constantes Win32
# --------------------------------------------------------------------------- #
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_MOUSEPRESENT = 19
SM_CMOUSEBUTTONS = 43
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SPI_GETMOUSEKEYS = 0x0036
SPI_SETMOUSEKEYS = 0x0037
SPIF_SENDCHANGE = 0x0002
MKF_MOUSEKEYSON = 0x00000001
MKF_AVAILABLE = 0x00000002

CURSOR_SHOWING = 0x00000001
CURSOR_SUPPRESSED = 0x00000002

THREAD_PRIORITY_HIGHEST = 2
THREAD_PRIORITY_TIME_CRITICAL = 15

# Marca colocada em dwExtraInfo para o Flow reconhecer os próprios eventos injetados.
FLOW_INJECT_TAG = 0x464C4F57  # "FLOW"

BUTTON_LEFT = 1
BUTTON_RIGHT = 2
BUTTON_MIDDLE = 3
BUTTON_X1 = 4
BUTTON_X2 = 5

_BUTTON_FLAGS: dict[int, tuple[int, int, int]] = {
    BUTTON_LEFT: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    BUTTON_RIGHT: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    BUTTON_MIDDLE: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    BUTTON_X1: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    BUTTON_X2: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}

# --------------------------------------------------------------------------- #
# Estruturas Win32 (layout compatível com 64 bits: sizeof(INPUT) == 40)
# --------------------------------------------------------------------------- #
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", POINT),
    ]


class MOUSEKEYS(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwFlags", wintypes.DWORD),
        ("iMaxSpeed", wintypes.DWORD),
        ("iTimeToMaxSpeed", wintypes.DWORD),
        ("iCtrlSpeed", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD),
        ("dwReserved2", wintypes.DWORD),
    ]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

user32.ShowCursor.argtypes = [wintypes.BOOL]
user32.ShowCursor.restype = ctypes.c_int

user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
user32.GetCursorInfo.restype = wintypes.BOOL

user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

user32.SetProcessDPIAware.argtypes = []
user32.SetProcessDPIAware.restype = wintypes.BOOL

user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
user32.SetThreadDesktop.restype = wintypes.BOOL
user32.CloseDesktop.argtypes = [wintypes.HANDLE]
user32.CloseDesktop.restype = wintypes.BOOL
user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]
user32.GetUserObjectInformationW.restype = wintypes.BOOL

_UOI_NAME = 2
_last_inj_err_ts = 0.0


def _injector_log(msg: str) -> None:
    """Grava diagnóstico em %PROGRAMDATA%\\Flow\\injector.log (seguro mesmo sem admin)."""
    try:
        base = Path(os.environ.get("PROGRAMDATA") or tempfile.gettempdir()) / "Flow"
        base.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(base / "injector.log", "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except OSError:
        pass

kernel32.GetCurrentThread.argtypes = []
kernel32.GetCurrentThread.restype = wintypes.HANDLE

kernel32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
kernel32.SetThreadPriority.restype = wintypes.BOOL


# --------------------------------------------------------------------------- #
# DPI e geometria da área de trabalho virtual
# --------------------------------------------------------------------------- #
_dpi_lock = threading.Lock()
_dpi_applied = False


def enable_dpi_awareness() -> None:
    """Torna o processo DPI-aware (pixels físicos reais) — precisa rodar antes das métricas."""
    global _dpi_applied
    with _dpi_lock:
        if _dpi_applied:
            return
        _dpi_applied = True
        try:
            fn = user32.SetProcessDpiAwarenessContext
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = wintypes.BOOL
            if fn(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
                return
        except AttributeError:
            pass
        try:
            shcore = ctypes.WinDLL("shcore")
            if shcore.SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
                return
        except (OSError, AttributeError):
            pass
        user32.SetProcessDPIAware()


@dataclass(frozen=True)
class VirtualDesktop:
    """Retângulo que engloba todos os monitores (a origem pode ser negativa)."""

    x: int
    y: int
    width: int
    height: int

    def clamp_offset(self, ox: int, oy: int) -> tuple[int, int]:
        return (
            min(max(ox, 0), self.width - 1),
            min(max(oy, 0), self.height - 1),
        )

    def normalize(self, abs_x: int, abs_y: int) -> tuple[int, int]:
        """Converte coordenadas absolutas de tela para o espaço 0..65535 do VIRTUALDESK."""
        ox, oy = self.clamp_offset(abs_x - self.x, abs_y - self.y)
        nx = (ox * 65535 + (self.width - 1) // 2) // max(1, self.width - 1)
        ny = (oy * 65535 + (self.height - 1) // 2) // max(1, self.height - 1)
        return nx, ny


def get_virtual_desktop() -> VirtualDesktop:
    enable_dpi_awareness()
    w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if w <= 0 or h <= 0:
        return VirtualDesktop(
            0,
            0,
            max(1, user32.GetSystemMetrics(SM_CXSCREEN)),
            max(1, user32.GetSystemMetrics(SM_CYSCREEN)),
        )
    return VirtualDesktop(
        user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        w,
        h,
    )


@dataclass(frozen=True)
class MonitorInfo:
    """Informações de um monitor físico detectado pelo Windows."""

    index: int
    device: str
    x: int
    y: int
    width: int
    height: int
    is_primary: bool


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)
user32.EnumDisplayMonitors.argtypes = [
    wintypes.HDC, ctypes.POINTER(wintypes.RECT), _MONITORENUMPROC, wintypes.LPARAM
]
user32.EnumDisplayMonitors.restype = wintypes.BOOL
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
user32.GetMonitorInfoW.restype = wintypes.BOOL

MONITORINFOF_PRIMARY = 0x00000001


def list_monitors() -> list[MonitorInfo]:
    """Enumera todos os monitores físicos ativos em pixels reais (DPI-aware)."""
    enable_dpi_awareness()
    found: list[MonitorInfo] = []

    def _cb(hmon, _hdc, _lprect, _lparam):
        info = _MONITORINFOEXW(cbSize=ctypes.sizeof(_MONITORINFOEXW))
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            found.append(
                MonitorInfo(
                    index=len(found) + 1,
                    device=info.szDevice,
                    x=r.left,
                    y=r.top,
                    width=max(1, r.right - r.left),
                    height=max(1, r.bottom - r.top),
                    is_primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                )
            )
        return True

    cb = _MONITORENUMPROC(_cb)
    user32.EnumDisplayMonitors(None, None, cb, 0)
    if not found:
        vd = get_virtual_desktop()
        found.append(
            MonitorInfo(index=1, device="DISPLAY1", x=vd.x, y=vd.y, width=vd.width, height=vd.height, is_primary=True)
        )
    return found


def has_physical_mouse() -> bool:
    """Heurística do Windows. Atenção: SM_MOUSEPRESENT raramente é 0 (mouses virtuais/portas)."""
    return bool(user32.GetSystemMetrics(SM_MOUSEPRESENT)) and user32.GetSystemMetrics(SM_CMOUSEBUTTONS) > 0


@dataclass(frozen=True)
class CursorState:
    showing: bool
    suppressed: bool
    x: int
    y: int


def cursor_state() -> Optional[CursorState]:
    """Estado real do cursor segundo o Windows (o que o DWM está renderizando)."""
    ci = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
    if not user32.GetCursorInfo(ctypes.byref(ci)):
        return None
    return CursorState(
        showing=bool(ci.flags & CURSOR_SHOWING),
        suppressed=bool(ci.flags & CURSOR_SUPPRESSED),
        x=ci.ptScreenPos.x,
        y=ci.ptScreenPos.y,
    )


# --------------------------------------------------------------------------- #
# Fallback headless: MouseKeys
# --------------------------------------------------------------------------- #
class MouseKeysGuard:
    """
    Liga o MouseKeys para o Windows desenhar o ponteiro sem mouse físico e restaura o estado
    original depois. Se o usuário já tinha o MouseKeys ligado, não mexe em nada.
    Efeito colateral enquanto ativo: com NumLock DESLIGADO, o teclado numérico move o mouse.
    """

    def __init__(self) -> None:
        self._saved: Optional[MOUSEKEYS] = None
        self.active = False
        atexit.register(self.release)

    @staticmethod
    def _read() -> Optional[MOUSEKEYS]:
        mk = MOUSEKEYS(cbSize=ctypes.sizeof(MOUSEKEYS))
        ok = user32.SystemParametersInfoW(SPI_GETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(mk), 0)
        return mk if ok else None

    def engage(self, force: bool = False) -> bool:
        if self.active and not force:
            return True
        current = self._read()
        if current is None:
            return False

        # Salva o estado original apenas na primeira ativação.
        if not self.active:
            if current.dwFlags & MKF_MOUSEKEYSON:
                self._saved = None  # já estava ligado pelo usuário
            else:
                self._saved = MOUSEKEYS.from_buffer_copy(current)

        wanted = MOUSEKEYS.from_buffer_copy(current)
        wanted.dwFlags |= MKF_MOUSEKEYSON | MKF_AVAILABLE
        if wanted.iMaxSpeed == 0:
            wanted.iMaxSpeed = 80
        if wanted.iTimeToMaxSpeed == 0:
            wanted.iTimeToMaxSpeed = 3000

        # Quando force=True (ex.: ao entrar na tela do Cliente ou após hotplug USB / Parsec),
        # o DWM do Windows pode estar com o sprite do cursor resetado mesmo com o flag ligado.
        # Alternar off -> on força o Windows a re-renderizar o ponteiro nativo imediatamente.
        if force and (current.dwFlags & MKF_MOUSEKEYSON):
            off_state = MOUSEKEYS.from_buffer_copy(wanted)
            off_state.dwFlags &= ~MKF_MOUSEKEYSON
            user32.SystemParametersInfoW(
                SPI_SETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(off_state), SPIF_SENDCHANGE
            )

        ok = user32.SystemParametersInfoW(
            SPI_SETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(wanted), SPIF_SENDCHANGE
        )
        self.active = bool(ok)
        if not ok and self._saved is not None:
            self._saved = None
        return self.active

    def release(self) -> None:
        if not self.active:
            return
        if self._saved is not None:
            user32.SystemParametersInfoW(
                SPI_SETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(self._saved), SPIF_SENDCHANGE
            )
        self._saved = None
        self.active = False


# --------------------------------------------------------------------------- #
# Backends de injeção
# --------------------------------------------------------------------------- #
class InjectionBackend(Protocol):
    """Interface de baixo nível. Os métodos acumulam eventos; ``flush`` os entrega ao SO."""

    name: str

    def move_absolute(self, nx: int, ny: int) -> None: ...
    def move_relative(self, dx: int, dy: int) -> None: ...
    def button(self, button: int, down: bool) -> None: ...
    def wheel(self, delta: int, horizontal: bool) -> None: ...
    def key(self, vk: int, scan: int, extended: bool, down: bool) -> None: ...
    def flush(self) -> int: ...


class SendInputBackend:
    """
    Backend padrão: monta um array de INPUT e entrega tudo num único ``SendInput`` atômico.
    Observação (UIPI): o Windows descarta silenciosamente eventos destinados a janelas de
    processos elevados (ex.: Gerenciador de Tarefas) se o Flow não estiver como administrador.
    """

    name = "SendInput"

    def __init__(self) -> None:
        self._pending: list[INPUT] = []
        self._warned = False

    def _mouse(self, dx: int, dy: int, data: int, flags: int) -> None:
        inp = INPUT(type=INPUT_MOUSE)
        inp.union.mi = MOUSEINPUT(
            dx=dx,
            dy=dy,
            mouseData=data & 0xFFFFFFFF,
            dwFlags=flags,
            time=0,
            dwExtraInfo=FLOW_INJECT_TAG,
        )
        self._pending.append(inp)

    def move_absolute(self, nx: int, ny: int) -> None:
        self._mouse(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)

    def move_relative(self, dx: int, dy: int) -> None:
        self._mouse(dx, dy, 0, MOUSEEVENTF_MOVE)

    def button(self, button: int, down: bool) -> None:
        spec = _BUTTON_FLAGS.get(button)
        if spec is None:
            return
        down_flag, up_flag, data = spec
        self._mouse(0, 0, data, down_flag if down else up_flag)

    def wheel(self, delta: int, horizontal: bool) -> None:
        self._mouse(0, 0, delta, MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL)

    def key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        flags = (KEYEVENTF_EXTENDEDKEY if extended else 0) | (0 if down else KEYEVENTF_KEYUP)
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.union.ki = KEYBDINPUT(
            wVk=vk & 0xFFFF,
            wScan=scan & 0xFFFF,
            dwFlags=flags,
            time=0,
            dwExtraInfo=FLOW_INJECT_TAG,
        )
        self._pending.append(inp)

    def flush(self) -> int:
        global _last_inj_err_ts
        n = len(self._pending)
        if n == 0:
            return 0
        arr = (INPUT * n)(*self._pending)
        self._pending.clear()
        ctypes.set_last_error(0)
        sent = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
        if sent != n:
            err = ctypes.get_last_error()
            now = time.monotonic()
            if not self._warned:
                self._warned = True
                print(f"[INPUT] SendInput injetou {sent}/{n} eventos (erro {err}).")
            if (now - _last_inj_err_ts) >= 1.0:
                _last_inj_err_ts = now
                _injector_log(f"SendInput injetou {sent}/{n} (erro={err})")
        return sent


class VirtualHidBackend:
    """
    Gancho para um driver HID virtual (ex.: vmulti, Interception, driver próprio via
    DeviceIoControl). Um mouse HID virtual faz o Windows enxergar um "mouse físico" de
    verdade, eliminando a necessidade do MouseKeys. Implemente os métodos abaixo
    traduzindo para relatórios HID e passe a instância para ``InputInjector(backend=...)``.
    """

    name = "VirtualHID"

    def __init__(self, device_path: str) -> None:
        self.device_path = device_path
        raise NotImplementedError("Backend HID virtual ainda não implementado (apenas o gancho).")

    def move_absolute(self, nx: int, ny: int) -> None:
        raise NotImplementedError

    def move_relative(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def button(self, button: int, down: bool) -> None:
        raise NotImplementedError

    def wheel(self, delta: int, horizontal: bool) -> None:
        raise NotImplementedError

    def key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        raise NotImplementedError

    def flush(self) -> int:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Injetor com thread dedicada
# --------------------------------------------------------------------------- #
_OP_ENTER = 1
_OP_LEAVE = 2
_OP_ABS = 3
_OP_REL = 4
_OP_BTN = 5
_OP_WHEEL = 6
_OP_KEY = 7
_OP_WAKE = 8
_OP_STOP = 9


class InputInjector:
    """
    Recebe comandos de qualquer thread (não bloqueante) e os injeta numa thread dedicada
    de alta prioridade. Coordenadas absolutas são offsets em pixels dentro da área de
    trabalho virtual (0..width-1, 0..height-1), exatamente o que o Host envia.

    mousekeys_mode:
      "always" -> liga o MouseKeys sempre que o cursor entra nesta tela (recomendado p/ PCs sem mouse)
      "auto"   -> só liga se o Windows reportar que não há mouse (SM_MOUSEPRESENT) ou se o
                  keepalive detectar que o cursor ficou invisível
      "never"  -> nunca mexe no MouseKeys
    """

    KEEPALIVE_INTERVAL = 1.0
    MAX_BATCH = 512

    def __init__(
        self,
        backend: Optional[InjectionBackend] = None,
        mousekeys_mode: str = "always",
        thread_priority: int = THREAD_PRIORITY_HIGHEST,
    ) -> None:
        if mousekeys_mode not in ("auto", "always", "never"):
            raise ValueError(f"mousekeys_mode inválido: {mousekeys_mode!r}")
        enable_dpi_awareness()
        self.backend: InjectionBackend = backend if backend is not None else SendInputBackend()
        self.mousekeys_mode = mousekeys_mode
        self._priority = thread_priority
        self._queue: queue.SimpleQueue[tuple[int, tuple]] = queue.SimpleQueue()
        self._thread: Optional[threading.Thread] = None
        self._desktop = get_virtual_desktop()
        self._mousekeys = MouseKeysGuard()

        # Estado abaixo é tocado apenas pela thread de injeção.
        self._on_screen = False
        self._cur_x = 0
        self._cur_y = 0
        self._show_cursor_delta = 0
        self._pressed_keys: dict[int, tuple[int, bool]] = {}
        self._pressed_buttons: set[int] = set()
        self.wake_count = 0

    # ---------------- API pública (thread-safe, não bloqueante) ---------------- #
    @property
    def desktop(self) -> VirtualDesktop:
        return self._desktop

    def refresh_desktop(self) -> VirtualDesktop:
        self._desktop = get_virtual_desktop()
        return self._desktop

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        self._thread = threading.Thread(target=self._run, name="FlowInputInjector", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        if self._thread is None:
            self._mousekeys.release()
            return
        self._queue.put((_OP_STOP, ()))
        self._thread.join(timeout)
        self._thread = None

    def enter(self, x: int, y: int) -> None:
        self._queue.put((_OP_ENTER, (x, y)))

    def leave(self) -> None:
        self._queue.put((_OP_LEAVE, ()))

    def move_absolute(self, x: int, y: int) -> None:
        self._queue.put((_OP_ABS, (x, y)))

    def move_relative(self, dx: int, dy: int) -> None:
        self._queue.put((_OP_REL, (dx, dy)))

    def button(self, button: int, down: bool) -> None:
        self._queue.put((_OP_BTN, (button, down)))

    def wheel(self, delta: int, horizontal: bool = False) -> None:
        self._queue.put((_OP_WHEEL, (delta, horizontal)))

    def key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        self._queue.put((_OP_KEY, (vk, scan, extended, down)))

    def wake(self) -> None:
        self._queue.put((_OP_WAKE, ()))

    def _get_desktop_name(self, hdesk) -> str:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        if user32.GetUserObjectInformationW(hdesk, _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value.strip()
        return ""

    def _sync_input_desktop(self, force: bool = False) -> None:
        """
        Garante que a thread de injeção esteja anexada ao desktop ativo (Default/Winlogon/UAC).
        Mantém o handle aberto e só fecha o anterior após aplicar o novo SetThreadDesktop.
        """
        now = time.monotonic()
        last_ts = getattr(self, "_last_sync_ts", 0.0)
        if not force and (now - last_ts) < 0.25:
            return
        self._last_sync_ts = now
        try:
            DESKTOP_ALL_ACCESS = 0x01FF
            DESKTOP_FALLBACK = 0x0001 | 0x0080 | 0x0100
            ctypes.set_last_error(0)
            hdesk = user32.OpenInputDesktop(0, False, DESKTOP_ALL_ACCESS)
            if not hdesk:
                hdesk = user32.OpenInputDesktop(0, False, DESKTOP_FALLBACK)
            if not hdesk:
                err = ctypes.get_last_error()
                if force or getattr(self, "_last_desk_err", None) != f"open:{err}":
                    self._last_desk_err = f"open:{err}"
                    _injector_log(f"OpenInputDesktop falhou (erro={err})")
                return

            desk_name = self._get_desktop_name(hdesk)
            prev_name = getattr(self, "_desktop_name", "")
            prev_handle = getattr(self, "_desktop_handle", None)

            if not force and desk_name and desk_name == prev_name and prev_handle:
                user32.CloseDesktop(hdesk)
                return

            ctypes.set_last_error(0)
            ok = bool(user32.SetThreadDesktop(hdesk))
            if ok:
                self._desktop_handle = hdesk
                self._desktop_name = desk_name
                self._last_desk_err = None
                if prev_handle:
                    user32.CloseDesktop(prev_handle)
                if desk_name != prev_name or force:
                    _injector_log(f"SetThreadDesktop OK -> '{desk_name or '?'}'")
            else:
                err = ctypes.get_last_error()
                user32.CloseDesktop(hdesk)
                if force or getattr(self, "_last_desk_err", None) != f"set:{err}:{desk_name}":
                    self._last_desk_err = f"set:{err}:{desk_name}"
                    _injector_log(f"SetThreadDesktop('{desk_name or '?'}') falhou (erro={err})")
        except Exception as exc:
            _injector_log(f"_sync_input_desktop exceção: {exc}")

    # ---------------- Thread de injeção ---------------- #
    def _run(self) -> None:
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), self._priority)
        self._last_sync_ts = 0.0
        self._sync_input_desktop(force=True)
        running = True
        try:
            while running:
                try:
                    if self._on_screen:
                        first = self._queue.get(timeout=self.KEEPALIVE_INTERVAL)
                    else:
                        first = self._queue.get()
                except queue.Empty:
                    self._sync_input_desktop()
                    self._keepalive()
                    continue

                if first[0] == _OP_ENTER:
                    self._sync_input_desktop(force=True)
                elif self._on_screen:
                    self._sync_input_desktop()

                batch = [first]
                while len(batch) < self.MAX_BATCH:
                    try:
                        batch.append(self._queue.get_nowait())
                    except queue.Empty:
                        break

                try:
                    running = self._process_batch(batch)
                except Exception as exc:  # nunca deixar a thread morrer
                    print(f"[INPUT] Erro ao injetar eventos: {exc}")
        finally:
            self._release_pressed()
            self.backend.flush()
            self._on_screen = False
            self._mousekeys.release()
            self._restore_show_cursor()

    def _process_batch(self, batch: list[tuple[int, tuple]]) -> bool:
        pending_abs: Optional[tuple[int, int]] = None
        rel_dx = 0
        rel_dy = 0
        has_rel = False

        def flush_motion() -> None:
            nonlocal pending_abs, rel_dx, rel_dy, has_rel
            if pending_abs is not None:
                self._emit_abs(*pending_abs)
                pending_abs = None
            if has_rel:
                self._emit_rel(rel_dx, rel_dy)
                rel_dx = rel_dy = 0
                has_rel = False

        for op, args in batch:
            # Movimentos consecutivos são coalescidos: só a posição final importa.
            if op == _OP_ABS:
                if has_rel:
                    flush_motion()
                pending_abs = args  # type: ignore[assignment]
                continue
            if op == _OP_REL:
                if pending_abs is not None:
                    flush_motion()
                rel_dx += args[0]
                rel_dy += args[1]
                has_rel = True
                continue

            flush_motion()  # preserva a ordem movimento -> clique/tecla
            if op == _OP_BTN:
                self._emit_button(*args)
            elif op == _OP_WHEEL:
                self.backend.wheel(*args)
            elif op == _OP_KEY:
                self._emit_key(*args)
            elif op == _OP_ENTER:
                self.backend.flush()
                self._do_enter(*args)
            elif op == _OP_LEAVE:
                self.backend.flush()
                self._do_leave()
            elif op == _OP_WAKE:
                self._emit_wake()
            elif op == _OP_STOP:
                self.backend.flush()
                return False

        flush_motion()
        self.backend.flush()
        return True

    def _emit_abs(self, x: int, y: int) -> None:
        vd = self._desktop
        ox, oy = vd.clamp_offset(x, y)
        nx, ny = vd.normalize(vd.x + ox, vd.y + oy)
        self.backend.move_absolute(nx, ny)
        self._cur_x, self._cur_y = ox, oy

    def _emit_rel(self, dx: int, dy: int) -> None:
        self.backend.move_relative(dx, dy)
        # Estimativa (a aceleração do ponteiro do Windows pode alterar o deslocamento real).
        self._cur_x, self._cur_y = self._desktop.clamp_offset(self._cur_x + dx, self._cur_y + dy)

    def _emit_button(self, button: int, down: bool) -> None:
        self.backend.button(button, down)
        if down:
            self._pressed_buttons.add(button)
        else:
            self._pressed_buttons.discard(button)

    def _emit_key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        self.backend.key(vk, scan, extended, down)
        if down:
            self._pressed_keys[vk] = (scan, extended)
        else:
            self._pressed_keys.pop(vk, None)

    def _emit_wake(self) -> None:
        """Eventos relativos reais fazem o subsistema de entrada voltar a desenhar o ponteiro."""
        self.backend.move_relative(0, 0)
        self.backend.move_relative(1, 0)
        self.backend.move_relative(-1, 0)
        self._emit_abs(self._cur_x, self._cur_y)  # corrige qualquer desvio da aceleração
        self.wake_count += 1

    def _release_pressed(self) -> None:
        """Evita teclas/botões 'presos' quando o cursor sai ou a conexão cai."""
        for vk, (scan, extended) in list(self._pressed_keys.items()):
            self.backend.key(vk, scan, extended, False)
        for button in list(self._pressed_buttons):
            self.backend.button(button, False)
        self._pressed_keys.clear()
        self._pressed_buttons.clear()

    def _should_force_cursor(self) -> bool:
        if self.mousekeys_mode == "always":
            return True
        if self.mousekeys_mode == "auto":
            return not has_physical_mouse()
        return False

    def _ensure_show_cursor(self) -> None:
        # Contador de exibição é por thread; só tem efeito sobre janelas desta thread,
        # mas mantém o contrato correto caso uma janela de captura seja criada aqui.
        for _ in range(32):
            count = user32.ShowCursor(True)
            self._show_cursor_delta += 1
            if count >= 0:
                break

    def _restore_show_cursor(self) -> None:
        while self._show_cursor_delta > 0:
            user32.ShowCursor(False)
            self._show_cursor_delta -= 1

    def _do_enter(self, x: int, y: int) -> None:
        self._desktop = get_virtual_desktop()  # monitores podem ter mudado
        self._on_screen = True
        if self._should_force_cursor():
            self._mousekeys.engage(force=True)
        self._ensure_show_cursor()
        self._emit_abs(x, y)
        self._emit_wake()
        self.backend.flush()

    def _do_leave(self) -> None:
        self._release_pressed()
        if self._on_screen:
            self._emit_abs(0, self._desktop.height - 1)  # estaciona no canto inferior esquerdo
        self.backend.flush()
        self._on_screen = False
        self._mousekeys.release()  # sem mouse físico, o cursor volta a ficar oculto
        self._restore_show_cursor()

    def _keepalive(self) -> None:
        if not self._on_screen:
            return
        state = cursor_state()
        if state is None or (state.showing and not state.suppressed):
            return
        if self.mousekeys_mode != "never":
            self._mousekeys.engage(force=True)
        self._emit_wake()
        self.backend.flush()


# --------------------------------------------------------------------------- #
# Autoteste manual
# --------------------------------------------------------------------------- #
def _selftest() -> None:
    import argparse
    import math
    import time

    parser = argparse.ArgumentParser(description="Autoteste do injetor nativo de mouse.")
    parser.add_argument("--mousekeys", choices=["auto", "always", "never"], default="always")
    parser.add_argument("--seconds", type=float, default=4.0)
    args = parser.parse_args()

    inj = InputInjector(mousekeys_mode=args.mousekeys)
    vd = inj.desktop
    print(f"Área virtual: origem ({vd.x}, {vd.y}) tamanho {vd.width}x{vd.height}")
    print(f"Mouse físico reportado pelo Windows: {has_physical_mouse()}")
    print(f"Antes: {cursor_state()}")

    inj.start()
    cx, cy = vd.width // 2, vd.height // 2
    inj.enter(cx, cy)
    time.sleep(0.3)
    print(f"Após enter/wake: {cursor_state()} | MouseKeys ativo: {inj._mousekeys.active}")

    start = time.perf_counter()
    moves = 0
    while time.perf_counter() - start < args.seconds:
        angle = (time.perf_counter() - start) * 2 * math.pi
        inj.move_absolute(int(cx + 250 * math.cos(angle)), int(cy + 250 * math.sin(angle)))
        moves += 1
        time.sleep(0.002)

    time.sleep(0.1)
    print(f"Movimentos enfileirados: {moves} | Wake-ups: {inj.wake_count}")
    print(f"Fim: {cursor_state()}")
    inj.leave()
    inj.stop()


if __name__ == "__main__":
    _selftest()
