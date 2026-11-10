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
        for expected in ("default", "rapidraw", "digikam", "gimp", "rawtherapee"):
            self.assertIn(expected, ids)
        for profile in profiles:
            # Every shipped profile must fill all nine keys; the catch-all is
            # the one that has to work everywhere, so it is not exempt.
            self.assertEqual(
                len(profile.keys), 9, f"{profile.id} does not bind all nine keys"
            )

    def test_packaged_commands_exist_on_this_machine(self):
        """Every `command` a shipped profile runs must be installed here.

        A profile that launches a binary which is not present fails silently
        at the moment the user presses the key, which is the worst time to
        find out. Only the first element is checked: it is the program.
        """
        import shutil

        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        profiles = load_profiles([os.path.join(here, "profiles")])

        missing = []
        checked = 0
        for profile in profiles:
            bindings = list(profile.keys.values())
            bindings += list(profile.dial.values())
            bindings += list(profile.page.values())
            for binding in bindings:
                if not binding.command:
                    continue
                checked += 1
                program = binding.command[0]
                # Absolute paths are checked as-is; bare names go through PATH.
                if os.path.isabs(program):
                    if not os.path.exists(program):
                        missing.append(f"{profile.id}: {program}")
                elif shutil.which(program) is None:
                    missing.append(f"{profile.id}: {program}")

        self.assertGreater(checked, 0, "no command bindings found to check")
        self.assertEqual(missing, [], f"profiles reference missing programs: {missing}")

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


if __name__ == "__main__":
    unittest.main()
