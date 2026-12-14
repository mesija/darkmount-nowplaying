"""Status icons on the numpad display keys.

The keys store their images in flash, so a key is only redrawn when its *state* changes
(not every time a number moves), each source has a minimum interval between writes, and the
last written state is remembered on disk so a restart does not rewrite unchanged keys.

Sources: power (smart server), weather (Open-Meteo), server status (smart server),
microphone mute (PipeWire/PulseAudio, or Windows' default recording device).
"""
import hashlib
import io
import json
import logging
import os
import struct
import threading
import time
import urllib.request

from . import audio, paths, protocol

log = logging.getLogger(__name__)

KEY_SIZE = 120
KEY_IDS = list(range(109, 117))  # top row left→right, then bottom row
NUMPAD = 32
NUMPAD_SET_IMAGE = 2
IMAGE_JPEG = 3
STATE_FILE = paths.KEYS_STATE_FILE
RENDER_VERSION = 5  # bump when icons change, so keys are redrawn once

# The icons were laid out with DejaVu Sans; on Windows, Segoe UI (Symbol) stands in unless DejaVu is installed.
_WINFONTS = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
FONT_BOLD = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             os.path.join(_WINFONTS, "DejaVuSans-Bold.ttf"), os.path.join(_WINFONTS, "segoeuib.ttf")]
FONT_SYMBOLS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                os.path.join(_WINFONTS, "DejaVuSans.ttf"), os.path.join(_WINFONTS, "seguisym.ttf")]

BG = (0, 0, 0)
WHITE = (240, 240, 240)
GREY = (110, 110, 110)
DIM = (60, 60, 60)
GREEN = (60, 200, 90)
RED = (230, 50, 40)
YELLOW = (255, 200, 40)
ORANGE = (0xDC, 0x4D, 0x00)
BLUE = (90, 160, 255)
BLACK = (0, 0, 0)
ALERT_BG = (235, 20, 20)  # bright red: something needs attention


# ------------------------------------------------------------- rendering ----

def _font(size, candidates=FONT_BOLD):
    from PIL import ImageFont
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _canvas(bg=BG):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (KEY_SIZE, KEY_SIZE), bg)
    return img, ImageDraw.Draw(img)


def _label(d, text, color=WHITE, y=96, size=19):
    """Bottom caption, shrunk until it fits inside the rounded key."""
    while size > 10:
        f = _font(size)
        if d.textlength(text, font=f) <= KEY_SIZE - 16:
            break
        size -= 1
    d.text((KEY_SIZE / 2, y), text, fill=color, font=f, anchor="mm")


def _bulb(d, color, cx=60, cy=44):
    d.ellipse([cx - 24, cy - 26, cx + 24, cy + 22], fill=color)
    d.rectangle([cx - 11, cy + 18, cx + 11, cy + 30], fill=color)
    d.rectangle([cx - 11, cy + 32, cx + 11, cy + 35], fill=GREY)
    d.rectangle([cx - 7, cy + 37, cx + 7, cy + 40], fill=GREY)


def _mic(d, color, cx=60, cy=40):
    d.rounded_rectangle([cx - 13, cy - 26, cx + 13, cy + 14], radius=13, fill=color)
    d.arc([cx - 22, cy - 12, cx + 22, cy + 24], start=0, end=180, fill=color, width=5)
    d.rectangle([cx - 2, cy + 24, cx + 2, cy + 34], fill=color)
    d.rectangle([cx - 13, cy + 33, cx + 13, cy + 37], fill=color)


def _bulb_outline(d, color, cx=60, cy=44, width=4):
    d.ellipse([cx - 24, cy - 26, cx + 24, cy + 22], outline=color, width=width)
    d.rectangle([cx - 11, cy + 21, cx + 11, cy + 30], fill=color)
    d.rectangle([cx - 7, cy + 33, cx + 7, cy + 36], fill=color)


