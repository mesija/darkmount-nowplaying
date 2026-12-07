"""Follow MPRIS players on the session bus and mirror the current track to the dock."""
import logging
import threading

from gi.repository import Gio, GLib

from . import artwork, protocol
from .text import to_dock_bytes

log = logging.getLogger(__name__)

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
STATES = {"Stopped": protocol.STOPPED, "Playing": protocol.PLAYING, "Paused": protocol.PAUSED}
TICK_SECONDS = 1


class NowPlaying:
    def __init__(self, keyboard=None, show_artwork=True):
        self.kb = keyboard or protocol.Keyboard()
        self.show_artwork = show_artwork
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.last_payload = None
        self.last_active = None  # bus name of the player that played most recently
        self.pending = None
        self.art_url = None
        sub = self.bus.signal_subscribe
        sub(None, "org.freedesktop.DBus.Properties", "PropertiesChanged", MPRIS_PATH, PLAYER_IFACE,
            Gio.DBusSignalFlags.NONE, self._on_signal)
        sub(None, PLAYER_IFACE, "Seeked", MPRIS_PATH, None, Gio.DBusSignalFlags.NONE, self._on_signal)
        sub("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus",
            None, Gio.DBusSignalFlags.NONE, self._on_signal)
        GLib.timeout_add_seconds(TICK_SECONDS, self._tick)
        self._schedule()

    # -- D-Bus -------------------------------------------------------------

    def _on_signal(self, *_):
        self._schedule()

    def _schedule(self):
        if self.pending is None:
            self.pending = GLib.timeout_add(150, self._refresh)

    def _tick(self):
        self._refresh(periodic=True)
        return True

    def players(self):
        names = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                   "ListNames", None, None, Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
        found = []
        for name in names:
            if not name.startswith(MPRIS_PREFIX):
                continue
            try:
                props = self.bus.call_sync(name, MPRIS_PATH, "org.freedesktop.DBus.Properties", "GetAll",
                                           GLib.Variant("(s)", (PLAYER_IFACE,)), None,
                                           Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
            except GLib.Error:
                continue
            found.append((name, props))
        return found

    def pick(self, players):
        """Prefer a playing player (sticking to the last one), then the last active, then any paused."""
        playing = [p for p in players if p[1].get("PlaybackStatus") == "Playing"]
        if playing:
            for p in playing:
                if p[0] == self.last_active:
                    return p
            self.last_active = playing[0][0]
            return playing[0]
        for p in players:
            if p[0] == self.last_active:
                return p
        paused = [p for p in players if p[1].get("PlaybackStatus") == "Paused"]
        return paused[0] if paused else None

    # -- dock ----------------------------------------------------------------

    def _update_art(self, url):
        if not self.show_artwork or url == self.art_url:
            return
        self.art_url = url

        def work():
            try:
                try:
                    raw = artwork.fetch(url) if url else None
                except Exception as e:
                    log.warning("artwork fetch failed: %s", e)
                    raw = None
                pixels = artwork.render(raw)
                if self.art_url != url:  # the track changed meanwhile
                    return
                self.kb.set_image(protocol.SLOT_ARTWORK, pixels, artwork.ART_SIZE, artwork.ART_SIZE)
                log.info("artwork uploaded: %s", url or "(note icon)")
            except Exception as e:
                log.warning("artwork upload failed: %s", e)
                if self.art_url == url:
                    self.art_url = None  # retry on the next refresh
        threading.Thread(target=work, daemon=True).start()

    def _refresh(self, periodic=False):
        if not periodic:
            self.pending = None
        try:
            chosen = self.pick(self.players())
            if chosen is None:
                payload = protocol.build_playback_info(protocol.STOPPED, 0, 0)
            else:
                props = chosen[1]
                md = props.get("Metadata") or {}
                artist = md.get("xesam:artist") or []
                artist = ", ".join(artist) if isinstance(artist, list) else str(artist)
                payload = protocol.build_playback_info(
                    STATES.get(props.get("PlaybackStatus"), protocol.STOPPED),
                    (props.get("Position") or 0) / 1e6,
                    (md.get("mpris:length") or 0) / 1e6,
                    to_dock_bytes(artist), to_dock_bytes(md.get("xesam:album")), to_dock_bytes(md.get("xesam:title")))
                self._update_art(md.get("mpris:artUrl") or "")
            if payload != self.last_payload:
                self.kb.session(lambda call: call(protocol.MEDIA_DOCK, protocol.DOCK_SET_PLAYBACK_INFO, payload))
                if payload[5:] != (self.last_payload or b"")[5:] or payload[0] != (self.last_payload or b"\xff")[0]:
                    info = protocol.parse_playback_info(payload)
                    log.info("state=%d %s | %s | %s", info["state"],
                             *(info[k].decode("cp1252", "replace") for k in ("artist", "album", "title")))
                self.last_payload = payload
        except Exception as e:  # keep the daemon alive (keyboard unplugged, player vanished, ...)
            log.warning("update failed: %s", e)
            self.last_payload = None
        return False


def run(show_artwork=True):
    NowPlaying(show_artwork=show_artwork)
    log.info("watching MPRIS players")
    try:
        GLib.MainLoop().run()
    except KeyboardInterrupt:
        pass
