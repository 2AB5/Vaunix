"""Low-level ctypes binding for the Vaunix Lab Brick LMS / BLX signal generator libraries.

Four vendor libraries share most functions but differ in names and units:

=================  ===========================  ==============================
Transport / OS      Windows                       Linux (build from SDK source)
=================  ===========================  ==============================
USB                 ``vnx_fmsynth64.dll``         ``liblmshid.so`` (libusb-1.0)
Ethernet (BLX)      ``VNX_Eth_BLX64.dll``         ``libblxsock.so``
=================  ===========================  ==============================

:class:`Library` resolves each *operation* to the function the loaded library
actually has (e.g. ``fnLMS_GetModelNameA`` vs ``fnLMS_GetModelName``, the 32-bit
``...Ex`` frequency functions on USB) and decodes the vendor status codes.

The vendor libraries are not thread-safe: every call goes through one lock.
"""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

log = logging.getLogger("vaunix")

LIB_DIR_ENV = "VAUNIX_LIB_DIR"
MAXDEVICES = 64
MAX_MODELNAME = 32
SEQ_MAX_ENTRIES = 50

# Status codes (high bit set = error). Frequencies are 10 Hz units, power 0.25 dB units.
STATUS_OK = 0
ERRORS = {
    0x80000000: "INVALID_DEVID",
    0x80010000: "BAD_PARAMETER",
    0x80020000: "BAD_HID_IO (USB/socket I/O error)",
    0x80030000: "DEVICE_NOT_READY",
    0x80040000: "FEATURE_NOT_SUPPORTED",
    0x80050000: "DEV_TABLE_FULL",
    0x80060000: "BAD_IP_ADDRESS",
}
ERRORS_EX = {0xFFFF0000: "INVALID_DEVID", 0xFFFF0001: "BAD_PARAMETER", 0xFFFF0002: "BAD_HID_IO",
             0xFFFF0003: "DEVICE_NOT_READY"}
FLOAT_ERRORS = {-1.0: "INVALID_DEVID", -2.0: "BAD_HID_IO", -3.0: "DEVICE_NOT_READY", -4.0: "BAD_PARAMETER"}
TRANSIENT = frozenset({0x80020000, 0x80030000, 0xFFFF0002, 0xFFFF0003})

# fnLMS_GetDeviceStatus bits
DEV_CONNECTED = 0x01
DEV_OPENED = 0x02
SWP_ACTIVE = 0x04
SWP_UP = 0x08
SWP_REPEAT = 0x10
SWP_BIDIRECTIONAL = 0x20
PLL_LOCKED = 0x40
FAST_PULSE_OPTION = 0x80
EXT_SWEEP_OPTION = 0x100

STOP_SEQUENCE, START_SEQUENCE, REPEAT_SEQUENCE, PAUSE_SEQUENCE, RESUME_SEQUENCE = 0, 1, 2, 3, 4


class Transport(str, Enum):
    USB = "usb"
    ETHERNET = "eth"


class VaunixError(RuntimeError):
    def __init__(self, func: str, code: int | float, name: str):
        self.func, self.code, self.name = func, code, name
        #: True when retrying or reconnecting may help (I/O error, device busy).
        self.transient = (int(code) & 0xFFFFFFFF) in TRANSIENT if isinstance(code, int) else code in (-2.0, -3.0)
        hexcode = f"0x{int(code) & 0xFFFFFFFF:08X}" if isinstance(code, int) else f"{code}"
        super().__init__(f"Vaunix {func} failed: {name} ({hexcode})")


class LibraryNotFound(OSError):
    pass


I, U, F, B = ctypes.c_int, ctypes.c_uint, ctypes.c_float, ctypes.c_bool
STR = ctypes.c_char_p


@dataclass(frozen=True)
class Op:
    """One operation and the library functions that can provide it, in order of preference."""

    names: tuple[str, ...]
    restype: Any
    argtypes: tuple[Any, ...]
    #: "status" (LVSTATUS), "int", "uint" (Ex style), "float", "str", "void"
    kind: str
    optional: bool = False


def _op(names: str | Sequence[str], restype, argtypes, kind: str, optional: bool = False) -> Op:
    names = (names,) if isinstance(names, str) else tuple(names)
    return Op(names, restype, tuple(argtypes), kind, optional)


