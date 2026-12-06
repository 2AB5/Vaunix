"""Python control of Vaunix Lab Brick BLX / LMS signal generators (USB and Ethernet,
Windows and Linux incl. Raspberry Pi), using the vendor's libraries through ctypes.

No dependencies beyond the Python standard library and the Vaunix SDK library.
"""

from ._binding import (
    LIB_DIR_ENV, Library, LibraryNotFound, Transport, VaunixError, find_library, library_names,
)
from .device import (
    LMS, DeviceInfo, PulseSettings, SequenceStep, Status, get_library,
)

#: Same class: BLX models use Vaunix's LMS programming interface.
BLX = LMS

__version__ = "0.1.0"

__all__ = [
    "LIB_DIR_ENV", "Library", "LibraryNotFound", "Transport", "VaunixError", "find_library", "library_names",
    "BLX", "LMS", "DeviceInfo", "PulseSettings", "SequenceStep", "Status", "get_library", "__version__",
]
