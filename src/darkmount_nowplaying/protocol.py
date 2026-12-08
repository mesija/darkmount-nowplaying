"""QLink protocol used by the be quiet! Dark Mount keyboard, over raw HID (Linux hidraw or Windows HID).

See PROTOCOL.md in the repository for the full description.
"""
import logging
import random
import struct
import threading
import time

from . import hid, presence

log = logging.getLogger(__name__)

VENDOR_ID = 0x373F
PRODUCT_ID = 0x0001
PACKET_SIZE = 64
FIRST_FRAME_DATA = 55   # 64 - 7 header bytes - 2 CRC bytes
NEXT_FRAME_DATA = 59    # 64 - 3 header bytes - 2 CRC bytes

# Features
ROOT = 1
MEDIA_DOCK = 33

# ROOT commands
OPEN_SESSION = 1
CLOSE_SESSION = 2
GET_SUPPORTED_FEATURES = 4
GET_ACTIVE_SESSION_INFO = 6
CLIENT_TYPE_WEB = 2

# MEDIA_DOCK commands
DOCK_GET_STATE = 1
DOCK_GET_CONFIG = 2
DOCK_SET_CONFIG = 3
DOCK_GET_DATE_TIME = 4
DOCK_SET_DATE_TIME = 5
DOCK_GET_IMAGE = 6
DOCK_SET_IMAGE = 7
DOCK_GET_PROFILE_INFO = 8
DOCK_SET_PROFILE_INFO = 9
DOCK_GET_PLAYBACK_INFO = 10
DOCK_SET_PLAYBACK_INFO = 11

# Image slots and formats
SLOT_SCREENSAVER = 0
SLOT_ARTWORK = 1
IMAGE_RGB565 = 1

# Playback states
STOPPED, PLAYING, PAUSED = 0, 1, 2

STATUS_NAMES = [
    "SUCCESS", "INVALID_SESSION_ID", "INVALID_FEATURE_ID", "INVALID_COMMAND_ID", "INVALID_REQUEST_ID",
    "INVALID_PARAMETER", "TIMEOUT", "BUSY", "NOT_AUTHORIZED", "NOT_ACTIVE", "INVALID_STATE",
    "INVALID_SIZE", "INSUFFICIENT_RESOURCES", "NOT_SUPPORTED",
]


class QLinkError(OSError):
    pass


class OtherClientActive(QLinkError):
    """Another client (e.g. IO Center Web) holds the active session: we stay out of its way."""


