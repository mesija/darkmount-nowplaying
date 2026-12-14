"""Follow the system's media players (MPRIS on Linux, media sessions on Windows) and mirror the current
track to the dock.

The keyboard keeps playback info and artwork across power cycles, so it most likely writes them to
flash. To limit wear, track/state changes and seeks are sent at once, but the progress position is only
refreshed every `position_interval` seconds, and identical artwork is never uploaded twice in a row.
"""
import hashlib
import logging
import sys
import threading
import time

from . import artwork, media, protocol
from .text import to_dock_bytes

log = logging.getLogger(__name__)

TICK_SECONDS = 1
DEBOUNCE_SECONDS = 0.15  # coalesce bursts of change events
DEFAULT_POSITION_INTERVAL = 10
SEEK_TOLERANCE = 3  # seconds of drift treated as a seek
PAUSE_RECHECK_SECONDS = 5  # how often to check whether IO Center has gone away


class NowPlaying:
    def __init__(self, keyboard=None, show_artwork=True, position_interval=DEFAULT_POSITION_INTERVAL):
        self.kb = keyboard or protocol.Keyboard()
        self.show_artwork = show_artwork
        self.position_interval = position_interval
        self.last_sent = None  # (payload, monotonic time) of the last successful SetPlaybackInfo
        self.last_active = None  # id of the player that played most recently
        self.art_key = None
        self.art_digest = None  # hash of the pixels last uploaded
        self.paused_until = 0.0  # while another client (IO Center) is connected
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.source = media.open_players(self.wake.set)
        self.thread = threading.Thread(target=self._loop, daemon=True, name="now-playing")
        self.thread.start()

    def _loop(self):
        """Refresh shortly after a change event, and every TICK_SECONDS anyway (progress, IO Center)."""
        next_tick = time.monotonic()
        while not self.stopped.is_set():
            if self.wake.wait(max(0.0, next_tick - time.monotonic())):
                time.sleep(DEBOUNCE_SECONDS)
                self.wake.clear()
            else:
                next_tick = time.monotonic() + TICK_SECONDS
            if not self.stopped.is_set():
                self._refresh()

    def stop(self):
        self.stopped.set()
        self.wake.set()
        self.thread.join(5)

    def pick(self, players):
        """Prefer a playing player (sticking to the last one), then the last active, then any paused."""
        playing = [p for p in players if p.state == protocol.PLAYING]
        if playing:
            for p in playing:
                if p.id == self.last_active:
                    return p
            self.last_active = playing[0].id
            return playing[0]
        for p in players:
            if p.id == self.last_active:
                return p
        paused = [p for p in players if p.state == protocol.PAUSED]
        return paused[0] if paused else None

    # -- dock ----------------------------------------------------------------

    def _update_art(self, key, loader=None):
        """key identifies the cover ("" = none: the note icon); loader() returns its raw bytes."""
        if not self.show_artwork or key == self.art_key:
            return
        self.art_key = key

        def work():
            try:
                try:
                    raw = loader() if key and loader else None
                except Exception as e:
                    log.warning("artwork fetch failed: %s", e)
                    raw = None
                try:
                    pixels = artwork.render(raw)
                except Exception as e:  # not an image Pillow can read
                    log.warning("artwork unreadable: %s", e)
                    pixels = artwork.render(None)
                if self.art_key != key:  # the track changed meanwhile
                    return
                digest = hashlib.sha1(pixels).digest()
                if digest == self.art_digest:  # same picture (e.g. same album): skip the flash write
                    log.debug("artwork unchanged: %s", key)
                    return
                self.kb.set_image(protocol.SLOT_ARTWORK, pixels, artwork.ART_SIZE, artwork.ART_SIZE)
                self.art_digest = digest
                log.info("artwork uploaded: %s", key or "(note icon)")
            except Exception as e:
                if not isinstance(e, protocol.OtherClientActive):
                    log.warning("artwork upload failed: %s", e)
                if self.art_key == key:
                    self.art_key = None  # retry on the next refresh
        threading.Thread(target=work, daemon=True).start()

    def _refresh(self):
        if time.monotonic() < self.paused_until:
            return
        try:
            chosen = self.pick(self.source.players())
            if chosen is None:  # no player left: empty track and the note icon
                payload = protocol.build_playback_info(protocol.STOPPED, 0, 0)
                self._update_art("")
            else:
                payload = protocol.build_playback_info(
                    chosen.state, chosen.position, chosen.duration,
                    to_dock_bytes(chosen.artist), to_dock_bytes(chosen.album), to_dock_bytes(chosen.title))
                self._update_art(chosen.art_key, chosen.art_loader)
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
    if with_actions:  # keys bound to Media -> MicMute or Volume Mixer in IO Center
        actions.ActionListener(open_targets=actions.open_targets_from_config(cfg),
                               mic_hotkey=actions.mic_hotkey_from_config(cfg))
    now_playing = NowPlaying(kb, show_artwork=show_artwork, position_interval=position_interval)
    if with_keys:
        keys.start(kb, cfg)
    frame = lighting.start(kb, cfg) if with_lighting else None
    game = games.start(kb, cfg, frame)
    done = threading.Lock()

    def shutdown():
        """Runs once: on SIGTERM/SIGINT, and on Windows also at logoff/shutdown."""
        if not done.acquire(blocking=False):
            return
        now_playing.stop()
        now_playing.clear()  # do not leave the last track on the dock after logout or shutdown
        if game:
            game.stop()  # restore the keyboard's game mode
        if frame:
            frame.stop()  # never leave the lamps in host mode
        log.info("stopped")

    if sys.platform == "win32":
        from . import winsession
        winsession.run_until_exit(shutdown)
    else:
        _glib_main_loop()
        shutdown()


def _glib_main_loop():
    """Run GLib (it delivers the D-Bus signals) until SIGTERM/SIGINT."""
    import signal
    from gi.repository import GLib
    loop = GLib.MainLoop()

    def quit_(*_):
        loop.quit()
        return GLib.SOURCE_REMOVE
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_)
    loop.run()
