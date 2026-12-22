"""Base Input-Leap-style mouse & keyboard sharing (Host -> Clients) using Win32 hooks + SendInput."""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import queue
import socket
import struct
import threading
import time
from typing import Optional

from syncs.protocol import ProtocolError, recv_exact

# Win32 Constants
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_MOUSEHWHEEL = 0x020E

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_PAINT = 0x000F
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_APP = 0x8000

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

LWA_COLORKEY = 0x00000001
SW_HIDE = 0
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
DI_NORMAL = 0x0003
IDC_ARROW = 32512

SM_CXSCREEN = 0
SM_CYSCREEN = 1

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
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

LLKHF_EXTENDED = 0x01
VK_PAUSE = 0x13
VK_SCROLL = 0x91

SPI_SETCURSORS = 0x0057
SPI_GETMOUSEKEYS = 0x0036
SPI_SETMOUSEKEYS = 0x0037
SPIF_SENDCHANGE = 0x0002
MKF_MOUSEKEYSON = 0x00000001
MKF_AVAILABLE = 0x00000002

OCR_SYSTEM_IDS = (
    32512,  # OCR_NORMAL
    32513,  # OCR_IBEAM
    32514,  # OCR_WAIT
    32515,  # OCR_CROSS
    32516,  # OCR_UP
    32642,  # OCR_SIZENWSE
    32643,  # OCR_SIZENESW
    32644,  # OCR_SIZEWE
    32645,  # OCR_SIZENS
    32646,  # OCR_SIZEALL
    32648,  # OCR_NO
    32649,  # OCR_HAND
    32650,  # OCR_APPSTARTING
)

# Wire protocol constants
INPUT_MAGIC = b"SINPUT"
HELLO_STRUCT = struct.Struct("!6sIIH")  # magic, screen_w, screen_h, name_len
EVENT_STRUCT = struct.Struct("!Biiii")  # ev_type, a, b, c, d

EV_MOUSE_ABS = 1   # a=x, b=y
EV_MOUSE_BTN = 2   # a=button (1=L,2=R,3=M,4=X1,5=X2), b=is_down (1/0)
EV_MOUSE_WHEEL = 3 # a=delta, b=is_horiz (0/1)
EV_KEY = 4         # a=vk_code, b=scan_code, c=is_extended (0/1), d=is_down (1/0)
EV_ENTER = 5       # a=x, b=y
EV_LEAVE = 6       # cursor left this client


# Win32 ctypes structures (64-bit safe)
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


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


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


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


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

user32.SetProcessDPIAware.argtypes = []
user32.SetProcessDPIAware.restype = wintypes.BOOL

user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL

user32.ShowCursor.argtypes = [wintypes.BOOL]
user32.ShowCursor.restype = ctypes.c_int

user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK

user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL

user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, WPARAM, LPARAM]
user32.CallNextHookEx.restype = LRESULT

user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL

user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL

user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT

user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, WPARAM, LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL

user32.CreateCursor.argtypes = [
    wintypes.HINSTANCE,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
user32.CreateCursor.restype = wintypes.HCURSOR

user32.CopyIcon.argtypes = [wintypes.HICON]
user32.CopyIcon.restype = wintypes.HICON

user32.SetSystemCursor.argtypes = [wintypes.HCURSOR, wintypes.DWORD]
user32.SetSystemCursor.restype = wintypes.BOOL

user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT

user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None

user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL

user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL

user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    wintypes.COLORREF,
    ctypes.c_ubyte,
    wintypes.DWORD,
]
user32.SetLayeredWindowAttributes.restype = wintypes.BOOL

user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wintypes.HCURSOR

user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wintypes.HDC

user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.EndPaint.restype = wintypes.BOOL

user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
user32.FillRect.restype = ctypes.c_int

user32.DrawIconEx.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HICON,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
    wintypes.HBRUSH,
    wintypes.UINT,
]
user32.DrawIconEx.restype = wintypes.BOOL

gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH

gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


_cursor_hidden = False
_prev_mousekeys: Optional[MOUSEKEYS] = None


