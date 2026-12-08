"""Stepped sweep 9-10 GHz in 100 MHz steps, 50 ms per step, run by the instrument (BLX).

    python examples/stepped_sweep.py
"""
import time

from vaunix import BLX

with BLX.open_usb() as sg:
    sg.power_dbm = -10
    sg.configure_sweep(start_hz=9e9, stop_hz=10e9, step_hz=100e6, dwell_s=0.05, repeat=True)
    sg.rf_on = True
    sg.start_sweep()
    print("Sweeping 9-10 GHz, Ctrl+C to stop")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        sg.stop_sweep()
        sg.rf_on = False