def render_power(state):
    """Power on: white bulb on black. Power off: struck-out black bulb and caption on a bright red key.
    Server unreachable or state unknown: grey bulb with a question mark."""
    nxt = state.get("next")
    if state["state"] == "off":
        img, d = _canvas(ALERT_BG)
        _bulb(d, BLACK)
        d.line([24, 10, 96, 82], fill=ALERT_BG, width=13)  # gap around the slash
        d.line([26, 12, 94, 80], fill=BLACK, width=6)
        caption_color = BLACK
    elif state["state"] == "on":
        img, d = _canvas()
        _bulb_outline(d, WHITE)
        caption_color = (190, 190, 190)
    else:
        img, d = _canvas()
        _bulb_outline(d, GREY)
        d.text((60, 40), "?", fill=GREY, font=_font(30), anchor="mm")
        caption_color = GREY
    if nxt:
        word = "вимк" if nxt["to"] == "off" else "увімк"
        soon = nxt.get("soon") and state["state"] != "off"
        _label(d, f"{'≈' if nxt['maybe'] else ''}{word} {nxt['hhmm']}", color=ORANGE if soon else caption_color)
    else:
        _label(d, {"on": "є світло", "off": "нема світла", "unreachable": "нема зв'язку"}.get(state["state"], "невідомо"),
               color=caption_color)
    return img


WEATHER_SYMBOLS = {  # kind -> (symbol, colour)
    "clear-day": ("☀", YELLOW), "clear-night": ("☾", (200, 200, 230)),
    "partly-day": ("⛅", YELLOW), "partly-night": ("☁", GREY),
    "cloudy": ("☁", (190, 190, 190)), "fog": ("≡", GREY),
    "rain": ("☂", BLUE), "snow": ("❄", (200, 230, 255)), "storm": ("⚡", YELLOW),
}


def render_weather(state):
    img, d = _canvas()
    if state["kind"] == "partly-day":  # no ⛅ glyph in DejaVu: sun peeking out behind a cloud
        d.text((44, 24), "☀", fill=YELLOW, font=_font(46, FONT_SYMBOLS), anchor="mm")
        d.text((64, 34), "☁", fill=(210, 210, 210), font=_font(76, FONT_SYMBOLS), anchor="mm")
    else:
        sym, color = WEATHER_SYMBOLS.get(state["kind"], ("?", WHITE))
        big = sym == "☁"  # the cloud glyph is drawn small by DejaVu
        d.text((60, 28 if big else 32), sym, fill=color, font=_font(76 if big else 52, FONT_SYMBOLS), anchor="mm")
    t = state["temp"]
    _label(d, f"{'−' if t < 0 else ''}{abs(t)}°", size=32, y=80)  # kept high: the bottom edge is hard to see
    return img


def _server_icon(d, color, cx=60, cy=61):
    """Two stacked server units with status LEDs, centred on the key."""
    for top in (cy - 30, cy + 2):
        d.rounded_rectangle([cx - 32, top, cx + 32, top + 26], radius=6, outline=color, width=5)
        d.ellipse([cx + 14, top + 9, cx + 22, top + 17], fill=color)
        d.rectangle([cx - 22, top + 11, cx + 2, top + 15], fill=color)


def render_server(state):
    """White server on black when fine; black server on a bright red key on a problem or no connection."""
    if state["status"] == "ok":
        img, d = _canvas()
        _server_icon(d, WHITE)
    else:
        img, d = _canvas(ALERT_BG)
        _server_icon(d, BLACK)
    return img


def render_mic(state):
    """White microphone on black when live; black struck-out microphone on a bright red key when muted."""
    if state["muted"]:
        img, d = _canvas(ALERT_BG)
        _mic(d, BLACK, cy=56)
        d.line([28, 18, 92, 94], fill=BLACK, width=7)
    else:
        img, d = _canvas()
        _mic(d, WHITE, cy=56)
    return img


# --------------------------------------------------------------- sources ----

