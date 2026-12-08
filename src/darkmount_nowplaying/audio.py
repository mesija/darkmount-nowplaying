"""Default output volume and default microphone mute: pactl (PipeWire/PulseAudio) on Linux, Core Audio on Windows.

- mic_muted() -> bool, toggle_mic()
- output_volume() -> (percent, muted) or None
- watch(on_change, what): calls on_change() from a background thread when the default "source"
  (microphone) or "sink" (output) changes, including a change of the default device.
"""
import logging
import re
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

WINDOWS = sys.platform == "win32"

if not WINDOWS:
    def _pactl(*args):
        return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5).stdout

    def mic_muted():
        return "yes" in _pactl("get-source-mute", "@DEFAULT_SOURCE@").lower()

    def toggle_mic():
        subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"], check=False, timeout=5)

    def output_volume():
        pcts = [int(m) for m in re.findall(r"(\d+)%", _pactl("get-sink-volume", "@DEFAULT_SINK@"))]
        if not pcts:
            return None
        return round(sum(pcts) / len(pcts)), "yes" in _pactl("get-sink-mute", "@DEFAULT_SINK@")

    def _wanted(line, what):
        if what == "sink":
            return "sink" in line and "change" in line and "sink-input" not in line
        return "source" in line or "server" in line

    def watch(on_change, what):
        def loop():
            while True:
                try:
                    with subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, text=True) as p:
                        for line in p.stdout:
                            if _wanted(line, what):
                                on_change()
                except Exception as e:
                    log.warning("pactl subscribe failed: %s", e)
                time.sleep(5)
        threading.Thread(target=loop, daemon=True, name=f"audio-{what}").start()

else:
    import ctypes
    from ctypes import HRESULT, POINTER, c_float, c_uint
    from ctypes.wintypes import BOOL, DWORD, LPCWSTR

    # comtypes initialises COM in the importing thread; ask for the multithreaded apartment, the one
    # pywinrt (media sessions) uses too, so the two never disagree about a thread.
    sys.coinit_flags = 0  # COINIT_MULTITHREADED
    import comtypes
    from comtypes import COMMETHOD, GUID, IUnknown

    _eRender, _eCapture = 0, 1
    _eConsole = 0  # the "default device" of the Sound settings
    _CLSCTX_ALL = 0x17

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "fLevelDB"),
                      (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "fLevel"),
                      (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], c_uint, "nChannel"),
                      (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"),
                      (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], c_uint, "nChannel"),
                      (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"),
                      (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetMute", (["in"], BOOL, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(BOOL), "pbMute")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], DWORD, "dwClsCtx"),
                      (["in"], ctypes.c_void_p, "pActivationParams"),
                      (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
            COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], DWORD, "stgmAccess"),
                      (["out"], POINTER(ctypes.c_void_p), "ppProperties")),
            COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(ctypes.c_wchar_p), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(DWORD), "pdwState")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], DWORD, "dataFlow"), (["in"], DWORD, "dwStateMask"),
                      (["out"], POINTER(ctypes.c_void_p), "ppDevices")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], DWORD, "dataFlow"), (["in"], DWORD, "role"),
                      (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
            COMMETHOD([], HRESULT, "GetDevice", (["in"], LPCWSTR, "pwstrId"),
                      (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
        ]

    _CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    _local = threading.local()

    def _endpoint(flow):
        """IAudioEndpointVolume of the default device for `flow`, in the calling thread's apartment."""
        if not getattr(_local, "com", False):
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            _local.com = True
        enum = comtypes.CoCreateInstance(_CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, _CLSCTX_ALL)
        dev = enum.GetDefaultAudioEndpoint(flow, _eConsole)
        return dev.Activate(IAudioEndpointVolume._iid_, _CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)

    def mic_muted():
        return bool(_endpoint(_eCapture).GetMute())

    def toggle_mic():
        ep = _endpoint(_eCapture)
        ep.SetMute(not ep.GetMute(), None)

    def output_volume():
        ep = _endpoint(_eRender)
        return round(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())

    POLL = 0.1          # seconds between reads: cheap in-process calls
    DEVICE_RECHECK = 2  # seconds between lookups of the default device

    def watch(on_change, what):
        """Polls the default endpoint; Core Audio callbacks would need a COM server object for little gain."""
        flow = _eRender if what == "sink" else _eCapture

        def read(ep):
            if flow == _eRender:
                return round(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())
            return bool(ep.GetMute())

        def loop():
            ep, last, found_at = None, None, 0.0
            while True:
                try:
                    now = time.monotonic()
                    if ep is None or now - found_at >= DEVICE_RECHECK:
                        ep, found_at = _endpoint(flow), now
                    value = read(ep)
                    if last is not None and value != last:
                        on_change()
                    last = value
                    time.sleep(POLL)
                except Exception as e:  # no device, device removed, ...
                    log.debug("audio %s: %s", what, e)
                    ep, last = None, None
                    time.sleep(5)
        threading.Thread(target=loop, daemon=True, name=f"audio-{what}").start()
