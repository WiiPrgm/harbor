"""Windows: let the GameCube unit use WinUSB, the driver for such devices that comes with Windows (8 and newer).

Windows doesn't choose it by itself, because the unit doesn't ask for it. This does what "Let me pick from a list" >
"Universal Serial Bus devices" > "WinUsb Device" does in the Device Manager, and adds the interface GUID by which libusb finds
the device. It needs administrator rights once for each USB port the unit is plugged into.
"""
import ctypes
import os
import subprocess
import sys
from ctypes import POINTER, byref, c_int32, c_uint16, c_uint32, c_uint64, c_void_p, c_wchar_p, sizeof

from .config import ROOT
from .msa500 import PID, VID

HARDWARE_ID = "USB\\VID_%04X&PID_%04X" % (VID, PID)
WINUSB_ID = "USB\\MS_COMP_WINUSB"          # the entry of the generic device in Windows' winusb.inf
USB_DEVICE_CLASS = "{88BAE032-5A81-49F0-BC3D-A4FF138216D6}"         # "Universal Serial Bus devices"
INTERFACE = "{07433E95-E030-4029-8444-61BC44F1BB04}"            # made for harbor
USABLE = ("libusbk", "libusb0")             # drivers from Zadig that libusb can use too

DIGCF_PRESENT, DIGCF_ALLCLASSES = 2, 4
SPDRP_HARDWAREID, SPDRP_SERVICE, SPDRP_CLASSGUID = 1, 4, 8
DICS_FLAG_GLOBAL, DIREG_DEV, KEY_READ = 1, 1, 0x20019
DI_ENUMSINGLEINF, DI_FLAGSEX_ALLOWEXCLUDEDDRVS, SPDIT_CLASSDRIVER = 0x10000, 0x800, 1
SEE_MASK_NOCLOSEPROCESS, SW_HIDE = 0x40, 0
INVALID_HANDLE = c_void_p(-1).value
DONE, CANCELLED, FAILED, RESTART_WINDOWS = 0, 1223, 1603, 3010              # Windows' own numbers
WAIT_MS = 180000


class DevInfo(ctypes.Structure):            # SP_DEVINFO_DATA
    _fields_ = [("size", c_uint32), ("class_guid", c_uint32 * 4), ("instance", c_uint32), ("reserved", c_void_p)]


class InstallParams(ctypes.Structure):      # SP_DEVINSTALL_PARAMS_W
    _fields_ = [("size", c_uint32), ("flags", c_uint32), ("flags_ex", c_uint32), ("parent", c_void_p),
                ("handler", c_void_p), ("context", c_void_p), ("queue", c_void_p), ("class_reserved", c_void_p),
                ("reserved", c_uint32), ("path", c_uint16 * 260)]


class DriverInfo(ctypes.Structure):         # SP_DRVINFO_DATA_V2_W
    _fields_ = [("size", c_uint32), ("type", c_uint32), ("reserved", c_void_p), ("description", c_uint16 * 256),
                ("manufacturer", c_uint16 * 256), ("provider", c_uint16 * 256), ("date", c_uint32 * 2), ("version", c_uint64)]


class DriverDetail(ctypes.Structure):       # SP_DRVINFO_DETAIL_DATA_W
    _fields_ = [("size", c_uint32), ("date", c_uint32 * 2), ("ids_offset", c_uint32), ("ids_length", c_uint32),
                ("reserved", c_void_p), ("section", c_uint16 * 256), ("inf", c_uint16 * 260),
                ("description", c_uint16 * 256), ("hardware_id", c_uint16 * 1)]


class ExecuteInfo(ctypes.Structure):        # SHELLEXECUTEINFOW
    _fields_ = [("size", c_uint32), ("mask", c_uint32), ("window", c_void_p), ("verb", c_wchar_p), ("file", c_wchar_p),
                ("parameters", c_wchar_p), ("directory", c_wchar_p), ("show", c_int32), ("instance", c_void_p),
                ("id_list", c_void_p), ("class_name", c_wchar_p), ("class_key", c_void_p), ("hot_key", c_uint32),
                ("icon", c_void_p), ("process", c_void_p)]