def _get_json(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "darkmount-nowplaying"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _hhmm(ms):
    return time.strftime("%H:%M", time.localtime(ms / 1000))


class Source:
    name = ""
    poll = 60          # seconds between polls
    min_write = 0      # minimum seconds between writes to the key
    render = None

    def read(self):
        raise NotImplementedError


class PowerSource(Source):
    name, poll, min_write = "power", 30, 0

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.failures = 0

    def read(self):
        try:
            p = _get_json(f"{self.base_url}/api/power")
            self.failures = 0
        except Exception:
            self.failures += 1
            if self.failures < 3:  # ride out short network hiccups
                raise
            return {"state": "unreachable", "next": None}  # don't keep showing a stale state
        nxt = p.get("next")
        out = {"state": p.get("state") or "unknown", "next": None}
        if nxt and nxt.get("at"):
            soon = 0 < nxt["at"] - p.get("now", time.time() * 1000) < 15 * 60_000 and nxt["to"] == "off"
            out["next"] = {"to": nxt["to"], "maybe": bool(nxt.get("maybe")), "hhmm": _hhmm(nxt["at"]),
                           "soon": soon}
        return out

    render = staticmethod(render_power)


class WeatherSource(Source):
    name, poll, min_write = "weather", 15 * 60, 30 * 60

    def __init__(self, lat, lon):
        self.url = ("https://api.open-meteo.com/v1/forecast?latitude={}&longitude={}"
                    "&current=temperature_2m,weather_code,is_day&timezone=auto").format(lat, lon)

    @staticmethod
    def kind(code, day):
        if code == 0:
            return "clear-day" if day else "clear-night"
        if code in (1, 2):
            return "partly-day" if day else "partly-night"
        if code == 3:
            return "cloudy"
        if code in (45, 48):
            return "fog"
        if code in (71, 73, 75, 77, 85, 86):
            return "snow"
        if code in (95, 96, 99):
            return "storm"
        return "rain"  # drizzle, rain, freezing rain, showers

    def read(self):
        c = _get_json(self.url)["current"]
        return {"kind": self.kind(c["weather_code"], c["is_day"]), "temp": round(c["temperature_2m"])}

    render = staticmethod(render_weather)


class ServerSource(Source):
    name, poll, min_write = "server", 60, 5 * 60
    DISK_FULL, TEMP_HOT = 90, 85

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.failures = 0

    def read(self):
        try:
            s = _get_json(f"{self.base_url}/api/server")
            self.failures = 0
        except Exception:
            self.failures += 1
            if self.failures < 3:  # ride out short network hiccups
                raise
            return {"status": "unreachable"}
        problems = list(s.get("problems") or [])
        if s.get("stale"):
            problems.append("немає даних")
        for disk in s.get("disks") or []:
            if (disk.get("pct") or 0) >= self.DISK_FULL:
                problems.append(f"диск {disk['pct']}%")
        if (s.get("tempC") or 0) >= self.TEMP_HOT:
            problems.append(f"CPU {s['tempC']}°C")
        if not problems:
            return {"status": "ok"}
        return {"status": "problem", "text": problems[0]}

    render = staticmethod(render_server)


class MicSource(Source):
    """Default microphone mute state; changes are pushed by the audio watcher."""
    name, poll, min_write = "mic", 30, 0

    def __init__(self, on_change):
        audio.watch(on_change, "source")

    def read(self):
        return {"muted": audio.mic_muted()}

    render = staticmethod(render_mic)


# ------------------------------------------------------------ controller ----

def encode_key_image(img):
    buf = io.BytesIO()
    img.rotate(-90).save(buf, "JPEG", quality=92)  # the key expects the picture turned 90° clockwise
    return buf.getvalue()


def upload_key(kb, key_id, jpeg):
    header = struct.pack("<IHHB", len(jpeg) + 9, KEY_SIZE, KEY_SIZE, IMAGE_JPEG)

    def up(call):
        call(NUMPAD, NUMPAD_SET_IMAGE, struct.pack("<HI", key_id, 0) + header)
        for i in range(0, len(jpeg), 49):
            call(NUMPAD, NUMPAD_SET_IMAGE, struct.pack("<HI", key_id, i + 9) + jpeg[i:i + 49])
    kb.session(up)


class KeysController:
    MAX_WRITES_PER_HOUR = 30  # hard cap per key, whatever a source does

    def __init__(self, kb, layout):
        """layout: list of (key_id, Source)."""
        self.kb = kb
        self.layout = layout
        self.wake = threading.Event()
        self.next_poll = {k: 0.0 for k, _ in layout}
        self.state = self._load()
        self.writes = {k: [] for k, _ in layout}
        threading.Thread(target=self._loop, daemon=True).start()

    def poke(self):
        """Re-read event-driven sources now (e.g. mic mute toggled)."""
        for k, src in self.layout:
            if src.name == "mic":
                self.next_poll[k] = 0
        self.wake.set()

    def _load(self):
        try:
            with open(STATE_FILE) as f:
                return {int(k): v for k, v in json.load(f).items()}
        except (OSError, ValueError):
            return {}

    def _save(self):
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, STATE_FILE)

    def _loop(self):
        time.sleep(1)  # let the playback daemon go first
        paused = False
        while True:
            now = time.time()
            due = [(k, s) for k, s in self.layout if now >= self.next_poll[k]]
            if due:
                try:
                    busy = self.kb.other_client_active()
                except (OSError, TimeoutError) as e:
                    log.debug("keyboard not available: %s", e)
                    busy = True
                if busy:
                    if not paused:
                        log.info("IO Center is connected: key updates paused")
                    paused = True
                    self.wake.wait(5)
                    self.wake.clear()
                    continue
                if paused:
                    log.info("IO Center disconnected: key updates resumed")
                    paused = False
            for key, src in due:
                if now >= self.next_poll[key]:
                    self.next_poll[key] = now + src.poll
                    self._update(key, src, now)
            self.wake.wait(max(0.5, min(self.next_poll.values()) - time.time()))
            self.wake.clear()
            time.sleep(0.3)  # debounce bursts of audio events

    def _update(self, key, src, now):
        try:
            value = src.read()
        except Exception as e:
            log.warning("%s: read failed: %s", src.name, e)
            return
        digest = hashlib.sha1(json.dumps([src.name, RENDER_VERSION, value], sort_keys=True).encode()).hexdigest()
        prev = self.state.get(key)
        if prev and prev["digest"] == digest:
            return
        restyled = prev is not None and prev.get("rv") != RENDER_VERSION  # new icons: redraw at once
        if prev and not restyled and prev.get("source") == src.name and now - prev.get("at", 0) < src.min_write:
            self.next_poll[key] = prev["at"] + src.min_write  # come back when allowed
            return
        recent = [t for t in self.writes[key] if now - t < 3600]
        if len(recent) >= self.MAX_WRITES_PER_HOUR:
            log.warning("%s: write cap reached, skipping", src.name)
            self.writes[key] = recent
            return
        try:
            upload_key(self.kb, key, encode_key_image(src.render(value)))
        except protocol.OtherClientActive:
            self.next_poll[key] = now + 5  # try again once IO Center is gone
            return
        except Exception as e:
            log.warning("%s: upload failed: %s", src.name, e)
            return
        self.writes[key] = recent + [now]
        self.state[key] = {"source": src.name, "digest": digest, "at": now, "value": value, "rv": RENDER_VERSION}
        self._save()
        log.info("key %d (%s) <- %s", key, src.name, value)


