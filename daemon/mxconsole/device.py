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

# Relative axes, by their real numbers. Getting these wrong is silent: the
# daemon simply never sees the axis it misnamed. REL_HWHEEL_HI_RES is 0x0C, not
# 0x0B (that one is REL_WHEEL_HI_RES) — the dial's fine movement arrives on
# 0x0C, so mislabeling it drops exactly the continuous part of a turn.
REL_HWHEEL = 0x06
REL_DIAL = 0x07
REL_WHEEL = 0x08
REL_MISC = 0x09
REL_WHEEL_HI_RES = 0x0B
REL_HWHEEL_HI_RES = 0x0C

# The dial and the small roller are separate controls on the same device;
# keeping their axes apart lets a profile bind each one differently.
DIAL_AXES = (REL_HWHEEL, REL_HWHEEL_HI_RES)
WHEEL_AXES = (REL_WHEEL, REL_WHEEL_HI_RES)
# Only the two hi-res axes: a real unit advertises no REL_MISC, and listing it
# here would silently route a stray REL_MISC event to the dial.
HI_RES_AXES = (REL_HWHEEL_HI_RES, REL_WHEEL_HI_RES)

# One step of either control arrives as 120 hi-res units. Measured on hardware:
# the dial is a smooth encoder emitting ~1 step per degree (~400 a turn) while
# the roller is detented (~24 clicks a turn), which is why the two need
# different per-profile step counts.
UNITS_PER_STEP = 120

# The dialpad's four buttons, from the upstream driver's DialpadButton enum.
# They are mouse side buttons underneath: 275 BTN_SIDE, 276 BTN_EXTRA,
# 277 BTN_FORWARD, 278 BTN_BACK.
DIALPAD_BUTTON_NAMES = {
    275: "top_left",
    276: "top_right",
    277: "bottom_left",
    278: "bottom_right",
}


def dialpad_button_name(code: int) -> Optional[str]:
    """Friendly name for a dialpad button code, or None if unmapped."""
    return DIALPAD_BUTTON_NAMES.get(code)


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


def _input_name(sys_path: str) -> str:
    """The input device's own name, straight from sysfs."""
    try:
        with open(os.path.join(sys_path, "device", "name"), "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


# Substrings that identify the dialpad by name. This is the only route over
# Bluetooth: a paired device has no USB ancestor to read ids from, so matching
# on vendor/product alone can never find the dialpad the way Logitech ships it.
_DIALPAD_NAME_HINTS = ("mx creative dialpad", "mx dialpad", "creative dialpad")


def find_dialpad(
    vendor: int = protocol.DIALPAD_VID,
    product: int = protocol.DIALPAD_PID,
    *,
    name_hints: tuple[str, ...] = _DIALPAD_NAME_HINTS,
) -> Optional[DialpadNode]:
    """Locate the dialpad's event node, or None when it is not connected.

    Tries the name first, then the USB ids, because the dialpad is a wireless
    device (Bluetooth LE or a Logi Bolt receiver) and the name survives both
    transports while the ids only exist on the USB path.
    """
    for sys_path in sorted(glob.glob(os.path.join(_SYSFS_INPUT, "event*"))):
        name = _input_name(sys_path)
        lowered = name.lower()
        by_name = any(hint in lowered for hint in name_hints)

        by_id = False
        if not by_name:
            node_vendor, node_product = _input_ids(sys_path)
            by_id = node_vendor == vendor and node_product == product

        if not (by_name or by_id):
            continue

        uevent = _read_uevent(os.path.join(sys_path, "device", "uevent"))
        node = os.path.join("/dev/input", os.path.basename(sys_path))
        log.debug(
            "dialpad at %s (%s, matched by %s)", node, name, "name" if by_name else "usb id"
        )
        return DialpadNode(path=node, name=name or "MX Creative Dialpad",
                           serial=uevent.get("UNIQ", ""))
    return None


@dataclasses.dataclass(frozen=True)
class InputInfo:
    """One input device, for the `mxcc inputs` diagnostic."""

    path: str
    name: str
    bustype: Optional[int]
    vendor: Optional[int]
    product: Optional[int]

    @property
    def transport(self) -> str:
        # busytype comes from the kernel's input ids: 3 is USB, 5 Bluetooth.
        return {1: "bus", 3: "usb", 5: "bluetooth", 0x18: "i8042"}.get(
            self.bustype or 0, f"bus {self.bustype}"
        )


def list_inputs() -> list[InputInfo]:
    """Every input device with its ids, so the dialpad can be identified.

    Used by `mxcc inputs`: after pairing the dialpad over Bluetooth, this is
    how you find out which node it landed on and what the kernel calls it.
    """
    def by_event_number(path: str) -> int:
        try:
            return int(path.rsplit("event", 1)[1])
        except (IndexError, ValueError):
            return 0

    found: list[InputInfo] = []
    for sys_path in sorted(glob.glob(os.path.join(_SYSFS_INPUT, "event*")),
                           key=by_event_number):
        # Ids live in separate sysfs files (bustype, vendor, product), not in a
        # uevent blob — and they are hex without a 0x prefix.
        found.append(
            InputInfo(
                path=os.path.join("/dev/input", os.path.basename(sys_path)),
                name=_input_name(sys_path),
                bustype=_read_id(sys_path, "bustype"),
                vendor=_read_id(sys_path, "vendor"),
                product=_read_id(sys_path, "product"),
            )
        )
    return found


def _read_id(sys_path: str, field: str) -> Optional[int]:
    """One hex id field from an input device, or None when absent."""
    try:
        with open(os.path.join(sys_path, "device", "id", field), encoding="utf-8") as handle:
            return int(handle.read().strip(), 16)
    except (OSError, ValueError):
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