def _hide_system_cursor() -> None:
    """Replace system cursors with a 32x32 transparent cursor."""
    global _cursor_hidden
    if _cursor_hidden:
        return
    and_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128))
    xor_mask = (ctypes.c_ubyte * 128)(*([0x00] * 128))
    blank = user32.CreateCursor(None, 0, 0, 32, 32, and_mask, xor_mask)
    if not blank:
        return
    for ocr_id in OCR_SYSTEM_IDS:
        copy = user32.CopyIcon(blank)
        if copy:
            user32.SetSystemCursor(copy, ocr_id)
    _cursor_hidden = True


def _restore_system_cursor() -> None:
    """Restore default Windows system cursors."""
    global _cursor_hidden
    if not _cursor_hidden:
        return
    user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)
    _cursor_hidden = False


def _ensure_cursor_visible_without_mouse() -> None:
    """Enable MouseKeys flag so Windows renders the cursor even with no physical mouse."""
    global _prev_mousekeys
    mk = MOUSEKEYS(cbSize=ctypes.sizeof(MOUSEKEYS))
    if user32.SystemParametersInfoW(SPI_GETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(mk), 0):
        if not (mk.dwFlags & MKF_MOUSEKEYSON):
            _prev_mousekeys = MOUSEKEYS(
                cbSize=mk.cbSize,
                dwFlags=mk.dwFlags,
                iMaxSpeed=mk.iMaxSpeed,
                iTimeToMaxSpeed=mk.iTimeToMaxSpeed,
                iCtrlSpeed=mk.iCtrlSpeed,
                dwReserved1=mk.dwReserved1,
                dwReserved2=mk.dwReserved2,
            )
            if mk.iMaxSpeed == 0:
                mk.iMaxSpeed = 40
            if mk.iTimeToMaxSpeed == 0:
                mk.iTimeToMaxSpeed = 3000
            mk.dwFlags |= MKF_MOUSEKEYSON | MKF_AVAILABLE
            user32.SystemParametersInfoW(
                SPI_SETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(mk), SPIF_SENDCHANGE
            )


def _restore_mousekeys() -> None:
    global _prev_mousekeys
    if _prev_mousekeys is not None:
        user32.SystemParametersInfoW(
            SPI_SETMOUSEKEYS, ctypes.sizeof(MOUSEKEYS), ctypes.byref(_prev_mousekeys), SPIF_SENDCHANGE
        )
        _prev_mousekeys = None


atexit.register(_restore_system_cursor)
atexit.register(_restore_mousekeys)


def get_screen_size() -> tuple[int, int]:
    user32.SetProcessDPIAware()
    w = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
    h = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
    return w, h


def pack_input_hello(screen_w: int, screen_h: int, hostname: str) -> bytes:
    name_bytes = hostname.encode("utf-8")[:65535]
    return HELLO_STRUCT.pack(INPUT_MAGIC, screen_w, screen_h, len(name_bytes)) + name_bytes


def unpack_input_hello(sock: socket.socket) -> tuple[int, int, str]:
    raw = recv_exact(sock, HELLO_STRUCT.size)
    magic, w, h, name_len = HELLO_STRUCT.unpack(raw)
    if magic != INPUT_MAGIC:
        raise ProtocolError(f"Cabeçalho de input inválido: {magic!r}")
    name = recv_exact(sock, name_len).decode("utf-8", errors="replace") if name_len > 0 else ""
    return max(1, w), max(1, h), name


def pack_input_event(ev_type: int, a: int = 0, b: int = 0, c: int = 0, d: int = 0) -> bytes:
    return EVENT_STRUCT.pack(ev_type, a, b, c, d)


def unpack_input_event(sock: socket.socket) -> tuple[int, int, int, int, int]:
    raw = recv_exact(sock, EVENT_STRUCT.size)
    return EVENT_STRUCT.unpack(raw)


def _wake_hardware_cursor() -> None:
    """Force Windows to render the hardware cursor even when no physical mouse is attached."""
    for _ in range(16):
        if user32.ShowCursor(True) >= 0:
            break
    inputs = (INPUT * 2)()
    inputs[0].type = INPUT_MOUSE
    inputs[0].union.mi = MOUSEINPUT(
        dx=1, dy=1, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0
    )
    inputs[1].type = INPUT_MOUSE
    inputs[1].union.mi = MOUSEINPUT(
        dx=-1, dy=-1, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0
    )
    user32.SendInput(2, inputs, ctypes.sizeof(INPUT))


