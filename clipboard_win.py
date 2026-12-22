"""Pure-stdlib Windows clipboard reader/writer using ctypes (text + files)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import struct
import time
from typing import Optional

CF_UNICODETEXT = 13
CF_HDROP = 15

GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040
HWND_MESSAGE = wintypes.HWND(-3)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

# Configure 64-bit safe argtypes and restypes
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

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL

user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL

user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL

user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE

user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE

user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = wintypes.LPVOID

kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL

kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL

shell32.DragQueryFileW.argtypes = [
    wintypes.HANDLE,
    wintypes.UINT,
    wintypes.LPWSTR,
    wintypes.UINT,
]
shell32.DragQueryFileW.restype = wintypes.UINT


class ClipboardError(Exception):
    """Raised when clipboard access fails."""


def get_sequence_number() -> int:
    """Return the current Windows clipboard sequence number."""
    return int(user32.GetClipboardSequenceNumber())


_owner_hwnd: Optional[wintypes.HWND] = None


def _get_owner_hwnd() -> Optional[wintypes.HWND]:
    """Create a hidden message-only window so EmptyClipboard/SetClipboardData succeed."""
    global _owner_hwnd
    if _owner_hwnd is None:
        hwnd = user32.CreateWindowExW(
            0, "STATIC", None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None
        )
        if hwnd:
            _owner_hwnd = hwnd
    return _owner_hwnd


class _ClipboardLock:
    """Context manager to open and close the Windows clipboard with retries."""

    def __init__(self, retries: int = 8, delay: float = 0.05) -> None:
        self.retries = retries
        self.delay = delay
        self.opened = False

    def __enter__(self) -> "_ClipboardLock":
        hwnd = _get_owner_hwnd()
        for _ in range(self.retries):
            if user32.OpenClipboard(hwnd):
                self.opened = True
                return self
            time.sleep(self.delay)
        err = ctypes.get_last_error()
        raise ClipboardError(f"Não foi possível abrir a área de transferência (erro {err}).")

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.opened:
            user32.CloseClipboard()
            self.opened = False


def read_clipboard() -> Optional[tuple[str, object]]:
    """
    Read the current clipboard content.
    Returns:
      ("files", list[str]) if files/folders are on the clipboard (CF_HDROP)
      ("text", str) if Unicode text is on the clipboard (CF_UNICODETEXT)
      None if empty or unsupported format.
    """
    has_files = bool(user32.IsClipboardFormatAvailable(CF_HDROP))
    has_text = bool(user32.IsClipboardFormatAvailable(CF_UNICODETEXT))
    if not has_files and not has_text:
        return None

    with _ClipboardLock():
        if user32.IsClipboardFormatAvailable(CF_HDROP):
            hdrop = user32.GetClipboardData(CF_HDROP)
            if hdrop:
                count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                paths: list[str] = []
                for i in range(count):
                    length = shell32.DragQueryFileW(hdrop, i, None, 0)
                    buf = ctypes.create_unicode_buffer(length + 1)
                    shell32.DragQueryFileW(hdrop, i, buf, length + 1)
                    if buf.value:
                        paths.append(buf.value)
                if paths:
                    return ("files", paths)

        if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            hmem = user32.GetClipboardData(CF_UNICODETEXT)
            if hmem:
                ptr = kernel32.GlobalLock(hmem)
                if ptr:
                    try:
                        text = ctypes.wstring_at(ptr)
                        return ("text", text)
                    finally:
                        kernel32.GlobalUnlock(hmem)

    return None


def set_text(text: str) -> int:
    """
    Put Unicode text onto the Windows clipboard.
    Returns the new clipboard sequence number.
    """
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(encoded))
    if not hmem:
        raise ClipboardError("Falha ao alocar memória global para texto.")

    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise ClipboardError("Falha ao travar memória global para texto.")
    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        kernel32.GlobalUnlock(hmem)

    with _ClipboardLock():
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            raise ClipboardError("Falha ao definir texto na área de transferência.")

    return get_sequence_number()


def set_files(paths: list[str]) -> int:
    """
    Put file/folder paths onto the Windows clipboard as CF_HDROP.
    Returns the new clipboard sequence number.
    """
    if not paths:
        raise ValueError("Lista de caminhos vazia.")

    # DROPFILES struct: pFiles=20, pt.x=0, pt.y=0, fNC=0, fWide=1
    dropfiles_header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    file_list = b"".join(p.encode("utf-16-le") + b"\x00\x00" for p in paths) + b"\x00\x00"
    payload = dropfiles_header + file_list

    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
    if not hmem:
        raise ClipboardError("Falha ao alocar memória global para arquivos.")

    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise ClipboardError("Falha ao travar memória global para arquivos.")
    try:
        ctypes.memmove(ptr, payload, len(payload))
    finally:
        kernel32.GlobalUnlock(hmem)

    with _ClipboardLock():
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_HDROP, hmem):
            kernel32.GlobalFree(hmem)
            raise ClipboardError("Falha ao definir arquivos na área de transferência.")

    return get_sequence_number()
