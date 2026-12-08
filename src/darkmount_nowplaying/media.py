"""What the system is playing: MPRIS players on the D-Bus session bus (Linux), or the media sessions of
Windows' System Media Transport Controls (the ones shown in the volume flyout).

`open_players(on_change)` returns an object with `players()` -> [Player]; on_change() is called from any
thread whenever something may have changed.
"""
import logging
import sys
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from . import protocol

log = logging.getLogger(__name__)


@dataclass
class Player:
    id: str
    state: int              # protocol.STOPPED / PLAYING / PAUSED
    position: float         # seconds
    duration: float         # seconds
    artist: str = ""
    album: str = ""
    title: str = ""
    art_key: str = ""       # identifies the cover; "" = none (note icon)
    art_loader: Optional[Callable[[], bytes]] = None  # returns the raw image bytes


# ------------------------------------------------------------------ MPRIS ----

class MprisPlayers:
    """Needs a GLib main loop running (in the main thread) for the change signals."""

    PREFIX = "org.mpris.MediaPlayer2."
    PATH = "/org/mpris/MediaPlayer2"
    IFACE = "org.mpris.MediaPlayer2.Player"
    STATES = {"Stopped": protocol.STOPPED, "Playing": protocol.PLAYING, "Paused": protocol.PAUSED}

    def __init__(self, on_change):
        from gi.repository import Gio
        self.Gio = Gio
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)

        def signal(*_):
            on_change()
        sub = self.bus.signal_subscribe
        sub(None, "org.freedesktop.DBus.Properties", "PropertiesChanged", self.PATH, self.IFACE,
            Gio.DBusSignalFlags.NONE, signal)
        sub(None, self.IFACE, "Seeked", self.PATH, None, Gio.DBusSignalFlags.NONE, signal)
        sub("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus",
            None, Gio.DBusSignalFlags.NONE, signal)
        log.info("watching MPRIS players")

    def players(self):
        from gi.repository import GLib
        Gio = self.Gio
        names = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                   "ListNames", None, None, Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
        found = []
        for name in names:
            if not name.startswith(self.PREFIX):
                continue
            try:
                props = self.bus.call_sync(name, self.PATH, "org.freedesktop.DBus.Properties", "GetAll",
                                           GLib.Variant("(s)", (self.IFACE,)), None,
                                           Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
            except GLib.Error:
                continue
            md = props.get("Metadata") or {}
            artist = md.get("xesam:artist") or []
            url = md.get("mpris:artUrl") or ""
            found.append(Player(
                id=name,
                state=self.STATES.get(props.get("PlaybackStatus"), protocol.STOPPED),
                position=(props.get("Position") or 0) / 1e6,
                duration=(md.get("mpris:length") or 0) / 1e6,
                artist=", ".join(artist) if isinstance(artist, list) else str(artist),
                album=md.get("xesam:album") or "",
                title=md.get("xesam:title") or "",
                art_key=url,
                art_loader=(lambda u=url: _fetch(u)) if url else None))
        return found


def _fetch(url):
    from . import artwork
    return artwork.fetch(url)


# ---------------------------------------------------------------- Windows ----

class WindowsPlayers:
    """GlobalSystemMediaTransportControlsSessionManager. All WinRT calls run on one asyncio thread."""

    # GlobalSystemMediaTransportControlsSessionPlaybackStatus
    CLOSED, OPENED, CHANGING, STOPPED, PLAYING, PAUSED = range(6)

    def __init__(self, on_change):
        import asyncio
        self.asyncio = asyncio
        self.on_change = on_change
        self.loop = asyncio.new_event_loop()
        self.sessions = {}   # session key -> {"session", "props", "tokens"}
        self.manager = None
        ready = threading.Event()
        threading.Thread(target=self._run, args=(ready,), daemon=True, name="media").start()
        ready.wait(10)
        if self.manager is None:
            raise RuntimeError("Windows media sessions are not available")
        log.info("watching Windows media sessions")

    def _run(self, ready):
        self.asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._start())
        except Exception as e:
            log.error("media sessions: %s", e)
        ready.set()
        self.loop.run_forever()

    async def _start(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        self.manager = await Manager.request_async()
        self.manager.add_sessions_changed(lambda *_: self._soon(self._sync()))
        await self._sync()

    def _soon(self, coro):
        """Schedule a coroutine from a WinRT event (any thread)."""
        self.loop.call_soon_threadsafe(lambda: self.loop.create_task(coro))

    @staticmethod
    def _key(session):
        return session.source_app_user_model_id or "?"

    async def _sync(self):
        current = {}
        for s in self.manager.get_sessions():
            key = self._key(s)
            while key in current:  # two sessions of one app
                key += "+"
            current[key] = s
        for key in list(self.sessions):
            if key not in current:
                entry = self.sessions.pop(key)
                self._detach(entry)
        for key, s in current.items():
            if key in self.sessions:
                continue
            entry = {"session": s, "props": None, "tokens": []}
            self.sessions[key] = entry
            entry["tokens"] = [
                ("media_properties", s.add_media_properties_changed(lambda *_, k=key: self._soon(self._props(k)))),
                ("playback_info", s.add_playback_info_changed(lambda *_: self.on_change())),
                ("timeline_properties", s.add_timeline_properties_changed(lambda *_: self.on_change())),
            ]
            await self._props(key)
        self.on_change()

    @staticmethod
    def _detach(entry):
        s = entry["session"]
        for name, token in entry["tokens"]:
            try:
                getattr(s, f"remove_{name}_changed")(token)
            except Exception:
                pass

    async def _props(self, key):
        entry = self.sessions.get(key)
        if not entry:
            return
        try:
            entry["props"] = await entry["session"].try_get_media_properties_async()
        except Exception as e:
            log.debug("media properties of %s: %s", key, e)
        self.on_change()

    def players(self):
        fut = self.asyncio.run_coroutine_threadsafe(self._snapshot(), self.loop)
        return fut.result(5)

    async def _snapshot(self):
        out = []
        for key, entry in self.sessions.items():
            try:
                out.append(self._player(key, entry))
            except Exception as e:  # the session went away under us
                log.debug("session %s: %s", key, e)
        return out

    def _player(self, key, entry):
        s, props = entry["session"], entry["props"]
        status = int(s.get_playback_info().playback_status)
        if status == self.PLAYING or status == self.CHANGING:  # CHANGING: between two tracks
            state = protocol.PLAYING
        elif status == self.PAUSED:
            state = protocol.PAUSED
        else:
            state = protocol.STOPPED
        tl = s.get_timeline_properties()
        duration = max(0.0, (tl.end_time - tl.start_time).total_seconds())
        position = max(0.0, (tl.position - tl.start_time).total_seconds())
        updated = tl.last_updated_time
        if state == protocol.PLAYING and updated is not None and updated.year > 2000:
            # many apps (Spotify) only report the position on seeks and state changes
            from datetime import datetime, timezone
            position += max(0.0, (datetime.now(timezone.utc) - updated).total_seconds())
        if duration:
            position = min(position, duration)
        title = artist = album = ""
        thumb = None
        if props is not None:
            title, artist, album = props.title or "", props.artist or "", props.album_title or ""
            thumb = props.thumbnail
        art_key = "|".join((key, title, artist, album)) if thumb is not None else ""
        return Player(id=key, state=state, position=position, duration=duration, artist=artist,
                      album=album, title=title, art_key=art_key,
                      art_loader=(lambda t=thumb: self._read_thumbnail(t)) if thumb is not None else None)

    def _read_thumbnail(self, ref):
        """Raw bytes of a thumbnail stream reference (called from a worker thread)."""
        fut = self.asyncio.run_coroutine_threadsafe(self._read_stream(ref), self.loop)
        return fut.result(10)

    @staticmethod
    async def _read_stream(ref):
        from winrt.windows.storage.streams import DataReader
        stream = await ref.open_read_async()
        size = int(stream.size)
        if not size:
            return None
        reader = DataReader(stream.get_input_stream_at(0))
        await reader.load_async(size)
        data = bytearray(size)
        reader.read_bytes(data)
        return bytes(data)


def open_players(on_change):
    if sys.platform == "win32":
        return WindowsPlayers(on_change)
    return MprisPlayers(on_change)

