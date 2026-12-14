"""Press a keyboard shortcut such as "ctrl+shift+alt+m" in the user's session.

Used to tell an app with a global keybind (Discord: Keybinds -> Toggle Mute) that the MicMute key was
pressed, so the app shows its own mute state. Windows: SendInput. Linux: xdotool (X11 only).
"""
import logging
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)

MODIFIERS = ("ctrl", "shift", "alt", "win")
_ALIASES = {"control": "ctrl", "super": "win", "meta": "win", "cmd": "win", "option": "alt"}


def parse(spec):
    """"Ctrl+Shift+M" -> ["ctrl", "shift", "m"]; raises ValueError on an unknown key."""
    parts = [p.strip().lower() for p in str(spec).split("+") if p.strip()]
    parts = [_ALIASES.get(p, p) for p in parts]
    if not parts or parts[-1] in MODIFIERS or any(p not in MODIFIERS for p in parts[:-1]):
        raise ValueError(f"{spec!r}: expected modifiers and one key, e.g. \"ctrl+shift+alt+m\"")
    if sys.platform == "win32":
        _vk(parts[-1])  # unknown key names fail here, at start-up, not on the first press
    return parts


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _VK_MOD = {"ctrl": 0xA2, "shift": 0xA0, "alt": 0xA4, "win": 0x5B}  # left-hand modifiers
    _VK_NAMED = {
        "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
        "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
        "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
        "pause": 0x13, "scrolllock": 0x91,
    }
    _EXTENDED = {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B}

    def _vk(name):
        if name in _VK_MOD:
            return _VK_MOD[name]
        if len(name) == 1 and (name.isalpha() or name.isdigit()):
            return ord(name.upper())
        if name in _VK_NAMED:
            return _VK_NAMED[name]
        if name.startswith("f") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
            return 0x6F + int(name[1:])
        if name.startswith("num") and name[3:].isdigit() and len(name) == 4:
            return 0x60 + int(name[3:])
        raise ValueError(f"unknown key {name!r}")

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_EXTENDEDKEY = 0x1
    _KEYEVENTF_KEYUP = 0x2
    _ULONG_PTR = ctypes.c_size_t

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]

    class _MOUSEINPUT(ctypes.Structure):  # only here to give the union its real size
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT
    _user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    _user32.MapVirtualKeyW.restype = wintypes.UINT

    def _event(vk, up):
        flags = (_KEYEVENTF_KEYUP if up else 0) | (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0)
        scan = _user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC: some apps look at scan codes
        return _INPUT(type=_INPUT_KEYBOARD, u=_INPUTUNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))

    def press(parts):
        vks = [_vk(p) for p in parts]
        events = [_event(vk, False) for vk in vks] + [_event(vk, True) for vk in reversed(vks)]
        arr = (_INPUT * len(events))(*events)
        sent = _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
        if sent != len(events):
            raise OSError(ctypes.get_last_error(), "SendInput was blocked")

else:
    def press(parts):
        xdotool = shutil.which("xdotool")
        if not xdotool:
            raise OSError("xdotool is not installed")
        names = {"win": "super"}
        subprocess.run([xdotool, "key", "+".join(names.get(p, p) for p in parts)], check=True, timeout=5)