def _inject_mouse_move_abs(x: int, y: int, screen_w: int, screen_h: int) -> None:
    clamped_x = max(0, min(screen_w - 1, x))
    clamped_y = max(0, min(screen_h - 1, y))
    norm_x = int(clamped_x * 65535 / max(1, screen_w - 1))
    norm_y = int(clamped_y * 65535 / max(1, screen_h - 1))
    inp = INPUT(type=INPUT_MOUSE)
    inp.union.mi = MOUSEINPUT(
        dx=norm_x,
        dy=norm_y,
        mouseData=0,
        dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
        time=0,
        dwExtraInfo=0,
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    user32.SetCursorPos(clamped_x, clamped_y)


def _inject_mouse_button(button: int, is_down: bool) -> None:
    flags = 0
    mouse_data = 0
    if button == 1:
        flags = MOUSEEVENTF_LEFTDOWN if is_down else MOUSEEVENTF_LEFTUP
    elif button == 2:
        flags = MOUSEEVENTF_RIGHTDOWN if is_down else MOUSEEVENTF_RIGHTUP
    elif button == 3:
        flags = MOUSEEVENTF_MIDDLEDOWN if is_down else MOUSEEVENTF_MIDDLEUP
    elif button == 4:
        flags = MOUSEEVENTF_XDOWN if is_down else MOUSEEVENTF_XUP
        mouse_data = 1
    elif button == 5:
        flags = MOUSEEVENTF_XDOWN if is_down else MOUSEEVENTF_XUP
        mouse_data = 2
    if not flags:
        return
    inp = INPUT(type=INPUT_MOUSE)
    inp.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=mouse_data, dwFlags=flags, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _inject_mouse_wheel(delta: int, is_horiz: bool) -> None:
    flags = MOUSEEVENTF_HWHEEL if is_horiz else MOUSEEVENTF_WHEEL
    inp = INPUT(type=INPUT_MOUSE)
    inp.union.mi = MOUSEINPUT(
        dx=0, dy=0, mouseData=ctypes.c_uint32(delta).value, dwFlags=flags, time=0, dwExtraInfo=0
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _inject_key(vk_code: int, scan_code: int, is_extended: bool, is_down: bool) -> None:
    flags = 0
    if is_extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if not is_down:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.union.ki = KEYBDINPUT(
        wVk=vk_code & 0xFFFF,
        wScan=scan_code & 0xFFFF,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


class _RemoteScreen:
    """Represents a connected Client screen arranged to the right of the Host."""

    def __init__(
        self, sock: socket.socket, ip: str, hostname: str, width: int, height: int
    ) -> None:
        self.sock = sock
        self.ip = ip
        self.hostname = hostname or ip
        self.width = width
        self.height = height
        self.send_queue: queue.SimpleQueue[Optional[bytes]] = queue.SimpleQueue()
        self.alive = True
        threading.Thread(target=self._writer_loop, daemon=True).start()

    def enqueue(self, payload: bytes) -> None:
        if self.alive:
            self.send_queue.put(payload)

    def close(self) -> None:
        self.alive = False
        self.send_queue.put(None)
        try:
            self.sock.close()
        except OSError:
            pass

    def _writer_loop(self) -> None:
        try:
            while self.alive:
                data = self.send_queue.get()
                if data is None:
                    break
                self.sock.sendall(data)
        except OSError:
            pass
        finally:
            self.alive = False


class InputHost:
    """
    Runs on the Host: captures local mouse & keyboard via Win32 low-level hooks.
    Moving the mouse past the right edge switches control to Client 1 (then Client 2, ...).
    Moving back past the left edge returns control to the previous screen / Host.
    Press ScrollLock or Pause at any time to immediately return control to the Host.
    """

    def __init__(self, input_port: int = 50508) -> None:
        self.input_port = input_port
        self._stop_event = threading.Event()
        self._server_sock: Optional[socket.socket] = None

        self._screens_lock = threading.Lock()
        self._screens: list[_RemoteScreen] = []
        # -1 = Host local; >= 0 = index into self._screens
        self._active_idx: int = -1
        self._remote_x: int = 0
        self._remote_y: int = 0

        self._host_w, self._host_h = get_screen_size()
        self._center_x = self._host_w // 2
        self._center_y = self._host_h // 2

        self._hook_thread_id: Optional[int] = None
        self._mouse_hook = None
        self._kb_hook = None

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.input_port))
        srv.listen(16)
        srv.settimeout(1.0)
        self._server_sock = srv

        threading.Thread(target=self._accept_loop, daemon=True).start()
        threading.Thread(target=self._hook_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()
        _restore_system_cursor()
        if self._hook_thread_id:
            # WM_QUIT = 0x0012
            user32.PostThreadMessageW(self._hook_thread_id, 0x0012, 0, 0)
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
        with self._screens_lock:
            for s in self._screens:
                s.close()
            self._screens.clear()
            self._active_idx = -1

    def _accept_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop_event.is_set():
            try:
                conn, addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                daemon=True,
            ).start()

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        ip = addr[0]
        screen: Optional[_RemoteScreen] = None
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(10.0)
            w, h, name = unpack_input_hello(conn)
            conn.settimeout(None)

            screen = _RemoteScreen(conn, ip, name, w, h)
            with self._screens_lock:
                self._screens.append(screen)
                idx = len(self._screens)
            print(
                f"[INPUT] Tela Cliente #{idx} conectada: {screen.hostname} ({ip}) [{w}x{h}] "
                f"(mova o mouse para a borda direita para entrar)"
            )

            # Wait until client disconnects
            while not self._stop_event.is_set() and screen.alive:
                chunk = conn.recv(64)
                if not chunk:
                    break
        except (OSError, ProtocolError):
            pass
        finally:
            if screen is not None:
                screen.close()
                with self._screens_lock:
                    if screen in self._screens:
                        removed_idx = self._screens.index(screen)
                        self._screens.remove(screen)
                        if self._active_idx == removed_idx:
                            self._switch_to_host(self._center_x, self._center_y)
                            print("[INPUT] Cliente ativo desconectou. Controle voltou ao Host.")
                        elif self._active_idx > removed_idx:
                            self._active_idx -= 1
                print(f"[INPUT] Tela Cliente desconectada: {screen.hostname} ({ip})")
            else:
                try:
                    conn.close()
                except OSError:
                    pass

    def _switch_to_host(self, entry_x: int, entry_y: int) -> None:
        self._active_idx = -1
        _restore_system_cursor()
        clamped_x = max(0, min(self._host_w - 2, entry_x))
        clamped_y = max(0, min(self._host_h - 1, entry_y))
        user32.SetCursorPos(clamped_x, clamped_y)
        print("[INPUT] Controle retornou para o Host")

    def _switch_to_client(self, idx: int, entry_x: int, entry_y: int) -> None:
        screen = self._screens[idx]
        self._active_idx = idx
        self._remote_x = max(0, min(screen.width - 1, entry_x))
        self._remote_y = max(0, min(screen.height - 1, entry_y))
        screen.enqueue(pack_input_event(EV_ENTER, self._remote_x, self._remote_y))
        # Hide Host cursor while controlling a Client and park at center so deltas never clip
        _hide_system_cursor()
        user32.SetCursorPos(self._center_x, self._center_y)
        print(f"[INPUT] Mouse/Teclado no Cliente #{idx + 1}: {screen.hostname}")

    def _hook_loop(self) -> None:
        self._hook_thread_id = kernel32.GetCurrentThreadId()

        def mouse_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0:
                info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if self._handle_mouse_event(wParam, info):
                    return 1
            return user32.CallNextHookEx(self._mouse_hook, nCode, wParam, lParam)

        def kb_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0:
                info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if self._handle_key_event(wParam, info):
                    return 1
            return user32.CallNextHookEx(self._kb_hook, nCode, wParam, lParam)

        mouse_cb = HOOKPROC(mouse_proc)
        kb_cb = HOOKPROC(kb_proc)

        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_cb, None, 0)
        self._kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, None, 0)

        msg = wintypes.MSG()
        while not self._stop_event.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None
        if self._kb_hook:
            user32.UnhookWindowsHookEx(self._kb_hook)
            self._kb_hook = None

    def _handle_mouse_event(self, wParam: int, info: MSLLHOOKSTRUCT) -> bool:
        with self._screens_lock:
            if not self._screens:
                self._active_idx = -1
                return False

            if self._active_idx == -1:
                # Currently on Host: check right-edge transition
                if wParam == WM_MOUSEMOVE and info.pt.x >= self._host_w - 1:
                    first = self._screens[0]
                    ratio_y = info.pt.y / max(1, self._host_h)
                    entry_y = int(ratio_y * first.height)
                    self._switch_to_client(0, 2, entry_y)
                    return True
                return False

            # Currently controlling a Client
            if self._active_idx >= len(self._screens):
                self._switch_to_host(self._center_x, self._center_y)
                return False

            screen = self._screens[self._active_idx]

            if wParam == WM_MOUSEMOVE:
                dx = info.pt.x - self._center_x
                dy = info.pt.y - self._center_y
                if dx == 0 and dy == 0:
                    return True

                new_x = self._remote_x + dx
                new_y = max(0, min(screen.height - 1, self._remote_y + dy))

                # Left edge -> move back left (to Host or previous Client)
                if new_x < 0:
                    ratio_y = new_y / max(1, screen.height)
                    screen.enqueue(pack_input_event(EV_LEAVE))
                    if self._active_idx == 0:
                        self._switch_to_host(self._host_w - 4, int(ratio_y * self._host_h))
                    else:
                        prev_screen = self._screens[self._active_idx - 1]
                        self._switch_to_client(
                            self._active_idx - 1,
                            prev_screen.width - 3,
                            int(ratio_y * prev_screen.height),
                        )
                    return True

                # Right edge -> move to next Client if available, else clamp
                if new_x >= screen.width:
                    if self._active_idx + 1 < len(self._screens):
                        ratio_y = new_y / max(1, screen.height)
                        screen.enqueue(pack_input_event(EV_LEAVE))
                        next_screen = self._screens[self._active_idx + 1]
                        self._switch_to_client(
                            self._active_idx + 1, 2, int(ratio_y * next_screen.height)
                        )
                        return True
                    new_x = screen.width - 1

                self._remote_x = new_x
                self._remote_y = new_y
                screen.enqueue(pack_input_event(EV_MOUSE_ABS, new_x, new_y))
                return True

            if wParam in (WM_LBUTTONDOWN, WM_LBUTTONUP):
                screen.enqueue(pack_input_event(EV_MOUSE_BTN, 1, 1 if wParam == WM_LBUTTONDOWN else 0))
                return True
            if wParam in (WM_RBUTTONDOWN, WM_RBUTTONUP):
                screen.enqueue(pack_input_event(EV_MOUSE_BTN, 2, 1 if wParam == WM_RBUTTONDOWN else 0))
                return True
            if wParam in (WM_MBUTTONDOWN, WM_MBUTTONUP):
                screen.enqueue(pack_input_event(EV_MOUSE_BTN, 3, 1 if wParam == WM_MBUTTONDOWN else 0))
                return True
            if wParam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                xbtn = (info.mouseData >> 16) & 0xFFFF
                btn_id = 4 if xbtn == 1 else 5
                screen.enqueue(
                    pack_input_event(EV_MOUSE_BTN, btn_id, 1 if wParam == WM_XBUTTONDOWN else 0)
                )
                return True
            if wParam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                delta = ctypes.c_int16((info.mouseData >> 16) & 0xFFFF).value
                screen.enqueue(
                    pack_input_event(EV_MOUSE_WHEEL, delta, 1 if wParam == WM_MOUSEHWHEEL else 0)
                )
                return True

            return True

    def _handle_key_event(self, wParam: int, info: KBDLLHOOKSTRUCT) -> bool:
        with self._screens_lock:
            if self._active_idx == -1 or self._active_idx >= len(self._screens):
                return False

            # Emergency return to Host: Pause or ScrollLock
            if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN) and info.vkCode in (VK_PAUSE, VK_SCROLL):
                self._screens[self._active_idx].enqueue(pack_input_event(EV_LEAVE))
                self._switch_to_host(self._center_x, self._center_y)
                return True

            is_down = 1 if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN) else 0
            is_ext = 1 if (info.flags & LLKHF_EXTENDED) else 0
            self._screens[self._active_idx].enqueue(
                pack_input_event(EV_KEY, info.vkCode, info.scanCode, is_ext, is_down)
            )
            return True


