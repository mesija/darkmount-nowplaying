"""Carry out key actions that IO Center performs in software on Windows.

- Media -> MicMute: toggle the default microphone (PipeWire/PulseAudio, or Windows' default recording device).
- Any other software-only action (e.g. Media -> Volume Mixer) on a key listed in the [open] table of
  config.toml: open the URL/path given there. (Open Browser itself is carried out by the keyboard and
  sends no notification.)

A key bound to Media -> MicMute does not send a key code to the computer: the keyboard only broadcasts a
BINDINGS / ActionFired notification on its vendor interface, and IO Center for Windows mutes the
microphone itself. These notifications arrive without opening a session, so listening on our own handle
never disturbs IO Center Web.
"""
import logging
import os
import subprocess
import sys
import threading
import time

from . import audio, hid, protocol

log = logging.getLogger(__name__)

BINDINGS = 17
ACTION_FIRED = 2
TYPE_MEDIA = 2
MEDIA_MIC_MUTE = 4


def parse_action(frame):
    """(key id, function type, action) of an ActionFired notification, or None."""
    if len(frame) == protocol.PACKET_SIZE + 1 and frame[0] == 0:
        frame = frame[1:]
    if len(frame) < 12 or frame[5] != BINDINGS or frame[6] != ACTION_FIRED:
        return None
    data = frame[7:]
    return data[0] | data[1] << 8, data[3], data[4]


def toggle_mic():
    try:
        audio.toggle_mic()
    except Exception as e:
        log.warning("MicMute: %s", e)


def open_target(target):
    """Open a URL, file or folder with the desktop's default application, detached from us."""
    if sys.platform == "win32":
        os.startfile(target)
        return
    subprocess.Popen(["xdg-open", target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def open_targets_from_config(cfg):
    """{key id: target} from the [open] table: slot "1".."8" (or a raw key id) -> URL/path."""
    from .keys import KEY_IDS
    out = {}
    for slot, target in (cfg.get("open") or {}).items():
        try:
            n = int(slot)
        except ValueError:
            log.warning("[open] %r: slot must be 1-8", slot)
            continue
        key = KEY_IDS[n - 1] if 1 <= n <= len(KEY_IDS) else n
        if isinstance(target, str) and target.strip():
            out[key] = os.path.expanduser(target.strip())
    return out


class ActionListener:
    def __init__(self, path=None, open_targets=None):
        self.path = path
        self.open_targets = open_targets or {}
        if self.open_targets:
            log.info("open on key press: %s", ", ".join(str(k) for k in sorted(self.open_targets)))
        threading.Thread(target=self._loop, daemon=True, name="actions").start()

    def _loop(self):
        while True:
            dev = None
            try:
                dev = hid.open_device(hid.VENDOR, self.path, read_only=True)
                log.debug("listening for key actions on %s", dev.path)
                while True:
                    frame = dev.read(60)
                    if frame:
                        self._handle(frame)
            except OSError as e:  # unplugged: try again later
                log.debug("action listener: %s", e)
            finally:
                if dev is not None:
                    dev.close()
            time.sleep(5)

    def _handle(self, frame):
        action = parse_action(frame)
        if not action:
            return
        key, kind, act = action
        log.debug("key %d: action type %d/%d", key, kind, act)
        if key in self.open_targets:  # any software-only action (e.g. Media -> Volume Mixer)
            log.info("key %d: open", key)  # the target may hold secrets: not logged
            try:
                open_target(self.open_targets[key])
            except OSError as e:
                log.warning("key %d: cannot open: %s", key, e)
        elif kind == TYPE_MEDIA and act == MEDIA_MIC_MUTE:
            log.info("key %d: MicMute", key)
            toggle_mic()