# The Windows functions used here: (result, arguments). Those with the result "ok" raise OSError when they fail.
_SET, _DEV, _DRV = c_void_p, POINTER(DevInfo), POINTER(DriverInfo)
FUNCTIONS = {
    "setupapi": {
        "SetupDiGetClassDevsW": (c_void_p, [c_void_p, c_wchar_p, c_void_p, c_uint32]),
        "SetupDiEnumDeviceInfo": (c_int32, [_SET, c_uint32, _DEV]),
        "SetupDiGetDeviceRegistryPropertyW": (c_int32, [_SET, _DEV, c_uint32, c_void_p, c_void_p, c_uint32, c_void_p]),
        "SetupDiSetDeviceRegistryPropertyW": ("ok", [_SET, _DEV, c_uint32, c_wchar_p, c_uint32]),
        "SetupDiOpenDevRegKey": (c_void_p, [_SET, _DEV, c_uint32, c_uint32, c_uint32, c_uint32]),
        "SetupDiCreateDevRegKeyW": (c_void_p, [_SET, _DEV, c_uint32, c_uint32, c_uint32, c_void_p, c_void_p]),
        "SetupDiGetDeviceInstallParamsW": ("ok", [_SET, _DEV, POINTER(InstallParams)]),
        "SetupDiSetDeviceInstallParamsW": ("ok", [_SET, _DEV, POINTER(InstallParams)]),
        "SetupDiBuildDriverInfoList": ("ok", [_SET, _DEV, c_uint32]),
        "SetupDiEnumDriverInfoW": (c_int32, [_SET, _DEV, c_uint32, c_uint32, _DRV]),
        "SetupDiGetDriverInfoDetailW": (c_int32, [_SET, _DEV, _DRV, c_void_p, c_uint32, c_void_p]),
        "SetupDiSetSelectedDriverW": ("ok", [_SET, _DEV, _DRV]),
        "SetupDiDestroyDeviceInfoList": (c_int32, [_SET])},
    "newdev": {"DiInstallDevice": ("ok", [c_void_p, _SET, _DEV, _DRV, c_uint32, POINTER(c_int32)])},
    "shell32": {"IsUserAnAdmin": (c_int32, []), "ShellExecuteExW": ("ok", [POINTER(ExecuteInfo)])},
    "kernel32": {"WaitForSingleObject": (c_uint32, [c_void_p, c_uint32]), "CloseHandle": (c_int32, [c_void_p]),
                 "GetExitCodeProcess": ("ok", [c_void_p, POINTER(c_uint32)])}}


class Windows:
    """The functions above as methods."""

    def __init__(self):
        for library, functions in FUNCTIONS.items():
            dll = ctypes.WinDLL(library, use_last_error=True)
            for name, (result, arguments) in functions.items():
                f = getattr(dll, name)
                f.argtypes, f.restype = arguments, c_int32 if result == "ok" else result
                if result == "ok":
                    f.errcheck = self._check
                setattr(self, name, f)

    @staticmethod
    def _check(result, _function, _arguments):
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        return result


