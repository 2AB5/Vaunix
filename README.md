# vaunix

Python wrapper for Vaunix Lab Brick BLX and LMS signal generators (e.g. BLX-403-20).
USB and Ethernet, Windows and Linux (x86-64, Raspberry Pi). Calls the Vaunix SDK
libraries through `ctypes`; no other dependencies.

## Install

```
pip install git+https://github.com/2AB5/Vaunix
```

Requires Python 3.10+ and the Vaunix library for your platform (not included, see below).

## Usage

```python
from vaunix import BLX

with BLX.open_usb() as sg:                       # first unit, or open_usb(serial=12345)
    print(sg.info.model, sg.info.serial)
    sg.frequency_hz = 10e9
    sg.power_dbm = -10                           # 0.5 dB steps
    sg.set_pulse(on_time_s=10e-6, period_s=100e-6)
    sg.rf_on = True

with BLX.open_ethernet("192.168.100.10") as sg:
    sg.load_sequence([(9e9, -10), (9.5e9, None), (10e9, -5)], dwell_s=0.05)
    sg.start_sequence(repeat=True)               # instrument-timed, up to 50 steps
```

Units are Hz, dBm and seconds. Vendor status codes raise `VaunixError`
(`.transient` is set for I/O errors). Calls are serialised per library.

`BLX` and `LMS` are the same class: Vaunix uses its LMS programming interface for the whole
family. BLX-only features (stepped sweep, sequences) raise `VaunixError` on LMS models,
which sweep continuously instead. Ethernet control is BLX only.

| Area | API |
|---|---|
| Output | `frequency_hz`, `power_dbm`, `rf_on`, `internal_reference` |
| Pulse | `set_pulse(on_time_s, period_s)`, `pulse_off()`, `pulse()` |
| Sweep | `configure_sweep(start_hz, stop_hz, step_hz, dwell_s)`, `start_sweep()`, `stop_sweep()` |
| Sequence (BLX) | `load_sequence(steps, dwell_s)`, `start_sequence()`, `pause_sequence()`, `stop_sequence()` |
| Device | `list_usb()`, `info`, `status()`, `save_settings()` |

## Examples

| Script | Shows |
|---|---|
| `examples/cw_pulse.py` | CW output, then 10 % duty-cycle pulse modulation (`--test` for simulated devices) |
| `examples/stepped_sweep.py` | Instrument-timed stepped sweep, 9-10 GHz |
| `examples/sequence.py` | 50-step frequency / power list, USB or Ethernet (BLX) |

## Command line

```
vaunix list
vaunix info --serial 12345
vaunix set --serial 12345 --freq 10e9 --power -10 --rf on
vaunix set --ip 192.168.100.10 --pulse 10e-6 100e-6 --rf on
```

`--test` uses the library's simulated devices. `--lib PATH` selects a library file.

## Vendor libraries

| OS | USB | Ethernet |
|---|---|---|
| Windows | `vnx_fmsynth64.dll` | `VNX_Eth_BLX64.dll` |
| Linux | `liblmshid.so` | `libblxsock.so` |

Windows: copy the x64 DLLs from the SDK (`USB\x64\Release`, `Ethernet\x64\Release`) next to
your script or into a folder named by `VAUNIX_LIB_DIR`.

Linux: build from the SDK source (needs `build-essential libusb-1.0-0-dev`):

```
scripts/build_vaunix.sh path/to/BLX_SDK.zip            # -> ~/.local/lib/vaunix
scripts/build_vaunix.sh --system path/to/BLX_SDK.zip   # -> /usr/local/lib
sudo cp scripts/99-vaunix.rules /etc/udev/rules.d/     # USB access without root
```

Search order: `path=` argument, `VAUNIX_LIB_DIR`, `~/.local/lib/vaunix`, `/usr/local/lib`,
`/usr/lib`, then the OS loader path.

## Notes

- The USB `...Ex` frequency functions (unsigned 10 Hz units) are used, so frequencies above
  21.47 GHz work. On Windows, power is read with `GetAbsPowerLevel` (`GetPowerLevel` is
  relative to maximum).
- Each operation is checked against the export tables of all four vendor libraries
  (`tests/data`), so function-name differences between them are handled.
- Minimum dwell for sweeps and sequences is 10 ms.

## Tests

```
pip install -e ".[dev]"
pytest
```

Set `VAUNIX_TEST_LIB` to a built library to also run tests against its simulated devices.

## License

MIT, for this wrapper only. The Vaunix SDK and libraries are subject to Vaunix's terms
and are not distributed here.