def crc16_modbus(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def find_vendor():
    """Path of the keyboard's vendor (usage page 0xFF00) interface: /dev/hidrawN or a Windows device path."""
    return hid.find(hid.VENDOR)


def build_frames(session, request_id, feature, command, data=b""):
    """Split one request into 64-byte frames."""
    chunks = [data[:FIRST_FRAME_DATA]]
    rest = data[FIRST_FRAME_DATA:]
    while rest:
        chunks.append(rest[:NEXT_FRAME_DATA])
        rest = rest[NEXT_FRAME_DATA:]
    frames = []
    for i, chunk in enumerate(chunks):
        p = bytearray(PACKET_SIZE)
        if len(chunks) > 1:
            p[1] = i | (0x80 if i < len(chunks) - 1 else 0)
        p[2] = session
        if i == 0:
            p[0] = len(chunk) + 6
            p[3:7] = bytes([0, request_id, feature, command])
            p[7:7 + len(chunk)] = chunk
        else:
            p[0] = len(chunk) + 2
            p[3:3 + len(chunk)] = chunk
        p[62:64] = crc16_modbus(p[:62]).to_bytes(2, "little")
        frames.append(bytes(p))
    return frames


class Keyboard:
    """Minimal QLink client. Every operation runs in its own short session."""

    def __init__(self, path=None):
        self.path = path
        self.dev = None
        self.request_id = 0
        self.lock = threading.RLock()

    # -- transport -------------------------------------------------------

    def _open(self):
        try:
            self.dev = hid.open_device(hid.VENDOR, self.path)
        except hid.DeviceNotFound as e:
            raise QLinkError(str(e)) from None

    def close(self):
        if self.dev is not None:
            self.dev.close()
            self.dev = None

    def _read(self, deadline, what):
        buf = self.dev.read(deadline - time.monotonic())
        if buf is None:
            raise TimeoutError(what)
        return buf

    def _request(self, session, feature, command, data=b"", timeout=1.0):
        """Send a request and return (status, response data of the first frame)."""
        self.request_id = self.request_id % 255 + 1
        rid = self.request_id
        for frame in build_frames(session, rid, feature, command, data):
            self.dev.write(frame)
        deadline = time.monotonic() + timeout
        while True:
            buf = self._read(deadline, f"no response to feature {feature} command {command}")
            # Notifications and replies to other clients are skipped.
            if len(buf) >= 7 and buf[4] == rid and buf[5] == feature and buf[6] == command:
                status, out = buf[3], bytearray(buf[7:buf[0] + 1])
                while buf[1] & 0x80:  # continuation frames follow
                    buf = self._read(deadline, "incomplete multi-frame response")
                    out += buf[3:buf[0] + 1]
                return status, bytes(out)

    def active_session(self):
        """(session id, timeout s, client type) of the active session; session id 0 = none.

        Works without opening a session, so other clients are not notified."""
        with self.lock:
            if self.dev is None:
                self._open()
            try:
                status, data = self._request(0, ROOT, GET_ACTIVE_SESSION_INFO)
            except (OSError, TimeoutError):
                self.close()
                raise
            if status != 0:
                return 0, 0, 0
            data = data + bytes(3)
            return data[0], data[1], data[2]

    def other_users(self):
        """Descriptions of other programs that have the keyboard open (e.g. IO Center Web in a browser)."""
        return presence.other_users(self.path or find_vendor())

    def other_client_active(self):
        """True while another program (IO Center Web in a browser) has the keyboard open."""
        return bool(self.other_users())

    def session(self, fn, yield_to_others=True):
        """Open a session, call fn(call) where call(feature, command, data) -> data, close it.

        Raises OtherClientActive instead when another program (IO Center Web) has the keyboard open."""
        with self.lock:
            if yield_to_others:
                others = self.other_users()
                if others:
                    raise OtherClientActive(f"keyboard is in use by {', '.join(others)}")
            for attempt in range(2):
                try:
                    if self.dev is None:
                        self._open()
                    nonce = random.randint(10000, 99999).to_bytes(4, "little")
                    status, resp = self._request(0, ROOT, OPEN_SESSION, nonce + bytes([CLIENT_TYPE_WEB]))
                    if status != 0 or len(resp) < 5:
                        raise QLinkError(f"OpenSession failed: {self.status_name(status)}")
                    sid = resp[4]

                    def call(feature, command, data=b""):
                        st, out = self._request(sid, feature, command, data)
                        if st != 0:
                            raise QLinkError(f"feature {feature} command {command}: {self.status_name(st)}")
                        return out
                    try:
                        return fn(call)
                    finally:
                        try:
                            self._request(sid, ROOT, CLOSE_SESSION, bytes([sid]))
                        except (OSError, TimeoutError):
                            pass
                except (OSError, TimeoutError) as e:
                    self.close()
                    if attempt or isinstance(e, QLinkError):
                        raise
                    log.warning("device error, retrying: %s", e)

    @staticmethod
    def status_name(status):
        return STATUS_NAMES[status] if status < len(STATUS_NAMES) else str(status)

    # -- media dock --------------------------------------------------------

    def set_playback_info(self, state, position_s, duration_s, artist=b"", album=b"", title=b""):
        """Show a track on the dock. Strings are bytes in Windows-1252, at most 255 bytes each."""
        payload = build_playback_info(state, position_s, duration_s, artist, album, title)
        self.session(lambda call: call(MEDIA_DOCK, DOCK_SET_PLAYBACK_INFO, payload))

    def set_image(self, slot, pixels, width, height, fmt=IMAGE_RGB565, chunk=49):
        """Upload an image (RGB565 little-endian pixels) to a dock slot."""
        header = struct.pack("<IHHB", len(pixels) + 9, width, height, fmt)

        def upload(call):
            call(MEDIA_DOCK, DOCK_SET_IMAGE, struct.pack("<BI", slot, 0) + header)
            for i in range(0, len(pixels), chunk):
                call(MEDIA_DOCK, DOCK_SET_IMAGE, struct.pack("<BI", slot, i + 9) + pixels[i:i + chunk])
        self.session(upload)

    def probe(self):
        """Read-only dump of what the dock reports."""
        def read(call):
            return {
                "supported_features": call(ROOT, GET_SUPPORTED_FEATURES),
                "dock_state": call(MEDIA_DOCK, DOCK_GET_STATE),
                "dock_config": call(MEDIA_DOCK, DOCK_GET_CONFIG),
                "dock_date_time": call(MEDIA_DOCK, DOCK_GET_DATE_TIME),
                "dock_profile_info": call(MEDIA_DOCK, DOCK_GET_PROFILE_INFO),
                "dock_playback_info": call(MEDIA_DOCK, DOCK_GET_PLAYBACK_INFO),
            }
        return self.session(read)


def build_playback_info(state, position_s, duration_s, artist=b"", album=b"", title=b""):
    def clamp(v):
        return min(max(int(v), 0), 0xFFFF)
    out = struct.pack("<BHH", state, clamp(position_s), clamp(duration_s))
    for s in (artist, album, title):
        s = bytes(s)[:255]
        out += bytes([len(s)]) + s
    return out


def parse_playback_info(payload):
    state, pos, dur = struct.unpack_from("<BHH", payload)
    fields, i = [], 5
    while i < len(payload) and len(fields) < 3:
        n = payload[i]
        fields.append(payload[i + 1:i + 1 + n])
        i += 1 + n
    fields += [b""] * (3 - len(fields))
    return {"state": state, "position": pos, "duration": dur,
            "artist": fields[0], "album": fields[1], "title": fields[2]}
