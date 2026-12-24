"""
Compartilhamento de mouse e teclado estilo Input Leap (Host -> Clientes).

Host:    captura mouse/teclado com hooks de baixo nível (WH_MOUSE_LL / WH_KEYBOARD_LL),
         decide em qual tela o cursor está e envia eventos pela rede.
Cliente: recebe os eventos e os repassa ao InputInjector (flow/input_injector.py), que
         injeta via SendInput numa thread dedicada e mantém o cursor nativo visível.
"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import queue
import socket
import struct
import threading
from typing import Callable, Optional

from flow import APP_VERSION
from flow.hotkeys import (
    MOD_VKS,
    MOUSE_TRIGGER_NAMES,
    hotkey_matches_event,
    key_name_to_vk,
    mouse_name_to_button,
    parse_key_combo,
    screen_allowed,
    vk_to_key_name,
)
from flow.input_injector import (
    FLOW_INJECT_TAG,
    InputInjector,
    SendInputBackend,
    enable_dpi_awareness,
    get_virtual_desktop,
)
from flow.protocol import ProtocolError, decode_hello_identity, encode_hello_identity, recv_exact

enable_dpi_awareness()

# --------------------------------------------------------------------------- #
# Constantes Win32 (lado Host)
# --------------------------------------------------------------------------- #
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012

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

LLKHF_EXTENDED = 0x01
LLMHF_INJECTED = 0x01
VK_PAUSE = 0x13
VK_SCROLL = 0x91
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C

SM_CXSCREEN = 0
SM_CYSCREEN = 1

SPI_SETCURSORS = 0x0057
OCR_SYSTEM_IDS = (
    32512, 32513, 32514, 32515, 32516, 32642, 32643,
    32644, 32645, 32646, 32648, 32649, 32650,
)

# --------------------------------------------------------------------------- #
# Protocolo de rede
# --------------------------------------------------------------------------- #
INPUT_MAGIC = b"SINPUT"
HELLO_STRUCT = struct.Struct("!6sIIH")  # magic, largura virtual, altura virtual, name_len
EVENT_STRUCT = struct.Struct("!Biiii")  # ev_type, a, b, c, d

EV_MOUSE_ABS = 1    # a=x, b=y (offset na área virtual do Cliente)
EV_MOUSE_BTN = 2    # a=botão (1=L,2=R,3=M,4=X1,5=X2), b=down
EV_MOUSE_WHEEL = 3  # a=delta, b=horizontal
EV_KEY = 4          # a=vk, b=scan, c=estendida, d=down
EV_ENTER = 5        # a=x, b=y
EV_LEAVE = 6
EV_MOUSE_REL = 7    # a=dx, b=dy

# --------------------------------------------------------------------------- #
# Estruturas e bindings Win32
# --------------------------------------------------------------------------- #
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


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

# SetCursorPos é usado SOMENTE no Host, para "estacionar" o cursor local (warp),
# exatamente como o MSWindowsScreen::warpCursor do Input Leap. A injeção no Cliente
# é 100% via SendInput (input_injector.py).
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL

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
    wintypes.HINSTANCE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p,
]
user32.CreateCursor.restype = wintypes.HCURSOR

user32.CopyIcon.argtypes = [wintypes.HICON]
user32.CopyIcon.restype = wintypes.HICON

user32.SetSystemCursor.argtypes = [wintypes.HCURSOR, wintypes.DWORD]
user32.SetSystemCursor.restype = wintypes.BOOL

user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# --------------------------------------------------------------------------- #
# Ocultar cursor do Host enquanto ele controla um Cliente
# --------------------------------------------------------------------------- #
_cursor_hidden = False


def _hide_system_cursor() -> None:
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
    global _cursor_hidden
    if not _cursor_hidden:
        return
    user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)
    _cursor_hidden = False


atexit.register(_restore_system_cursor)


def get_screen_size() -> tuple[int, int]:
    """Tamanho da área de trabalho virtual (todos os monitores)."""
    vd = get_virtual_desktop()
    return vd.width, vd.height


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
    return EVENT_STRUCT.unpack(recv_exact(sock, EVENT_STRUCT.size))


# --------------------------------------------------------------------------- #
# Host
# --------------------------------------------------------------------------- #
class _RemoteScreen:
    """Tela de um Cliente, posicionada à direita do Host (Cliente #1, #2, ...)."""

    def __init__(
        self, sock: socket.socket, ip: str, hostname: str, width: int, height: int, version: str = ""
    ) -> None:
        self.sock = sock
        self.ip = ip
        self.hostname = hostname or ip
        self.width = width
        self.height = height
        self.version = version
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


def find_grid_neighbor(
    grid: dict[str, str], current_name: str, direction: str
) -> Optional[str]:
    """Return the PC name placed adjacent to current_name in a 3x6 layout grid."""
    deltas = {
        "left": (0, -1),
        "right": (0, 1),
        "up": (-1, 0),
        "down": (1, 0),
    }
    if direction not in deltas:
        return None
    dr, dc = deltas[direction]
    cur_pos: Optional[tuple[int, int]] = None
    for key, name in grid.items():
        if name == current_name:
            try:
                r_str, c_str = key.split(",")
                cur_pos = (int(r_str), int(c_str))
            except ValueError:
                continue
            break
    if cur_pos is None:
        return None
    target_key = f"{cur_pos[0] + dr},{cur_pos[1] + dc}"
    return grid.get(target_key)


class InputHost:
    """
    Captura mouse/teclado locais. Borda direita -> Cliente #1 (depois #2...).
    Borda esquerda volta para a tela anterior / Host. ScrollLock ou Pause voltam ao Host.
    relative_mouse=True envia deltas (EV_MOUSE_REL) em vez de posições absolutas.
    """

    def __init__(
        self,
        input_port: int = 50508,
        relative_mouse: bool = False,
        layout_grid: Optional[dict[str, str]] = None,
        host_name: Optional[str] = None,
        hotkeys: Optional[list[dict]] = None,
        on_cursor_lock_changed: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self.input_port = input_port
        self.relative_mouse = relative_mouse
        self._layout_grid: dict[str, str] = dict(layout_grid) if layout_grid else {}
        self._host_name: str = host_name or socket.gethostname()
        self._hotkeys: list[dict] = list(hotkeys) if hotkeys else []
        self._on_cursor_lock_changed = on_cursor_lock_changed
        self._active_mods: set[str] = set()
        self._held_keys: set[int] = set()
        self._cursor_locked: bool = False
        self._last_client_name: Optional[str] = None
        self._local_backend = SendInputBackend()
        self._stop_event = threading.Event()
        self._server_sock: Optional[socket.socket] = None

        self._screens_lock = threading.Lock()
        self._screens: list[_RemoteScreen] = []
        self._active_idx: int = -1  # -1 = Host
        self._remote_x = 0
        self._remote_y = 0

        vd = get_virtual_desktop()
        self._host_x, self._host_y = vd.x, vd.y
        self._host_w, self._host_h = vd.width, vd.height
        # Ponto de estacionamento: centro do monitor principal (sempre existe).
        self._center_x = max(2, user32.GetSystemMetrics(SM_CXSCREEN)) // 2
        self._center_y = max(2, user32.GetSystemMetrics(SM_CYSCREEN)) // 2

        self._hook_thread_id: Optional[int] = None
        self._mouse_hook = None
        self._kb_hook = None
        self._mouse_cb = None
        self._kb_cb = None
        self._action_queue: queue.SimpleQueue[Optional[tuple[dict, str]]] = queue.SimpleQueue()
        self._action_thread: Optional[threading.Thread] = None
        self._hooks_ready = threading.Event()

    def start(self) -> None:
        self._hooks_ready.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.input_port))
        srv.listen(16)
        srv.settimeout(1.0)
        self._server_sock = srv
        self._action_thread = threading.Thread(
            target=self._action_worker_loop, name="FlowHotkeyWorker", daemon=True
        )
        self._action_thread.start()
        threading.Thread(target=self._accept_loop, name="FlowInputAccept", daemon=True).start()
        threading.Thread(target=self._hook_loop, name="FlowInputHooks", daemon=True).start()
        self._hooks_ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stop_event.set()
        self._action_queue.put(None)
        _restore_system_cursor()
        if self._hook_thread_id:
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)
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
            threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True).start()

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        ip = addr[0]
        screen: Optional[_RemoteScreen] = None
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(10.0)
            w, h, name = unpack_input_hello(conn)
            conn.settimeout(None)

            raw_name = name
            hostname, version = decode_hello_identity(raw_name)
            screen = _RemoteScreen(conn, ip, hostname, w, h, version=version)
            with self._screens_lock:
                # Remove conexão antiga duplicada do mesmo Cliente (ex.: transição GUI <-> Winlogon)
                old_screens = [s for s in self._screens if s.hostname.lower() == screen.hostname.lower()]
                for old in old_screens:
                    old_idx = self._screens.index(old)
                    self._screens.remove(old)
                    if self._active_idx == old_idx:
                        self._active_idx = -1
                    elif self._active_idx > old_idx:
                        self._active_idx -= 1
                    old.close()
                self._screens.append(screen)
                idx = len(self._screens)
            ver_tag = f" v{version}" if version else " (versão desconhecida)"
            print(
                f"[INPUT] Tela Cliente #{idx} conectada: {screen.hostname}{ver_tag} ({ip}) [{w}x{h}] "
                "(mova o mouse para a borda direita para entrar)"
            )
            if version != APP_VERSION:
                print(
                    f"[AVISO] {screen.hostname} está em versão diferente do Host "
                    f"(cliente={version or 'desconhecida'}, host={APP_VERSION}). "
                    "Atualize todos os clientes para a mesma versão do host."
                )
            while not self._stop_event.is_set() and screen.alive:
                if not conn.recv(64):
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

    def set_hotkeys(self, hotkeys: list[dict]) -> None:
        """Update configured hotkeys/actions in real time."""
        with self._screens_lock:
            self._hotkeys = list(hotkeys)

    def get_client_versions(self) -> dict[str, str]:
        """Return {hostname: version} for connected input clients."""
        with self._screens_lock:
            return {s.hostname: (s.version or "desconhecida") for s in self._screens}

    def _current_screen_name(self) -> str:
        if self._active_idx == -1 or self._active_idx >= len(self._screens):
            return self._host_name
        return self._screens[self._active_idx].hostname

    def _send_key_combo_to_target(self, target_name: str, combo: str, mode: str) -> None:
        """Inject key/mouse button (key_down / key_up / key_tap) on Host or a Client."""
        mods, main_key = parse_key_combo(combo)
        mod_vks: list[int] = []
        for m in ("Ctrl", "Alt", "Shift", "Win"):
            if m in mods:
                mvk = key_name_to_vk(m)
                if mvk is not None:
                    mod_vks.append(mvk)
        mouse_btn = mouse_name_to_button(main_key)
        main_vk = None if mouse_btn is not None else (key_name_to_vk(main_key) if main_key else None)
        if not mod_vks and mouse_btn is None and main_vk is None:
            return

        is_host = target_name.lower() == self._host_name.lower()
        target_screen: Optional[_RemoteScreen] = None
        if not is_host:
            idx = self._find_screen_index_by_name(target_name)
            if idx is None:
                return
            target_screen = self._screens[idx]

        def emit_vk(vk: int, down: bool) -> None:
            if is_host:
                self._local_backend.key(vk, 0, False, down)
                self._local_backend.flush()
            elif target_screen is not None:
                target_screen.enqueue(pack_input_event(EV_KEY, vk, 0, 0, int(down)))

        def emit_btn(btn: int, down: bool) -> None:
            if is_host:
                self._local_backend.button(btn, down)
                self._local_backend.flush()
            elif target_screen is not None:
                target_screen.enqueue(pack_input_event(EV_MOUSE_BTN, btn, int(down)))

        if mode == "key_down":
            for vk in mod_vks:
                emit_vk(vk, True)
            if mouse_btn is not None:
                emit_btn(mouse_btn, True)
            elif main_vk is not None:
                emit_vk(main_vk, True)
        elif mode == "key_up":
            if mouse_btn is not None:
                emit_btn(mouse_btn, False)
            elif main_vk is not None:
                emit_vk(main_vk, False)
            for vk in reversed(mod_vks):
                emit_vk(vk, False)
        else:  # key_tap
            for vk in mod_vks:
                emit_vk(vk, True)
            if mouse_btn is not None:
                emit_btn(mouse_btn, True)
                emit_btn(mouse_btn, False)
            elif main_vk is not None:
                emit_vk(main_vk, True)
                emit_vk(main_vk, False)
            for vk in reversed(mod_vks):
                emit_vk(vk, False)

    def _action_worker_loop(self) -> None:
        """Executa ações de hotkey fora do callback WH_KEYBOARD_LL / WH_MOUSE_LL."""
        while not self._stop_event.is_set():
            item = self._action_queue.get()
            if item is None:
                break
            action, cur_name = item
            try:
                self._execute_hotkey_action(action, origin_screen=cur_name)
            except Exception as exc:
                print(f"[ERRO ATALHO] {exc}")

    def _get_live_mods(self) -> set[str]:
        """Lê o estado real dos modificadores via GetAsyncKeyState (evita tecla presa)."""
        mods: set[str] = set()
        if user32.GetAsyncKeyState(VK_CONTROL) & 0x8000:
            mods.add("Ctrl")
        if user32.GetAsyncKeyState(VK_MENU) & 0x8000:
            mods.add("Alt")
        if user32.GetAsyncKeyState(VK_SHIFT) & 0x8000:
            mods.add("Shift")
        if (user32.GetAsyncKeyState(VK_LWIN) & 0x8000) or (
            user32.GetAsyncKeyState(VK_RWIN) & 0x8000
        ):
            mods.add("Win")
        return mods or self._active_mods

    def _execute_hotkey_action(self, action: dict, origin_screen: Optional[str] = None) -> None:
        atype = action.get("type", "")
        log_msg: Optional[str] = None
        lock_changed_to: Optional[bool] = None

        with self._screens_lock:
            cur_name = origin_screen or self._current_screen_name()

            if atype in ("key_down", "key_up", "key_tap"):
                key_combo = str(action.get("key") or "").strip()
                if not key_combo:
                    return
                targets = action.get("target_screens") or []
                if not targets:
                    targets = [cur_name]
                # Separa alvos locais e remotos para não segurar lock durante SendInput
                local_targets: list[str] = []
                remote_targets: list[tuple[_RemoteScreen, str]] = []
                for tname in targets:
                    tstr = str(tname)
                    if tstr.lower() == self._host_name.lower():
                        local_targets.append(tstr)
                    else:
                        idx = self._find_screen_index_by_name(tstr)
                        if idx is not None:
                            remote_targets.append((self._screens[idx], tstr))
                log_msg = f"[ATALHO] {atype} '{key_combo}' -> {', '.join(str(t) for t in targets)}"
            elif atype == "switch_to_screen":
                target = str(action.get("target_screen") or "").strip()
                if not target:
                    return
                if target.lower() == self._host_name.lower():
                    if self._active_idx != -1:
                        self._screens[self._active_idx].enqueue(pack_input_event(EV_LEAVE))
                    self._switch_to_host(self._center_x, self._center_y)
                    log_msg = f"[ATALHO] Mudar para tela -> {self._host_name} (Host)"
                else:
                    idx = self._find_screen_index_by_name(target)
                    if idx is None:
                        log_msg = f"[ATALHO] Tela '{target}' não encontrada/conectada."
                    else:
                        if self._active_idx != -1 and self._active_idx != idx:
                            self._screens[self._active_idx].enqueue(pack_input_event(EV_LEAVE))
                        sc = self._screens[idx]
                        self._last_client_name = sc.hostname
                        self._switch_to_client(idx, sc.width // 2, sc.height // 2)
                        log_msg = f"[ATALHO] Mudar para tela -> {sc.hostname}"
            elif atype == "lock_cursor":
                mode = str(action.get("lock_mode") or "toggle").lower()
                if mode == "toggle":
                    self._cursor_locked = not self._cursor_locked
                elif mode == "on":
                    self._cursor_locked = True
                elif mode == "off":
                    self._cursor_locked = False
                lock_changed_to = self._cursor_locked
                log_msg = (
                    f"[ATALHO] Travar cursor na tela ({cur_name}): "
                    f"{'ON' if self._cursor_locked else 'OFF'}"
                )
            else:
                return

        if atype in ("key_down", "key_up", "key_tap"):
            key_combo = str(action.get("key") or "").strip()
            for tstr in local_targets:
                self._send_key_combo_to_target(tstr, key_combo, atype)
            for sc, _tstr in remote_targets:
                mods, main_key = parse_key_combo(key_combo)
                mod_vks: list[int] = []
                for m in ("Ctrl", "Alt", "Shift", "Win"):
                    if m in mods:
                        mvk = key_name_to_vk(m)
                        if mvk is not None:
                            mod_vks.append(mvk)
                mouse_btn = mouse_name_to_button(main_key)
                main_vk = None if mouse_btn is not None else (key_name_to_vk(main_key) if main_key else None)
                if atype == "key_down":
                    for vk in mod_vks:
                        sc.enqueue(pack_input_event(EV_KEY, vk, 0, 0, 1))
                    if mouse_btn is not None:
                        sc.enqueue(pack_input_event(EV_MOUSE_BTN, mouse_btn, 1))
                    elif main_vk is not None:
                        sc.enqueue(pack_input_event(EV_KEY, main_vk, 0, 0, 1))
                elif atype == "key_up":
                    if mouse_btn is not None:
                        sc.enqueue(pack_input_event(EV_MOUSE_BTN, mouse_btn, 0))
                    elif main_vk is not None:
                        sc.enqueue(pack_input_event(EV_KEY, main_vk, 0, 0, 0))
                    for vk in reversed(mod_vks):
                        sc.enqueue(pack_input_event(EV_KEY, vk, 0, 0, 0))
                else:
                    for vk in mod_vks:
                        sc.enqueue(pack_input_event(EV_KEY, vk, 0, 0, 1))
                    if mouse_btn is not None:
                        sc.enqueue(pack_input_event(EV_MOUSE_BTN, mouse_btn, 1))
                        sc.enqueue(pack_input_event(EV_MOUSE_BTN, mouse_btn, 0))
                    elif main_vk is not None:
                        sc.enqueue(pack_input_event(EV_KEY, main_vk, 0, 0, 1))
                        sc.enqueue(pack_input_event(EV_KEY, main_vk, 0, 0, 0))
                    for vk in reversed(mod_vks):
                        sc.enqueue(pack_input_event(EV_KEY, vk, 0, 0, 0))

        if lock_changed_to is not None and self._on_cursor_lock_changed is not None:
            try:
                self._on_cursor_lock_changed(lock_changed_to)
            except Exception:
                pass

        if log_msg:
            print(log_msg)

    def _try_trigger_hotkeys(
        self,
        event_key: str,
        is_down: bool,
        *,
        dispatch_async: bool = False,
        mods: Optional[set[str]] = None,
    ) -> bool:
        if not self._hotkeys:
            return False
        phase = "press" if is_down else "release"
        cur_name = self._current_screen_name()
        active_mods = self._active_mods if mods is None else mods
        matched = False
        for hk in self._hotkeys:
            trigger = str(hk.get("trigger") or "").strip()
            if not trigger:
                continue
            if not screen_allowed(hk.get("only_when_on"), cur_name):
                continue
            if not hotkey_matches_event(trigger, active_mods, event_key):
                continue
            for action in hk.get("actions") or []:
                if str(action.get("trigger_on") or "press") == phase:
                    if dispatch_async:
                        self._action_queue.put((dict(action), cur_name))
                    else:
                        self._execute_hotkey_action(action, origin_screen=cur_name)
                    matched = True
        return matched

    def _switch_to_host(self, entry_x: int, entry_y: int) -> None:
        self._active_idx = -1
        _restore_system_cursor()
        x = max(self._host_x, min(self._host_x + self._host_w - 2, entry_x))
        y = max(self._host_y, min(self._host_y + self._host_h - 1, entry_y))
        user32.SetCursorPos(x, y)
        print("[INPUT] Controle retornou para o Host")

    def _switch_to_client(self, idx: int, entry_x: int, entry_y: int) -> None:
        screen = self._screens[idx]
        self._active_idx = idx
        self._remote_x = max(0, min(screen.width - 1, entry_x))
        self._remote_y = max(0, min(screen.height - 1, entry_y))
        screen.enqueue(pack_input_event(EV_ENTER, self._remote_x, self._remote_y))
        _hide_system_cursor()
        user32.SetCursorPos(self._center_x, self._center_y)
        print(f"[INPUT] Mouse/Teclado no Cliente #{idx + 1}: {screen.hostname}")

    def _hook_loop(self) -> None:
        self._hook_thread_id = kernel32.GetCurrentThreadId()

        def mouse_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0:
                try:
                    info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if self._handle_mouse_event(wParam, info):
                        return 1
                except Exception:
                    _restore_system_cursor()
            return user32.CallNextHookEx(self._mouse_hook, nCode, wParam, lParam)

        def kb_proc(nCode: int, wParam: int, lParam: int) -> int:
            if nCode >= 0:
                try:
                    info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if self._handle_key_event(wParam, info):
                        return 1
                except Exception:
                    _restore_system_cursor()
            return user32.CallNextHookEx(self._kb_hook, nCode, wParam, lParam)

        self._mouse_cb = HOOKPROC(mouse_proc)
        self._kb_cb = HOOKPROC(kb_proc)
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_cb, None, 0)
        self._kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_cb, None, 0)
        self._hooks_ready.set()

        msg = wintypes.MSG()
        try:
            while not self._stop_event.is_set():
                if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
                self._mouse_hook = None
            if self._kb_hook:
                user32.UnhookWindowsHookEx(self._kb_hook)
                self._kb_hook = None
            _restore_system_cursor()

    def _find_screen_index_by_name(self, name: str) -> Optional[int]:
        for idx, s in enumerate(self._screens):
            if s.hostname.lower() == name.lower() or s.ip == name:
                return idx
        return None

    def _grid_transition(
        self, current_name: str, direction: str, rx: float, ry: float
    ) -> bool:
        neighbor = find_grid_neighbor(self._layout_grid, current_name, direction)
        if not neighbor:
            return False
        if neighbor.lower() == self._host_name.lower():
            if direction == "left":
                tx, ty = self._host_x + self._host_w - 4, self._host_y + int(ry * self._host_h)
            elif direction == "right":
                tx, ty = self._host_x + 3, self._host_y + int(ry * self._host_h)
            elif direction == "up":
                tx, ty = self._host_x + int(rx * self._host_w), self._host_y + self._host_h - 4
            else:
                tx, ty = self._host_x + int(rx * self._host_w), self._host_y + 3
            if self._active_idx != -1:
                self._screens[self._active_idx].enqueue(pack_input_event(EV_LEAVE))
            self._switch_to_host(tx, ty)
            return True

        target_idx = self._find_screen_index_by_name(neighbor)
        if target_idx is None:
            return False
        target = self._screens[target_idx]
        if direction == "left":
            tx, ty = target.width - 3, int(ry * target.height)
        elif direction == "right":
            tx, ty = 2, int(ry * target.height)
        elif direction == "up":
            tx, ty = int(rx * target.width), target.height - 3
        else:
            tx, ty = int(rx * target.width), 2
        if self._active_idx != -1:
            self._screens[self._active_idx].enqueue(pack_input_event(EV_LEAVE))
        self._switch_to_client(target_idx, tx, ty)
        return True

    def _handle_mouse_event(self, wParam: int, info: MSLLHOOKSTRUCT) -> bool:
        # Ignora eventos injetados pelo próprio Flow.
        if (info.flags & LLMHF_INJECTED) and info.dwExtraInfo == FLOW_INJECT_TAG:
            return False

        with self._screens_lock:
            if not self._screens:
                self._active_idx = -1
                return False

            if self._active_idx == -1:
                if wParam != WM_MOUSEMOVE:
                    if wParam in (WM_MBUTTONDOWN, WM_MBUTTONUP):
                        self._try_trigger_hotkeys(
                            "MOUSE3",
                            wParam == WM_MBUTTONDOWN,
                            dispatch_async=True,
                            mods=self._get_live_mods(),
                        )
                    elif wParam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                        xbtn = (info.mouseData >> 16) & 0xFFFF
                        self._try_trigger_hotkeys(
                            MOUSE_TRIGGER_NAMES.get(4 if xbtn == 1 else 5, "MOUSE4"),
                            wParam == WM_XBUTTONDOWN,
                            dispatch_async=True,
                            mods=self._get_live_mods(),
                        )
                    return False
                if self._cursor_locked:
                    return False
                if self._layout_grid:
                    rx = (info.pt.x - self._host_x) / max(1, self._host_w)
                    ry = (info.pt.y - self._host_y) / max(1, self._host_h)
                    if info.pt.x <= self._host_x:
                        return self._grid_transition(self._host_name, "left", rx, ry)
                    if info.pt.x >= self._host_x + self._host_w - 1:
                        return self._grid_transition(self._host_name, "right", rx, ry)
                    if info.pt.y <= self._host_y:
                        return self._grid_transition(self._host_name, "up", rx, ry)
                    if info.pt.y >= self._host_y + self._host_h - 1:
                        return self._grid_transition(self._host_name, "down", rx, ry)
                    return False
                if info.pt.x >= self._host_x + self._host_w - 1:
                    first = self._screens[0]
                    ratio_y = (info.pt.y - self._host_y) / max(1, self._host_h)
                    self._switch_to_client(0, 2, int(ratio_y * first.height))
                    return True
                return False

            if self._active_idx >= len(self._screens):
                self._switch_to_host(self._center_x, self._center_y)
                return False

            screen = self._screens[self._active_idx]

            if wParam == WM_MOUSEMOVE:
                dx = info.pt.x - self._center_x
                dy = info.pt.y - self._center_y
                if dx == 0 and dy == 0:
                    return True

                raw_x = self._remote_x + dx
                raw_y = self._remote_y + dy
                rx = max(0.0, min(1.0, raw_x / max(1, screen.width)))
                ry = max(0.0, min(1.0, raw_y / max(1, screen.height)))

                if self._cursor_locked:
                    new_x = max(0, min(screen.width - 1, raw_x))
                    new_y = max(0, min(screen.height - 1, raw_y))
                elif self._layout_grid:
                    if raw_x < 0 and self._grid_transition(screen.hostname, "left", rx, ry):
                        return True
                    if raw_x >= screen.width and self._grid_transition(screen.hostname, "right", rx, ry):
                        return True
                    if raw_y < 0 and self._grid_transition(screen.hostname, "up", rx, ry):
                        return True
                    if raw_y >= screen.height and self._grid_transition(screen.hostname, "down", rx, ry):
                        return True
                    new_x = max(0, min(screen.width - 1, raw_x))
                    new_y = max(0, min(screen.height - 1, raw_y))
                else:
                    new_x = raw_x
                    new_y = max(0, min(screen.height - 1, raw_y))
                    if new_x < 0:
                        ratio_y = new_y / max(1, screen.height)
                        screen.enqueue(pack_input_event(EV_LEAVE))
                        if self._active_idx == 0:
                            self._switch_to_host(
                                self._host_x + self._host_w - 4,
                                self._host_y + int(ratio_y * self._host_h),
                            )
                        else:
                            prev_screen = self._screens[self._active_idx - 1]
                            self._switch_to_client(
                                self._active_idx - 1,
                                prev_screen.width - 3,
                                int(ratio_y * prev_screen.height),
                            )
                        return True

                    if new_x >= screen.width:
                        if self._active_idx + 1 < len(self._screens):
                            ratio_y = new_y / max(1, screen.height)
                            screen.enqueue(pack_input_event(EV_LEAVE))
                            next_screen = self._screens[self._active_idx + 1]
                            self._switch_to_client(self._active_idx + 1, 2, int(ratio_y * next_screen.height))
                            return True
                        new_x = screen.width - 1

                if self.relative_mouse:
                    eff_dx = new_x - self._remote_x
                    eff_dy = new_y - self._remote_y
                    self._remote_x, self._remote_y = new_x, new_y
                    if eff_dx or eff_dy:
                        screen.enqueue(pack_input_event(EV_MOUSE_REL, eff_dx, eff_dy))
                else:
                    self._remote_x, self._remote_y = new_x, new_y
                    screen.enqueue(pack_input_event(EV_MOUSE_ABS, new_x, new_y))
                return True

            if wParam in (WM_LBUTTONDOWN, WM_LBUTTONUP):
                screen.enqueue(pack_input_event(EV_MOUSE_BTN, 1, int(wParam == WM_LBUTTONDOWN)))
                return True
            if wParam in (WM_RBUTTONDOWN, WM_RBUTTONUP):
                screen.enqueue(pack_input_event(EV_MOUSE_BTN, 2, int(wParam == WM_RBUTTONDOWN)))
                return True
            if wParam in (WM_MBUTTONDOWN, WM_MBUTTONUP):
                if self._try_trigger_hotkeys(
                    "MOUSE3",
                    wParam == WM_MBUTTONDOWN,
                    dispatch_async=True,
                    mods=self._get_live_mods(),
                ):
                    return True
                screen.enqueue(pack_input_event(EV_MOUSE_BTN, 3, int(wParam == WM_MBUTTONDOWN)))
                return True
            if wParam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                xbtn = (info.mouseData >> 16) & 0xFFFF
                btn_name = MOUSE_TRIGGER_NAMES.get(4 if xbtn == 1 else 5, "MOUSE4")
                if self._try_trigger_hotkeys(
                    btn_name,
                    wParam == WM_XBUTTONDOWN,
                    dispatch_async=True,
                    mods=self._get_live_mods(),
                ):
                    return True
                screen.enqueue(
                    pack_input_event(EV_MOUSE_BTN, 4 if xbtn == 1 else 5, int(wParam == WM_XBUTTONDOWN))
                )
                return True
            if wParam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                delta = ctypes.c_int16((info.mouseData >> 16) & 0xFFFF).value
                screen.enqueue(pack_input_event(EV_MOUSE_WHEEL, delta, int(wParam == WM_MOUSEHWHEEL)))
                return True
            return True

    def _handle_key_event(self, wParam: int, info: KBDLLHOOKSTRUCT) -> bool:
        # Ignore our own injected keys to prevent hotkey loops
        if (info.flags & 0x10) and info.dwExtraInfo == FLOW_INJECT_TAG:
            return False

        is_down = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_repeat = False
        if is_down:
            if info.vkCode in self._held_keys:
                is_repeat = True
            else:
                self._held_keys.add(info.vkCode)
        else:
            self._held_keys.discard(info.vkCode)

        mod_name = MOD_VKS.get(info.vkCode)
        if mod_name:
            if is_down:
                self._active_mods.add(mod_name)
            else:
                self._active_mods.discard(mod_name)

        with self._screens_lock:
            key_name = vk_to_key_name(info.vkCode) or mod_name
            if key_name and not is_repeat and self._try_trigger_hotkeys(
                key_name,
                is_down,
                dispatch_async=True,
                mods=self._get_live_mods(),
            ):
                return True

            if self._active_idx == -1 or self._active_idx >= len(self._screens):
                return False

            if is_down and not self._cursor_locked and info.vkCode in (VK_PAUSE, VK_SCROLL):
                self._screens[self._active_idx].enqueue(pack_input_event(EV_LEAVE))
                self._switch_to_host(self._center_x, self._center_y)
                return True

            is_ext = int(bool(info.flags & LLKHF_EXTENDED))
            self._screens[self._active_idx].enqueue(
                pack_input_event(EV_KEY, info.vkCode, info.scanCode, is_ext, int(is_down))
            )
            return True


