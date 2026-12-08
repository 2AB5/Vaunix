"""CW output, then 10 % duty-cycle pulse modulation, on the first USB unit.

    python examples/cw_pulse.py            # real hardware
    python examples/cw_pulse.py --test     # the library's simulated devices
"""
import sys
import time

from vaunix import BLX

with BLX.open_usb(test_mode="--test" in sys.argv) as sg:
    print(f"{sg.info.model} #{sg.info.serial}: "
          f"{sg.info.min_frequency_hz / 1e9:.3f}-{sg.info.max_frequency_hz / 1e9:.3f} GHz")

    sg.frequency_hz = 2.4e9
    sg.power_dbm = -20
    sg.rf_on = True
    print(f"CW {sg.frequency_hz / 1e9:.3f} GHz, {sg.power_dbm:.1f} dBm")
    time.sleep(2)

    p = sg.set_pulse(on_time_s=10e-6, period_s=100e-6)
    print(f"Pulse {p.on_time_s * 1e6:.1f} us / {p.period_s * 1e6:.1f} us, "
          f"duty {p.duty_cycle * 100:.1f} %, PRF {p.prf_hz / 1e3:.1f} kHz")
    time.sleep(2)

    sg.pulse_off()
    sg.rf_on = False
