"""Follow MPRIS players on the session bus and mirror the current track to the dock.

The keyboard keeps playback info and artwork across power cycles, so it most likely writes them to
flash. To limit wear, track/state changes and seeks are sent at once, but the progress position is only
refreshed every `position_interval` seconds, and identical artwork is never uploaded twice in a row.
"""
import hashlib
import logging
import signal
import threading
import time

from gi.repository import Gio, GLib

from . import artwork, protocol
from .text import to_dock_bytes

log = logging.getLogger(__name__)

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
STATES = {"Stopped": protocol.STOPPED, "Playing": protocol.PLAYING, "Paused": protocol.PAUSED}
TICK_SECONDS = 1
DEFAULT_POSITION_INTERVAL = 10
SEEK_TOLERANCE = 3  # seconds of drift treated as a seek
PAUSE_RECHECK_SECONDS = 5  # how often to check whether IO Center has gone away


class NowPlaying:
    def __init__(self, keyboard=None, show_artwork=True, position_interval=DEFAULT_POSITION_INTERVAL):
        self.kb = keyboard or protocol.Keyboard()
        self.show_artwork = show_artwork
        self.position_interval = position_interval
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.last_sent = None  # (payload, monotonic time) of the last successful SetPlaybackInfo
        self.last_active = None  # bus name of the player that played most recently
        self.pending = None
        self.art_url = None
        self.art_digest = None  # hash of the pixels last uploaded
        self.paused_until = 0.0  # while another client (IO Center) is connected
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
                digest = hashlib.sha1(pixels).digest()
                if digest == self.art_digest:  # same picture (e.g. same album): skip the flash write
                    log.debug("artwork unchanged: %s", url)
                    return
                self.kb.set_image(protocol.SLOT_ARTWORK, pixels, artwork.ART_SIZE, artwork.ART_SIZE)
                self.art_digest = digest
                log.info("artwork uploaded: %s", url or "(note icon)")
            except Exception as e:
                if not isinstance(e, protocol.OtherClientActive):
                    log.warning("artwork upload failed: %s", e)
                if self.art_url == url:
                    self.art_url = None  # retry on the next refresh
        threading.Thread(target=work, daemon=True).start()

    def _refresh(self, periodic=False):
        if not periodic:
            self.pending = None
        if time.monotonic() < self.paused_until:
            return False
        try:
            chosen = self.pick(self.players())
            if chosen is None:  # no player left: empty track and the note icon
                payload = protocol.build_playback_info(protocol.STOPPED, 0, 0)
                self._update_art("")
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
            now = time.monotonic()
            if self._should_send(payload, now):
                self.kb.session(lambda call: call(protocol.MEDIA_DOCK, protocol.DOCK_SET_PLAYBACK_INFO, payload))
                prev = self.last_sent[0] if self.last_sent else b"\xff"
                if payload[0] != prev[0] or payload[3:] != prev[3:]:
                    info = protocol.parse_playback_info(payload)
                    log.info("state=%d %s | %s | %s", info["state"],
                             *(info[k].decode("cp1252", "replace") for k in ("artist", "album", "title")))
                self.last_sent = (payload, now)
            if self.paused_until:
                self.paused_until = 0.0
                log.info("IO Center disconnected: dock updates resumed")
        except protocol.OtherClientActive:
            if not self.paused_until:
                log.info("IO Center is connected: dock updates paused")
            self.paused_until = time.monotonic() + PAUSE_RECHECK_SECONDS
            self.last_sent = None  # resend everything once it is gone
        except Exception as e:  # keep the daemon alive (keyboard unplugged, player vanished, ...)
            log.warning("update failed: %s", e)
            self.last_sent = None
        return False

    def clear(self):
        """Leave an empty, stopped track and the note icon on the dock (on exit), unless already there."""
        empty = protocol.build_playback_info(protocol.STOPPED, 0, 0)
        try:
            if not self.last_sent or self.last_sent[0] != empty:
                self.kb.session(lambda call: call(protocol.MEDIA_DOCK, protocol.DOCK_SET_PLAYBACK_INFO, empty))
            if self.show_artwork:
                pixels = artwork.render(None)
                if hashlib.sha1(pixels).digest() != self.art_digest:
                    self.kb.set_image(protocol.SLOT_ARTWORK, pixels, artwork.ART_SIZE, artwork.ART_SIZE)
            log.info("dock cleared")
        except protocol.OtherClientActive:
            log.info("dock not cleared: IO Center is connected")
        except Exception as e:
            log.warning("dock not cleared: %s", e)

    def _should_send(self, payload, now):
        """Send at once on track/state/duration changes and seeks; otherwise refresh the position
        only every position_interval seconds while playing."""
        if self.last_sent is None:
            return True
        prev, sent_at = self.last_sent
        if payload == prev:
            return False
        if payload[0] != prev[0] or payload[3:] != prev[3:]:  # state, duration or strings changed
            return True
        pos = protocol.parse_playback_info(payload)["position"]
        prev_pos = protocol.parse_playback_info(prev)["position"]
        elapsed = now - sent_at
        expected = prev_pos + (elapsed if prev[0] == protocol.PLAYING else 0)
        if abs(pos - expected) > SEEK_TOLERANCE:  # seek (players without Position keep reporting 0)
            return True
        return (payload[0] == protocol.PLAYING and self.position_interval > 0
                and elapsed >= self.position_interval)


def run(show_artwork=True, position_interval=DEFAULT_POSITION_INTERVAL, with_keys=True, with_actions=True,
        with_lighting=True):
    from . import actions, games, keys, lighting
    kb = protocol.Keyboard()  # shared, so dock and key updates never overlap
    cfg = keys.load_config()
    if with_actions:  # keys bound to Media -> MicMute or Open Browser in IO Center
        actions.ActionListener(open_targets=actions.open_targets_from_config(cfg))
    now_playing = NowPlaying(kb, show_artwork=show_artwork, position_interval=position_interval)
    log.info("watching MPRIS players")
    if with_keys:
        keys.start(kb, cfg)
    frame = lighting.start(kb, cfg) if with_lighting else None
    game = games.start(kb, cfg, frame)
    loop = GLib.MainLoop()

    def quit_(*_):
        loop.quit()
        return GLib.SOURCE_REMOVE
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_)
    try:
        loop.run()
    finally:
        now_playing.clear()  # do not leave the last track on the dock after logout or shutdown
        if game:
            game.stop()  # restore the keyboard's game mode
        if frame:
            frame.stop()  # never leave the lamps in host mode