def load_config(path=paths.CONFIG_FILE):
    try:
        import tomllib
    except ModuleNotFoundError:  # Python < 3.11
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}


def build_layout(cfg, on_mic_change):
    """Map key IDs to sources from the [keys] table, e.g. 109 = "power"."""
    smart_url = (cfg.get("smart") or {}).get("url")
    weather = cfg.get("weather") or {}
    layout = []
    for slot, name in sorted((cfg.get("keys") or {}).items()):
        key = KEY_IDS[int(slot) - 1] if int(slot) <= 8 else int(slot)
        if name in ("power", "server") and not smart_url:
            log.warning("key %s: [smart] url is not set, skipping %s", slot, name)
            continue
        if name == "power":
            layout.append((key, PowerSource(smart_url)))
        elif name == "server":
            layout.append((key, ServerSource(smart_url)))
        elif name == "weather":
            layout.append((key, WeatherSource(weather.get("lat", 49.553), weather.get("lon", 25.594))))
        elif name == "mic":
            layout.append((key, MicSource(on_mic_change)))
        else:
            log.warning("key %s: unknown source %r", slot, name)
    return layout


def start(kb, cfg):
    holder = {}
    layout = build_layout(cfg, lambda: holder["c"].poke() if "c" in holder else None)
    if not layout:
        return None
    holder["c"] = KeysController(kb, layout)
    log.info("numpad keys: %s", ", ".join(f"{k}={s.name}" for k, s in layout))
    return holder["c"]