def _units(w):
    """Every GameCube unit that is plugged in, as (device set, device)."""
    devices = w.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if devices in (None, INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        index, device = 0, DevInfo(size=sizeof(DevInfo))
        while w.SetupDiEnumDeviceInfo(devices, index, byref(device)):
            if HARDWARE_ID in (i.upper() for i in _strings(w, devices, device, SPDRP_HARDWAREID)):
                yield devices, device
            index += 1
    finally:
        w.SetupDiDestroyDeviceInfoList(devices)


def _strings(w, devices, device, what):
    buffer = (c_uint16 * 2048)()
    if not w.SetupDiGetDeviceRegistryPropertyW(devices, byref(device), what, None, buffer, sizeof(buffer) - 4, None):
        return []
    return [s for s in _text(buffer).split("\0") if s]


def _text(buffer):
    return bytes(buffer).decode("utf-16-le", "replace")


def _has_interface(w, devices, device):
    import winreg
    key = w.SetupDiOpenDevRegKey(devices, byref(device), DICS_FLAG_GLOBAL, 0, DIREG_DEV, KEY_READ)
    if key in (None, INVALID_HANDLE):
        return False
    try:
        for name in ("DeviceInterfaceGUIDs", "DeviceInterfaceGUID"):
            try:
                if winreg.QueryValueEx(key, name)[0]:
                    return True
            except FileNotFoundError:
                pass
        return False
    finally:
        winreg.CloseKey(key)


def _is_set_up(w, devices, device):
    driver = (_strings(w, devices, device, SPDRP_SERVICE) or [""])[0].lower()
    return driver in USABLE or driver == "winusb" and _has_interface(w, devices, device)


def _install(w, devices, device):
    """Returns True if Windows has to be restarted."""
    import winreg
    key = w.SetupDiCreateDevRegKeyW(devices, byref(device), DICS_FLAG_GLOBAL, 0, DIREG_DEV, None, None)
    if key in (None, INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        winreg.SetValueEx(key, "DeviceInterfaceGUIDs", 0, winreg.REG_MULTI_SZ, [INTERFACE])
    finally:
        winreg.CloseKey(key)
    w.SetupDiSetDeviceRegistryPropertyW(devices, byref(device), SPDRP_CLASSGUID, USB_DEVICE_CLASS,
                                        (len(USB_DEVICE_CLASS) + 1) * 2)

    # Only the drivers in winusb.inf, also those that don't name this device
    params = InstallParams(size=sizeof(InstallParams))
    w.SetupDiGetDeviceInstallParamsW(devices, byref(device), byref(params))
    inf = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "INF", "winusb.inf")
    path = (inf + "\0").encode("utf-16-le")
    ctypes.memmove(params.path, path, min(len(path), sizeof(params.path)))
    params.flags |= DI_ENUMSINGLEINF
    params.flags_ex |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS
    w.SetupDiSetDeviceInstallParamsW(devices, byref(device), byref(params))
    w.SetupDiBuildDriverInfoList(devices, byref(device), SPDIT_CLASSDRIVER)
    index, driver = 0, DriverInfo(size=sizeof(DriverInfo))
    while _driver_id(w, devices, device, driver, index) != WINUSB_ID:
        index += 1
    w.SetupDiSetSelectedDriverW(devices, byref(device), byref(driver))
    restart = c_int32(0)
    w.DiInstallDevice(None, devices, byref(device), byref(driver), 0, byref(restart))
    return bool(restart.value)


def _driver_id(w, devices, device, driver, index):
    """Read the driver with this number into `driver` and return the hardware ID it is meant for."""
    if not w.SetupDiEnumDriverInfoW(devices, byref(device), SPDIT_CLASSDRIVER, index, byref(driver)):
        raise FileNotFoundError(2, "winusb.inf has no WinUsb Device")
    buffer = (c_uint64 * 1024)()            # the hardware ID goes on after the end of the structure
    detail = DriverDetail.from_buffer(buffer)
    detail.size = sizeof(DriverDetail)
    if not w.SetupDiGetDriverInfoDetailW(devices, byref(device), byref(driver), buffer, sizeof(buffer), None):
        return ""
    return _text(bytes(buffer)[DriverDetail.hardware_id.offset:]).split("\0")[0].upper()


# ---------------------------------------------------------------- what harbor calls
def needed():
    """Is a GameCube unit plugged in that harbor can't use yet?"""
    w = Windows()
    return any([not _is_set_up(w, *unit) for unit in _units(w)])


def install():
    """Set up every unit that needs it. Has to run as administrator. Returns one of Windows' numbers."""
    w, code = Windows(), DONE
    try:
        for unit in _units(w):
            if not _is_set_up(w, *unit) and _install(w, *unit):
                code = RESTART_WINDOWS
    except OSError as e:
        print("harbor: %s" % e, flush=True)
        code = getattr(e, "winerror", None) or FAILED
    return c_int32(code).value              # SetupAPI's numbers are too big for a signed one, which sys.exit() wants


def _install_as_administrator():
    """Windows asks the user, then runs install() in a second, hidden harbor."""
    w = Windows()
    info = ExecuteInfo(size=sizeof(ExecuteInfo), mask=SEE_MASK_NOCLOSEPROCESS, verb="runas", file=sys.executable,
                       parameters=subprocess.list2cmdline([str(ROOT / "run.py"), "--setup-usb"]), directory=str(ROOT),
                       show=SW_HIDE)
    w.ShellExecuteExW(byref(info))
    if not info.process:
        return FAILED
    try:
        code = c_uint32(FAILED)
        if w.WaitForSingleObject(info.process, WAIT_MS) == 0:
            w.GetExitCodeProcess(info.process, byref(code))
        return code.value
    finally:
        w.CloseHandle(info.process)


def setup(log):
    """When harbor starts: set the unit up if it needs it. Asks for administrator rights only then."""
    try:
        if not needed():
            return
        log("GC   setting up the GameCube unit's driver. Windows asks for permission, this is needed once per USB port")
        code = install() if Windows().IsUserAnAdmin() else _install_as_administrator()
    except OSError as e:
        code = getattr(e, "winerror", None) or FAILED
    code &= 0xFFFFFFFF
    log("GC   " + {DONE: "the driver is set up", RESTART_WINDOWS: "the driver is set up. Restart Windows to use it",
                   CANCELLED: "ERROR the driver was not allowed, so no game can start. Restart harbor to be asked again"}.get(
        code, "ERROR the driver couldn't be set up (Windows error 0x%X). See the README" % code))
