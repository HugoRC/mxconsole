"""Wire protocol for the Logitech MX Creative Console on Linux.

Covers both halves of the console:

* **Keypad** (``046d:c354``) — the nine LCD keys plus the two P1/P2 page
  buttons, which talk over a Logitech vendor HID collection. Reports are read
  straight from ``/dev/hidrawN``; the LCD images are uploaded through the same
  node as a stream of 4095-byte packets.
* **Dialpad** (``046d:bc00``) — an ordinary evdev device whose dial arrives as
  ``REL_HWHEEL`` (coarse) and ``REL_MISC`` (high-resolution) events.

The report layouts and the image-packet framing were cross-checked against the
``logilinux`` driver (MIT, github.com/logilinux/logilinux); ``tests/`` compares
this module's packet bytes against a C++ transcription of that driver so the
two stay in step.

Nothing here touches the filesystem or the network: it is pure parsing and
serialisation, which keeps it testable without the hardware attached.
"""

from __future__ import annotations

import dataclasses
from typing import Iterable, List, Union

__all__ = [
    "KEYPAD_VID",
    "KEYPAD_PID",
    "DIALPAD_VID",
    "DIALPAD_PID",
    "KEY_COUNT",
    "LCD_SIZE",
    "KEY_PITCH",
    "GRID_ORIGIN",
    "SCREEN_SIZE",
    "MAX_PACKET_SIZE",
    "INIT_REPORTS",
    "BRIGHTNESS_FEATURE_ID",
    "hidpp_get_feature_report",
    "hidpp_parse_feature_index",
    "hidpp_get_brightness_report",
    "hidpp_parse_brightness",
    "hidpp_set_brightness_report",
    "PButtonEvent",
    "GridButtonEvent",
    "Event",
    "Decoder",
    "key_origin",
    "image_packets",
    "screen_packets",
]

# --------------------------------------------------------------------- ids

KEYPAD_VID = 0x046D
KEYPAD_PID = 0xC354
DIALPAD_VID = 0x046D
DIALPAD_PID = 0xBC00

# ----------------------------------------------------------- lcd geometry
#
# The keypad's screen is a single 434x434 surface drawn at (23, 6) inside a
# larger framebuffer. Each of the nine keys is a 118x118 tile on a 158px pitch
# (the 40px difference is the gap between tiles). Key 0 is top-left.

GRID_COLS = 3
GRID_ROWS = 3
KEY_COUNT = GRID_COLS * GRID_ROWS

LCD_SIZE = 118
KEY_GUTTER = 40
KEY_PITCH = LCD_SIZE + KEY_GUTTER  # 158
GRID_ORIGIN = (23, 6)
SCREEN_WIDTH = GRID_COLS * LCD_SIZE + (GRID_COLS - 1) * KEY_GUTTER  # 434
SCREEN_HEIGHT = GRID_ROWS * LCD_SIZE + (GRID_ROWS - 1) * KEY_GUTTER  # 434
SCREEN_SIZE = (SCREEN_WIDTH, SCREEN_HEIGHT)

# An image upload is split into fixed 4095-byte reports, each prefixed with the
# 0x14 report id. The device reads exactly this many bytes per write, so every
# packet is zero-padded up to this size before being sent.
MAX_PACKET_SIZE = 4095

_PACKET_BASE_HEADER = bytes((0x14, 0xFF, 0x02, 0x2B))
_PACKET1_GEOMETRY = bytes((0x01, 0x00, 0x01, 0x00, 0x00, 0x00))

# Written once after the node is opened. This diverts the P1/P2 page buttons
# onto the vendor channel; without it they never appear in the report stream.
INIT_REPORTS = (
    bytes((0x11, 0xFF, 0x0B, 0x3B, 0x01, 0xA1, 0x03)) + bytes(13),
    bytes((0x11, 0xFF, 0x0B, 0x3B, 0x01, 0xA2, 0x03)) + bytes(13),
)

_P_BUTTON_CODES = {0xA1: 1, 0xA2: 2}

# HID++ 2.0/4.5 feature ID for LCD backlight brightness control on MX Creative Keypad.
BRIGHTNESS_FEATURE_ID = 0x8040
_HIDPP_LONG_LEN = 20