# --------------------------------------------------------------------------- #
# Cliente
# --------------------------------------------------------------------------- #
class InputClient:
    """
    Conecta ao Host e repassa os eventos ao InputInjector. A thread de rede apenas
    decodifica e enfileira (não bloqueia); a injeção acontece na thread do injetor.
    """

    def __init__(
        self,
        host_ip: str,
        input_port: int = 50508,
        mousekeys_mode: str = "always",
        pause_on_lock_screen: bool = True,
    ) -> None:
        self.host_ip = host_ip
        self.input_port = input_port
        self.hostname = socket.gethostname()
        self.pause_on_lock_screen = pause_on_lock_screen
        self.injector = InputInjector(mousekeys_mode=mousekeys_mode)
        self._stop_event = threading.Event()
        self._sock: Optional[socket.socket] = None

    def start(self) -> None:
        self.injector.start()
        threading.Thread(target=self._loop, name="FlowInputClientNet", daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        self.injector.stop()

    def _dispatch(self, ev_type: int, a: int, b: int, c: int, d: int) -> None:
        inj = self.injector
        if ev_type == EV_MOUSE_ABS:
            inj.move_absolute(a, b)
        elif ev_type == EV_MOUSE_REL:
            inj.move_relative(a, b)
        elif ev_type == EV_MOUSE_BTN:
            inj.button(a, bool(b))
        elif ev_type == EV_MOUSE_WHEEL:
            inj.wheel(a, bool(b))
        elif ev_type == EV_KEY:
            inj.key(a, b, bool(c), bool(d))
        elif ev_type == EV_ENTER:
            print(f"[INPUT] Cursor entrou na tela ({a}, {b})")
            inj.enter(a, b)
        elif ev_type == EV_LEAVE:
            inj.leave()

    def _is_locked_desktop(self) -> bool:
        if not self.pause_on_lock_screen:
            return False
        try:
            from flow.win_service import is_input_desktop_locked

            return is_input_desktop_locked()
        except Exception:
            return False

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            if self._is_locked_desktop():
                self._stop_event.wait(0.25)
                continue

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(10.0)
            try:
                sock.connect((self.host_ip, self.input_port))
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(0.35)
                self._sock = sock

                vd = self.injector.refresh_desktop()
                sock.sendall(pack_input_hello(vd.width, vd.height, encode_hello_identity(self.hostname, APP_VERSION)))
                print(
                    f"[INPUT] Conectado ao Host {self.host_ip}:{self.input_port} | "
                    f"área virtual {vd.width}x{vd.height} origem ({vd.x}, {vd.y}) | "
                    f"backend {self.injector.backend.name} | MouseKeys: {self.injector.mousekeys_mode}"
                )

                while not self._stop_event.is_set():
                    if self._is_locked_desktop():
                        print("[INPUT] Tela bloqueada detectada — cedendo controle ao worker SYSTEM (Winlogon).")
                        break
                    try:
                        self._dispatch(*unpack_input_event(sock))
                    except socket.timeout:
                        continue
            except (OSError, ProtocolError) as exc:
                if not self._stop_event.is_set():
                    print(f"[INPUT] Conexão com Host perdida ({exc}). Reconectando em 3s...")
            finally:
                self.injector.leave()  # solta teclas presas e restaura o MouseKeys
                if self._sock is sock:
                    self._sock = None
                try:
                    sock.close()
                except OSError:
                    pass
                self._stop_event.wait(0.4 if self._is_locked_desktop() else 3.0)