# Frequency functions: USB libraries take unsigned 10 Hz units through the "...Ex" names
# (the plain names are signed and overflow above 21 GHz); the Ethernet libraries use the
# plain names, already unsigned.
OPS: dict[str, Op] = {
    "init": _op("fnLMS_Init", None, [], "void", optional=True),
    "set_test_mode": _op("fnLMS_SetTestMode", None, [B], "void"),
    "lib_version": _op(["fnLMS_GetLibVersion", "fnLMS_GetDLLVersion"], I, [], "int", optional=True),
    "num_devices": _op("fnLMS_GetNumDevices", I, [], "int"),
    "dev_info": _op("fnLMS_GetDevInfo", I, [ctypes.POINTER(U)], "int"),
    "model_name": _op(["fnLMS_GetModelNameA", "fnLMS_GetModelName"], I, [U, STR], "int"),
    "serial": _op("fnLMS_GetSerialNumber", I, [U], "int"),
    "init_device": _op("fnLMS_InitDevice", I, [U], "status"),
    "close_device": _op("fnLMS_CloseDevice", I, [U], "status"),
    "device_status": _op("fnLMS_GetDeviceStatus", I, [U], "int"),
    "perror": _op("fnLMS_perror", STR, [I], "str", optional=True),
    # Ethernet only
    "add_device": _op("fnLMS_AddLMSDevice", I, [STR], "status", optional=True),
    "remove_device": _op("fnLMS_RemoveLMSDevice", I, [STR], "status", optional=True),
    "check_ready": _op("fnLMS_CheckDeviceReady", I, [U], "status", optional=True),
    "ip_address": _op("fnLMS_GetIPAddress", I, [U, STR], "status", optional=True),
    "ip_mode": _op("fnLMS_GetIPMode", I, [U, ctypes.POINTER(I)], "status", optional=True),
    "netmask": _op("fnLMS_GetNetmask", I, [U, STR], "status", optional=True),
    "gateway": _op("fnLMS_GetGateway", I, [U, STR], "status", optional=True),
    # frequency (10 Hz units)
    "set_frequency": _op(["fnLMS_SetFrequencyEx", "fnLMS_SetFrequency"], I, [U, U], "status"),
    "get_frequency": _op(["fnLMS_GetFrequencyEx", "fnLMS_GetFrequency"], U, [U], "uint"),
    "min_freq": _op(["fnLMS_GetMinFreqEx", "fnLMS_GetMinFreq"], U, [U], "uint"),
    "max_freq": _op(["fnLMS_GetMaxFreqEx", "fnLMS_GetMaxFreq"], U, [U], "uint"),
    # power (0.25 dB units). GetAbsPowerLevel is absolute; on Linux USB (no Abs function)
    # GetPowerLevel is absolute, while on Windows it is relative to max - Abs is used there.
    "set_power": _op("fnLMS_SetPowerLevel", I, [U, I], "status"),
    "get_power": _op(["fnLMS_GetAbsPowerLevel", "fnLMS_GetPowerLevel"], I, [U], "int"),
    "max_power": _op("fnLMS_GetMaxPwr", I, [U], "int"),
    "min_power": _op("fnLMS_GetMinPwr", I, [U], "int"),
    "set_rf_on": _op("fnLMS_SetRFOn", I, [U, B], "status"),
    "get_rf_on": _op("fnLMS_GetRF_On", I, [U], "int"),
    "set_internal_ref": _op("fnLMS_SetUseInternalRef", I, [U, B], "status"),
    "get_internal_ref": _op("fnLMS_GetUseInternalRef", I, [U], "int"),
    # pulse modulation (seconds)
    "set_fast_pulse": _op("fnLMS_SetFastPulsedOutput", I, [U, F, F, B], "status"),
    "set_pulse_on_time": _op("fnLMS_SetPulseOnTime", I, [U, F], "status"),
    "set_pulse_off_time": _op("fnLMS_SetPulseOffTime", I, [U, F], "status"),
    "enable_pulse": _op("fnLMS_EnableInternalPulseMod", I, [U, B], "status"),
    "set_external_pulse": _op("fnLMS_SetUseExternalPulseMod", I, [U, B], "status"),
    "get_pulse_on_time": _op("fnLMS_GetPulseOnTime", F, [U], "float"),
    "get_pulse_off_time": _op("fnLMS_GetPulseOffTime", F, [U], "float"),
    "get_pulse_mode": _op("fnLMS_GetPulseMode", I, [U], "int"),
    "has_fast_pulse": _op("fnLMS_GetHasFastPulseMode", I, [U], "int"),
    "get_internal_pulse": _op("fnLMS_GetUseInternalPulseMod", I, [U], "int"),
    # stepped sweep (hardware)
    "set_start_freq": _op(["fnLMS_SetStartFrequencyEx", "fnLMS_SetStartFrequency"], I, [U, U], "status"),
    "set_end_freq": _op(["fnLMS_SetEndFrequencyEx", "fnLMS_SetEndFrequency"], I, [U, U], "status"),
    "set_freq_step": _op(["fnLMS_SetFrequencyStepEx", "fnLMS_SetFrequencyStep"], I, [U, U], "status"),
    "get_start_freq": _op(["fnLMS_GetStartFrequencyEx", "fnLMS_GetStartFrequency"], U, [U], "uint"),
    "get_end_freq": _op(["fnLMS_GetEndFrequencyEx", "fnLMS_GetEndFrequency"], U, [U], "uint"),
    "get_freq_step": _op(["fnLMS_GetFrequencyStepEx", "fnLMS_GetFrequencyStep"], U, [U], "uint"),
    "set_dwell": _op("fnLMS_SetDwellTime", I, [U, I], "status"),
    "set_idle": _op("fnLMS_SetIdleTime", I, [U, I], "status"),
    "get_dwell": _op("fnLMS_GetDwellTime", I, [U], "int"),
    "get_idle": _op("fnLMS_GetIdleTime", I, [U], "int"),
    "set_sweep_time": _op("fnLMS_SetSweepTime", I, [U, I], "status", optional=True),
    "set_sweep_direction": _op("fnLMS_SetSweepDirection", I, [U, B], "status"),
    "set_sweep_mode": _op("fnLMS_SetSweepMode", I, [U, B], "status"),
    "set_sweep_type": _op("fnLMS_SetSweepType", I, [U, B], "status"),
    "start_sweep": _op("fnLMS_StartSweep", I, [U, B], "status"),
    "set_ext_sweep_trigger": _op(["fnLMS_SetUseExternalSweepTrigger", "fnLMS_SetUseExtSweepTrigger"], I, [U, B],
                                 "status", optional=True),
    # sequence (hardware list mode, up to 50 entries)
    "set_seq_element": _op("fnLMS_SetSequenceElement", I, [U, I, U, I, B], "status"),
    "set_seq_start": _op("fnLMS_SetSequenceStart", I, [U, I], "status"),
    "set_seq_count": _op("fnLMS_SetSequenceCount", I, [U, I], "status"),
    "set_seq_dwell": _op("fnLMS_SetSequenceDwellTime", I, [U, I], "status"),
    "set_seq_idle": _op("fnLMS_SetSequenceIdleTime", I, [U, I], "status"),
    "start_sequence": _op("fnLMS_StartSequence", I, [U, I], "status"),
    "get_seq_count": _op("fnLMS_GetSequenceCount", I, [U], "int"),
    # chirp (USB only, some models)
    "has_chirp": _op("fnLMS_GetHasChirpMode", I, [U], "int", optional=True),
    "set_chirp_mode": _op("fnLMS_SetChirpMode", I, [U, B], "status", optional=True),
    "set_chirp_length": _op("fnLMS_SetChirpLength", I, [U, F], "status", optional=True),
    "set_chirp_repeat": _op("fnLMS_SetChirpRepeatRate", I, [U, F], "status", optional=True),
    "get_chirp_length": _op("fnLMS_GetChirpLength", F, [U], "float", optional=True),
    "get_chirp_repeat": _op("fnLMS_GetChirpRepeatRate", F, [U], "float", optional=True),
    "save_settings": _op("fnLMS_SaveSettings", I, [U], "status"),
}


