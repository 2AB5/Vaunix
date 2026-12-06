"""Small command line tool:  python -m vaunix list | info | set ...

    python -m vaunix list
    python -m vaunix info --serial 12345
    python -m vaunix set --serial 12345 --freq 10e9 --power -10 --rf on
    python -m vaunix set --ip 192.168.100.10 --pulse 10e-6 100e-6 --rf on
    python -m vaunix list --test        # the library's simulated devices
"""

from __future__ import annotations

import argparse
import json
import sys

from . import LMS, VaunixError, __version__
from ._binding import LibraryNotFound


def _open(args) -> LMS:
    if args.ip:
        return LMS.open_ethernet(args.ip, path=args.lib)
    return LMS.open_usb(args.serial, path=args.lib, test_mode=args.test)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="vaunix", description=f"Vaunix BLX / LMS control {__version__}")
    p.add_argument("--lib", help="path to the vendor library")
    p.add_argument("--test", action="store_true", help="use the library's simulated devices")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("info", "set"):
        s = sub.add_parser(name)
        s.add_argument("--serial", type=int)
        s.add_argument("--ip")
        if name == "set":
            s.add_argument("--freq", type=float, help="Hz")
            s.add_argument("--power", type=float, help="dBm")
            s.add_argument("--rf", choices=["on", "off"])
            s.add_argument("--pulse", nargs=2, type=float, metavar=("ON_S", "PERIOD_S"))
            s.add_argument("--no-pulse", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.cmd == "list":
            from . import get_library
            from ._binding import Transport
            lib = get_library(Transport.USB, args.lib)
            lib.set_test_mode(args.test)
            devices = LMS.list_usb(args.lib)
            if not devices:
                print("No USB devices found. For Ethernet BLX units use --ip with info/set.")
            for d in devices:
                print(f"{d.model:12} serial {d.serial}")
            return 0
        with _open(args) as sg:
            if args.cmd == "set":
                if args.freq is not None:
                    sg.frequency_hz = args.freq
                if args.power is not None:
                    sg.power_dbm = args.power
                if args.pulse:
                    sg.set_pulse(args.pulse[0], args.pulse[1], True)
                if args.no_pulse:
                    sg.pulse_off()
                if args.rf:
                    sg.rf_on = args.rf == "on"
            state = {"info": sg.info.to_dict(), "frequency_hz": sg.frequency_hz, "power_dbm": sg.power_dbm,
                     "rf_on": sg.rf_on, "pulse": vars(sg.pulse()), "status": vars(sg.status())}
            print(json.dumps(state, indent=2))
        return 0
    except (VaunixError, LibraryNotFound, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
