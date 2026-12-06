"""High-level, unit-safe access to a Vaunix Lab Brick LMS / BLX signal generator.

All values use SI units: Hz, dBm, seconds. Conversions to the vendor's 10 Hz /
0.25 dB / millisecond units and status checks happen here.

    from vaunix import LMS

    with LMS.open_usb() as sg:                  # first USB device
        sg.frequency_hz = 10e9
        sg.power_dbm = -10
        sg.set_pulse(on_time_s=10e-6, period_s=100e-6, enabled=True)
        sg.rf_on = True

    with LMS.open_ethernet("192.168.100.10") as sg:
        print(sg.info)
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Iterable, Sequence

from . import _binding as b
from ._binding import Library, Transport, VaunixError

FREQ_UNIT_HZ = 10.0
POWER_UNIT_DB = 0.25
POWER_RESOLUTION_DB = 0.5
PULSE_MIN_S = 100e-9
PULSE_MAX_S = 1000.0
MIN_DWELL_S = 0.010
CHIRP_MIN_S, CHIRP_MAX_S = 1e-6, 50e-3

_libraries: dict[tuple[Transport, str | None], Library] = {}


def get_library(transport: Transport | str = Transport.USB, path: str | None = None) -> Library:
    """Shared :class:`Library` per transport (the vendor library keeps global state)."""
    key = (Transport(transport), path)
    if key not in _libraries:
        _libraries[key] = Library(Transport(transport), path)
    return _libraries[key]


@dataclass
class DeviceInfo:
    device_id: int
    model: str
    serial: int
    transport: str
    ip_address: str | None = None
    min_frequency_hz: float = 0.0
    max_frequency_hz: float = 0.0
    min_power_dbm: float = 0.0
    max_power_dbm: float = 0.0
    has_pulse: bool = False
    has_chirp: bool = False
    #: BLX models step through frequencies (step + dwell); older LMS models sweep continuously.
    stepped_sweep: bool = False
    library_version: str = ""
    library_path: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PulseSettings:
    on_time_s: float
    period_s: float
    enabled: bool
    external: bool = False

    @property
    def off_time_s(self) -> float:
        return max(self.period_s - self.on_time_s, 0.0)

    @property
    def duty_cycle(self) -> float:
        return self.on_time_s / self.period_s if self.period_s > 0 else 1.0

    @property
    def prf_hz(self) -> float:
        return 1.0 / self.period_s if self.period_s > 0 else 0.0


@dataclass
class SequenceStep:
    frequency_hz: float
    #: None = frequency only (power stays at the current level).
    power_dbm: float | None = None


@dataclass
class Status:
    raw: int
    connected: bool
    opened: bool
    sweeping: bool
    sweep_up: bool
    sweep_repeat: bool
    sweep_bidirectional: bool
    pll_locked: bool
    fast_pulse_option: bool

    @classmethod
    def from_bits(cls, bits: int) -> "Status":
        return cls(bits, bool(bits & b.DEV_CONNECTED), bool(bits & b.DEV_OPENED), bool(bits & b.SWP_ACTIVE),
                   bool(bits & b.SWP_UP), bool(bits & b.SWP_REPEAT), bool(bits & b.SWP_BIDIRECTIONAL),
                   bool(bits & b.PLL_LOCKED), bool(bits & b.FAST_PULSE_OPTION))


def _f10(hz: float) -> int:
    units = int(round(hz / FREQ_UNIT_HZ))
    if not 0 <= units <= 0xFFFEFFFF:
        raise ValueError(f"frequency {hz} Hz out of range")
    return units


def _p4(dbm: float) -> int:
    # Hardware resolution is 0.5 dB: round to it so read-back matches.
    return int(round(round(dbm / POWER_RESOLUTION_DB) * POWER_RESOLUTION_DB / POWER_UNIT_DB))


def _ms(seconds: float, minimum_s: float = 0.0) -> int:
    return max(int(round(max(seconds, minimum_s) * 1000)), int(round(minimum_s * 1000)))


class LMS:
    """One open signal generator. Not thread-safe by itself; calls are serialised per library."""

    def __init__(self, library: Library, device_id: int):
        self.lib = library
        self.id = device_id
        self._open = False
        self.info: DeviceInfo | None = None

    # ---- discovery / opening -----------------------------------------------------------
    @staticmethod
    def list_usb(path: str | None = None) -> list[DeviceInfo]:
        """Connected USB devices (not opened)."""
        lib = get_library(Transport.USB, path)
        return [_basic_info(lib, d) for d in lib.device_ids()]

    @classmethod
    def open_usb(cls, serial: int | None = None, path: str | None = None, test_mode: bool = False) -> "LMS":
        """Open the USB device with ``serial`` (or the first one). ``test_mode`` uses the
        library's simulated devices."""
        lib = get_library(Transport.USB, path)
        lib.set_test_mode(test_mode)
        ids = lib.device_ids()
        for dev in ids:
            if serial is None or lib.call("serial", dev) == int(serial):
                return cls(lib, dev).open()
        found = ", ".join(str(lib.call("serial", d)) for d in ids) or "none"
        raise VaunixError("open", 0x80000000, f"no USB device with serial {serial} (found: {found})")

    @classmethod
    def open_ethernet(cls, ip: str, path: str | None = None, timeout_s: float = 5.0) -> "LMS":
        """Open a BLX over Ethernet by IP address."""
        lib = get_library(Transport.ETHERNET, path)
        before = set(lib.device_ids())
        lib.call("add_device", ip.encode("ascii"))
        deadline = time.monotonic() + timeout_s
        while True:
            ids = lib.device_ids()
            match = [d for d in ids if lib.ip_address(d) == ip] or [d for d in ids if d not in before]
            if match:
                return cls(lib, match[0]).open()
            if time.monotonic() > deadline:
                raise VaunixError("open", 0x80030000, f"no BLX answered at {ip}")
            time.sleep(0.1)

    def open(self) -> "LMS":
        if not self._open:
            self.lib.call("init_device", self.id)
            self._open = True
            self.info = self._read_info()
        return self

    def close(self) -> None:
        if self._open:
            try:
                self.lib.call("close_device", self.id)
            finally:
                self._open = False
                if self.lib.transport == Transport.ETHERNET and self.info and self.info.ip_address:
                    try:
                        self.lib.call("remove_device", self.info.ip_address.encode("ascii"))
                    except VaunixError:
                        pass

    def __enter__(self) -> "LMS":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def is_open(self) -> bool:
        return self._open

    def _read_info(self) -> DeviceInfo:
        info = _basic_info(self.lib, self.id)
        c = self.lib.call
        info.min_frequency_hz = c("min_freq", self.id) * FREQ_UNIT_HZ
        info.max_frequency_hz = c("max_freq", self.id) * FREQ_UNIT_HZ
        info.min_power_dbm = c("min_power", self.id) * POWER_UNIT_DB
        info.max_power_dbm = c("max_power", self.id) * POWER_UNIT_DB
        info.has_pulse = bool(c("has_fast_pulse", self.id))
        info.has_chirp = bool(self.lib.has("has_chirp") and c("has_chirp", self.id))
        info.stepped_sweep = info.model.upper().startswith("BLX")
        return info

    # ---- basic output ------------------------------------------------------------------
    @property
    def frequency_hz(self) -> float:
        return self.lib.call("get_frequency", self.id) * FREQ_UNIT_HZ

    @frequency_hz.setter
    def frequency_hz(self, hz: float) -> None:
        self.lib.call("set_frequency", self.id, _f10(hz))

    @property
    def power_dbm(self) -> float:
        return self.lib.call("get_power", self.id) * POWER_UNIT_DB

    @power_dbm.setter
    def power_dbm(self, dbm: float) -> None:
        self.lib.call("set_power", self.id, _p4(dbm))

    @property
    def rf_on(self) -> bool:
        return bool(self.lib.call("get_rf_on", self.id))

    @rf_on.setter
    def rf_on(self, on: bool) -> None:
        self.lib.call("set_rf_on", self.id, bool(on))

    @property
    def internal_reference(self) -> bool:
        return bool(self.lib.call("get_internal_ref", self.id))

    @internal_reference.setter
    def internal_reference(self, internal: bool) -> None:
        self.lib.call("set_internal_ref", self.id, bool(internal))

    def status(self) -> Status:
        return Status.from_bits(self.lib.call("device_status", self.id))

    def save_settings(self) -> None:
        """Store the current settings as the device's power-up defaults (writes flash)."""
        self.lib.call("save_settings", self.id)

    # ---- pulse modulation ----------------------------------------------------------------
    def set_pulse(self, on_time_s: float, period_s: float, enabled: bool = True,
                  external: bool = False) -> PulseSettings:
        """Internal pulse modulation: RF on for ``on_time_s`` every ``period_s`` (100 ns – 1000 s)."""
        if not (PULSE_MIN_S <= on_time_s <= PULSE_MAX_S and PULSE_MIN_S <= period_s <= PULSE_MAX_S):
            raise ValueError("pulse times must be between 100 ns and 1000 s")
        if on_time_s >= period_s:
            raise ValueError("pulse on time must be shorter than the period")
        self.lib.call("set_fast_pulse", self.id, float(on_time_s), float(period_s), bool(enabled))
        if self.lib.has("set_external_pulse"):
            self.lib.call("set_external_pulse", self.id, bool(external))
        return self.pulse()

    def pulse_off(self) -> None:
        self.lib.call("enable_pulse", self.id, False)

    def pulse(self) -> PulseSettings:
        on = self.lib.call("get_pulse_on_time", self.id)
        off = self.lib.call("get_pulse_off_time", self.id)
        enabled = bool(self.lib.call("get_pulse_mode", self.id))
        internal = bool(self.lib.call("get_internal_pulse", self.id))
        return PulseSettings(on, on + off, enabled, external=not internal)

    # ---- stepped sweep (runs on the instrument) -------------------------------------------
    def configure_sweep(self, start_hz: float, stop_hz: float, step_hz: float, dwell_s: float,
                        idle_s: float = 0.0, repeat: bool = False, bidirectional: bool = False) -> None:
        """Hardware sweep. Direction follows start/stop.

        BLX models step by ``step_hz`` and stay ``dwell_s`` (>= 10 ms) at each step, then idle
        ``idle_s``. Older LMS models sweep continuously; their sweep time is
        ``dwell_s`` x number of steps.
        """
        if step_hz <= 0:
            raise ValueError("step must be positive")
        c, d = self.lib.call, self.id
        c("set_start_freq", d, _f10(start_hz))
        c("set_end_freq", d, _f10(stop_hz))
        if self.info is not None and not self.info.stepped_sweep:
            steps = int(abs(stop_hz - start_hz) // step_hz) + 1
            c("set_sweep_time", d, max(1, _ms(dwell_s * steps)))
        else:
            c("set_freq_step", d, _f10(step_hz))
            c("set_dwell", d, _ms(dwell_s, MIN_DWELL_S))
            c("set_idle", d, _ms(idle_s))
        c("set_sweep_direction", d, stop_hz >= start_hz)
        c("set_sweep_mode", d, bool(repeat))
        c("set_sweep_type", d, bool(bidirectional))

    def start_sweep(self) -> None:
        self.lib.call("start_sweep", self.id, True)

    def stop_sweep(self) -> None:
        self.lib.call("start_sweep", self.id, False)

    # ---- sequence (hardware list, up to 50 steps) ----------------------------------------
    def load_sequence(self, steps: Sequence[SequenceStep] | Iterable[tuple[float, float | None]],
                      dwell_s: float, idle_s: float = 0.0) -> int:
        """Load up to 50 steps (frequency, optional power). Same dwell for every step.
        BLX models only."""
        if self.info is not None and not self.info.stepped_sweep:
            raise VaunixError("load_sequence", 0x80040000, f"{self.info.model} has no sequence mode (BLX only)")
        items = [s if isinstance(s, SequenceStep) else SequenceStep(*s) for s in steps]
        if not 1 <= len(items) <= b.SEQ_MAX_ENTRIES:
            raise ValueError(f"a sequence has 1..{b.SEQ_MAX_ENTRIES} steps (got {len(items)})")
        c, d = self.lib.call, self.id
        for i, s in enumerate(items):
            with_power = s.power_dbm is not None
            c("set_seq_element", d, i, _f10(s.frequency_hz), _p4(s.power_dbm) if with_power else 0, with_power)
        c("set_seq_start", d, 0)
        c("set_seq_count", d, len(items))
        c("set_seq_dwell", d, _ms(dwell_s, MIN_DWELL_S))
        c("set_seq_idle", d, _ms(idle_s))
        return len(items)

    def start_sequence(self, repeat: bool = False) -> None:
        self.lib.call("start_sequence", self.id, b.REPEAT_SEQUENCE if repeat else b.START_SEQUENCE)

    def stop_sequence(self) -> None:
        self.lib.call("start_sequence", self.id, b.STOP_SEQUENCE)

    def pause_sequence(self, pause: bool = True) -> None:
        self.lib.call("start_sequence", self.id, b.PAUSE_SEQUENCE if pause else b.RESUME_SEQUENCE)

    # ---- chirp (models with the chirp option) ---------------------------------------------
    def configure_chirp(self, length_s: float, repeat_s: float, enabled: bool = True) -> None:
        if not (self.info and self.info.has_chirp):
            raise VaunixError("chirp", 0x80040000, "this device has no chirp mode")
        if not CHIRP_MIN_S <= length_s <= CHIRP_MAX_S:
            raise ValueError("chirp length must be 1 µs .. 50 ms")
        self.lib.call("set_chirp_length", self.id, float(length_s))
        self.lib.call("set_chirp_repeat", self.id, float(max(repeat_s, 10e-6)))
        self.lib.call("set_chirp_mode", self.id, bool(enabled))


def _basic_info(lib: Library, dev: int) -> DeviceInfo:
    return DeviceInfo(dev, lib.model_name(dev), lib.call("serial", dev), lib.transport.value,
                      lib.ip_address(dev), library_version=lib.version(), library_path=lib.path)
