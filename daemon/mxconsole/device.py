"""Finding and talking to the two halves of the console.

Discovery is by the ids in the kernel's own ``uevent`` files rather than by
guessing ``/dev/hidrawN`` numbers, so a replug or a second Logitech device
cannot move the console out from under us.

* The **keypad** is opened on its hidraw node for both directions: reads carry
  the button reports, writes upload the LCD images.
* The **dialpad** is an evdev device, read through the same ``/dev/input``
  nodes ``evtest`` uses.
"""

from __future__ import annotations

import dataclasses
import glob
import logging
import os
import struct
from typing import Iterator, List, Optional

from . import protocol

log = logging.getLogger("mxconsole.device")

__all__ = ["KeypadNode", "DialpadNode", "find_keypad", "find_dialpad", "input_event"]

_SYSFS_HIDRAW = "/sys/class/hidraw"
_SYSFS_INPUT = "/sys/class/input"

# struct input_event on 64-bit Linux: two longs (time), then u16 type, u16
# code, s32 value.
_INPUT_EVENT_FORMAT = "llHHi"
_INPUT_EVENT_SIZE = struct.calcsize(_INPUT_EVENT_FORMAT)
EV_KEY = 0x01
EV_REL = 0x02
REL_HWHEEL = 0x06
REL_HWHEEL_HI_RES = 0x0B
REL_DIAL = 0x07
REL_MISC = 0x09


def _read_uevent(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if "=" in line:
                    key, _, value = line.partition("=")
                    values[key.strip()] = value.strip()
    except OSError:
        pass
    return values


def _hid_id_matches(hid_id: str, vendor: int, product: int) -> bool:
    """``HID_ID`` is ``BUS:VENDOR:PRODUCT`` in hex, so compare numerically to
    tolerate kernel formatting differences."""
    parts = hid_id.split(":")
    if len(parts) != 3:
        return False
    try:
        return int(parts[1], 16) == vendor and int(parts[2], 16) == product
    except ValueError:
        return False


@dataclasses.dataclass(frozen=True)
class KeypadNode:
    """A discovered keypad (the nine LCD keys)."""

    path: str
    name: str
    serial: str = ""


@dataclasses.dataclass(frozen=True)
class DialpadNode:
    """A discovered dialpad (the dial)."""

    path: str
    name: str
    serial: str = ""


def find_keypad(vendor: int = protocol.KEYPAD_VID, product: int = protocol.KEYPAD_PID) -> Optional[KeypadNode]:
    """Locate the keypad's hidraw node, or None when it is unplugged."""
    for sys_path in sorted(glob.glob(os.path.join(_SYSFS_HIDRAW, "hidraw*"))):
        uevent = _read_uevent(os.path.join(sys_path, "device", "uevent"))
        if not _hid_id_matches(uevent.get("HID_ID", ""), vendor, product):
            continue
        # Only the vendor collection carries the button reports and the LCD
        # channel; skip any secondary interface on the same device.
        if "HID_NAME" not in uevent:
            continue
        node = os.path.join("/dev", os.path.basename(sys_path))
        log.debug("keypad at %s (%s)", node, uevent.get("HID_NAME", "?"))
        return KeypadNode(
            path=node,
            name=uevent.get("HID_NAME", "MX Creative Keypad"),
            serial=uevent.get("HID_UNIQ", ""),
        )
    return None


def _input_ids(sys_path: str) -> tuple[Optional[int], Optional[int]]:
    """Vendor/product for an input device, read from its USB ancestor."""
    current = os.path.join(sys_path, "device")
    for _ in range(6):  # walk up until the USB device node, bounded
        ids = _read_uevent(os.path.join(current, "uevent"))
        if "PRODUCT" in ids:
            try:
                _, vendor, product = ids["PRODUCT"].split("/")
                return int(vendor, 16), int(product, 16)
            except (ValueError, IndexError):
                return None, None
        parent = os.path.dirname(os.path.realpath(current))
        if parent == current or parent == "/":
            break
        current = parent
    return None, None


def find_dialpad(vendor: int = protocol.DIALPAD_VID, product: int = protocol.DIALPAD_PID) -> Optional[DialpadNode]:
    """Locate the dialpad's event node, or None when it is unplugged."""
    for sys_path in sorted(glob.glob(os.path.join(_SYSFS_INPUT, "event*"))):
        node_vendor, node_product = _input_ids(sys_path)
        if node_vendor != vendor or node_product != product:
            continue
        uevent = _read_uevent(os.path.join(sys_path, "device", "uevent"))
        name = uevent.get("NAME", "MX Creative Dialpad")
        node = os.path.join("/dev/input", os.path.basename(sys_path))
        log.debug("dialpad at %s (%s)", node, name)
        return DialpadNode(path=node, name=name, serial=uevent.get("UNIQ", ""))
    return None


@dataclasses.dataclass(frozen=True)
class Rotation:
    """One dial movement, in coarse steps and in high-resolution units."""

    steps: int
    hi_res: int
    clockwise: bool


@dataclasses.dataclass(frozen=True)
class RawKey:
    """A raw evdev key from the dialpad's own buttons."""

    code: int
    pressed: bool


def input_event(data: bytes):
    """Unpack one ``struct input_event``; None when ``data`` is short."""
    if len(data) < _INPUT_EVENT_SIZE:
        return None
    return struct.unpack(_INPUT_EVENT_FORMAT, data[:_INPUT_EVENT_SIZE])


def iter_events(buffer: bytes) -> Iterator[tuple[int, int, int]]:
    """Yield ``(type, code, value)`` triples from a raw read buffer."""
    for offset in range(0, len(buffer) - _INPUT_EVENT_SIZE + 1, _INPUT_EVENT_SIZE):
        _, _, ev_type, code, value = struct.unpack(
            _INPUT_EVENT_FORMAT, buffer[offset : offset + _INPUT_EVENT_SIZE]
        )
        yield ev_type, code, value
