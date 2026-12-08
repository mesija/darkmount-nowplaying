"""Windows: keep the daemon running until Ctrl+C, the console closing, logoff or shutdown, then clean up.

A process started with pythonw.exe has no console, so it learns about logoff and shutdown only through
WM_QUERYENDSESSION/WM_ENDSESSION, which Windows sends to top-level windows: we create a hidden one.
(A message-only window would not get these broadcasts.)
"""
import ctypes
import logging
from ctypes import wintypes

log = logging.getLogger(__name__)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
HANDLER_ROUTINE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

WM_DESTROY, WM_CLOSE, WM_QUIT = 0x0002, 0x0010, 0x0012
WM_QUERYENDSESSION, WM_ENDSESSION = 0x0011, 0x0016


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


_user32.DefWindowProcW.restype = LRESULT
_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                    wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.ShutdownBlockReasonCreate.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
_user32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
_k32.GetModuleHandleW.restype = wintypes.HMODULE
_k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_k32.SetConsoleCtrlHandler.argtypes = [HANDLER_ROUTINE, wintypes.BOOL]


def run_until_exit(cleanup):
    """Block the main thread in a message loop; call cleanup() once when it is time to go."""
    hwnd_box = {}

    def finish(reason):
        log.info("%s: shutting down", reason)
        hwnd = hwnd_box.get("hwnd")
        if hwnd and reason in ("logoff", "shutdown"):
            # tell Windows why we need a moment (shown only if cleanup takes long)
            _user32.ShutdownBlockReasonCreate(hwnd, "Clearing the keyboard's media dock")
        try:
            cleanup()
        finally:
            if hwnd and reason in ("logoff", "shutdown"):
                _user32.ShutdownBlockReasonDestroy(hwnd)

    @WNDPROC
    def wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_QUERYENDSESSION:
            return 1  # we do not object
        if msg == WM_ENDSESSION:
            if wparam:  # the session really ends: the process is killed soon after we return
                finish("logoff" if lparam & 0x80000000 else "shutdown")
            return 0
        if msg == WM_CLOSE:
            _user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    @HANDLER_ROUTINE
    def console_handler(event):  # runs in a new thread: Ctrl+C 0, Ctrl+Break 1, close 2, logoff 5, shutdown 6
        if event in (0, 1):
            _user32.PostMessageW(hwnd_box.get("hwnd"), WM_CLOSE, 0, 0)
            return True
        finish({2: "console closed", 5: "logoff", 6: "shutdown"}.get(event, f"console event {event}"))
        return False  # let the default handler end the process

    hinst = _k32.GetModuleHandleW(None)
    wc = WNDCLASSW(lpfnWndProc=wndproc, hInstance=hinst, lpszClassName="DarkMountNowPlaying")
    if not _user32.RegisterClassW(ctypes.byref(wc)):
        raise ctypes.WinError(ctypes.get_last_error())
    hwnd = _user32.CreateWindowExW(0, wc.lpszClassName, "darkmount-nowplaying", 0, 0, 0, 0, 0,
                                   None, None, hinst, None)  # never shown
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    hwnd_box["hwnd"] = hwnd
    _k32.SetConsoleCtrlHandler(console_handler, True)

    msg = wintypes.MSG()
    while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))
    finish("stopped")  # Ctrl+C / Ctrl+Break: cleanup() runs once, later calls are no-ops


_mutex = None


def single_instance(name="Local\\darkmount-nowplaying"):
    """True if no other daemon of this user is running (held until the process exits)."""
    global _mutex
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _mutex = _k32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS

