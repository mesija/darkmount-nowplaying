"""Real-time lighting over the keyboard's standard HID LampArray interface: frame alerts and volume.

The Dark Mount exposes a HID LampArray (usage page 0x59, USB interface 3): the interface Windows Dynamic
Lighting uses. Turning AutonomousMode off hands every lamp to the host; colours set then are not stored,
and turning it back on returns the lamps to the keyboard's own lighting profile.

There is no partial control: while the host holds the lamps, the keys keep the last colour the host set.
So during an alert the keys are filled with the profile's colour (read from the keyboard over QLink) and
only the frame shows the alert. With no alert the lamps are handed back, and animated profile effects run
as usual.
"""
import fcntl
import glob
import logging
import math
import os
import re
import struct
import subprocess
import threading
import time

from . import protocol

log = logging.getLogger(__name__)

# LampArray feature reports (see the HID Usage Tables, "Lighting and Illumination" page)
REPORT_ATTRIBUTES = 1          # lamp count u16, bounding box w/h/d u32 (µm), kind u32, min update interval u32 (µs)
REPORT_LAMP_REQUEST = 2        # lamp id u16
REPORT_LAMP_RESPONSE = 3       # lamp id u16, x/y/z u32, latency u32, purposes u32, R/G/B levels, programmable, input binding
REPORT_MULTI_UPDATE = 4        # count u8, flags u8, 8 lamp ids u16, 8 x RGB
REPORT_RANGE_UPDATE = 5        # flags u8, first id u16, last id u16, RGB
REPORT_CONTROL = 6             # autonomous mode u8
UPDATE_COMPLETE = 1
MULTI_MAX = 8

# On the Dark Mount, lamps bound to inputs 1-105 are keys; 106-201 are the light frame around the
# keyboard and numpad.
FRAME_FIRST_BINDING = 106
F_KEY_BINDINGS = range(88, 100)  # F1-F12 (87 is Esc)

LIGHTINGS = 16
GET_LAYER_CONFIG = 5
EFFECT_OFF = 6
COLOR_GRADIENT, COLOR_ORIENTED_GRADIENT = 2, 3

RED = (255, 0, 0)
ORANGE = (255, 110, 0)


def _ioc(nr, size):
    return (3 << 30) | (size << 16) | (ord("H") << 8) | nr  # _IOWR('H', nr, size)


def find_lamparray():
    want = f"{protocol.VENDOR_ID:08X}:{protocol.PRODUCT_ID:08X}"
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(f"{d}/device/uevent") as f:
                uevent = f.read().upper()
            with open(f"{d}/device/report_descriptor", "rb") as f:
                descriptor = f.read()
        except OSError:
            continue
        if want in uevent and descriptor[:2] == b"\x05\x59":
            return "/dev/" + os.path.basename(d)
    return None


_LAMP_TABLES = {}  # device node -> (lamp count, min update interval, input binding per lamp)


class LampArray:
    def __init__(self, path=None):
        path = path or find_lamparray()
        if not path:
            raise protocol.QLinkError("LampArray interface not found (is the udev rule installed?)")
        self.fd = os.open(path, os.O_RDWR)
        try:
            if path not in _LAMP_TABLES:  # reading 201 lamps takes ~1.7 s: do it once per device node
                _LAMP_TABLES[path] = self._read_table()
            self.count, self.min_interval, self.bindings = _LAMP_TABLES[path]
        except OSError:
            os.close(self.fd)
            raise
        self.frame = [i for i, b in enumerate(self.bindings) if b >= FRAME_FIRST_BINDING]
        self.by_binding = {b: i for i, b in enumerate(self.bindings)}
        self.fkeys = [self.by_binding[b] for b in F_KEY_BINDINGS if b in self.by_binding]

    def _read_table(self):
        attrs = self._get(REPORT_ATTRIBUTES, 22)
        count, = struct.unpack_from("<H", attrs, 1)
        min_interval = struct.unpack_from("<I", attrs, 19)[0] / 1e6
        bindings = []
        for lamp in range(count):
            self._set(struct.pack("<BH", REPORT_LAMP_REQUEST, lamp))
            bindings.append(self._get(REPORT_LAMP_RESPONSE, 27)[27])
        return count, min_interval, bindings

    def _get(self, report, size):
        buf = bytearray([report]) + bytearray(size)
        fcntl.ioctl(self.fd, _ioc(7, len(buf)), buf)  # HIDIOCGFEATURE
        return bytes(buf)

    def _set(self, data):
        buf = bytearray(data)
        fcntl.ioctl(self.fd, _ioc(6, len(buf)), buf)  # HIDIOCSFEATURE

    def autonomous(self, on):
        self._set(bytes([REPORT_CONTROL, 1 if on else 0]))

    def fill(self, rgb):
        self._set(struct.pack("<BBHH3B", REPORT_RANGE_UPDATE, UPDATE_COMPLETE, 0, self.count - 1, *rgb))

    def paint(self, lamps, rgb):
        for i in range(0, len(lamps), MULTI_MAX):
            chunk = lamps[i:i + MULTI_MAX]
            flags = UPDATE_COMPLETE if i + MULTI_MAX >= len(lamps) else 0
            ids = chunk + [0] * (MULTI_MAX - len(chunk))
            self._set(struct.pack("<BBB", REPORT_MULTI_UPDATE, len(chunk), flags)
                      + struct.pack(f"<{MULTI_MAX}H", *ids) + bytes(rgb) * MULTI_MAX)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def profile_colour(kb):
    """The colour the keys show in the keyboard's own lighting profile (layer 0), scaled by brightness.

    Animated effects are approximated by their (first) colour."""
    c = kb.session(lambda call: call(LIGHTINGS, GET_LAYER_CONFIG, bytes([0])))
    if len(c) < 8 or c[0] == EFFECT_OFF:
        return (0, 0, 0)
    if c[4] == COLOR_GRADIENT:
        rgb = c[6:9]
    elif c[4] == COLOR_ORIENTED_GRADIENT:
        rgb = c[9:12]
    else:  # single or dual colour
        rgb = c[5:8]
    scale = min(c[2], 100) / 100
    return tuple(round(v * scale) for v in rgb)