def hidpp_get_feature_report(feature_id: int, sw_id: int = 0x0A) -> bytes:
    """Build a 20-byte HID++ IRoot.getFeature(feature_id) request."""
    buf = bytearray(_HIDPP_LONG_LEN)
    buf[0] = 0x11
    buf[1] = 0xFF
    buf[2] = 0x00  # IRoot feature index
    buf[3] = 0x00 | (sw_id & 0x0F)
    buf[4] = (feature_id >> 8) & 0xFF
    buf[5] = feature_id & 0xFF
    return bytes(buf)


def hidpp_parse_feature_index(data: bytes, sw_id: int = 0x0A) -> int | None:
    """Parse an IRoot.getFeature reply and return the feature index (1..255)."""
    if len(data) < 5 or data[0] not in (0x10, 0x11):
        return None
    if data[2] != 0x00 or (data[3] & 0xF0) != 0x00 or (data[3] & 0x0F) != (sw_id & 0x0F):
        return None
    idx = data[4]
    return idx if idx > 0 else None


def hidpp_get_brightness_report(feature_index: int, sw_id: int = 0x0A) -> bytes:
    """Build a HID++ 0x8040 getBrightness (fn 1) request."""
    buf = bytearray(_HIDPP_LONG_LEN)
    buf[0] = 0x11
    buf[1] = 0xFF
    buf[2] = feature_index & 0xFF
    buf[3] = 0x10 | (sw_id & 0x0F)
    return bytes(buf)


def hidpp_parse_brightness(data: bytes, feature_index: int, sw_id: int = 0x0A) -> int | None:
    """Parse a HID++ 0x8040 getBrightness reply into 0..100."""
    if len(data) < 6 or data[0] not in (0x10, 0x11):
        return None
    if data[2] != (feature_index & 0xFF) or (data[3] & 0xF0) != 0x10 or (data[3] & 0x0F) != (sw_id & 0x0F):
        return None
    val = (data[4] << 8) | data[5]
    return max(0, min(100, val))


def hidpp_set_brightness_report(feature_index: int, level: int, sw_id: int = 0x0A) -> bytes:
    """Build a HID++ 0x8040 setBrightness (fn 2) request for ``level`` (0..100)."""
    clamped = max(0, min(100, int(level)))
    buf = bytearray(_HIDPP_LONG_LEN)
    buf[0] = 0x11
    buf[1] = 0xFF
    buf[2] = feature_index & 0xFF
    buf[3] = 0x20 | (sw_id & 0x0F)
    buf[4] = (clamped >> 8) & 0xFF
    buf[5] = clamped & 0xFF
    return bytes(buf)


# ---------------------------------------------------------------- events


@dataclasses.dataclass(frozen=True)
class PButtonEvent:
    """P1/P2 page button. ``which`` is 1 or 2, or 0 on a release we could not
    attribute (the device sends one bare release report for either button)."""

    which: int
    pressed: bool


@dataclasses.dataclass(frozen=True)
class GridButtonEvent:
    """One of the nine LCD keys. ``index`` is 0-8, row-major from top-left."""

    index: int
    pressed: bool


Event = Union[PButtonEvent, GridButtonEvent]


class Decoder:
    """Turns the raw hidraw report stream into press/release events.

    The grid arrives as a *set* of currently-held keys rather than as deltas,
    so the decoder remembers the previous set and emits the difference. The P
    buttons report a press with their own id but a release that names no
    button, so the last pressed one is remembered to attribute it.
    """

    def __init__(self) -> None:
        self._grid: frozenset[int] = frozenset()
        self._last_p: int = 0

    @property
    def held_grid(self) -> frozenset[int]:
        return self._grid

    def feed(self, data: bytes) -> List[Event]:
        events: List[Event] = []
        events.extend(self._feed_p(data))
        events.extend(self._feed_grid(data))
        return events

    # A P button report:
    #   11 ff 0b 00 01 a1|a2   press of P1 or P2
    #   11 ff 0b 00 00 00      release
    def _feed_p(self, data: bytes) -> List[Event]:
        if len(data) < 6 or data[0:4] != b"\x11\xff\x0b\x00":
            return []
        if data[4] == 0x01 and data[5] in _P_BUTTON_CODES:
            self._last_p = _P_BUTTON_CODES[data[5]]
            return [PButtonEvent(which=self._last_p, pressed=True)]
        if data[4] == 0x00:
            which = self._last_p
            self._last_p = 0
            if which:
                return [PButtonEvent(which=which, pressed=False)]
        return []

    # A grid report:
    #   13 ff 02 00 xx 01 <codes...>   codes are 1-9, zero-terminated
    def _feed_grid(self, data: bytes) -> List[Event]:
        if (
            len(data) < 7
            or data[0:4] != b"\x13\xff\x02\x00"
            or data[5] != 0x01
        ):
            return []

        pressed = set()
        for code in data[6:]:
            if code == 0:
                break
            if 1 <= code <= KEY_COUNT:
                pressed.add(code - 1)
        current = frozenset(pressed)

        events: List[Event] = []
        for index in sorted(current - self._grid):
            events.append(GridButtonEvent(index=index, pressed=True))
        for index in sorted(self._grid - current):
            events.append(GridButtonEvent(index=index, pressed=False))
        self._grid = current
        return events


