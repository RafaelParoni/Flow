"""Zero-dependency Windows system tray icon using Shell_NotifyIconW (ctypes)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import threading
from typing import Callable, Optional

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IDI_APPLICATION = 32512
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
MF_STRING = 0x00000000

_PROJECT_ROOT = (
    Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
FAVICON_PATH = _PROJECT_ROOT / "favicon.ico"
FAVICON_OFF_PATH = _PROJECT_ROOT / "faviconOff.ico"
FAVICON_LOCK_PATH = _PROJECT_ROOT / "faviconCursorBlock.ico"

STATE_ICONS = {
    "normal": FAVICON_PATH,
    "off": FAVICON_OFF_PATH,
    "locked": FAVICON_LOCK_PATH,
}

STATE_TIPS_BY_LANG = {
    "English": {
        "normal": "Flow — Running",
        "off": "Flow — Stopped",
        "locked": "Flow — Cursor locked on screen",
    },
    "Português (BR)": {
        "normal": "Flow — Executando",
        "off": "Flow — Parado",
        "locked": "Flow — Cursor travado na tela",
    },
    "Español": {
        "normal": "Flow — En ejecución",
        "off": "Flow — Detenido",
        "locked": "Flow — Cursor bloqueado en pantalla",
    },
}

MENU_LABELS_BY_LANG = {
    "English": ("Open Flow", "Exit"),
    "Português (BR)": ("Abrir Flow", "Sair"),
    "Español": ("Abrir Flow", "Salir"),
}

STATE_TIPS = STATE_TIPS_BY_LANG["English"]
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

CMD_OPEN = 1001
CMD_EXIT = 1002

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HCURSOR),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HICON
user32.LoadImageW.argtypes = [
    wintypes.HINSTANCE,
    wintypes.LPCWSTR,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.LoadImageW.restype = wintypes.HANDLE
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.DestroyMenu.restype = wintypes.BOOL
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
]
user32.TrackPopupMenu.restype = wintypes.UINT
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class SystemTrayIcon:
    """Native Windows notification-area icon running on a background thread."""

    def __init__(
        self,
        tooltip: str,
        on_open: Callable[[], None],
        on_exit: Callable[[], None],
        language: str = "English",
    ) -> None:
        self.tooltip = tooltip[:127]
        self._on_open = on_open
        self._on_exit = on_exit
        self._hwnd: Optional[wintypes.HWND] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._icons: dict[str, object] = {}
        self._state = "off"
        self._language = language if language in STATE_TIPS_BY_LANG else "English"
        self._fallback_icon = None

    def _tip_for(self, state: str) -> str:
        tips = STATE_TIPS_BY_LANG.get(self._language, STATE_TIPS_BY_LANG["English"])
        return tips.get(state, self.tooltip)

    def set_language(self, language: str) -> None:
        self._language = language if language in STATE_TIPS_BY_LANG else "English"
        self.set_state(self._state)

    def _load_icon(self, path: Path):
        if path.exists():
            h = user32.LoadImageW(
                None,
                str(path),
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if h:
                return h
        return None

    def set_state(self, state: str, tooltip: Optional[str] = None) -> None:
        """Update tray icon state: 'off', 'normal', or 'locked'."""
        if state not in STATE_ICONS:
            state = "normal"
        self._state = state
        if not self._hwnd:
            return
        hicon = self._icons.get(state) or self._icons.get("normal") or self._fallback_icon
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_ICON | NIF_TIP
        nid.hIcon = hicon
        nid.szTip = tooltip or self._tip_for(state)
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="FlowTrayIcon", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stop_event.set()
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        self._hwnd = None

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"FlowTrayWindow_{id(self)}"
        self._fallback_icon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        for key, path in STATE_ICONS.items():
            icon = self._load_icon(path)
            if icon:
                self._icons[key] = icon
        hicon = self._icons.get(self._state) or self._icons.get("normal") or self._fallback_icon

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = self._tip_for(self._state)

        def wnd_proc(hwnd: wintypes.HWND, msg: int, wParam: int, lParam: int) -> int:
            if msg == WM_TRAYICON:
                ev = lParam & 0xFFFF
                if ev == WM_LBUTTONDBLCLK:
                    self._on_open()
                elif ev == WM_RBUTTONUP:
                    self._show_menu(hwnd)
                return 0
            if msg == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wParam, lParam)

        cb = WNDPROC(wnd_proc)
        wc = WNDCLASSEXW(
            cbSize=ctypes.sizeof(WNDCLASSEXW),
            style=0,
            lpfnWndProc=cb,
            cbClsExtra=0,
            cbWndExtra=0,
            hInstance=hinst,
            hIcon=hicon,
            hCursor=None,
            hbrBackground=None,
            lpszMenuName=None,
            lpszClassName=class_name,
            hIconSm=None,
        )
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, class_name, "FlowTray", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not hwnd:
            self._ready.set()
            return

        self._hwnd = hwnd
        nid.hWnd = hwnd
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._ready.set()

        msg = wintypes.MSG()
        while not self._stop_event.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _show_menu(self, hwnd: wintypes.HWND) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            open_lbl, exit_lbl = MENU_LABELS_BY_LANG.get(self._language, MENU_LABELS_BY_LANG["English"])
            user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, open_lbl)
            user32.AppendMenuW(menu, MF_STRING, CMD_EXIT, exit_lbl)
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(
                menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None
            )
            if cmd == CMD_OPEN:
                self._on_open()
            elif cmd == CMD_EXIT:
                self._on_exit()
        finally:
            user32.DestroyMenu(menu)
