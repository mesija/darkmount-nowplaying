"""Game profile: while a game has the focus, light only the keys it uses and turn on the keyboard's game mode.

The active window is followed with `xprop -spy` (X11). A window counts as a game when its process was
started by Steam (SteamAppId in its environment; this covers Proton games too) or its WM_CLASS matches one
of the configured classes.
"""
import logging
import re
import subprocess
import threading
import time

from . import protocol

log = logging.getLogger(__name__)

KEYBOARD = 7
GET_STATE, SET_STATE = 4, 5
STATE_GAME_MODE = 1  # bit 1 is Snap Tap

# Key indices (= LampArray input bindings) of the Dark Mount, from IO Center's KEY_ID table.
KEY_IDS = {
    "`": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11, "-": 12, "=": 13,
    "BACKSPACE": 14, "TAB": 15, "Q": 16, "W": 17, "E": 18, "R": 19, "T": 20, "Y": 21, "U": 22, "I": 23,
    "O": 24, "P": 25, "[": 26, "]": 27, "\\": 28, "CAPS": 29, "A": 30, "S": 31, "D": 32, "F": 33, "G": 34,
    "H": 35, "J": 36, "K": 37, "L": 38, ";": 39, "'": 40, "ENTER": 41, "LSHIFT": 42, "Z": 43, "X": 44,
    "C": 45, "V": 46, "B": 47, "N": 48, "M": 49, ",": 50, ".": 51, "/": 52, "RSHIFT": 53, "LCTRL": 54,
    "FN": 55, "LALT": 56, "SPACE": 57, "RALT": 58, "RCTRL": 59, "INSERT": 60, "DELETE": 61, "LEFT": 62,
    "HOME": 63, "END": 64, "UP": 65, "DOWN": 66, "PAGEUP": 67, "PAGEDOWN": 68, "RIGHT": 69,
    "NUMLOCK": 70, "KP7": 71, "KP4": 72, "KP1": 73, "KP/": 74, "KP8": 75, "KP5": 76, "KP2": 77, "KP0": 78,
    "KP*": 79, "KP9": 80, "KP6": 81, "KP3": 82, "KP.": 83, "KP-": 84, "KP+": 85, "KPENTER": 86,
    "ESC": 87, **{f"F{i}": 87 + i for i in range(1, 13)}, "PRINT": 100, "SCROLLLOCK": 101, "PAUSE": 102,
    "LWIN": 103, "MENU": 104,
}
DEFAULT_KEYS = ["ESC", "TAB", "1", "2", "3", "4", "5", "Q", "W", "E", "R", "F", "A", "S", "D",
                "LSHIFT", "LCTRL", "SPACE", "M"]


def key_bindings(names):
    out = []
    for name in names:
        key = KEY_IDS.get(str(name).upper())
        if key is None:
            log.warning("[game] unknown key %r (known: %s)", name, " ".join(KEY_IDS))
        else:
            out.append(key)
    return out


def _window_info(wid):
    out = subprocess.run(["xprop", "-id", wid, "WM_CLASS", "_NET_WM_PID", "_NET_WM_NAME"],
                         capture_output=True, text=True, timeout=5).stdout
    classes = re.findall(r'"([^"]*)"', out.split("\n")[0]) if "WM_CLASS" in out else []
    pid = re.search(r"_NET_WM_PID\(CARDINAL\) = (\d+)", out)
    name = re.search(r'_NET_WM_NAME\(UTF8_STRING\) = "(.*)"', out)
    return classes, int(pid.group(1)) if pid else None, name.group(1) if name else ""


def _steam_app(pid):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = f.read().split(b"\0")
    except OSError:
        return None
    for item in env:
        if item.startswith((b"SteamAppId=", b"SteamGameId=")):
            value = item.split(b"=", 1)[1].decode(errors="replace")
            if value not in ("", "0"):
                return value
    return None


class GameWatcher:
    """Calls on_change(title or None) when a game gains or loses the focus."""

    def __init__(self, on_change, classes=()):
        self.on_change = on_change
        self.classes = [c.lower() for c in classes]
        self.current = None
        threading.Thread(target=self._watch, daemon=True, name="games").start()

    def is_game(self, wid):
        classes, pid, title = _window_info(wid)
        lowered = [c.lower() for c in classes]
        if any(c in lowered for c in self.classes):
            return title or classes[-1]
        if pid and _steam_app(pid):
            return title or (classes[-1] if classes else f"Steam app {_steam_app(pid)}")
        return None

    def _watch(self):
        while True:
            try:
                proc = subprocess.Popen(["xprop", "-spy", "-root", "_NET_ACTIVE_WINDOW"],
                                        stdout=subprocess.PIPE, text=True)
                for line in proc.stdout:
                    m = re.search(r"window id # (0x[0-9a-f]+)", line)
                    game = self.is_game(m.group(1)) if m and m.group(1) != "0x0" else None
                    if game != self.current:
                        self.current = game
                        self.on_change(game)
            except Exception as e:  # no X11 (Wayland), xprop missing, ...
                log.warning("game watcher: %s", e)
            time.sleep(10)


class GameProfile:
    """Applies the game profile (key lighting via Lights, the keyboard's game mode) while a game is focused."""

    SETTLE = 2.0  # seconds a focus change must last before game mode is switched (Alt+Tab bursts)

    def __init__(self, kb, lights, keys, game_mode=True, classes=()):
        self.kb, self.lights, self.keys, self.game_mode = kb, lights, keys, game_mode
        self.game = None
        self.saved_state = None
        self.timer = None
        self.lock = threading.Lock()
        GameWatcher(self._changed, classes)

    def _changed(self, game):
        log.info("game: %s", game or "none")
        self.game = game
        if self.lights:
            self.lights.set_game(self.keys if game else None)
        if self.game_mode:
            if self.timer:
                self.timer.cancel()
            self.timer = threading.Timer(self.SETTLE, self._apply_game_mode)
            self.timer.daemon = True
            self.timer.start()

    def _apply_game_mode(self):
        with self.lock:
            want = self.game is not None
            try:
                if want and self.saved_state is None:
                    state = self.kb.session(lambda call: call(KEYBOARD, GET_STATE))[0]
                    self.saved_state = state
                    if not state & STATE_GAME_MODE:
                        self._set_state(state | STATE_GAME_MODE)
                        log.info("game mode on")
                elif not want and self.saved_state is not None:
                    if not self.saved_state & STATE_GAME_MODE:
                        state = self.kb.session(lambda call: call(KEYBOARD, GET_STATE))[0]
                        self._set_state(state & ~STATE_GAME_MODE)
                        log.info("game mode off")
                    self.saved_state = None
            except (OSError, IndexError) as e:
                log.warning("game mode: %s", e)

    def _set_state(self, state):
        self.kb.session(lambda call: call(KEYBOARD, SET_STATE, bytes([state])))

    def stop(self):
        if self.timer:
            self.timer.cancel()
        self.game = None
        self._apply_game_mode()


def start(kb, cfg, lights):
    game = cfg.get("game") or {}
    if not game.get("enabled"):
        return None
    keys = key_bindings(game.get("keys") or DEFAULT_KEYS)
    log.info("game profile: %d keys, game mode %s", len(keys), "on" if game.get("game_mode", True) else "off")
    return GameProfile(kb, lights, keys, game.get("game_mode", True), game.get("classes") or ())