def library_names(transport: Transport) -> list[str]:
    """File names of the vendor library for ``transport`` on this OS, in order of preference."""
    if sys.platform == "win32":
        bits64 = platform.architecture()[0] == "64bit"
        if transport == Transport.USB:
            return ["vnx_fmsynth64.dll"] if bits64 else ["vnx_fmsynth.dll"]
        return ["VNX_Eth_BLX64.dll"] if bits64 else ["VNX_Eth_BLX.dll"]
    ext = ".dylib" if sys.platform == "darwin" else ".so"
    return [f"liblmshid{ext}"] if transport == Transport.USB else [f"libblxsock{ext}"]


def default_search_dirs(extra: Iterable[str | os.PathLike] = ()) -> list[Path]:
    dirs = [Path(p) for p in os.environ.get(LIB_DIR_ENV, "").split(os.pathsep) if p.strip()]
    dirs += [Path(p) for p in extra]
    if sys.platform != "win32":
        dirs += [Path.home() / ".local" / "lib" / "vaunix", Path("/usr/local/lib"), Path("/usr/lib")]
        machine = platform.machine().lower()
        triplet = {"x86_64": "x86_64-linux-gnu", "aarch64": "aarch64-linux-gnu",
                   "armv7l": "arm-linux-gnueabihf"}.get(machine)
        if triplet:
            dirs += [Path("/usr/lib") / triplet]
    else:
        dirs += [Path(r"C:\Program Files\Vaunix"), Path(r"C:\Program Files (x86)\Vaunix")]
    return dirs


def find_library(transport: Transport, extra_dirs: Iterable[str | os.PathLike] = ()) -> str:
    """Path (or bare name for the OS loader) of the vendor library."""
    names = library_names(transport)
    for d in default_search_dirs(extra_dirs):
        for n in names:
            if (d / n).is_file():
                return str(d / n)
    return names[0]


