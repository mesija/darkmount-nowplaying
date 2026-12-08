"""Raw HID access to the keyboard's two non-keyboard interfaces, on Linux (hidraw) and Windows (HID API).

- vendor: the QLink interface (usage page 0xFF00), 64-byte input/output reports without report IDs.
- lamparray: the standard HID LampArray (usage page 0x59), driven with feature reports.

`HidDevice.read()` returns a 64-byte report without the report ID byte, or None on timeout.
"""
import os
import sys

VENDOR_ID = 0x373F
PRODUCT_ID = 0x0001
REPORT_SIZE = 64

VENDOR = "vendor"
LAMPARRAY = "lamparray"
_USAGE_PAGE = {VENDOR: 0xFF00, LAMPARRAY: 0x59}

WINDOWS = sys.platform == "win32"


class DeviceNotFound(OSError):
    pass


# ------------------------------------------------------------------- Linux ----

if not WINDOWS:
    import fcntl
    import glob
    import select

    _DESCRIPTOR_PREFIX = {VENDOR: b"\x06\x00\xff", LAMPARRAY: b"\x05\x59"}

    def find(kind):
        """The /dev/hidrawN node of the keyboard's `kind` interface, or None."""
        want = f"{VENDOR_ID:08X}:{PRODUCT_ID:08X}"
        for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
            try:
                with open(f"{d}/device/uevent") as f:
                    uevent = f.read().upper()
                with open(f"{d}/device/report_descriptor", "rb") as f:
                    descriptor = f.read()
            except OSError:
                continue
            if want in uevent and descriptor.startswith(_DESCRIPTOR_PREFIX[kind]):
                return "/dev/" + os.path.basename(d)
        return None

    def _ioc(nr, size):
        return (3 << 30) | (size << 16) | (ord("H") << 8) | nr  # _IOWR('H', nr, size)

    class HidDevice:
        def __init__(self, path, read_only=False):
            self.path = path
            self.fd = os.open(path, (os.O_RDONLY if read_only else os.O_RDWR) | os.O_NONBLOCK)

        def write(self, report):
            os.write(self.fd, b"\x00" + report)  # report ID 0: the interface has no report IDs

        def read(self, timeout):
            if not select.select([self.fd], [], [], max(timeout, 0))[0]:
                return None
            buf = os.read(self.fd, 128)
            if len(buf) == REPORT_SIZE + 1 and buf[0] == 0:
                buf = buf[1:]
            return buf

        def get_feature(self, report_id, size):
            buf = bytearray([report_id]) + bytearray(size)
            fcntl.ioctl(self.fd, _ioc(7, len(buf)), buf)  # HIDIOCGFEATURE
            return bytes(buf)

        def set_feature(self, data):
            buf = bytearray(data)
            fcntl.ioctl(self.fd, _ioc(6, len(buf)), buf)  # HIDIOCSFEATURE

        def close(self):
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None


# ----------------------------------------------------------------- Windows ----

