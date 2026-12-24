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
import fcntl
import glob
import logging
import os
import struct
from typing import Iterator, List, Optional

from . import protocol

log = logging.getLogger("mxconsole.device")

__all__ = [
    "KeypadNode",
    "DialpadNode",
    "VirtualWheel",
    "VirtualKeyboard",
    "find_keypad",
    "find_dialpad",
    "read_dialpad_battery",
    "grab_input",
    "EVIOCGRAB",
    "input_event",
]

# _IOW('E', 0x90, int) from <linux/input.h>: grab or release exclusive access
# to an evdev node so dial turns and side buttons do not also reach the
# compositor as raw horizontal scroll / browser back-forward events.
EVIOCGRAB = 0x40044590


def read_dialpad_battery(serial: str = "") -> Optional[int]:
    """Read the wireless MX Dialpad battery percentage (0..100), or None."""
    import re
    import shutil
    import subprocess

    # 1. Fast sysfs check (/sys/class/power_supply/hid-*/capacity)
    norm_serial = serial.strip().strip('"').lower().replace(":", "")
    for ps_dir in sorted(glob.glob("/sys/class/power_supply/*")):
        base = os.path.basename(ps_dir).lower()
        model_file = os.path.join(ps_dir, "model_name")
        model = ""
        try:
            with open(model_file, "r", encoding="utf-8", errors="replace") as h:
                model = h.read().strip().lower()
        except OSError:
            pass
        matched = any(h in model for h in _DIALPAD_NAME_HINTS) or (
            norm_serial and norm_serial in base.replace(":", "").replace("-", "")
        )
        if not matched:
            continue
        try:
            with open(os.path.join(ps_dir, "capacity"), "r", encoding="utf-8") as h:
                val = int(h.read().strip())
                return max(0, min(100, val))
        except (OSError, ValueError):
            pass

    # 2. BlueZ Battery1 via bluetoothctl info <MAC>
    mac_match = re.search(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", serial or "")
    btctl = shutil.which("bluetoothctl")
    if btctl and mac_match:
        try:
            res = subprocess.run(
                [btctl, "info", mac_match.group(1).upper()],
                capture_output=True, text=True, timeout=1.5, check=False,
            )
            m = re.search(r"Battery Percentage:\s*0x[0-9a-fA-F]+\s*\((\d+)\)", res.stdout or "")
            if m:
                return max(0, min(100, int(m.group(1))))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return None


def grab_input(fd: int, grab: bool = True) -> bool:
    """Request exclusive access on an evdev fd via EVIOCGRAB.

    Returns False silently when ``fd`` is not an evdev device (e.g. a pipe in
    tests) or when the kernel refuses the grab.
    """
    try:
        fcntl.ioctl(fd, EVIOCGRAB, 1 if grab else 0)
        return True
    except OSError as exc:
        log.debug("EVIOCGRAB(%s) skipped on fd %d: %s", grab, fd, exc)
        return False

_SYSFS_HIDRAW = "/sys/class/hidraw"
_SYSFS_INPUT = "/sys/class/input"

# struct input_event on 64-bit Linux: two longs (time), then u16 type, u16
# code, s32 value.
_INPUT_EVENT_FORMAT = "llHHi"
_INPUT_EVENT_SIZE = struct.calcsize(_INPUT_EVENT_FORMAT)

EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02

SYN_REPORT = 0x00
BTN_LEFT = 0x110
REL_X = 0x00
REL_Y = 0x01

# uinput ioctls from <linux/uinput.h> (x86_64/generic Linux _IO/_IOW encoding)
_UI_DEV_CREATE = 0x5501
_UI_DEV_DESTROY = 0x5502
_UI_DEV_SETUP = 0x405C5503   # _IOW('U', 3, struct uinput_setup [92 bytes])
_UI_SET_EVBIT = 0x40045564   # _IOW('U', 100, int)
_UI_SET_KEYBIT = 0x40045565  # _IOW('U', 101, int)
_UI_SET_RELBIT = 0x40045566  # _IOW('U', 102, int)
_BUS_VIRTUAL = 0x06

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


class VirtualWheel:
    """Pure-Python /dev/uinput virtual mouse for smooth vertical/horizontal scroll.

    Lazily opened on first scroll event so tests and sessions without /dev/uinput
    never fail at startup. Advertises BTN_LEFT + REL_X/REL_Y alongside the wheel
    axes so libinput/Hyprland classifies it as a pointer device.

    The device name deliberately avoids "MX Dialpad" so ``find_dialpad()`` can
    never match our own virtual emitter.
    """

    def __init__(self, *, dry_run: bool = False) -> None:
        self._dry_run = dry_run
        self._fd: Optional[int] = None
        self._failed = False
        self._accum_v = 0
        self._accum_h = 0

    @property
    def available(self) -> bool:
        if self._dry_run:
            return True
        if self._fd is not None:
            return True
        if self._failed:
            return False
        return os.access("/dev/uinput", os.W_OK)

    def open(self) -> bool:
        """Pre-create the virtual wheel so Hyprland registers it before the first turn."""
        return self._ensure_open()

    def _ensure_open(self) -> bool:
        if self._dry_run:
            return True
        if self._fd is not None:
            return True
        if self._failed:
            return False
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            log.warning("cannot open /dev/uinput for virtual scroll: %s", exc)
            self._failed = True
            return False
        try:
            fcntl.ioctl(fd, _UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(fd, _UI_SET_EVBIT, EV_REL)
            fcntl.ioctl(fd, _UI_SET_KEYBIT, BTN_LEFT)
            for axis in (
                REL_X,
                REL_Y,
                REL_WHEEL,
                REL_WHEEL_HI_RES,
                REL_HWHEEL,
                REL_HWHEEL_HI_RES,
            ):
                fcntl.ioctl(fd, _UI_SET_RELBIT, axis)
            # struct uinput_setup: input_id (4 x u16) + char name[80] + u32 ff_effects_max
            setup = struct.pack(
                "HHHH80sI",
                _BUS_VIRTUAL,
                0x046D,
                0xC355,
                1,
                b"MX Console Virtual Wheel",
                0,
            )
            fcntl.ioctl(fd, _UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, _UI_DEV_CREATE)
            self._fd = fd
            log.info("virtual scroll wheel ready on /dev/uinput")
            return True
        except OSError as exc:
            log.warning("failed to initialize /dev/uinput virtual wheel: %s", exc)
            try:
                os.close(fd)
            except OSError:
                pass
            self._failed = True
            return False

    def scroll(self, vertical_hi: int = 0, horizontal_hi: int = 0) -> bool:
        """Emit hi-res wheel scroll events (120 units = 1 standard wheel notch).

        Positive ``vertical_hi`` scrolls up; negative scrolls down.
        Positive ``horizontal_hi`` scrolls right; negative scrolls left.
        Coarse ``REL_WHEEL`` / ``REL_HWHEEL`` clicks are emitted once every 120
        accumulated units so both Wayland hi-res and legacy apps scroll cleanly.
        """
        if not vertical_hi and not horizontal_hi:
            return False
        if self._dry_run:
            log.debug("[dry-run] virtual scroll v=%d h=%d", vertical_hi, horizontal_hi)
            return True
        if not self._ensure_open() or self._fd is None:
            return False

        events: List[tuple[int, int, int]] = []
        if vertical_hi:
            events.append((EV_REL, REL_WHEEL_HI_RES, vertical_hi))
            self._accum_v += vertical_hi
            while abs(self._accum_v) >= UNITS_PER_STEP:
                step = 1 if self._accum_v > 0 else -1
                self._accum_v -= step * UNITS_PER_STEP
                events.append((EV_REL, REL_WHEEL, step))
        if horizontal_hi:
            events.append((EV_REL, REL_HWHEEL_HI_RES, horizontal_hi))
            self._accum_h += horizontal_hi
            while abs(self._accum_h) >= UNITS_PER_STEP:
                step = 1 if self._accum_h > 0 else -1
                self._accum_h -= step * UNITS_PER_STEP
                events.append((EV_REL, REL_HWHEEL, step))

        events.append((EV_SYN, SYN_REPORT, 0))
        payload = b"".join(
            struct.pack(_INPUT_EVENT_FORMAT, 0, 0, ev_type, code, value)
            for ev_type, code, value in events
        )
        try:
            os.write(self._fd, payload)
            return True
        except OSError as exc:
            log.warning("virtual scroll write failed: %s", exc)
            self.close()
            return False

    def close(self) -> None:
        if self._fd is not None:
            try:
                fcntl.ioctl(self._fd, _UI_DEV_DESTROY)
            except OSError:
                pass
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


# Real Linux evdev keycodes from <linux/input-event-codes.h>.
# Sending chords via /dev/uinput with real hardware keycodes avoids wtype's
# minimal-keymap bug where every synthetic key lands on keycode 1 (KEY_ESC)
# and makes WebKitGTK/Tauri apps like RapidRAW see Escape on every key press.
_MOD_KEYCODES = {
    "ctrl": 29,    # KEY_LEFTCTRL
    "shift": 42,   # KEY_LEFTSHIFT
    "alt": 56,     # KEY_LEFTALT
    "logo": 125,   # KEY_LEFTMETA
    "altgr": 100,  # KEY_RIGHTALT
}

_BASE_KEYCODES = {
    "Escape": 1,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6,
    "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "BackSpace": 14,
    "Tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20,
    "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "Return": 28,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34,
    "h": 35, "j": 36, "k": 37, "l": 38,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48,
    "n": 49, "m": 50,
    "comma": 51,
    "period": 52,
    "space": 57,
    "F1": 59, "F2": 60, "F3": 61, "F4": 62, "F5": 63,
    "F6": 64, "F7": 65, "F8": 66, "F9": 67, "F10": 68,
    "KP_Subtract": 74,
    "minus": 74,     # KEY_KPMINUS: produces '-' on every XKB layout
    "KP_Add": 78,
    "plus": 78,      # KEY_KPPLUS: produces '+' on every XKB layout
    "F11": 87, "F12": 88,
    "Home": 102,
    "Up": 103,
    "Prior": 104,
    "Left": 105,
    "Right": 106,
    "End": 107,
    "Down": 108,
    "Next": 109,
    "Insert": 110,
    "Delete": 111,
}

# Symbol keys whose evdev position depends on the active XKB layout.
_LAYOUT_SYMBOLS = {
    "es": {
        "equal": (["shift"], 11),          # Shift+0 -> '='
        "bracketleft": (["altgr"], 26),    # AltGr+` -> '['
        "bracketright": (["altgr"], 27),   # AltGr++ -> ']'
        "slash": (["shift"], 8),           # Shift+7 -> '/'
        "backslash": (["altgr"], 41),      # AltGr+º -> '\'
        "less": ([], 86),                  # KEY_102ND -> '<'
        "greater": (["shift"], 86),        # Shift+KEY_102ND -> '>'
        "semicolon": (["shift"], 51),      # Shift+, -> ';'
        "colon": (["shift"], 52),          # Shift+. -> ':'
        "underscore": (["shift"], 53),     # Shift+- -> '_'
        "asterisk": (["shift"], 27),       # Shift++ -> '*'
        "numbersign": (["altgr"], 4),      # AltGr+3 -> '#'
        "apostrophe": ([], 12),            # KEY_MINUS -> "'"
        "grave": ([], 26),
    },
    "us": {
        "equal": ([], 13),                 # KEY_EQUAL
        "bracketleft": ([], 26),           # KEY_LEFTBRACE
        "bracketright": ([], 27),          # KEY_RIGHTBRACE
        "slash": ([], 53),                 # KEY_SLASH
        "backslash": ([], 43),             # KEY_BACKSLASH
        "less": (["shift"], 51),           # Shift+,
        "greater": (["shift"], 52),        # Shift+.
        "semicolon": ([], 39),             # KEY_SEMICOLON
        "colon": (["shift"], 39),          # Shift+;
        "underscore": (["shift"], 12),     # Shift+-
        "asterisk": (["shift"], 9),        # Shift+8
        "numbersign": (["shift"], 4),      # Shift+3 -> '#'
        "apostrophe": ([], 40),            # KEY_APOSTROPHE
        "grave": ([], 41),                 # KEY_GRAVE
    },
}


def detect_keyboard_layout() -> str:
    """Detect whether Hyprland's active keyboard layout is Spanish or US."""
    import json
    import shutil
    import subprocess

    hyprctl = shutil.which("hyprctl")
    if hyprctl:
        try:
            res = subprocess.run(
                [hyprctl, "devices", "-j"],
                capture_output=True, text=True, timeout=1.5, check=False,
            )
            data = json.loads(res.stdout or "{}")
            for kb in data.get("keyboards", []):
                if not isinstance(kb, dict):
                    continue
                layout = str(kb.get("layout") or "").lower()
                keymap = str(kb.get("active_keymap") or "").lower()
                if "spanish" in keymap or layout.startswith("es"):
                    return "es"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return "us"


class VirtualKeyboard:
    """Pure-Python /dev/uinput virtual keyboard emitting real evdev keycodes.

    Unlike ``wtype`` (which creates a transient 1-key keymap placing every key
    on evdev keycode 1 = KEY_ESC, causing WebKitGTK/Tauri apps like RapidRAW
    to interpret every shortcut as Escape), this emits standard Linux keycodes
    through Hyprland's active XKB keymap.
    """

    def __init__(self, *, dry_run: bool = False, layout: Optional[str] = None) -> None:
        self._dry_run = dry_run
        self._layout = layout
        self._fd: Optional[int] = None
        self._failed = False

    @property
    def layout(self) -> str:
        if self._layout is None:
            self._layout = "us" if self._dry_run else detect_keyboard_layout()
        return self._layout

    @property
    def available(self) -> bool:
        if self._dry_run:
            return True
        if self._fd is not None:
            return True
        if self._failed:
            return False
        return os.access("/dev/uinput", os.W_OK)

    def resolve_chord(self, mods: List[str], key: str) -> Optional[tuple[List[int], int]]:
        """Translate ``(mods, key)`` from ``parse_chord`` into evdev keycodes."""
        extra_mods: List[str] = []
        code: Optional[int] = None

        if key in _BASE_KEYCODES:
            code = _BASE_KEYCODES[key]
        elif len(key) == 1 and "A" <= key <= "Z" and key.lower() in _BASE_KEYCODES:
            code = _BASE_KEYCODES[key.lower()]
            extra_mods.append("shift")
        else:
            table = _LAYOUT_SYMBOLS.get(self.layout, _LAYOUT_SYMBOLS["us"])
            if key in table:
                extra_mods, code = table[key]

        if code is None:
            return None

        mod_codes: List[int] = []
        for m in list(mods) + list(extra_mods):
            mc = _MOD_KEYCODES.get(m)
            if mc is None:
                return None
            if mc not in mod_codes:
                mod_codes.append(mc)
        return mod_codes, code

    def open(self) -> bool:
        """Pre-create the virtual keyboard so Hyprland registers it at startup."""
        if self._dry_run:
            return True
        if self._fd is not None:
            return True
        if self._failed:
            return False
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            log.warning("cannot open /dev/uinput for virtual keyboard: %s", exc)
            self._failed = True
            return False
        try:
            fcntl.ioctl(fd, _UI_SET_EVBIT, EV_KEY)
            all_codes = set(_MOD_KEYCODES.values()) | set(_BASE_KEYCODES.values()) | {
                12, 13, 26, 27, 39, 40, 41, 43, 53, 86,
            }
            for kc in sorted(all_codes):
                fcntl.ioctl(fd, _UI_SET_KEYBIT, kc)
            setup = struct.pack(
                "HHHH80sI",
                _BUS_VIRTUAL,
                0x046D,
                0xC356,
                1,
                b"MX Console Virtual Keyboard",
                0,
            )
            fcntl.ioctl(fd, _UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, _UI_DEV_CREATE)
            self._fd = fd
            log.info(
                "virtual keyboard ready on /dev/uinput (layout=%s)", self.layout
            )
            return True
        except OSError as exc:
            log.warning("failed to initialize /dev/uinput virtual keyboard: %s", exc)
            try:
                os.close(fd)
            except OSError:
                pass
            self._failed = True
            return False

    def _emit_key(self, code: int, value: int) -> None:
        assert self._fd is not None
        payload = (
            struct.pack(_INPUT_EVENT_FORMAT, 0, 0, EV_KEY, code, value)
            + struct.pack(_INPUT_EVENT_FORMAT, 0, 0, EV_SYN, SYN_REPORT, 0)
        )
        os.write(self._fd, payload)

    def send_chord(self, mods: List[str], key: str) -> bool:
        """Press and release a real evdev key chord. Returns False if unsupported."""
        import time

        resolved = self.resolve_chord(mods, key)
        if resolved is None:
            return False
        mod_codes, key_code = resolved
        if self._dry_run:
            log.debug("[dry-run] virtual key mods=%s code=%d", mod_codes, key_code)
            return True
        if not self.open() or self._fd is None:
            return False
        try:
            for mc in mod_codes:
                self._emit_key(mc, 1)
            if mod_codes:
                time.sleep(0.004)
            self._emit_key(key_code, 1)
            time.sleep(0.008)
            self._emit_key(key_code, 0)
            if mod_codes:
                time.sleep(0.004)
            for mc in reversed(mod_codes):
                self._emit_key(mc, 0)
            return True
        except OSError as exc:
            log.warning("virtual keyboard write failed: %s", exc)
            self.close()
            return False

    def close(self) -> None:
        if self._fd is not None:
            try:
                fcntl.ioctl(self._fd, _UI_DEV_DESTROY)
            except OSError:
                pass
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
