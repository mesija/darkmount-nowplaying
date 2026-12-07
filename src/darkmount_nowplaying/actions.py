"""Carry out key actions that IO Center performs in software on Windows.

A key bound to Media -> MicMute does not send a key code to the computer: the keyboard only broadcasts a
BINDINGS / ActionFired notification on its vendor interface, and IO Center for Windows mutes the
microphone itself. These notifications arrive without opening a session, so listening on our own file
descriptor never disturbs IO Center Web.
"""
import logging
import os
import select
import subprocess
import threading
import time

from . import protocol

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
    subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"], check=False, timeout=5)


class ActionListener:
    def __init__(self, path=None):
        self.path = path
        threading.Thread(target=self._loop, daemon=True, name="actions").start()

    def _loop(self):
        while True:
            fd = None
            try:
                path = self.path or protocol.find_hidraw()
                if not path:
                    raise protocol.QLinkError("keyboard not found")
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                log.debug("listening for key actions on %s", path)
                while True:
                    if select.select([fd], [], [], 60)[0]:
                        self._handle(os.read(fd, 128))
            except OSError as e:  # unplugged: try again later
                log.debug("action listener: %s", e)
            finally:
                if fd is not None:
                    os.close(fd)
            time.sleep(5)

    def _handle(self, frame):
        action = parse_action(frame)
        if not action:
            return
        key, kind, act = action
        if kind == TYPE_MEDIA and act == MEDIA_MIC_MUTE:
            log.info("key %d: MicMute", key)
            toggle_mic()