def _scale(rgb, k):
    return tuple(round(v * k) for v in rgb)


class VolumeWatcher:
    """Calls on_change(percent, muted) when the default output's volume or mute state changes."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.last = None
        threading.Thread(target=self._watch, daemon=True, name="volume").start()

    @staticmethod
    def read():
        vol = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True,
                             text=True, timeout=5).stdout
        mute = subprocess.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], capture_output=True,
                              text=True, timeout=5).stdout
        pcts = [int(m) for m in re.findall(r"(\d+)%", vol)]
        if not pcts:
            return None
        return round(sum(pcts) / len(pcts)), "yes" in mute

    def _watch(self):
        while True:
            try:
                self.last = self.read()  # baseline: do not show anything at start-up
                proc = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, text=True)
                for line in proc.stdout:
                    if "sink" not in line or "change" not in line or "sink-input" in line:
                        continue
                    now = self.read()
                    if now and now != self.last:
                        self.last = now
                        self.on_change(*now)
            except Exception as e:
                log.debug("volume watcher: %s", e)
            time.sleep(5)


class Lights:
    """Real-time lighting on top of the keyboard's own profile.

    - Frame alerts: no power = solid red; server problem or unreachable = red pulse;
      scheduled power cut within 15 minutes = orange pulse.
    - Volume: for a moment after the volume changes, F1-F12 show it as a bar (red when muted).
    - Game: while a game has the focus, only its keys are lit (in the profile colour), the rest dimmed.

    The lamps are taken only while something is shown, and handed back afterwards.
    """
    GAME_DIM = 0.06
    FPS = 15
    PULSE_PERIOD = 2.0
    VOLUME_SECONDS = 2.0
    VOLUME_ON = (255, 255, 255)
    VOLUME_OFF = (0, 0, 0)

    def __init__(self, kb, power=None, server=None, volume=False):
        self.kb = kb
        self.sources = [s for s in (power, server) if s]
        self.values = {}
        self.next_poll = {s.name: 0 for s in self.sources}
        self.lamps = None
        self.base = None
        self.shown = None          # (alert, volume, game) currently on the lamps
        self.game = None           # key bindings to light while a game is focused
        self.colours = {}          # lamp -> base colour (profile colour, or the game layout)
        self.volume = None         # (percent, muted, until)
        self.busy_checked, self.busy = 0, False
        self.lock = threading.Lock()
        self.wake = threading.Event()
        if volume:
            VolumeWatcher(self._volume_changed)
        threading.Thread(target=self._loop, daemon=True, name="lights").start()

    def set_game(self, bindings):
        self.game = tuple(bindings) if bindings else None
        self.wake.set()

    def _volume_changed(self, percent, muted):
        self.volume = (percent, muted, time.monotonic() + self.VOLUME_SECONDS)
        self.wake.set()

    def alert(self):
        power, server = self.values.get("power"), self.values.get("server")
        if power and power["state"] == "off":
            return ("solid", RED)
        if server and server["status"] != "ok":
            return ("pulse", RED)
        if power and power["state"] == "on" and power.get("next") and power["next"]["soon"]:
            return ("pulse", ORANGE)
        return None

    def _poll(self, now):
        for src in self.sources:
            if now >= self.next_poll[src.name]:
                self.next_poll[src.name] = now + src.poll
                try:
                    self.values[src.name] = src.read()
                except Exception as e:
                    log.debug("lights: %s unavailable: %s", src.name, e)
        if now - self.busy_checked >= 5:  # leave the lighting alone while IO Center is open
            self.busy_checked = now
            try:
                self.busy = self.kb.other_client_active()
            except OSError:
                self.busy = True

    def _loop(self):
        try:  # read the lamp table now, so the first volume change is shown at once
            LampArray().close()
        except OSError as e:
            log.debug("lights: %s", e)
        while True:
            now = time.monotonic()
            animated = False
            try:
                self._poll(now)
                vol = self.volume if self.volume and now < self.volume[2] else None
                alert = None if self.busy else self.alert()
                if self.busy:
                    vol = None
                game = None if self.busy else self.game
                animated = self._show(alert, vol[:2] if vol else None, game, now)
            except Exception as e:  # unplugged, permissions, ...
                log.warning("lights: %s", e)
                self._drop()
                time.sleep(10)
            self.wake.wait(1 / self.FPS if animated else 1)
            self.wake.clear()

    def _show(self, alert, vol, game, now):
        """Bring the lamps up to date; returns True while something animates."""
        with self.lock:
            if alert != (self.shown or (None,))[0]:
                log.info("frame: %s", f"{alert[0]} {alert[1]}" if alert else "clear")
            if alert is None and vol is None and game is None:
                self._release()
                return False
            fresh = self.lamps is None
            if fresh:
                self.base = profile_colour(self.kb)
                self.lamps = LampArray()
                self.lamps.autonomous(False)
            prev_alert, prev_vol, prev_game = self.shown or (None, None, None)
            if fresh or game != prev_game:  # new base layer: repaint everything
                self._layout(game)
                self._paint_base(range(self.lamps.count))
                fresh = True
            # frame
            if alert and alert[0] == "pulse":
                k = 0.15 + 0.85 * (0.5 + 0.5 * math.sin(2 * math.pi * now / self.PULSE_PERIOD))
                self.lamps.paint(self.lamps.frame, _scale(alert[1], k))
            elif alert and (fresh or alert != prev_alert):
                self.lamps.paint(self.lamps.frame, alert[1])
            elif not alert and prev_alert and not fresh:
                self._paint_base(self.lamps.frame)
            # F1-F12
            if vol and (vol != prev_vol or fresh):
                self._paint_volume(vol)
            elif not vol and prev_vol and not fresh:
                self._paint_base(self.lamps.fkeys)
            self.shown = (alert, vol, game)
            return bool(vol) or bool(alert and alert[0] == "pulse")

    def _layout(self, game):
        if game is None:
            self.colours = {i: self.base for i in range(self.lamps.count)}
            return
        lit = self.base if any(self.base) else (255, 255, 255)
        dim = _scale(lit, self.GAME_DIM)
        self.colours = {i: dim for i in range(self.lamps.count)}
        for binding in game:
            if binding in self.lamps.by_binding:
                self.colours[self.lamps.by_binding[binding]] = lit

    def _paint_base(self, lamps):
        groups = {}
        for i in lamps:
            groups.setdefault(self.colours.get(i, self.base), []).append(i)
        for rgb, ids in groups.items():
            self.lamps.paint(ids, rgb)

    def _paint_volume(self, vol):
        keys = self.lamps.fkeys
        percent, muted = vol
        if muted:
            self.lamps.paint(keys, RED)
            return
        lit = min(len(keys), round(percent / 100 * len(keys)))
        if percent > 0:
            lit = max(lit, 1)
        if lit:
            self.lamps.paint(keys[:lit], ORANGE if percent > 100 else self.VOLUME_ON)
        if lit < len(keys):
            self.lamps.paint(keys[lit:], self.VOLUME_OFF)

    def _release(self):
        if self.lamps is not None:
            try:
                self.lamps.autonomous(True)
            finally:
                self._drop()

    def _drop(self):
        if self.lamps is not None:
            self.lamps.close()
        self.lamps, self.shown = None, None

    def stop(self):
        """Hand the lamps back to the keyboard (call on exit)."""
        with self.lock:
            try:
                if self.lamps is not None:
                    log.info("lights: lamps handed back to the keyboard")
                self._release()
            except OSError:
                pass


def start(kb, cfg):
    frame = cfg.get("frame") or {}
    lighting = cfg.get("lighting") or {}
    alerts = bool(frame.get("alerts") or lighting.get("alerts"))
    volume = bool(lighting.get("volume"))
    game = bool((cfg.get("game") or {}).get("enabled"))
    power = server = None
    if alerts:
        url = (cfg.get("smart") or {}).get("url")
        if url:
            from .keys import PowerSource, ServerSource
            power, server = PowerSource(url), ServerSource(url)
        else:
            log.warning("frame alerts need [smart] url")
            alerts = False
    if not (alerts or volume or game):
        return None
    log.info("lighting: %s", ", ".join(n for n, on in (("frame alerts", alerts), ("volume on F1-F12", volume),
                                                         ("game keys", game)) if on))
    return Lights(kb, power, server, volume)
