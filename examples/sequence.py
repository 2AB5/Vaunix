"""Frequency / power list played by the instrument (BLX only, up to 50 steps).

    python examples/sequence.py                    # USB
    python examples/sequence.py 192.168.100.10     # Ethernet
"""
import sys
import time

from vaunix import BLX, SequenceStep

steps = [
    SequenceStep(9.0e9, -10.0),
    SequenceStep(9.5e9),            # power unchanged
    SequenceStep(10.0e9, -5.0),
    SequenceStep(10.5e9, -15.0),
]

sg = BLX.open_ethernet(sys.argv[1]) if len(sys.argv) > 1 else BLX.open_usb()
with sg:
    n = sg.load_sequence(steps, dwell_s=0.1)
    sg.rf_on = True
    sg.start_sequence(repeat=True)
    print(f"Playing {n} steps, 100 ms each, for 5 s")
    time.sleep(5)
    sg.stop_sequence()
    sg.rf_on = False
