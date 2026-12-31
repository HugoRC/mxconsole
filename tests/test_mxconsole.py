"""Tests for the parts that can be checked without the hardware attached.

Run with:  python3 -m unittest discover -s tests -v
       or: ./tests/run
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon"))

from mxconsole import device, protocol
from mxconsole.actions import ActionRunner
from mxconsole.profiles import (
    Binding,
    Profile,
    ProfileError,
    load_profiles,
    match_profile,
    parse_chord,
)


class PacketFramingTests(unittest.TestCase):
    """The LCD upload framing must match the byte layout the firmware expects."""

    def test_single_packet_shape(self):
        jpeg = b"\xff\xd8" + b"\x00" * 100 + b"\xff\xd9"
        packets = protocol.image_packets(23, 6, 118, 118, jpeg)
        self.assertEqual(len(packets), 1)
        packet = packets[0]
        self.assertEqual(len(packet), protocol.MAX_PACKET_SIZE)
        self.assertEqual(packet[:4], bytes((0x14, 0xFF, 0x02, 0x2B)))
        # First and last in one packet: 0x20 | 0x80 | 0x40, for part 1.
        self.assertEqual(packet[4], 0x01 | 0x20 | 0x80 | 0x40)
        # Geometry header the driver writes.
        self.assertEqual(packet[5:9], bytes((0x01, 0x00, 0x01, 0x00)))
        # x=23 (0x0017), y=6 (0x0006), w=118 (0x0076), h=118.
        self.assertEqual(packet[9:11], b"\x00\x17")
        self.assertEqual(packet[11:13], b"\x00\x06")
        self.assertEqual(packet[13:15], b"\x00\x76")
        self.assertEqual(packet[15:17], b"\x00\x76")
        size = packet[18] << 8 | packet[19]
        self.assertEqual(size, len(jpeg))
        self.assertEqual(packet[20 : 20 + len(jpeg)], jpeg)

    def test_multi_packet_parts_and_flags(self):
        jpeg = bytes(range(256)) * 100  # 25600 bytes, needs several packets
        packets = protocol.image_packets(23, 6, 434, 434, jpeg)
        self.assertGreater(len(packets), 2)
        for packet in packets:
            self.assertEqual(len(packet), protocol.MAX_PACKET_SIZE)
            self.assertEqual(packet[:4], bytes((0x14, 0xFF, 0x02, 0x2B)))
        # First packet is marked first but not last.
        self.assertTrue(packets[0][4] & 0x80)
        self.assertFalse(packets[0][4] & 0x40)
        # Middle packets are neither.
        for packet in packets[1:-1]:
            self.assertFalse(packet[4] & 0x80)
            self.assertFalse(packet[4] & 0x40)
        # Last packet is last but not first.
        self.assertFalse(packets[-1][4] & 0x80)
        self.assertTrue(packets[-1][4] & 0x40)
        # Parts are numbered from 1 with the 0x20 bit set.
        parts = [p[4] & 0x1F for p in packets]
        self.assertEqual(parts, list(range(1, len(packets) + 1)))

    def test_payload_round_trips(self):
        jpeg = os.urandom(9000)
        packets = protocol.image_packets(23, 6, 434, 434, jpeg)
        body = packets[0][20:] + b"".join(p[5:] for p in packets[1:])
        self.assertEqual(body[: len(jpeg)], jpeg)

    def test_screen_packets_use_grid_origin(self):
        packets = protocol.screen_packets(b"\xff\xd8\xff\xd9")
        self.assertEqual(packets[0][9:11], b"\x00\x17")
        self.assertEqual(packets[0][11:13], b"\x00\x06")
        self.assertEqual(packets[0][13:15], (434).to_bytes(2, "big"))

    def test_rejects_empty_and_oversized(self):
        with self.assertRaises(ValueError):
            protocol.image_packets(0, 0, 1, 1, b"")
        with self.assertRaises(ValueError):
            protocol.image_packets(0, 0, 1, 1, b"x" * 70000)


class GeometryTests(unittest.TestCase):
    def test_key_origins(self):
        self.assertEqual(protocol.key_origin(0), (23, 6))
        self.assertEqual(protocol.key_origin(1), (23 + 158, 6))
        self.assertEqual(protocol.key_origin(3), (23, 6 + 158))
        self.assertEqual(protocol.key_origin(8), (23 + 2 * 158, 6 + 2 * 158))

    def test_in_screen_origins_fit_the_canvas(self):
        # The face is uploaded at GRID_ORIGIN, so tiles must be laid out from
        # (0, 0). Using framebuffer coords here pushed the last column off the
        # right edge, which is why this is pinned.
        self.assertEqual(protocol.key_origin_in_screen(0), (0, 0))
        self.assertEqual(protocol.key_origin_in_screen(2), (316, 0))
        self.assertEqual(protocol.key_origin_in_screen(8), (316, 316))
        right = protocol.key_origin_in_screen(8)[0] + protocol.LCD_SIZE
        bottom = protocol.key_origin_in_screen(8)[1] + protocol.LCD_SIZE
        self.assertEqual(right, protocol.SCREEN_WIDTH)
        self.assertEqual(bottom, protocol.SCREEN_HEIGHT)
        for index in range(protocol.KEY_COUNT):
            x, y = protocol.key_origin_in_screen(index)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + protocol.LCD_SIZE, protocol.SCREEN_WIDTH)
            self.assertLessEqual(y + protocol.LCD_SIZE, protocol.SCREEN_HEIGHT)

    def test_out_of_range(self):
        for bad in (-1, 9, 99):
            with self.assertRaises(ValueError):
                protocol.key_origin(bad)

    def test_screen_holds_the_grid(self):
        # Nine 118px tiles on a 158px pitch, plus the 40px gutter either side
        # of the middle column, is exactly 434.
        self.assertEqual(protocol.SCREEN_WIDTH, 434)
        self.assertEqual(protocol.SCREEN_HEIGHT, 434)


class DecoderTests(unittest.TestCase):
    def test_grid_press_and_release(self):
        decoder = protocol.Decoder()
        # Report carries the set of held keys; 1 means key index 0.
        events = decoder.feed(b"\x13\xff\x02\x00\x05\x01\x01\x00")
        self.assertEqual(events, [protocol.GridButtonEvent(index=0, pressed=True)])

        events = decoder.feed(b"\x13\xff\x02\x00\x00\x01\x00")
        self.assertEqual(events, [protocol.GridButtonEvent(index=0, pressed=False)])

    def test_grid_multi_key_and_delta(self):
        decoder = protocol.Decoder()
        # Keys 1 and 3 held: codes 1 and 3 => indices 0 and 2.
        events = decoder.feed(b"\x13\xff\x02\x00\x00\x01\x01\x03\x00")
        self.assertEqual(
            sorted(e.index for e in events),
            [0, 2],
        )
        # Only key 3 still held: key 1 released, nothing else changes.
        events = decoder.feed(b"\x13\xff\x02\x00\x00\x01\x03\x00")
        self.assertEqual(events, [protocol.GridButtonEvent(index=0, pressed=False)])

    def test_p_button_press_and_release(self):
        decoder = protocol.Decoder()
        events = decoder.feed(b"\x11\xff\x0b\x00\x01\xa1")
        self.assertEqual(events, [protocol.PButtonEvent(which=1, pressed=True)])
        events = decoder.feed(b"\x11\xff\x0b\x00\x00\x00")
        self.assertEqual(events, [protocol.PButtonEvent(which=1, pressed=False)])

    def test_p_button_two_is_tracked(self):
        decoder = protocol.Decoder()
        decoder.feed(b"\x11\xff\x0b\x00\x01\xa2")
        self.assertEqual(
            decoder.feed(b"\x11\xff\x0b\x00\x00\x00"),
            [protocol.PButtonEvent(which=2, pressed=False)],
        )

    def test_ignores_unrelated_reports(self):
        decoder = protocol.Decoder()
        self.assertEqual(decoder.feed(b"\x99\x00\x00"), [])
        self.assertEqual(decoder.feed(b""), [])

    def test_held_grid_reflects_state(self):
        decoder = protocol.Decoder()
        decoder.feed(b"\x13\xff\x02\x00\x00\x01\x02\x05\x00")
        self.assertEqual(decoder.held_grid, frozenset({1, 4}))


class ChordTests(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(parse_chord("z"), ([], "z"))

    def test_modifiers(self):
        self.assertEqual(parse_chord("ctrl+z"), (["ctrl"], "z"))
        self.assertEqual(parse_chord("ctrl+shift+z"), (["ctrl", "shift"], "z"))

    def test_aliases(self):
        self.assertEqual(parse_chord("control+alt+x"), (["ctrl", "alt"], "x"))
        self.assertEqual(parse_chord("super+space"), (["logo"], "space"))
        self.assertEqual(parse_chord("cmd+Left"), (["logo"], "Left"))

    def test_named_keys(self):
        self.assertEqual(parse_chord("pgup"), ([], "Prior"))
        self.assertEqual(parse_chord("ctrl+plus"), (["ctrl"], "plus"))
        self.assertEqual(parse_chord("F11"), ([], "F11"))

    def test_duplicate_modifier_collapses(self):
        self.assertEqual(parse_chord("ctrl+ctrl+z"), (["ctrl"], "z"))

    def test_bad_chords(self):
        for bad in ("", "+", "ctrl+", "hyper+z", "ctrl+nope"):
            with self.assertRaises(ProfileError):
                parse_chord(bad)


def _profile(pid, match_class=(), match_title=()):
    return Profile(id=pid, name=pid, match_class=match_class, match_title=match_title)


class MatchingTests(unittest.TestCase):
    def test_exact_class(self):
        profiles = [_profile("catchall"), _profile("raw", ("rapidraw",))]
        self.assertEqual(match_profile(profiles, "rapidraw").id, "raw")

    def test_reverse_domain_class(self):
        profiles = [_profile("catchall"), _profile("dk", ("digikam",))]
        self.assertEqual(match_profile(profiles, "org.kde.digikam").id, "dk")

    def test_substring_does_not_match_across_dots(self):
        profiles = [_profile("catchall"), _profile("raw", ("rapidraw",))]
        # "rawplus" must not match the "rapidraw" pattern.
        self.assertEqual(match_profile(profiles, "rawplus").id, "catchall")

    def test_title_beats_class(self):
        profiles = [
            _profile("catchall"),
            _profile("byclass", ("gimp",)),
            _profile("bytitle", match_title=("Export",)),
        ]
        self.assertEqual(match_profile(profiles, "gimp", "Export").id, "bytitle")

    def test_title_matches_substring(self):
        profiles = [
            _profile("catchall"),
            _profile("photopea", match_title=("Photopea",)),
        ]
        self.assertEqual(
            match_profile(profiles, "chromium", "DSC0123.RAW - Photopea — Chromium").id,
            "photopea",
        )

    def test_catchall_when_nothing_matches(self):
        profiles = [_profile("raw", ("rapidraw",)), _profile("catchall")]
        self.assertEqual(match_profile(profiles, "firefox").id, "catchall")

    def test_none_when_no_catchall(self):
        profiles = [_profile("raw", ("rapidraw",))]
        self.assertIsNone(match_profile(profiles, "firefox"))


class ProfileLoadingTests(unittest.TestCase):
    def test_bundled_profiles_load(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        profiles = load_profiles([os.path.join(here, "profiles")])
        ids = {p.id for p in profiles}
        for expected in (
            "default", "rapidraw", "greycard", "digikam", "darktable", "gimp", "rawtherapee",
            "kdenlive", "omaview", "firefox", "obsidian", "youtube", "webapp-design",
            "x-social", "gemini-ai", "wordpress-web", "google-photos", "github-web",
            "gmail-web", "music-web",
        ):
            self.assertIn(expected, ids)
        for profile in profiles:
            self.assertEqual(
                len(profile.keys), 9, f"{profile.id} does not bind all nine keys"
            )
            for idx, page in enumerate(profile.effective_pages()):
                self.assertEqual(
                    len(page.keys), 9, f"{profile.id} page {idx + 1} does not bind all nine keys"
                )
            self.assertGreaterEqual(
                len(profile.effective_dial_modes()), 1, f"{profile.id} has no dial modes"
            )

    def test_packaged_commands_exist_on_this_machine(self):
        """Every `command` a shipped profile runs must be installed here."""
        import shutil

        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        profiles = load_profiles([os.path.join(here, "profiles")])

        missing = []
        checked = 0
        for profile in profiles:
            for binding in profile.all_bindings():
                if not binding.command:
                    continue
                checked += 1
                program = binding.command[0]
                if os.path.isabs(program):
                    if not os.path.exists(program):
                        missing.append(f"{profile.id}: {program}")
                elif shutil.which(program) is None:
                    missing.append(f"{profile.id}: {program}")

        self.assertGreater(checked, 0, "no command bindings found to check")
        self.assertEqual(missing, [], f"profiles reference missing programs: {missing}")

    def test_pages_and_dial_modes_round_trip(self):
        from mxconsole.profiles import save_profile, with_updated_key, with_updated_step

        with tempfile.TemporaryDirectory() as directory:
            payload = {
                "id": "photo",
                "name": "Photo App",
                "match": {"class": ["photoapp"]},
                "pages": [
                    {"name": "Cull", "keys": {"1": {"label": "Pick", "shortcut": "p", "icon": "pick", "color": "green"}}},
                    {"name": "Edit", "keys": {"1": {"label": "Crop", "shortcut": "c", "icon": "crop", "color": "yellow"}}},
                ],
                "dial_modes": [
                    {"id": "zoom", "name": "Zoom", "step": 10, "cw": {"shortcut": "plus"}, "ccw": {"shortcut": "minus"}},
                    {"id": "brush", "name": "Brush", "step": 6, "cw": {"shortcut": "bracketright"}, "ccw": {"shortcut": "bracketleft"}},
                ],
            }
            with open(os.path.join(directory, "photo.json"), "w") as handle:
                json.dump(payload, handle)
            prof = load_profiles([directory])[0]
            self.assertEqual(prof.page_count, 2)
            self.assertEqual(prof.binding_for_key(0, 0).label, "Pick")
            self.assertEqual(prof.binding_for_key(0, 1).label, "Crop")
            self.assertEqual(prof.binding_for_page_button(1).action, "page:prev")
            self.assertEqual(prof.binding_for_page_button(2).action, "page:next")
            self.assertEqual(len(prof.effective_dial_modes()), 2)

            edited = with_updated_key(prof, 1, 2, Binding(label="Export", shortcut="ctrl+e", icon="export", color="blue"))
            edited = with_updated_step(edited, "dial", 5, dial_mode_index=1)
            save_profile(edited, directory)
            reloaded = load_profiles([directory])[0]
            self.assertEqual(reloaded.binding_for_key(2, 1).label, "Export")
            self.assertEqual(reloaded.binding_for_key(2, 1).color, "blue")
            self.assertEqual(reloaded.dial_mode_at(1).step, 5)

    def test_all_render_icons_exist_in_font(self):
        import shutil
        import subprocess
        from mxconsole.render import ICONS

        if not shutil.which("fc-match") or not shutil.which("fc-query"):
            self.skipTest("fontconfig tools not installed")
        ttf = subprocess.check_output(
            ["fc-match", "-f", "%{file}", "JetBrainsMono Nerd Font:style=Regular"]
        ).decode().strip()
        if not ttf or not os.path.exists(ttf):
            self.skipTest("JetBrainsMono Nerd Font not installed")
        charset = subprocess.check_output(["fc-query", "-f", "%{charset}", ttf]).decode().strip()
        supported = set()
        for tok in charset.split():
            if "-" in tok:
                a, b = tok.split("-")
                supported.update(range(int(a, 16), int(b, 16) + 1))
            else:
                supported.add(int(tok, 16))
        missing = [name for name, glyph in ICONS.items() if ord(glyph) not in supported]
        self.assertEqual(missing, [], f"missing glyphs in JetBrainsMono NF: {missing}")

    def test_user_profile_overrides_builtin(self):
        with tempfile.TemporaryDirectory() as builtin, tempfile.TemporaryDirectory() as user:
            with open(os.path.join(builtin, "x.json"), "w") as handle:
                json.dump({"id": "x", "name": "Built in", "match": {}, "keys": {}}, handle)
            with open(os.path.join(user, "x.json"), "w") as handle:
                json.dump({"id": "x", "name": "Mine", "match": {}, "keys": {}}, handle)
            profiles = load_profiles([builtin, user])
            self.assertEqual(len(profiles), 1)
            self.assertEqual(profiles[0].name, "Mine")
            self.assertFalse(profiles[0].builtin)

    def test_unknown_action_field_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "bad.json"), "w") as handle:
                json.dump({"id": "bad", "keys": {"1": {"label": "x", "sneaky": 1}}}, handle)
            with self.assertRaises(ProfileError):
                load_profiles([directory])

    def test_two_actions_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "bad.json"), "w") as handle:
                json.dump({"id": "bad", "keys": {"1": {"shortcut": "a", "text": "b"}}}, handle)
            with self.assertRaises(ProfileError):
                load_profiles([directory])

    def test_bad_key_number_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "bad.json"), "w") as handle:
                json.dump({"id": "bad", "keys": {"10": {"shortcut": "a"}}}, handle)
            with self.assertRaises(ProfileError):
                load_profiles([directory])

    def test_bad_shortcut_rejected_at_load(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "bad.json"), "w") as handle:
                json.dump({"id": "bad", "keys": {"1": {"shortcut": "hyper+q"}}}, handle)
            with self.assertRaises(ProfileError):
                load_profiles([directory])

    def test_dialpad_buttons_and_wheel_parse(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {
                "id": "pad",
                "buttons": {
                    "top_left": {"label": "Undo", "shortcut": "ctrl+z"},
                    "bottom_right": {"label": "Redo", "shortcut": "ctrl+y"},
                },
                "wheel": {"cw": {"shortcut": "plus"}, "ccw": {"shortcut": "minus"}},
            }
            with open(os.path.join(directory, "pad.json"), "w") as handle:
                json.dump(payload, handle)
            profile = load_profiles([directory])[0]
            self.assertEqual(profile.binding_for_button("top_left").label, "Undo")
            self.assertEqual(profile.binding_for_button("bottom_right").shortcut, "ctrl+y")
            # Unset buttons are present but empty, so lookups never KeyError.
            self.assertTrue(profile.binding_for_button("top_right").is_empty)
            self.assertEqual(profile.wheel["cw"].shortcut, "plus")

    def test_unknown_dialpad_button_name_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {"id": "bad", "buttons": {"middle": {"shortcut": "a"}}}
            with open(os.path.join(directory, "bad.json"), "w") as handle:
                json.dump(payload, handle)
            with self.assertRaises(ProfileError) as caught:
                load_profiles([directory])
            self.assertIn("middle", str(caught.exception))

    def test_unknown_wheel_trigger_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {"id": "bad", "wheel": {"up": {"shortcut": "a"}}}
            with open(os.path.join(directory, "bad.json"), "w") as handle:
                json.dump(payload, handle)
            with self.assertRaises(ProfileError):
                load_profiles([directory])

    def test_step_is_read_from_the_dial_and_wheel_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {
                "id": "tuned",
                "dial": {"step": 30, "cw": {"shortcut": "plus"}},
                "wheel": {"step": 4, "cw": {"shortcut": "a"}},
            }
            with open(os.path.join(directory, "tuned.json"), "w") as handle:
                json.dump(payload, handle)
            profile = load_profiles([directory])[0]
            self.assertEqual(profile.dial_step, 30)
            self.assertEqual(profile.wheel_step, 4)
            # And the scalar must not be mistaken for a trigger.
            self.assertEqual(profile.dial["cw"].shortcut, "plus")

    def test_step_defaults_differ_between_the_smooth_dial_and_detented_roller(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {"id": "plain", "dial": {"cw": {"shortcut": "a"}}}
            with open(os.path.join(directory, "plain.json"), "w") as handle:
                json.dump(payload, handle)
            profile = load_profiles([directory])[0]
            # The dial is smooth and needs reducing; the roller is clicky.
            self.assertEqual(profile.dial_step, 12)
            self.assertEqual(profile.wheel_step, 1)

    def test_bad_step_values_rejected(self):
        for bad in (0, -3, "fast", 2.5, True):
            with self.subTest(step=bad):
                with tempfile.TemporaryDirectory() as directory:
                    payload = {"id": "bad", "dial": {"step": bad}}
                    with open(os.path.join(directory, "bad.json"), "w") as handle:
                        json.dump(payload, handle)
                    with self.assertRaises(ProfileError):
                        load_profiles([directory])


class KernelHeaderTests(unittest.TestCase):
    """Pin the evdev constants against the kernel's own header.

    Same principle as the C++ packet parity check: a mislabelled axis fails
    silently, because the daemon simply never sees the axis it named wrong.
    An earlier revision had REL_HWHEEL_HI_RES as 0x0B, which is actually
    REL_WHEEL_HI_RES, so the dial's fine movement was dropped. Asserting
    against linux/input-event-codes.h is what makes that impossible to repeat.
    """

    HEADER = "/usr/include/linux/input-event-codes.h"
    # The dial and the roller must never share an axis, or one control would
    # silently drive the other's bindings.
    AXES = ("REL_HWHEEL", "REL_DIAL", "REL_WHEEL", "REL_MISC",
            "REL_WHEEL_HI_RES", "REL_HWHEEL_HI_RES")
    BUTTONS = ("BTN_SIDE", "BTN_EXTRA", "BTN_FORWARD", "BTN_BACK")

    @classmethod
    def setUpClass(cls):
        if not os.path.exists(cls.HEADER):
            raise unittest.SkipTest("linux/input-event-codes.h is not installed")
        cls.defines = {}
        pattern = re.compile(r"#define\s+(\w+)\s+(0x[0-9a-fA-F]+|\d+)")
        with open(cls.HEADER, encoding="utf-8") as handle:
            for line in handle:
                match = pattern.match(line.strip())
                if match:
                    cls.defines[match.group(1)] = int(match.group(2), 0)

    def test_relative_axes_match_the_kernel(self):
        for name in self.AXES:
            with self.subTest(axis=name):
                self.assertIn(name, self.defines, f"{name} not in the header")
                self.assertEqual(getattr(device, name), self.defines[name])

    def test_dial_and_roller_axes_are_disjoint(self):
        overlap = set(device.DIAL_AXES) & set(device.WHEEL_AXES)
        self.assertEqual(overlap, set(), f"axes shared by dial and roller: {overlap}")

    def test_hi_res_dial_axis_is_in_the_dial_set(self):
        # The exact regression: the dial's fine axis must be handled.
        self.assertIn(device.REL_HWHEEL_HI_RES, device.DIAL_AXES)
        self.assertIn(device.REL_HWHEEL_HI_RES, device.HI_RES_AXES)
        self.assertNotIn(device.REL_HWHEEL_HI_RES, device.WHEEL_AXES)

    def test_dialpad_button_codes_match_the_kernel(self):
        """Our button names must sit on the mouse side buttons the kernel defines."""
        expected = {275: "BTN_SIDE", 276: "BTN_EXTRA", 277: "BTN_FORWARD", 278: "BTN_BACK"}
        for code, kernel_name in expected.items():
            with self.subTest(button=kernel_name):
                self.assertEqual(self.defines[kernel_name], code)
                # And the daemon must know that code, under some name.
                self.assertIsNotNone(
                    device.dialpad_button_name(code),
                    f"code {code} ({kernel_name}) is unmapped",
                )
        self.assertEqual(
            sorted(device.DIALPAD_BUTTON_NAMES), [275, 276, 277, 278]
        )

    def test_virtual_keyboard_keycodes_match_the_kernel(self):
        """Pin VirtualKeyboard evdev codes against linux/input-event-codes.h."""
        checks = {
            "Escape": "KEY_ESC", "Return": "KEY_ENTER", "space": "KEY_SPACE",
            "Left": "KEY_LEFT", "Right": "KEY_RIGHT", "Up": "KEY_UP", "Down": "KEY_DOWN",
            "plus": "KEY_KPPLUS", "minus": "KEY_KPMINUS",
            "w": "KEY_W", "a": "KEY_A", "d": "KEY_D", "p": "KEY_P", "z": "KEY_Z",
        }
        for key, kname in checks.items():
            with self.subTest(key=key):
                self.assertEqual(device._BASE_KEYCODES[key], self.defines[kname])


class DeviceDiscoveryTests(unittest.TestCase):
    @staticmethod
    def _fake_inputs(directory, devices):
        """Build a minimal sysfs tree, so discovery can be tested hermetically.

        Reading the real /sys/class/input makes a test that passes only on a
        machine which happens to lack the hardware — which is not a test. The
        "no dialpad" case went red the moment a real one was paired.
        """
        for event, name in devices.items():
            node = os.path.join(directory, event, "device")
            os.makedirs(node, exist_ok=True)
            with open(os.path.join(node, "name"), "w", encoding="utf-8") as handle:
                handle.write(name + "\n")
        return directory

    def test_find_dialpad_locates_by_name_over_bluetooth(self):
        """Matching by name is the only route that works over Bluetooth.

        A paired BLE device has no USB ancestor, so there are no ids to read.
        "MX Dialpad Mouse" is the name a real paired unit reports.
        """
        with tempfile.TemporaryDirectory() as directory:
            self._fake_inputs(directory, {"event29": "MX Dialpad Mouse"})
            with mock.patch.object(device, "_SYSFS_INPUT", directory):
                node = device.find_dialpad()
        self.assertIsNotNone(node, "name matching found nothing")
        self.assertEqual(node.name, "MX Dialpad Mouse")
        self.assertTrue(node.path.endswith("event29"), node.path)

    def test_find_dialpad_returns_none_when_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            self._fake_inputs(
                directory, {"event3": "Some Keyboard", "event4": "Some Mouse"}
            )
            with mock.patch.object(device, "_SYSFS_INPUT", directory):
                self.assertIsNone(device.find_dialpad())

    def test_input_listing_reports_ids_for_usb_devices(self):
        keypad_nodes = [i for i in device.list_inputs() if "MX Creative Keypad" in i.name]
        self.assertTrue(keypad_nodes, "the keypad's input nodes were not listed")
        node = keypad_nodes[0]
        self.assertEqual(node.vendor, 0x046D)
        self.assertEqual(node.bustype, 3)  # BUS_USB

    def test_unmapped_button_code_has_no_name(self):
        self.assertIsNone(device.dialpad_button_name(272))  # BTN_LEFT


class ActionRunnerTests(unittest.TestCase):
    def test_chord_argv(self):
        argv = ActionRunner._chord_argv(["ctrl", "shift"], "z")
        self.assertEqual(argv, ["-M", "ctrl", "-M", "shift", "-k", "z", "-m", "shift", "-m", "ctrl"])

    def test_dry_run_never_executes(self):
        runner = ActionRunner(dry_run=True)
        self.assertTrue(runner.available)
        self.assertTrue(runner.run(Binding(shortcut="ctrl+z")))
        self.assertTrue(runner.run(Binding(command=["false"])))
        self.assertTrue(runner.run(Binding(text="hello")))

    def test_empty_binding_is_a_noop(self):
        runner = ActionRunner(dry_run=True)
        self.assertFalse(runner.run(Binding()))

    def test_virtual_keyboard_maps_real_evdev_keycodes_for_es_layout(self):
        vk = device.VirtualKeyboard(dry_run=True, layout="es")
        # Must use real evdev keycodes (never keycode 1 = KEY_ESC like wtype)
        self.assertEqual(vk.resolve_chord([], "p"), ([], 25))       # KEY_P
        self.assertEqual(vk.resolve_chord([], "w"), ([], 17))       # KEY_W
        self.assertEqual(vk.resolve_chord([], "Right"), ([], 106))  # KEY_RIGHT
        self.assertEqual(vk.resolve_chord(["ctrl"], "z"), ([29], 44))  # LEFTCTRL+Z
        # Spanish layout brackets use AltGr (100) + 26/27
        self.assertEqual(vk.resolve_chord([], "bracketleft"), ([100], 26))
        self.assertEqual(vk.resolve_chord([], "bracketright"), ([100], 27))


class LogiParityProtocolAndProfileTests(unittest.TestCase):
    """Tests for v3.0 Logi Options+ parity features: HID++ brightness, macros,
    folders, ring, long_press, custom PNG/SVG icons, and shortcut resolution."""

    def test_hidpp_brightness_reports_and_parsers(self):
        req = protocol.hidpp_get_feature_report(protocol.BRIGHTNESS_FEATURE_ID)
        self.assertEqual(len(req), 20)
        self.assertEqual(req[:4], bytes((0x11, 0xFF, 0x00, 0x0A)))
        self.assertEqual(req[4:6], bytes((0x80, 0x40)))

        # Response carrying feature index 0x0f at byte 4
        resp = bytes((0x11, 0xFF, 0x00, 0x0A, 0x0F)) + bytes(15)
        self.assertEqual(protocol.hidpp_parse_feature_index(resp), 0x0F)
        self.assertIsNone(protocol.hidpp_parse_feature_index(bytes(20)))

        get_req = protocol.hidpp_get_brightness_report(0x0F)
        self.assertEqual(get_req[:4], bytes((0x11, 0xFF, 0x0F, 0x1A)))
        get_resp = bytes((0x11, 0xFF, 0x0F, 0x1A, 0x00, 0x46)) + bytes(14)
        self.assertEqual(protocol.hidpp_parse_brightness(get_resp, 0x0F), 70)

        set_req = protocol.hidpp_set_brightness_report(0x0F, 85)
        self.assertEqual(set_req[:6], bytes((0x11, 0xFF, 0x0F, 0x2A, 0x00, 85)))
        # Clamps out-of-range inputs cleanly
        self.assertEqual(protocol.hidpp_set_brightness_report(0x0F, 150)[5], 100)
        self.assertEqual(protocol.hidpp_set_brightness_report(0x0F, -10)[5], 0)

    def test_macro_folders_ring_and_long_press_round_trip(self):
        from mxconsole.profiles import (
            save_profile,
            with_updated_accel,
            with_updated_button,
            with_updated_wheel,
        )

        with tempfile.TemporaryDirectory() as directory:
            payload = {
                "id": "studio",
                "name": "Studio",
                "match": {"class": ["studio"]},
                "keys": {
                    "1": {
                        "label": "Combo",
                        "icon": "macro",
                        "color": "green",
                        "macro": [
                            {"shortcut": "ctrl+s"},
                            {"sleep_ms": 50},
                            {"action": "folder:open:sub"},
                        ],
                    },
                    "2": {
                        "label": "Mute",
                        "state": "mute",
                        "active_label": "Muted",
                        "active_color": "red",
                        "shortcut": "m",
                        "long_press": {"label": "Ring", "action": "ring:toggle"},
                    },
                },
                "folders": {
                    "sub": {
                        "name": "Subfolder",
                        "keys": {
                            "1": {"label": "Back", "icon": "back", "action": "folder:back"}
                        },
                    }
                },
                "ring": [
                    {"label": "Save", "icon": "save", "shortcut": "ctrl+s"},
                    {"label": "Undo", "icon": "undo", "shortcut": "ctrl+z"},
                ],
                "dial_modes": [
                    {
                        "id": "scroll",
                        "name": "Scroll",
                        "step": 2,
                        "accel": True,
                        "cw": {"action": "scroll:page_down"},
                        "ccw": {"action": "scroll:page_up"},
                    }
                ],
            }
            with open(os.path.join(directory, "studio.json"), "w") as handle:
                json.dump(payload, handle)
            prof = load_profiles([directory])[0]
            self.assertEqual(len(prof.binding_for_key(0).macro), 3)
            self.assertEqual(prof.binding_for_key(1).state, "mute")
            self.assertEqual(prof.binding_for_key(1).long_press.action, "ring:toggle")
            self.assertIn("sub", prof.folders)
            self.assertEqual(len(prof.ring), 2)
            self.assertTrue(prof.dial_mode_at(0).accel)
            # P1 inside a folder exits the folder
            self.assertEqual(prof.binding_for_page_button(1, folder_id="sub").action, "folder:back")

            updated = with_updated_accel(prof, False, dial_mode_index=0)
            updated = with_updated_button(updated, "top_left", Binding(label="Ring", action="ring:toggle"))
            updated = with_updated_wheel(updated, "cw", Binding(label="Up", shortcut="plus"))
            save_profile(updated, directory)
            reloaded = load_profiles([directory])[0]
            self.assertFalse(reloaded.dial_mode_at(0).accel)
            self.assertEqual(reloaded.binding_for_button("top_left").action, "ring:toggle")
            self.assertEqual(reloaded.wheel["cw"].shortcut, "plus")

    def test_custom_svg_icon_and_live_state_render_valid_jpeg(self):
        import shutil
        from mxconsole.render import Renderer, Theme

        if not (shutil.which("magick") or shutil.which("convert")):
            self.skipTest("ImageMagick not installed")
        with tempfile.TemporaryDirectory() as directory:
            svg_path = os.path.join(directory, "sample.svg")
            with open(svg_path, "w", encoding="utf-8") as handle:
                handle.write(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                    '<circle cx="32" cy="32" r="24" fill="#88c0d0"/></svg>'
                )
            prof = Profile(
                id="imgtest",
                name="ImgTest",
                keys={
                    0: Binding(label="SVG", image=svg_path, color="cyan", shortcut="a"),
                    1: Binding(
                        label="Mute",
                        icon="mute",
                        state="mute",
                        active_label="Silenciado",
                        active_color="red",
                        shortcut="m",
                    ),
                },
            )
            renderer = Renderer(Theme())
            tile_svg = renderer.tile_for(prof, 0, pressed=False)
            self.assertIsNotNone(tile_svg)
            self.assertTrue(tile_svg.startswith(b"\xff\xd8"))
            self.assertTrue(tile_svg.endswith(b"\xff\xd9"))

            tile_off = renderer.tile_for(prof, 1, pressed=False, active=False)
            tile_on = renderer.tile_for(prof, 1, pressed=False, active=True)
            self.assertIsNotNone(tile_off)
            self.assertIsNotNone(tile_on)
            self.assertNotEqual(tile_off, tile_on)

    def test_all_bundled_shortcuts_resolve_on_es_and_us_virtual_keyboard(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        profiles = load_profiles([os.path.join(here, "profiles")])
        for layout in ("es", "us"):
            vk = device.VirtualKeyboard(dry_run=True, layout=layout)
            unresolved = []
            for p in profiles:
                for b in p.all_bindings():
                    if b.shortcut:
                        mods, key = parse_chord(b.shortcut)
                        if vk.resolve_chord(mods, key) is None:
                            unresolved.append(f"{p.id}({layout}): {b.shortcut}")
            self.assertEqual(unresolved, [], f"unresolved shortcuts: {unresolved}")

    def test_class_and_title_specificity_for_browser_tab_subprofiles(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        profiles = load_profiles([os.path.join(here, "profiles")])
        self.assertEqual(match_profile(profiles, "firefox", "Inicio — Mozilla Firefox").id, "firefox")
        self.assertEqual(match_profile(profiles, "firefox", "Curso RAW — YouTube — Mozilla Firefox").id, "youtube")
        self.assertEqual(match_profile(profiles, "firefox", "UI Kit — Figma — Mozilla Firefox").id, "webapp-design")
        self.assertEqual(match_profile(profiles, "firefox", "Inicio / X — Mozilla Firefox").id, "x-social")
        self.assertEqual(match_profile(profiles, "chromium", "Hugo en X: \"Hola\" / X - Chromium").id, "x-social")
        # Plain "X" / "Linux" / "Xorg" titles must never false-match x-social!
        self.assertEqual(match_profile(profiles, "firefox", "Linux / Xorg guide — Mozilla Firefox").id, "firefox")
        self.assertEqual(match_profile(profiles, "firefox", "Google Gemini — Mozilla Firefox").id, "gemini-ai")
        self.assertEqual(match_profile(profiles, "firefox", "Claude — Mozilla Firefox").id, "gemini-ai")
        self.assertEqual(
            match_profile(profiles, "firefox", "Editar entrada ‹ GuiaDeh — WordPress — Mozilla Firefox").id,
            "wordpress-web",
        )
        self.assertEqual(match_profile(profiles, "firefox", "Google Fotos — Mozilla Firefox").id, "google-photos")
        self.assertEqual(match_profile(profiles, "firefox", "hugo/mxconsole · GitHub — Mozilla Firefox").id, "github-web")
        self.assertEqual(
            match_profile(profiles, "firefox", "Recibidos (4) - hugo@gmail.com - Gmail — Mozilla Firefox").id,
            "gmail-web",
        )
        self.assertEqual(match_profile(profiles, "firefox", "YouTube Music — Mozilla Firefox").id, "music-web")
        # Non-browser app whose window title mentions a web service must stay on its own app profile!
        self.assertEqual(match_profile(profiles, "obsidian", "YouTube ideas — Obsidian").id, "obsidian")
        self.assertEqual(match_profile(profiles, "obsidian", "Google Gemini prompts — Obsidian").id, "obsidian")

    def test_live_widgets_and_desktop_app_icons_render_valid_jpegs(self):
        import shutil
        from mxconsole.render import Renderer, Theme, WidgetData, resolve_app_icon

        if not (shutil.which("magick") or shutil.which("convert")):
            self.skipTest("ImageMagick not installed")
        # Installed app icon lookup (firefox/kdenlive/RapidRAW)
        app_icon = resolve_app_icon("kdenlive") or resolve_app_icon("firefox") or resolve_app_icon("RapidRAW")
        self.assertTrue(app_icon and os.path.isfile(app_icon), f"no desktop icon resolved: {app_icon!r}")

        prof = Profile(
            id="wtest",
            name="WTest",
            keys={
                0: Binding(label="Kdenlive", image="app:kdenlive", command=["kdenlive"]),
                1: Binding(label="Vol", widget="volume"),
            },
        )
        renderer = Renderer(Theme())
        t_app = renderer.tile_for(prof, 0, pressed=False)
        self.assertTrue(t_app.startswith(b"\xff\xd8") and t_app.endswith(b"\xff\xd9"))

        for sample in (
            WidgetData(title="Vol 68%", icon="volume", color="green", progress=0.68),
            WidgetData(title="23:45", subtitle="23 Dic", color="blue"),
            WidgetData(title="CPU 22%", subtitle="RAM 48%", icon="cpu", color="cyan", progress=0.22),
            WidgetData(title="Mosaico", icon="layout", color="cyan", cycle_index=1, cycle_count=3),
        ):
            jpeg = renderer.tile_for(prof, 1, pressed=False, widget_data=sample)
            self.assertTrue(jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"))

    def test_profile_pack_export_import_and_path_traversal_guard(self):
        import io
        import tarfile
        from mxconsole.profiles import export_profile_pack, import_profile_pack, save_profile

        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            u1 = os.path.join(src_dir, "profiles")
            i1 = os.path.join(src_dir, "icons")
            os.makedirs(i1, exist_ok=True)
            icon_file = os.path.join(i1, "badge.svg")
            with open(icon_file, "w", encoding="utf-8") as h:
                h.write('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>')
            prof = Profile(
                id="mypack",
                name="My Pack",
                match_class=("mypack",),
                keys={0: Binding(label="Badge", image="badge.svg", shortcut="ctrl+b")},
                builtin=False,
            )
            save_profile(prof, u1)
            pack_path = os.path.join(src_dir, "backup.tar.gz")
            exp = export_profile_pack(pack_path, user_dir=u1, icons_dir=i1)
            self.assertEqual(exp["profiles"], ["mypack"])
            self.assertIn("badge.svg", exp["icons"])

            u2 = os.path.join(dst_dir, "profiles")
            i2 = os.path.join(dst_dir, "icons")
            imp = import_profile_pack(pack_path, user_dir=u2, icons_dir=i2)
            self.assertEqual(imp["profiles"], ["mypack"])
            self.assertTrue(os.path.isfile(os.path.join(i2, "badge.svg")))
            reloaded = load_profiles([u2])[0]
            self.assertEqual(reloaded.binding_for_key(0).image, "badge.svg")

            # Malicious path traversal archive must be rejected
            evil_tar = os.path.join(src_dir, "evil.tar.gz")
            with tarfile.open(evil_tar, "w:gz") as tar:
                raw = b'{"id":"evil","keys":{}}'
                ti = tarfile.TarInfo("../evil.json")
                ti.size = len(raw)
                tar.addfile(ti, io.BytesIO(raw))
            with self.assertRaises(ProfileError):
                import_profile_pack(evil_tar, user_dir=u2, icons_dir=i2)

    def test_bilingual_i18n_and_set_language_ipc(self):
        from mxconsole import i18n
        from mxconsole.daemon import Daemon, DaemonConfig

        with tempfile.TemporaryDirectory() as directory:
            lang_file = os.path.join(directory, "language")
            with open(lang_file, "w", encoding="utf-8") as h:
                h.write("en\n")
            with mock.patch.dict(os.environ, {"OMARCHY_LANGUAGE_FILE": lang_file}, clear=False):
                self.assertEqual(i18n.detect_language("auto"), "en")
                self.assertEqual(i18n.detect_language("es"), "es")
            with open(lang_file, "w", encoding="utf-8") as h:
                h.write("es-MX\n")
            with mock.patch.dict(os.environ, {"OMARCHY_LANGUAGE_FILE": lang_file}, clear=False):
                self.assertEqual(i18n.detect_language("auto"), "es")
                self.assertEqual(i18n.detect_language("en"), "en")

            self.assertEqual(i18n.translate_label("Escritorio", "en"), "Desktop")
            self.assertEqual(i18n.translate_label("Ver Tuit", "en"), "Open Post")
            self.assertEqual(i18n.translate_label("Ajustar", "en"), "Zoom Fit")
            self.assertEqual(i18n.translate_label("Escritorio", "es"), "Escritorio")

            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            cfg = DaemonConfig(
                builtin_profiles=os.path.join(here, "profiles"),
                user_profiles=os.path.join(directory, "user"),
                runtime_dir=os.path.join(directory, "run"),
                dry_run=True,
            )
            d = Daemon(cfg)
            d.load_profiles()
            d._reselect()

            res_en = d._dispatch({"command": "set-language", "language": "en"})
            self.assertTrue(res_en["ok"])
            self.assertEqual(res_en["language"], "en")
            st_en = d.status()
            self.assertEqual(st_en["profileName"], "Desktop")
            self.assertEqual(st_en["pageName"], "Media & Apps")
            self.assertEqual(st_en["keys"][0]["label"], "Previous")
            self.assertEqual(st_en["actionCatalog"][0]["category"], "Media & Audio")

            res_es = d._dispatch({"command": "set-language", "language": "es"})
            self.assertTrue(res_es["ok"])
            self.assertEqual(res_es["language"], "es")
            st_es = d.status()
            self.assertEqual(st_es["profileName"], "Escritorio")
            self.assertEqual(st_es["keys"][0]["label"], "Anterior")

    def test_profile_pack_import_bounds_entries_size_links_and_private_staging(self):
        import io
        import stat
        import tarfile
        from mxconsole import profiles as prof_mod

        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            u_dst = os.path.join(dst_dir, "profiles")
            i_dst = os.path.join(dst_dir, "icons")

            # 1) Exceeding total entry count must be rejected
            many_tar = os.path.join(src_dir, "many.tar.gz")
            with tarfile.open(many_tar, "w:gz") as tar:
                payload = b'{"id":"p","keys":{}}'
                for idx in range(prof_mod._PACK_MAX_ENTRIES + 5):
                    ti = tarfile.TarInfo(f"profiles/p{idx}.json")
                    ti.size = len(payload)
                    tar.addfile(ti, io.BytesIO(payload))
            with self.assertRaises(ProfileError):
                prof_mod.import_profile_pack(many_tar, user_dir=u_dst, icons_dir=i_dst)

            # 2) Exceeding total expanded bytes across members must be rejected
            big_tar = os.path.join(src_dir, "big.tar.gz")
            with tarfile.open(big_tar, "w:gz") as tar:
                p_raw = b'{"id":"ok","keys":{}}'
                ti = tarfile.TarInfo("profiles/ok.json")
                ti.size = len(p_raw)
                tar.addfile(ti, io.BytesIO(p_raw))
                # 10 x 1.8 MiB = 18 MiB > 16 MiB total cap (each under 2 MiB per-member cap)
                chunk = b"\x00" * (1800 * 1024)
                for idx in range(10):
                    ti = tarfile.TarInfo(f"icons/img{idx}.png")
                    ti.size = len(chunk)
                    tar.addfile(ti, io.BytesIO(chunk))
            with self.assertRaises(ProfileError):
                prof_mod.import_profile_pack(big_tar, user_dir=u_dst, icons_dir=i_dst)

            # 3) Symlink inside archive must be rejected
            sym_tar = os.path.join(src_dir, "sym.tar.gz")
            with tarfile.open(sym_tar, "w:gz") as tar:
                ti = tarfile.TarInfo("icons/link.png")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/passwd"
                tar.addfile(ti)
            with self.assertRaises(ProfileError):
                prof_mod.import_profile_pack(sym_tar, user_dir=u_dst, icons_dir=i_dst)

            # 3b) Oversized PAX extended metadata / gzip stream bomb must be rejected
            #     at the decompressed stream layer BEFORE tarfile finishes reading it
            import gzip
            pax_tar = os.path.join(src_dir, "pax_bomb.tar.gz")
            with tarfile.open(pax_tar, "w:gz", format=tarfile.PAX_FORMAT) as tar:
                ti = tarfile.TarInfo("profiles/bomb.json")
                ti.pax_headers = {"comment": "A" * (128 * 1024)}
                raw = b'{"id":"bomb","keys":{}}'
                ti.size = len(raw)
                tar.addfile(ti, io.BytesIO(raw))
            with mock.patch.object(prof_mod, "_PACK_MAX_STREAM_BYTES", 32 * 1024):
                with self.assertRaises(ProfileError) as ctx:
                    prof_mod.import_profile_pack(pax_tar, user_dir=u_dst, icons_dir=i_dst)
                self.assertIn("expanded stream size", str(ctx.exception))

            # 4) Valid import writes private 0600 files and leaves no leftover temp files
            good_tar = os.path.join(src_dir, "good.tar.gz")
            with tarfile.open(good_tar, "w:gz") as tar:
                p_raw = b'{"id":"safe","name":"Safe","keys":{"1":{"label":"A","shortcut":"a"}}}'
                ti = tarfile.TarInfo("profiles/safe.json")
                ti.size = len(p_raw)
                tar.addfile(ti, io.BytesIO(p_raw))
                i_raw = b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>'
                ti2 = tarfile.TarInfo("icons/safe.svg")
                ti2.size = len(i_raw)
                tar.addfile(ti2, io.BytesIO(i_raw))
            res = prof_mod.import_profile_pack(good_tar, user_dir=u_dst, icons_dir=i_dst)
            self.assertEqual(res["profiles"], ["safe"])
            self.assertEqual(res["icons"], ["safe.svg"])
            icon_mode = stat.S_IMODE(os.stat(os.path.join(i_dst, "safe.svg")).st_mode)
            prof_mode = stat.S_IMODE(os.stat(os.path.join(u_dst, "safe.json")).st_mode)
            self.assertEqual(icon_mode, 0o600)
            self.assertEqual(prof_mode, 0o600)
            self.assertEqual(os.listdir(i_dst), ["safe.svg"])

    def test_session_lock_and_unverifiable_state_suspend_all_input_actions(self):
        from mxconsole.daemon import Daemon, DaemonConfig

        with tempfile.TemporaryDirectory() as directory:
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            cfg = DaemonConfig(
                builtin_profiles=os.path.join(here, "profiles"),
                user_profiles=os.path.join(directory, "user"),
                runtime_dir=os.path.join(directory, "run"),
                dry_run=False,
            )
            d = Daemon(cfg)
            d.load_profiles()
            d._reselect()
            fired = []
            d.runner = mock.Mock()
            d.runner.run.side_effect = lambda b: (fired.append(b.label), True)[1]
            # Deliberately keep keypad_fd = None (e.g. Dialpad-only session)
            self.assertIsNone(d.keypad_fd)

            fake_res = mock.Mock()
            with mock.patch("shutil.which", return_value="/usr/bin/omarchy-hyprland-session-locked"), \
                 mock.patch("subprocess.run", return_value=fake_res):
                # Locked (exit 0) -> suspend all input actions even without keypad
                fake_res.returncode = 0
                d._check_session_lock()
                self.assertTrue(d._inputs_suspended())
                d._handle_grid_or_page(protocol.GridButtonEvent(index=0, pressed=True))
                d._handle_dialpad_key(275, 1)
                self.assertFalse(d._run_action("dial:next"))
                self.assertEqual(fired, [])

                # Undetermined (exit 2) -> fail-closed, still suspended
                fake_res.returncode = 2
                d._check_session_lock()
                self.assertTrue(d._inputs_suspended())
                self.assertFalse(d._run_action("page:next"))
                self.assertEqual(fired, [])

                # Unlocked (exit 1) -> resume inputs cleanly
                fake_res.returncode = 1
                d._check_session_lock()
                self.assertFalse(d._inputs_suspended())
                self.assertTrue(d._run_action("page:next"))

            # Missing checker binary -> fail-closed (unverifiable)
            with mock.patch("shutil.which", return_value=None):
                d._check_session_lock()
                self.assertTrue(d._inputs_suspended())
                self.assertFalse(d._run_action("page:next"))


if __name__ == "__main__":
    unittest.main()
