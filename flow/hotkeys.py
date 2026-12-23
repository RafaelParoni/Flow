"""Win32 Virtual-Key mapping and hotkey parser/matcher for Flow (supports F1-F22)."""

from __future__ import annotations

import ctypes
import sys
from typing import Optional

_IS_WIN = sys.platform == "win32"
_MAPVK_VK_TO_CHAR = 2
_user32 = ctypes.windll.user32 if _IS_WIN else None
if _user32 is not None:
    _user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
    _user32.MapVirtualKeyW.restype = ctypes.c_uint

# Complete VK lookup table (case-insensitive keys)
KEY_NAME_TO_VK: dict[str, int] = {
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "PAUSE": 0x13,
    "CAPSLOCK": 0x14,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "NUMLOCK": 0x90,
    "SCROLLLOCK": 0x91,
    "SHIFT": 0x10,
    "CTRL": 0x11,
    "CONTROL": 0x11,
    "ALT": 0x12,
    "WIN": 0x5B,
    "META": 0x5B,
    "SUPER": 0x5B,
}

# Digits 0-9
for _d in range(10):
    KEY_NAME_TO_VK[str(_d)] = 0x30 + _d

# Letters A-Z
for _c in range(ord("A"), ord("Z") + 1):
    KEY_NAME_TO_VK[chr(_c)] = _c

# Function keys F1-F24 (includes F13-F22)
for _n in range(1, 25):
    KEY_NAME_TO_VK[f"F{_n}"] = 0x6F + _n

# OEM / Punctuation keys (US + ABNT2 common defaults)
OEM_KEY_MAP: dict[str, int] = {
    ";": 0xBA,
    "Ç": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "BACKQUOTE": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
    "QUOTE": 0xDE,
    "´": 0xDB,
    "~": 0xDE,
}
KEY_NAME_TO_VK.update(OEM_KEY_MAP)

# Numpad & Media keys
EXTRA_KEYS: dict[str, int] = {
    "NUMMUL": 0x6A,
    "NUMADD": 0x6B,
    "NUMSUB": 0x6D,
    "NUMDOT": 0x6E,
    "NUMDIV": 0x6F,
    "VOLMUTE": 0xAD,
    "VOLDOWN": 0xAE,
    "VOLUP": 0xAF,
    "MEDIANEXT": 0xB0,
    "MEDIAPREV": 0xB1,
    "MEDIASTOP": 0xB2,
    "MEDIAPLAY": 0xB3,
}
for _nd in range(10):
    EXTRA_KEYS[f"NUM{_nd}"] = 0x60 + _nd
KEY_NAME_TO_VK.update(EXTRA_KEYS)

VK_TO_KEY_NAME: dict[int, str] = {
    vk: name
    for name, vk in KEY_NAME_TO_VK.items()
    if name not in ("RETURN", "ESCAPE", "DEL", "CONTROL", "META", "SUPER", "BACKQUOTE", "QUOTE", "Ç", "´", "~")
}
# Ensure OEM defaults have clear canonical names
VK_TO_KEY_NAME.setdefault(0xC0, "`")
VK_TO_KEY_NAME.setdefault(0xDE, "'")
VK_TO_KEY_NAME.setdefault(0xC1, "/")
VK_TO_KEY_NAME.setdefault(0xE2, "\\")

MOD_VKS = {
    0x10: "Shift",
    0xA0: "Shift",
    0xA1: "Shift",
    0x11: "Ctrl",
    0xA2: "Ctrl",
    0xA3: "Ctrl",
    0x12: "Alt",
    0xA4: "Alt",
    0xA5: "Alt",
    0x5B: "Win",
    0x5C: "Win",
}

MOUSE_TRIGGER_NAMES = {
    1: "MOUSE1",
    2: "MOUSE2",
    3: "MOUSE3",
    4: "MOUSE4",
    5: "MOUSE5",
}

MOUSE_NAME_TO_BUTTON = {name: btn for btn, name in MOUSE_TRIGGER_NAMES.items()}


def mouse_name_to_button(name: str | None) -> Optional[int]:
    if not name:
        return None
    return MOUSE_NAME_TO_BUTTON.get(name.strip().upper())


def parse_key_combo(combo: str) -> tuple[frozenset[str], Optional[str]]:
    """
    Parse a combo string like 'Ctrl+Alt+F13' or 'F15' or 'Mouse4'.
    Returns (frozenset_of_modifiers, main_key_upper_or_None).
    """
    mods: set[str] = set()
    main_key: Optional[str] = None
    for part in combo.replace(" ", "").split("+"):
        if not part:
            continue
        up = part.upper()
        if up in ("CTRL", "CONTROL"):
            mods.add("Ctrl")
        elif up == "ALT":
            mods.add("Alt")
        elif up == "SHIFT":
            mods.add("Shift")
        elif up in ("WIN", "META", "SUPER"):
            mods.add("Win")
        else:
            main_key = up
    return frozenset(mods), main_key


def key_name_to_vk(name: str) -> Optional[int]:
    if not name:
        return None
    up = name.strip().upper()
    if up in KEY_NAME_TO_VK:
        return KEY_NAME_TO_VK[up]
    if _user32 is not None and len(up) == 1:
        # Fallback for locale-specific single characters
        res = _user32.VkKeyScanW(ord(name.strip()))
        vk = res & 0xFF
        if vk != 0xFF:
            return vk
    return None


def vk_to_key_name(vk: int) -> Optional[str]:
    # Prefer the static table for named keys (A-Z, 0-9, F1-F24, navigation, etc.)
    if vk in VK_TO_KEY_NAME and vk not in range(0xBA, 0xE3):
        return VK_TO_KEY_NAME[vk]
    # For OEM/punctuation keys, ask Windows for the actual layout char (e.g. ABNT2 ' vs US `)
    if _user32 is not None and 0xBA <= vk <= 0xE2:
        ch = _user32.MapVirtualKeyW(vk, _MAPVK_VK_TO_CHAR) & 0x7FFF
        if ch > 0x20:
            return chr(ch).upper()
    return VK_TO_KEY_NAME.get(vk)


def hotkey_matches_event(
    hotkey_trigger: str,
    active_mods: set[str],
    event_key: str,
) -> bool:
    """Return True if the event key + currently held modifiers match hotkey_trigger."""
    req_mods, req_key = parse_key_combo(hotkey_trigger)
    ev = event_key.upper()
    # Modifier-only combo (e.g. 'Alt+Shift', 'Ctrl+Shift')
    if not req_key:
        if not req_mods:
            return False
        req_mods_upper = {m.upper() for m in req_mods}
        return ev in req_mods_upper and frozenset(active_mods) == req_mods
    # Normalize aliases for quote/backquote across layouts
    aliases = {"BACKQUOTE": "`", "QUOTE": "'"}
    req_norm = aliases.get(req_key, req_key)
    ev_norm = aliases.get(ev, ev)
    if req_mods != frozenset(active_mods):
        return False
    if req_norm == ev_norm:
        return True
    # Extra tolerance for ABNT2 vs US key above Tab (' vs `)
    if {req_norm, ev_norm} == {"'", "`"}:
        return True
    return False


def screen_allowed(only_when_on: list[str] | None, current_screen: str) -> bool:
    """Return True if the hotkey is allowed to fire on current_screen."""
    if not only_when_on:
        return True
    cur = current_screen.strip().lower()
    return any(s.strip().lower() == cur for s in only_when_on if s)