class Library:
    """A loaded vendor library with every operation resolved and typed."""

    def __init__(self, transport: Transport, path: str | None = None, extra_dirs: Iterable[str] = ()):
        self.transport = Transport(transport)
        target = path or find_library(self.transport, extra_dirs)
        try:
            if sys.platform == "win32" and os.path.isabs(target):
                os.add_dll_directory(os.path.dirname(target))
            self._cdll = ctypes.CDLL(target)
        except OSError as exc:
            raise LibraryNotFound(
                f"Could not load the Vaunix {self.transport.value.upper()} library ({target}): {exc}. "
                f"Put it in a folder listed in {LIB_DIR_ENV}, next to the app, or in /usr/local/lib "
                f"(Linux: build it from the Vaunix SDK source)."
            ) from exc
        self.path = target
        self._funcs: dict[str, tuple[str, Callable[..., Any]]] = {}
        missing = []
        for op_name, op in OPS.items():
            for name in op.names:
                fn = getattr(self._cdll, name, None)
                if fn is not None:
                    fn.restype = op.restype
                    fn.argtypes = list(op.argtypes)
                    self._funcs[op_name] = (name, fn)
                    break
            else:
                if not op.optional:
                    missing.append("/".join(op.names))
        if missing:
            raise LibraryNotFound(f"{target} is not a Vaunix LMS/BLX library (missing {', '.join(missing)})")
        if self.transport == Transport.ETHERNET and "add_device" not in self._funcs:
            raise LibraryNotFound(f"{target} has no fnLMS_AddLMSDevice: it is the USB library, not the Ethernet one")
        self._lock = threading.RLock()
        self.call("init")
        self.call("set_test_mode", False)

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def has(self, op: str) -> bool:
        return op in self._funcs

    def function_name(self, op: str) -> str | None:
        entry = self._funcs.get(op)
        return entry[0] if entry else None

    def error_name(self, code: int) -> str:
        code &= 0xFFFFFFFF
        if code in ERRORS:
            return ERRORS[code]
        if "perror" in self._funcs:
            try:
                msg = self._funcs["perror"][1](ctypes.c_int(code - (1 << 32) if code & 0x80000000 else code).value)
                if msg:
                    return msg.decode("ascii", "replace")
            except Exception:  # noqa: BLE001
                pass
        return "error"

    def call(self, op: str, *args: Any) -> Any:
        """Call an operation, check its result and return the decoded value."""
        spec = OPS[op]
        entry = self._funcs.get(op)
        if entry is None:
            if spec.kind == "void" and spec.optional:
                return None
            raise VaunixError(spec.names[0], 0x80040000, "function not available in this library")
        name, fn = entry
        with self._lock:
            result = fn(*args)
        kind = spec.kind
        if kind in ("void", "str"):
            return result
        if kind == "status":
            code = int(result) & 0xFFFFFFFF
            if code & 0x80000000:
                raise VaunixError(name, code, self.error_name(code))
            return int(result)
        if kind == "int":
            code = int(result) & 0xFFFFFFFF
            if code in ERRORS:
                raise VaunixError(name, code, ERRORS[code])
            return int(result)
        if kind == "uint":
            code = int(result) & 0xFFFFFFFF
            if code in ERRORS_EX:
                raise VaunixError(name, code, ERRORS_EX[code])
            if code in ERRORS:  # plain (non-Ex) Ethernet getters report errors this way
                raise VaunixError(name, code, ERRORS[code])
            return code
        if kind == "float":
            value = float(result)
            for err, label in FLOAT_ERRORS.items():
                if abs(value - err) < 1e-6:
                    raise VaunixError(name, value, label)
            return value
        raise AssertionError(kind)

    def set_test_mode(self, on: bool) -> None:
        """Vendor test mode: the library simulates devices (no hardware access)."""
        self.call("set_test_mode", bool(on))

    def version(self) -> str:
        try:
            v = self.call("lib_version")
        except VaunixError:
            return "?"
        if v is None:
            return "?"
        return f"{(v >> 8) & 0xFF}.{v & 0xFF:02d}" if v > 0xFF else str(v)

    def device_ids(self) -> list[int]:
        self.call("num_devices")  # refreshes the library's device table
        ids = (ctypes.c_uint * MAXDEVICES)()
        n = self.call("dev_info", ids)
        return [int(ids[i]) for i in range(max(0, min(n, MAXDEVICES)))]

    def model_name(self, dev: int) -> str:
        buf = ctypes.create_string_buffer(MAX_MODELNAME + 8)
        self.call("model_name", dev, buf)
        return buf.value.decode("ascii", "replace").strip()

    def ip_address(self, dev: int) -> str | None:
        if not self.has("ip_address"):
            return None
        buf = ctypes.create_string_buffer(64)
        try:
            self.call("ip_address", dev, buf)
        except VaunixError:
            return None
        return buf.value.decode("ascii", "replace").strip() or None