# --------------------------------------------------------------- geometry


def key_origin(index: int) -> tuple[int, int]:
    """Top-left corner of key ``index`` in the framebuffer, as ``(x, y)``."""
    if not 0 <= index < KEY_COUNT:
        raise ValueError(f"key index out of range: {index}")
    row, col = divmod(index, GRID_COLS)
    return (
        GRID_ORIGIN[0] + col * KEY_PITCH,
        GRID_ORIGIN[1] + row * KEY_PITCH,
    )


def key_origin_in_screen(index: int) -> tuple[int, int]:
    """Top-left corner of key ``index`` *within the uploaded screen image*.

    The full-face image is itself uploaded at :data:`GRID_ORIGIN`, so a
    compositor drawing onto that 434x434 canvas must place tiles relative to
    its own top-left corner — not at their framebuffer coordinates, which
    would push the last column past the right edge.
    """
    x, y = key_origin(index)
    return x - GRID_ORIGIN[0], y - GRID_ORIGIN[1]


# ----------------------------------------------------------- image upload


def _write_packet_byte(index: int, is_first: bool, is_last: bool) -> int:
    value = index | 0x20
    if is_first:
        value |= 0x80
    if is_last:
        value |= 0x40
    return value


def image_packets(x: int, y: int, width: int, height: int, jpeg: bytes) -> List[bytes]:
    """Frame a JPEG as the packet list that draws it at ``(x, y, w, h)``.

    Every returned packet is exactly :data:`MAX_PACKET_SIZE` bytes and starts
    with the 0x14 report id, so the caller can hand them to the device
    unchanged (ideally as one vectored write).
    """
    if not jpeg:
        raise ValueError("no image data")
    if len(jpeg) > 0xFFFF:
        raise ValueError("jpeg too large for a 16-bit length field")

    first_capacity = MAX_PACKET_SIZE - 20
    rest_capacity = MAX_PACKET_SIZE - 5
    total = len(jpeg)

    header = bytearray(20)
    header[0:4] = _PACKET_BASE_HEADER
    header[4] = _write_packet_byte(1, True, total <= first_capacity)
    header[5:11] = _PACKET1_GEOMETRY
    # The geometry block only fixes the tile kind; the real rectangle is the
    # eight bytes that follow it.
    header[9] = (x >> 8) & 0xFF
    header[10] = x & 0xFF
    header[11] = (y >> 8) & 0xFF
    header[12] = y & 0xFF
    header[13] = (width >> 8) & 0xFF
    header[14] = width & 0xFF
    header[15] = (height >> 8) & 0xFF
    header[16] = height & 0xFF
    header[18] = (total >> 8) & 0xFF
    header[19] = total & 0xFF

    first_bytes = min(total, first_capacity)
    first = bytearray(MAX_PACKET_SIZE)
    first[0:20] = header
    first[20 : 20 + first_bytes] = jpeg[:first_bytes]

    packets: List[bytes] = [bytes(first)]
    offset = first_bytes
    remaining = total - first_bytes
    part = 2
    while remaining > 0:
        take = min(remaining, rest_capacity)
        sub = bytearray(5)
        sub[0:4] = _PACKET_BASE_HEADER
        sub[4] = _write_packet_byte(part, False, remaining - take == 0)
        packet = bytearray(MAX_PACKET_SIZE)
        packet[0:5] = sub
        packet[5 : 5 + take] = jpeg[offset : offset + take]
        packets.append(bytes(packet))
        offset += take
        remaining -= take
        part += 1
    return packets


def screen_packets(jpeg: bytes) -> List[bytes]:
    """Frame a full-screen 434x434 JPEG at the grid origin."""
    return image_packets(GRID_ORIGIN[0], GRID_ORIGIN[1], SCREEN_WIDTH, SCREEN_HEIGHT, jpeg)


def flatten(packets: Iterable[bytes]) -> bytes:
    """Join packets for a single blocking write."""
    return b"".join(packets)
