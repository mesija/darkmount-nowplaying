"""Real-time lighting over the keyboard's standard HID LampArray interface, and frame alerts.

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
import struct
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


class LampArray:
    def __init__(self, path=None):
        path = path or find_lamparray()
        if not path:
            raise protocol.QLinkError("LampArray interface not found (is the udev rule installed?)")
        self.fd = os.open(path, os.O_RDWR)
        try:
            attrs = self._get(REPORT_ATTRIBUTES, 22)
            self.count, = struct.unpack_from("<H", attrs, 1)
            self.min_interval = struct.unpack_from("<I", attrs, 19)[0] / 1e6
            self.bindings = []
            for lamp in range(self.count):
                self._set(struct.pack("<BH", REPORT_LAMP_REQUEST, lamp))
                self.bindings.append(self._get(REPORT_LAMP_RESPONSE, 27)[27])
        except OSError:
            os.close(self.fd)
            raise
        self.frame = [i for i, b in enumerate(self.bindings) if b >= FRAME_FIRST_BINDING]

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


class FrameAlerts:
    """Light the frame while something needs attention:

    - no power: solid red
    - server problem or unreachable: red pulse
    - scheduled power cut within 15 minutes: orange pulse
    """
    FPS = 15
    PULSE_PERIOD = 2.0

    def __init__(self, kb, power=None, server=None):
        self.kb = kb
        self.sources = [s for s in (power, server) if s]
        self.values = {}
        self.next_poll = {s.name: 0 for s in self.sources}
        self.lamps = None
        self.base = None
        self.shown = None
        self.busy_checked, self.busy = 0, False
        self.lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True, name="frame").start()

    def alert(self):
        power, server = self.values.get("power"), self.values.get("server")
        if self.busy:
            return None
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
                    log.debug("frame: %s unavailable: %s", src.name, e)
        if now - self.busy_checked >= 5:  # leave the lighting alone while IO Center is open
            self.busy_checked = now
            try:
                self.busy = self.kb.other_client_active()
            except OSError:
                self.busy = True

    def _loop(self):
        while True:
            now = time.monotonic()
            try:
                self._poll(now)
                self._show(self.alert(), now)
            except Exception as e:  # unplugged, permissions, ...
                log.warning("frame: %s", e)
                self._drop()
                time.sleep(10)
            time.sleep(1 / self.FPS if self.shown and self.shown[0] == "pulse" else 1)

    def _show(self, alert, now):
        with self.lock:
            if alert != self.shown:
                log.info("frame: %s", f"{alert[0]} {alert[1]}" if alert else "released")
            if alert is None:
                self._release()
                return
            if self.lamps is None:
                self.base = profile_colour(self.kb)
                self.lamps = LampArray()
                self.lamps.autonomous(False)
                self.lamps.fill(self.base)
            kind, rgb = alert
            if kind == "pulse":
                k = 0.15 + 0.85 * (0.5 + 0.5 * math.sin(2 * math.pi * now / self.PULSE_PERIOD))
                self.lamps.paint(self.lamps.frame, _scale(rgb, k))
            elif alert != self.shown:
                self.lamps.paint(self.lamps.frame, rgb)
            self.shown = alert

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
                    log.info("frame: lamps handed back to the keyboard")
                self._release()
            except OSError:
                pass


def start(kb, cfg):
    frame = cfg.get("frame") or {}
    if not frame.get("alerts"):
        return None
    from .keys import PowerSource, ServerSource
    url = (cfg.get("smart") or {}).get("url")
    if not url:
        log.warning("[frame] alerts need [smart] url")
        return None
    log.info("frame alerts: power, server")
    return FrameAlerts(kb, PowerSource(url), ServerSource(url))
