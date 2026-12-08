"""Is another program (IO Center Web in a browser, or the IO Center app) using the keyboard right now?

The daemon steps aside while it is: every session we open is announced to the other client, and IO Center
reacts to each one.

- Linux: other processes that have the keyboard's hidraw node open (Chrome keeps it open while IO Center Web
  is connected).
- Windows: there is no cheap way to see who has a device open, so a visible window whose title mentions
  IO Center counts (the browser's title is that of the active tab).
"""
import glob
import os
import sys

OURS = (b"darkmount-nowplaying", b"darkmount_nowplaying")
TITLE_MARK = "io center"


if sys.platform != "win32":
    def _is_ours(pid):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmdline = f.read()
        except OSError:
            return False
        return any(mark in cmdline for mark in OURS)

    def _comm(pid):
        try:
            with open(f"/proc/{pid}/comm") as f:
                return f.read().strip()
        except OSError:
            return "?"

    def other_users(path):
        """["PID 1234 (chrome)", ...] of other processes that have the hidraw node `path` open."""
        if not path:
            return []
        path = os.path.realpath(path)
        me, found = os.getpid(), []
        for fd_dir in glob.glob("/proc/[0-9]*/fd"):
            pid = int(fd_dir.split("/")[2])
            if pid == me or _is_ours(pid):  # the daemon itself keeps the node open to hear key actions
                continue
            try:
                for fd in os.listdir(fd_dir):
                    if os.readlink(f"{fd_dir}/{fd}") == path:
                        found.append(f"PID {pid} ({_comm(pid)})")
                        break
            except OSError:  # process gone, or not ours to inspect
                continue
        return found

else:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

    def _windows_titled(mark):
        me, found = os.getpid(), []

        @_WNDENUMPROC
        def each(hwnd, _):
            if _user32.IsWindowVisible(hwnd):
                n = _user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    _user32.GetWindowTextW(hwnd, buf, n + 1)
                    if mark in buf.value.lower():
                        pid = wintypes.DWORD()
                        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        if pid.value != me:
                            found.append(f"window \"{buf.value}\" (PID {pid.value})")
            return True
        _user32.EnumWindows(each, 0)
        return found

    def other_users(path):
        return _windows_titled(TITLE_MARK)