else:
    import ctypes
    from ctypes import wintypes

    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _hid = ctypes.WinDLL("hid", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", _GUID), ("Flags", wintypes.DWORD),
                    ("Reserved", ctypes.c_size_t)]

    class _HIDD_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Size", wintypes.ULONG), ("VendorID", wintypes.USHORT), ("ProductID", wintypes.USHORT),
                    ("VersionNumber", wintypes.USHORT)]

    class _HIDP_CAPS(ctypes.Structure):
        _fields_ = [("Usage", wintypes.USHORT), ("UsagePage", wintypes.USHORT),
                    ("InputReportByteLength", wintypes.USHORT), ("OutputReportByteLength", wintypes.USHORT),
                    ("FeatureReportByteLength", wintypes.USHORT), ("Reserved", wintypes.USHORT * 17),
                    ("NumberLinkCollectionNodes", wintypes.USHORT), ("NumberInputButtonCaps", wintypes.USHORT),
                    ("NumberInputValueCaps", wintypes.USHORT), ("NumberInputDataIndices", wintypes.USHORT),
                    ("NumberOutputButtonCaps", wintypes.USHORT), ("NumberOutputValueCaps", wintypes.USHORT),
                    ("NumberOutputDataIndices", wintypes.USHORT), ("NumberFeatureButtonCaps", wintypes.USHORT),
                    ("NumberFeatureValueCaps", wintypes.USHORT), ("NumberFeatureDataIndices", wintypes.USHORT)]

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]

    _DIGCF_PRESENT, _DIGCF_DEVICEINTERFACE = 0x2, 0x10
    _GENERIC_READ, _GENERIC_WRITE = 0x80000000, 0x40000000
    _FILE_SHARE_READ, _FILE_SHARE_WRITE = 0x1, 0x2
    _OPEN_EXISTING = 3
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _ERROR_IO_PENDING = 997
    _WAIT_OBJECT_0, _WAIT_TIMEOUT = 0, 0x102
    _HIDP_STATUS_SUCCESS = 0x00110000

    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                              ctypes.POINTER(_OVERLAPPED)]
    _k32.WriteFile.argtypes = _k32.ReadFile.argtypes
    _k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                         ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.CancelIo.argtypes = [wintypes.HANDLE]
    _k32.ResetEvent.argtypes = [wintypes.HANDLE]
    _setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    _setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(_GUID), wintypes.LPCWSTR, wintypes.HWND,
                                               wintypes.DWORD]
    _setupapi.SetupDiEnumDeviceInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_GUID),
                                                      wintypes.DWORD, ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA)]
    _setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [wintypes.HANDLE,
                                                           ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
                                                           ctypes.c_void_p, wintypes.DWORD,
                                                           ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
    _hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(_GUID)]
    _hid.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(_HIDD_ATTRIBUTES)]
    _hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    _hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    _hid.HidP_GetCaps.restype = ctypes.c_long
    _hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
    _hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
    _hid.HidD_SetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]

    def _winerror(what):
        err = ctypes.get_last_error()
        return OSError(None, f"{what}: {ctypes.FormatError(err).strip()}", None, err)

    def _device_paths():
        guid = _GUID()
        _hid.HidD_GetHidGuid(ctypes.byref(guid))
        info = _setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None,
                                              _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE)
        if info == _INVALID_HANDLE:
            raise _winerror("SetupDiGetClassDevs")
        try:
            i = 0
            while True:
                iface = _SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(_SP_DEVICE_INTERFACE_DATA))
                if not _setupapi.SetupDiEnumDeviceInterfaces(info, None, ctypes.byref(guid), i, ctypes.byref(iface)):
                    return
                i += 1
                needed = wintypes.DWORD()
                _setupapi.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(iface), None, 0,
                                                           ctypes.byref(needed), None)
                buf = ctypes.create_string_buffer(needed.value)
                # SP_DEVICE_INTERFACE_DETAIL_DATA_W: cbSize is 8 on 64-bit, 6 on 32-bit Python
                ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
                if _setupapi.SetupDiGetDeviceInterfaceDetailW(info, ctypes.byref(iface), buf, needed,
                                                              None, None):
                    yield ctypes.wstring_at(ctypes.addressof(buf) + 4)
        finally:
            _setupapi.SetupDiDestroyDeviceInfoList(info)

    def _open(path, overlapped=True, access=_GENERIC_READ | _GENERIC_WRITE):
        return _k32.CreateFileW(path, access, _FILE_SHARE_READ | _FILE_SHARE_WRITE, None, _OPEN_EXISTING,
                                _FILE_FLAG_OVERLAPPED if overlapped else 0, None)

    def _caps(handle):
        attrs = _HIDD_ATTRIBUTES(Size=ctypes.sizeof(_HIDD_ATTRIBUTES))
        if not _hid.HidD_GetAttributes(handle, ctypes.byref(attrs)):
            return None, None
        pre = ctypes.c_void_p()
        if not _hid.HidD_GetPreparsedData(handle, ctypes.byref(pre)):
            return attrs, None
        try:
            caps = _HIDP_CAPS()
            ok = (_hid.HidP_GetCaps(pre, ctypes.byref(caps)) & 0xFFFFFFFF) == _HIDP_STATUS_SUCCESS
            return attrs, caps if ok else None
        finally:
            _hid.HidD_FreePreparsedData(pre)

    def find(kind):
        """The device interface path of the keyboard's `kind` collection, or None."""
        page = _USAGE_PAGE[kind]
        for path in _device_paths():
            if f"vid_{VENDOR_ID:04x}&pid_{PRODUCT_ID:04x}" not in path.lower():
                continue
            h = _open(path, overlapped=False, access=0)  # attributes need no access rights
            if h == _INVALID_HANDLE:
                continue
            try:
                attrs, caps = _caps(h)
            finally:
                _k32.CloseHandle(h)
            if attrs and caps and attrs.VendorID == VENDOR_ID and attrs.ProductID == PRODUCT_ID \
                    and caps.UsagePage == page:
                return path
        return None

    class HidDevice:
        """One handle to a HID collection, with overlapped reads so they can time out."""

        def __init__(self, path, read_only=False):
            self.path = path
            access = _GENERIC_READ if read_only else _GENERIC_READ | _GENERIC_WRITE
            self.handle = _open(path, access=access)
            if self.handle == _INVALID_HANDLE:
                self.handle = None
                raise _winerror(f"cannot open {path}")
            self._read_event = _k32.CreateEventW(None, True, False, None)
            self._write_event = _k32.CreateEventW(None, True, False, None)
            self._read_buf = ctypes.create_string_buffer(REPORT_SIZE + 1)
            self._read_ov = None  # a read still pending from an earlier timeout
            _, caps = _caps(self.handle)
            # Windows wants feature buffers of the collection's largest feature report (plus the ID byte)
            self._feature_len = caps.FeatureReportByteLength if caps else 0

        def _wait(self, ov, event, timeout_ms, buf_name):
            got = wintypes.DWORD()
            r = _k32.WaitForSingleObject(event, timeout_ms)
            if r == _WAIT_TIMEOUT:
                return None
            if r != _WAIT_OBJECT_0 or not _k32.GetOverlappedResult(self.handle, ctypes.byref(ov),
                                                                   ctypes.byref(got), False):
                raise _winerror(buf_name)
            return got.value

        def write(self, report):
            buf = ctypes.create_string_buffer(b"\x00" + bytes(report), REPORT_SIZE + 1)
            ov = _OVERLAPPED(hEvent=self._write_event)
            _k32.ResetEvent(self._write_event)
            if not _k32.WriteFile(self.handle, buf, REPORT_SIZE + 1, None, ctypes.byref(ov)):
                if ctypes.get_last_error() != _ERROR_IO_PENDING:
                    raise _winerror("WriteFile")
                if self._wait(ov, self._write_event, 2000, "WriteFile") is None:
                    _k32.CancelIo(self.handle)
                    raise TimeoutError("HID write timed out")

        def read(self, timeout):
            if self._read_ov is None:  # start a read; keep it pending across timeouts
                self._read_ov = _OVERLAPPED(hEvent=self._read_event)
                _k32.ResetEvent(self._read_event)
                if not _k32.ReadFile(self.handle, self._read_buf, REPORT_SIZE + 1, None,
                                     ctypes.byref(self._read_ov)):
                    if ctypes.get_last_error() != _ERROR_IO_PENDING:
                        self._read_ov = None
                        raise _winerror("ReadFile")
            try:
                n = self._wait(self._read_ov, self._read_event, max(0, int(timeout * 1000)), "ReadFile")
            except OSError:
                self._read_ov = None
                raise
            if n is None:
                return None
            self._read_ov = None
            data = self._read_buf.raw[:n]
            return data[1:] if len(data) == REPORT_SIZE + 1 else data  # strip report ID 0

        def get_feature(self, report_id, size):
            n = max(size + 1, self._feature_len)
            buf = ctypes.create_string_buffer(bytes([report_id]), n)
            if not _hid.HidD_GetFeature(self.handle, buf, n):
                raise _winerror(f"HidD_GetFeature({report_id})")
            return buf.raw[:size + 1]

        def set_feature(self, data):
            data = bytes(data)
            n = max(len(data), self._feature_len)
            buf = ctypes.create_string_buffer(data, n)
            if not _hid.HidD_SetFeature(self.handle, buf, n):
                raise _winerror(f"HidD_SetFeature({data[0]})")

        def close(self):
            if self.handle is not None:
                if self._read_ov is not None:
                    _k32.CancelIo(self.handle)
                    got = wintypes.DWORD()
                    _k32.GetOverlappedResult(self.handle, ctypes.byref(self._read_ov), ctypes.byref(got), True)
                    self._read_ov = None
                _k32.CloseHandle(self.handle)
                _k32.CloseHandle(self._read_event)
                _k32.CloseHandle(self._write_event)
                self.handle = None


def open_device(kind, path=None, read_only=False):
    path = path or find(kind)
    if not path:
        hint = "" if WINDOWS else " (is the udev rule installed?)"
        raise DeviceNotFound(f"be quiet! Dark Mount {kind} interface not found{hint}")
    return HidDevice(path, read_only=read_only)