class _CursorOverlay:
    """
    Click-through transparent topmost window that draws the Windows arrow cursor
    at (x, y) on headless Clients where Windows hides the hardware cursor sprite.
    """

    WM_MOVE_CURSOR = WM_APP + 1
    WM_HIDE_CURSOR = WM_APP + 2
    COLOR_KEY = 0x00FF00FF  # Magenta

    def __init__(self) -> None:
        self._hwnd: Optional[wintypes.HWND] = None
        self._ready = threading.Event()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def move(self, x: int, y: int) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, self.WM_MOVE_CURSOR, x & 0xFFFFFFFF, y & 0xFFFFFFFF)

    def hide(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, self.WM_HIDE_CURSOR, 0, 0)

    def close(self) -> None:
        self._stop_event.set()
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        bg_brush = gdi32.CreateSolidBrush(self.COLOR_KEY)
        arrow = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        class_name = f"SyncsCursorOverlay_{id(self)}"

        def wnd_proc(hwnd: wintypes.HWND, msg: int, wParam: int, lParam: int) -> int:
            if msg == self.WM_MOVE_CURSOR:
                x = ctypes.c_int32(wParam).value
                y = ctypes.c_int32(lParam).value
                user32.SetWindowPos(
                    hwnd, HWND_TOPMOST, x, y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
                )
                return 0
            if msg == self.WM_HIDE_CURSOR:
                user32.ShowWindow(hwnd, SW_HIDE)
                return 0
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                if hdc:
                    rc = wintypes.RECT(0, 0, 32, 32)
                    user32.FillRect(hdc, ctypes.byref(rc), bg_brush)
                    if arrow:
                        user32.DrawIconEx(hdc, 0, 0, arrow, 32, 32, 0, None, DI_NORMAL)
                    user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_DESTROY:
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
            hIcon=None,
            hCursor=None,
            hbrBackground=bg_brush,
            lpszMenuName=None,
            lpszClassName=class_name,
            hIconSm=None,
        )
        user32.RegisterClassExW(ctypes.byref(wc))

        ex_style = (
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
        hwnd = user32.CreateWindowExW(
            ex_style, class_name, "", WS_POPUP, 0, 0, 32, 32, None, None, hinst, None
        )
        if hwnd:
            user32.SetLayeredWindowAttributes(hwnd, self.COLOR_KEY, 0, LWA_COLORKEY)
            self._hwnd = hwnd
        self._ready.set()

        msg = wintypes.MSG()
        while not self._stop_event.is_set() and self._hwnd:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        gdi32.DeleteObject(bg_brush)


class InputClient:
    """Runs on a Client: connects to Host and injects received mouse & keyboard events."""

    def __init__(self, host_ip: str, input_port: int = 50508) -> None:
        self.host_ip = host_ip
        self.input_port = input_port
        self.hostname = socket.gethostname()
        self._stop_event = threading.Event()
        self._sock: Optional[socket.socket] = None

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()
        _restore_system_cursor()
        _restore_mousekeys()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(10.0)
            try:
                sock.connect((self.host_ip, self.input_port))
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(None)
                self._sock = sock

                w, h = get_screen_size()
                _ensure_cursor_visible_without_mouse()
                sock.sendall(pack_input_hello(w, h, self.hostname))
                print(f"[INPUT] Conectado ao Host {self.host_ip}:{self.input_port} (tela {w}x{h})")

                while not self._stop_event.is_set():
                    ev_type, a, b, c, d = unpack_input_event(sock)
                    if ev_type == EV_ENTER:
                        print(f"[INPUT] Cursor entrou na tela ({a}, {b})")
                        _wake_hardware_cursor()
                        _inject_mouse_move_abs(a, b, w, h)
                    elif ev_type == EV_MOUSE_ABS:
                        _inject_mouse_move_abs(a, b, w, h)
                    elif ev_type == EV_MOUSE_BTN:
                        _inject_mouse_button(a, bool(b))
                    elif ev_type == EV_MOUSE_WHEEL:
                        _inject_mouse_wheel(a, bool(b))
                    elif ev_type == EV_KEY:
                        _inject_key(a, b, bool(c), bool(d))
                    elif ev_type == EV_LEAVE:
                        _inject_mouse_move_abs(0, h - 1, w, h)
            except (OSError, ProtocolError) as exc:
                if not self._stop_event.is_set():
                    print(f"[INPUT] Conexão com Host perdida ({exc}). Reconectando em 3s...")
            finally:
                if self._sock is sock:
                    self._sock = None
                try:
                    sock.close()
                except OSError:
                    pass
                self._stop_event.wait(3.0)
