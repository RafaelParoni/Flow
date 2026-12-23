"""Win32 Virtual-Key mapping and hotkey parser/matcher for Flow (supports F1-F22)."""

from __future__ import annotations

from typing import Optional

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

VK_TO_KEY_NAME: dict[int, str] = {
    vk: name
    for name, vk in KEY_NAME_TO_VK.items()
    if name not in ("RETURN", "ESCAPE", "DEL", "CONTROL", "META", "SUPER")
}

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
    3: "MOUSE3",
    4: "MOUSE4",
    5: "MOUSE5",
}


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
    return KEY_NAME_TO_VK.get(name.strip().upper())


def vk_to_key_name(vk: int) -> Optional[str]:
    return VK_TO_KEY_NAME.get(vk)


def hotkey_matches_event(
    hotkey_trigger: str,
    active_mods: set[str],
    event_key: str,
) -> bool:
    """Return True if the event key + currently held modifiers match hotkey_trigger."""
    req_mods, req_key = parse_key_combo(hotkey_trigger)
    if not req_key:
        return False
    return req_key == event_key.upper() and req_mods == frozenset(active_mods)


def screen_allowed(only_when_on: list[str] | None, current_screen: str) -> bool:
    """Return True if the hotkey is allowed to fire on current_screen."""
    if not only_when_on:
        return True
    cur = current_screen.strip().lower()
    return any(s.strip().lower() == cur for s in only_when_on if s)
