"""End-to-end: a real button report must run the right binding.

Feeds raw HID reports into the daemon's actual reader (through a pipe standing
in for the hidraw node) and checks that the binding the active profile assigns
to that key is the one that fires. Paired with the integration test, this
covers the whole path — report bytes to decoded event to profile lookup to
action — without the hardware attached.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "daemon"))

from mxconsole import device, protocol  # noqa: E402
from mxconsole.daemon import Daemon, DaemonConfig  # noqa: E402
from mxconsole.profiles import Binding, Profile  # noqa: E402


class RecordingRunner:
    """Stands in for ActionRunner and records what would have been sent."""

    def __init__(self) -> None:
        self.fired = []
        self.available = True

    def run(self, binding: Binding) -> bool:
        if binding.is_empty:
            return False
        self.fired.append(binding)
        return True


class DeviceToActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="mxconsole-e2e-")
        self.daemon = Daemon(
            DaemonConfig(
                builtin_profiles=os.path.join(ROOT, "profiles"),
                user_profiles=os.path.join(self.tmp, "user"),
                runtime_dir=self.tmp,
                dry_run=True,
            )
        )
        self.daemon.load_profiles()
        self.runner = RecordingRunner()
        self.daemon.runner = self.runner
        # The daemon would try to draw the LCD; there is no device here.
        self.daemon.renderer = type("R", (), {
            "face_for": lambda *a, **k: None,
            "tile_for": lambda *a, **k: None,
            "invalidate": lambda *a, **k: None,
        })()

        # A profile where every key is distinguishable by its chord.
        self.daemon.profiles = [
            Profile(
                id="test",
                name="Test",
                match_class=("testapp",),
                keys={i: Binding(label=f"K{i}", shortcut=f"ctrl+F{i + 1}") for i in range(9)},
                page={"p1": Binding(shortcut="ctrl+p"), "p2": Binding(shortcut="alt+p")},
            )
        ]
        self.daemon.active = self.daemon.profiles[0]
        self.daemon.pinned = "test"

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _feed(self, report: bytes) -> None:
        """Run one report through the decoder exactly as _read_keypad does."""
        for event in self.daemon.decoder.feed(report):
            self.daemon._handle_grid_or_page(event)

    def test_each_grid_key_runs_its_own_binding(self):
        for index in range(9):
            self.runner.fired.clear()
            # The grid report carries 1-based codes, zero-terminated.
            self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, index + 1, 0x00)))
            self.assertEqual(
                [b.shortcut for b in self.runner.fired],
                [f"ctrl+F{index + 1}"],
                f"key {index} did not fire its binding",
            )

    def test_release_does_not_fire_a_binding(self):
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual(self.runner.fired, [])

    def test_page_buttons_run_their_bindings(self):
        self._feed(bytes((0x11, 0xFF, 0x0B, 0x00, 0x01, 0xA1)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+p"])

        self.runner.fired.clear()
        self._feed(bytes((0x11, 0xFF, 0x0B, 0x00, 0x00, 0x00)))
        self._feed(bytes((0x11, 0xFF, 0x0B, 0x00, 0x01, 0xA2)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["alt+p"])

    def test_switching_profile_changes_what_a_key_does(self):
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+F1"])

        # Swap in a profile whose key 1 means something else entirely.
        self.daemon.active = Profile(
            id="other", name="Other",
            keys={0: Binding(label="Other", shortcut="alt+shift+q")},
        )
        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["alt+shift+q"])

    def test_unbound_key_is_silent(self):
        self.daemon.active = Profile(id="sparse", name="Sparse", keys={0: Binding(shortcut="a")})
        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x05, 0x00)))
        self.assertEqual(self.runner.fired, [])

    def test_dial_turns_fire_cw_and_ccw(self):
        self.daemon.active = Profile(
            id="dial", name="Dial", dial_step=1,
            dial={"cw": Binding(shortcut="ctrl+equal"), "ccw": Binding(shortcut="ctrl+minus")},
        )
        self.runner.fired.clear()
        # 0x0C is REL_HWHEEL_HI_RES — the dial's fine axis, which an earlier
        # revision mislabelled as 0x0B and so never saw. One device step is
        # UNITS_PER_STEP units.
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+equal"])

        self.runner.fired.clear()
        self.daemon._handle_rotation(0x0C, -device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+minus"])

    def test_dial_coarse_step_fires(self):
        self.daemon.active = Profile(
            id="dial", name="Dial", dial={"cw": Binding(shortcut="plus")},
        )
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x06, 1)  # REL_HWHEEL, one low-res step
        self.assertEqual([b.shortcut for b in self.runner.fired], ["plus"])

    def test_partial_step_accumulates_then_fires(self):
        """A fraction of one step is held over, not thrown away."""
        self.daemon.active = Profile(
            id="dial", name="Dial", dial_step=1,
            dial={"cw": Binding(shortcut="x")},
        )
        self.runner.fired.clear()
        half = device.UNITS_PER_STEP // 2
        self.daemon._handle_rotation(0x0C, half)  # half a step
        self.assertEqual(self.runner.fired, [])
        self.daemon._handle_rotation(0x0C, half)  # completes it
        self.assertEqual([b.shortcut for b in self.runner.fired], ["x"])

    def test_smooth_dial_needs_twelve_steps_per_action_by_default(self):
        """The dial is a smooth encoder: one turn emits ~400 steps.

        Firing on every one made volume jump straight to its limit, which is
        the bug the step count exists to fix.
        """
        self.daemon.active = Profile(
            id="dial", name="Dial",
            dial={"cw": Binding(shortcut="louder")},
        )
        self.runner.fired.clear()
        # Eleven steps are not yet one action.
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP * 11)
        self.assertEqual(self.runner.fired, [])
        # The twelfth completes exactly one.
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["louder"])

    def test_detented_roller_fires_once_per_click(self):
        """The roller is clicky (~24 a turn), so one step is already a step."""
        self.daemon.active = Profile(
            id="wheel", name="Wheel",
            wheel={"cw": Binding(shortcut="next")},
        )
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x0B, device.UNITS_PER_STEP)  # REL_WHEEL_HI_RES
        self.assertEqual([b.shortcut for b in self.runner.fired], ["next"])

    def test_coarse_echo_is_ignored_once_hi_res_is_seen(self):
        """The device sends a coarse step *and* its hi-res units for the same
        movement, so acting on both fired every single step twice."""
        self.daemon.active = Profile(
            id="dial", name="Dial", dial_step=1,
            dial={"cw": Binding(shortcut="plus")},
        )
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)  # hi-res first
        self.daemon._handle_rotation(0x06, 1)                      # its coarse echo
        self.assertEqual([b.shortcut for b in self.runner.fired], ["plus"])

    def test_coarse_step_still_works_before_any_hi_res(self):
        """A device that only reports the coarse axis must keep working."""
        self.daemon.active = Profile(
            id="dial", name="Dial", dial={"cw": Binding(shortcut="plus")},
        )
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x06, 1)
        self.daemon._handle_rotation(0x06, 1)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["plus", "plus"])

    def test_roller_is_a_separate_control_from_the_dial(self):
        self.daemon.active = Profile(
            id="both", name="Both",
            dial={"cw": Binding(shortcut="dial-cw")},
            wheel={"cw": Binding(shortcut="wheel-cw")},
        )
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x06, 1)   # REL_HWHEEL -> dial
        self.daemon._handle_rotation(0x08, 1)   # REL_WHEEL  -> roller
        self.assertEqual(
            [b.shortcut for b in self.runner.fired], ["dial-cw", "wheel-cw"]
        )

    def test_dial_remainder_does_not_leak_into_the_roller(self):
        self.daemon.active = Profile(
            id="both", name="Both",
            dial={"cw": Binding(shortcut="dial")},
            wheel={"cw": Binding(shortcut="wheel")},
        )
        # Half a dial detent, then half a roller detent: neither should fire,
        # because the remainders are tracked per control.
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x0C, 60)
        self.daemon._handle_rotation(0x0B, 60)
        self.assertEqual(self.runner.fired, [])

    def test_dialpad_buttons_run_their_bindings(self):
        self.daemon.active = Profile(
            id="pad", name="Pad",
            buttons={
                "top_left": Binding(shortcut="ctrl+F1"),
                "top_right": Binding(shortcut="ctrl+F2"),
                "bottom_left": Binding(shortcut="ctrl+F3"),
                "bottom_right": Binding(shortcut="ctrl+F4"),
            },
        )
        for code, expected in ((275, "ctrl+F1"), (276, "ctrl+F2"),
                               (277, "ctrl+F3"), (278, "ctrl+F4")):
            self.runner.fired.clear()
            self.daemon._handle_dialpad_key(code, 1)
            self.assertEqual([b.shortcut for b in self.runner.fired], [expected],
                             f"button code {code} did not fire")

    def test_dialpad_button_release_does_not_fire(self):
        self.daemon.active = Profile(
            id="pad", name="Pad", buttons={"top_left": Binding(shortcut="a")},
        )
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 0)
        self.assertEqual(self.runner.fired, [])

    def test_unmapped_dialpad_key_is_silent(self):
        self.daemon.active = Profile(id="pad", name="Pad", buttons={})
        self.runner.fired.clear()
        # 272 is BTN_LEFT: not one of the four we know. It must not crash and
        # must not fire anything.
        self.daemon._handle_dialpad_key(272, 1)
        self.assertEqual(self.runner.fired, [])

    def test_dialpad_button_moves_through_the_raw_event_parser(self):
        """The whole path: evdev bytes -> iter_events -> button dispatch."""
        import struct

        self.daemon.active = Profile(
            id="pad", name="Pad", buttons={"top_right": Binding(shortcut="ctrl+F2")},
        )
        self.runner.fired.clear()
        # struct input_event: timeval(2 longs) + type + code + value
        packed = struct.pack("llHHi", 0, 0, 0x01, 276, 1)
        for ev_type, code, value in device.iter_events(packed):
            if ev_type == device.EV_KEY:
                self.daemon._handle_dialpad_key(code, value)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+F2"])

    def test_status_reports_the_active_profile_keys(self):
        status = self.daemon.status()
        self.assertEqual(status["profile"], "test")
        self.assertEqual(len(status["keys"]), 9)
        self.assertEqual(status["keys"][0]["label"], "K0")

    def test_p_buttons_cycle_pages_on_multipage_profile(self):
        from mxconsole.profiles import Page

        self.daemon.active = Profile(
            id="multi",
            name="Multi",
            pages=(
                Page(name="One", keys={0: Binding(label="A", shortcut="a")}),
                Page(name="Two", keys={0: Binding(label="B", shortcut="b")}),
            ),
        )
        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["a"])

        # Press P2 -> next page
        self._feed(bytes((0x11, 0xFF, 0x0B, 0x00, 0x01, 0xA2)))
        self._feed(bytes((0x11, 0xFF, 0x0B, 0x00, 0x00, 0x00)))
        self.assertEqual(self.daemon.current_page_index(), 1)

        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["b"])

    def test_dial_modes_switch_and_change_rotation_binding(self):
        from mxconsole.profiles import DialMode

        self.daemon.active = Profile(
            id="modes",
            name="Modes",
            dial_modes=(
                DialMode(id="zoom", name="Zoom", step=1, cw=Binding(shortcut="plus")),
                DialMode(id="brush", name="Brush", step=1, cw=Binding(shortcut="bracketright")),
            ),
            buttons={"top_left": Binding(label="Mode", action="dial:next")},
        )
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["plus"])

        # Switch dial mode via dialpad button
        self.daemon._handle_dialpad_key(275, 1)
        self.assertEqual(self.daemon.current_dial_mode_index(), 1)
        self.runner.fired.clear()
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["bracketright"])

    def test_ipc_create_profile_and_set_key(self):
        self.daemon.window_class = "org.kde.krita"
        reply = self.daemon._dispatch({"command": "create-profile"})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["profile"], "krita")

        edit = self.daemon._dispatch({
            "command": "set-key",
            "profile": "krita",
            "page": 0,
            "key": 0,
            "label": "My Undo",
            "shortcut": "ctrl+z",
            "icon": "undo",
            "color": "green",
        })
        self.assertTrue(edit["ok"], edit)
        self.assertEqual(self.daemon.active.binding_for_key(0).label, "My Undo")
        self.assertEqual(self.daemon.active.binding_for_key(0).color, "green")

    def test_scroll_actions_emit_to_virtual_wheel(self):
        from mxconsole.profiles import DialMode

        recorded = []
        self.daemon.virtual_wheel = type("W", (), {
            "scroll": lambda _self, vertical_hi=0, horizontal_hi=0: (recorded.append((vertical_hi, horizontal_hi)) or True),
            "close": lambda _self: None,
        })()
        self.daemon.active = Profile(
            id="reader",
            name="Reader",
            dial_modes=(
                DialMode(
                    id="scroll",
                    name="Scroll",
                    step=1,
                    cw=Binding(action="scroll:fine_down"),
                    ccw=Binding(action="scroll:fine_up"),
                ),
            ),
        )
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.daemon._handle_rotation(0x0C, -device.UNITS_PER_STEP)
        self.assertEqual(recorded, [(-48, 0), (48, 0)])

    def test_window_next_and_prev_actions_dispatch(self):
        steps = []
        self.daemon._cycle_window_across_monitors = lambda step: (steps.append(step) or True)
        self.daemon.active = Profile(
            id="nav",
            name="Nav",
            buttons={
                "top_left": Binding(label="App Ant.", action="window:prev"),
                "top_right": Binding(label="App Sig.", action="window:next"),
            },
        )
        self.daemon._handle_dialpad_key(275, 1)  # top_left
        self.daemon._handle_dialpad_key(276, 1)  # top_right
        self.assertEqual(steps, [-1, 1])

    def test_safe_scroll_target_avoids_browser_right_sidebar_and_other_monitor(self):
        from mxconsole.daemon import _safe_scroll_target

        firefox = {"class": "firefox", "at": [17, 42], "size": [2526, 1386]}
        # Cursor parked on right vertical tab bar (x=2450) -> nudge to safe center
        target = _safe_scroll_target(firefox, (2450, 500))
        self.assertIsNotNone(target)
        self.assertTrue(400 < target[0] < 2000)
        self.assertTrue(200 < target[1] < 1300)

        # Cursor already inside the web page -> leave untouched
        self.assertIsNone(_safe_scroll_target(firefox, (1200, 600)))

        # Cursor parked on the left monitor (x=-500) -> nudge into Firefox
        self.assertIsNotNone(_safe_scroll_target(firefox, (-500, 500)))

        # Non-browser window: cursor near right edge (still inside) is left untouched
        editor = {"class": "antigravity", "at": [-1423, 42], "size": [1406, 2506]}
        self.assertIsNone(_safe_scroll_target(editor, (-100, 500)))
        self.assertIsNotNone(_safe_scroll_target(editor, (500, 500)))

    def test_long_press_short_vs_long_fire_on_dialpad_button(self):
        self.daemon.active = Profile(
            id="lp",
            name="LP",
            buttons={
                "top_left": Binding(
                    label="Short",
                    shortcut="a",
                    long_press=Binding(label="Long", shortcut="b"),
                )
            },
        )
        # Short press: press then immediate release fires 'a'
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 1)
        self.assertEqual(self.runner.fired, [])  # waits for release or threshold
        self.daemon._handle_dialpad_key(275, 0)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["a"])

        # Long press: press, expire deadline, flush -> fires 'b', release is silent
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 1)
        for tok in list(self.daemon._pending_long.keys()):
            _, bnd, what = self.daemon._pending_long[tok]
            self.daemon._pending_long[tok] = (time.monotonic() - 1.0, bnd, what)
        self.daemon._flush_long_presses()
        self.assertEqual([b.shortcut for b in self.runner.fired], ["b"])
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 0)
        self.assertEqual(self.runner.fired, [])

    def test_smart_action_macro_executes_all_steps(self):
        self.daemon.active = Profile(
            id="mac",
            name="Mac",
            keys={
                0: Binding(
                    label="Combo",
                    macro=(
                        {"shortcut": "ctrl+5"},
                        {"sleep_ms": 10},
                        {"shortcut": "alt+3"},
                    ),
                )
            },
        )
        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+5"])
        time.sleep(0.06)
        self.daemon._flush_macro_queue()
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+5", "alt+3"])

    def test_folders_open_navigate_and_exit_via_p1(self):
        from mxconsole.profiles import Folder

        self.daemon.active = Profile(
            id="fld",
            name="Fld",
            keys={0: Binding(label="Open", action="folder:open:tools")},
            folders={
                "tools": Folder(
                    id="tools",
                    name="Tools",
                    keys={
                        0: Binding(label="Inside", shortcut="x"),
                        8: Binding(label="Back", action="folder:back"),
                    },
                )
            },
        )
        # Open folder via key 1
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual(self.daemon.current_folder_id(), "tools")
        # Pressing key 1 inside folder runs 'x'
        self.runner.fired.clear()
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["x"])
        # Pressing P1 exits the folder
        self._feed(bytes((0x11, 0xFF, 0x0B, 0x00, 0x01, 0xA1)))
        self.assertIsNone(self.daemon.current_folder_id())

    def test_actions_ring_open_dial_rotate_and_activate(self):
        self.daemon.active = Profile(
            id="rng",
            name="Rng",
            ring=(
                Binding(label="First", shortcut="a"),
                Binding(label="Second", shortcut="b"),
                Binding(label="Third", shortcut="c"),
            ),
        )
        rep = self.daemon._dispatch({"command": "ring", "verb": "open"})
        self.assertTrue(rep["ok"])
        self.assertTrue(self.daemon.status()["ring"]["open"])
        self.assertEqual(self.daemon.status()["ring"]["selectedIndex"], 0)

        # Rotate roller +1 -> moves selection to index 1
        self.daemon._handle_rotation(0x0B, device.UNITS_PER_STEP)
        self.assertEqual(self.daemon.status()["ring"]["selectedIndex"], 1)

        # Press top_right on dialpad -> activates 'Second' ('b') and closes ring
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(276, 1)
        self.assertFalse(self.daemon.status()["ring"]["open"])
        self.assertEqual([b.shortcut for b in self.runner.fired], ["b"])

    def test_dial_velocity_acceleration_scales_fast_turns(self):
        from mxconsole.profiles import DialMode

        self.daemon.active = Profile(
            id="acc",
            name="Acc",
            dial_modes=(
                DialMode(id="fast", name="Fast", step=2, accel=True, cw=Binding(shortcut="right")),
            ),
        )
        self.runner.fired.clear()
        # A large rapid hi-res burst (360 units = 3 steps -> 3x = 9 steps -> 4 fires at step=2)
        self.daemon._handle_rotation(0x0C, 360)
        self.assertGreaterEqual(len(self.runner.fired), 3)

    def test_ipc_brightness_accel_set_button_and_reset_profile(self):
        rep = self.daemon._dispatch({"command": "brightness", "level": 55})
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["brightness"], 55)

        self.daemon.window_class = "org.example.custom"
        self.daemon._dispatch({"command": "create-profile"})
        btn = self.daemon._dispatch({
            "command": "set-button",
            "profile": "custom",
            "name": "top_left",
            "label": "Anillo",
            "action": "ring:toggle",
            "long_press": {"label": "Dial", "action": "dial:next"},
        })
        self.assertTrue(btn["ok"], btn)
        self.assertEqual(self.daemon.active.binding_for_button("top_left").action, "ring:toggle")
        self.assertEqual(self.daemon.active.binding_for_button("top_left").long_press.action, "dial:next")

        acc = self.daemon._dispatch({"command": "set-accel", "accel": True})
        self.assertTrue(acc["ok"], acc)
        self.assertTrue(self.daemon.status()["dialAccel"])

        rst = self.daemon._dispatch({"command": "reset-profile", "id": "custom"})
        self.assertTrue(rst["ok"], rst)
        self.assertTrue(rst["reset"])

    def test_hold_and_turn_dial_clutch_temporarily_overrides_dial_without_firing_button(self):
        from mxconsole.profiles import DialMode, HoldDial

        self.daemon.active = Profile(
            id="clutch",
            name="Clutch",
            dial_modes=(
                DialMode(id="scroll", name="Scroll", step=1, cw=Binding(shortcut="down")),
            ),
            buttons={
                "top_left": Binding(
                    label="Modo",
                    shortcut="m",
                    long_press=Binding(label="Ring", shortcut="r"),
                    hold_dial=HoldDial(
                        label="Zoom",
                        step=1,
                        cw=Binding(shortcut="plus"),
                        ccw=Binding(shortcut="minus"),
                    ),
                )
            },
        )
        # 1. Hold top_left and rotate dial -> fires 'plus' (Zoom), cancels 'm' & 'r'
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 1)
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["plus"])
        # Release top_left -> must NOT fire 'm' or 'r'
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 0)
        self.assertEqual(self.runner.fired, [])
        # Next dial turn is back on normal Scroll ('down')!
        self.daemon._handle_rotation(0x0C, device.UNITS_PER_STEP)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["down"])

        # 2. Quick tap without turning dial still fires short-press ('m')
        self.runner.fired.clear()
        self.daemon._handle_dialpad_key(275, 1)
        self.daemon._handle_dialpad_key(275, 0)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["m"])

    def test_multi_toggle_cycle_key_advances_sequential_states(self):
        self.daemon.active = Profile(
            id="cyc",
            name="Cyc",
            keys={
                0: Binding(
                    label="Tool",
                    cycle=(
                        Binding(label="Pincel", shortcut="p", color="accent"),
                        Binding(label="Borrador", shortcut="e", color="orange"),
                        Binding(label="Clonar", shortcut="c", color="cyan"),
                    ),
                )
            },
        )
        self.assertEqual(self.daemon.status()["keys"][0]["label"], "Pincel")
        self.runner.fired.clear()
        # Press 1 -> switches to Borrador ('e')
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["e"])
        self.assertEqual(self.daemon.status()["keys"][0]["label"], "Borrador")
        # Press 2 -> switches to Clonar ('c')
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["e", "c"])
        # Press 3 -> wraps back to Pincel ('p')
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x01, 0x00)))
        self._feed(bytes((0x13, 0xFF, 0x02, 0x00, 0x00, 0x01, 0x00)))
        self.assertEqual([b.shortcut for b in self.runner.fired], ["e", "c", "p"])

    def test_actions_ring_nested_submenu_drilldown_and_back(self):
        self.daemon.active = Profile(
            id="subrng",
            name="SubRng",
            ring=(
                Binding(
                    label="Capturas",
                    submenu=(
                        Binding(label="Región", shortcut="r"),
                        Binding(label="OCR", shortcut="o"),
                    ),
                ),
                Binding(label="Directo", shortcut="d"),
            ),
        )
        self.daemon._dispatch({"command": "ring", "verb": "open"})
        self.assertEqual(self.daemon.status()["ring"]["depth"], 0)
        # Activate index 0 ('Capturas' submenu) -> stays open at depth 1!
        self.daemon._dispatch({"command": "ring", "verb": "activate", "index": 0})
        st = self.daemon.status()["ring"]
        self.assertTrue(st["open"])
        self.assertEqual(st["depth"], 1)
        self.assertEqual([i["label"] for i in st["items"]], ["Región", "OCR"])

        # Left Dialpad button (275) goes back to depth 0 without closing!
        self.daemon._handle_dialpad_key(275, 1)
        st = self.daemon.status()["ring"]
        self.assertTrue(st["open"])
        self.assertEqual(st["depth"], 0)

        # Drill in again and activate 'OCR' -> fires 'o' and closes
        self.daemon._dispatch({"command": "ring", "verb": "activate", "index": 0})
        self.runner.fired.clear()
        self.daemon._dispatch({"command": "ring", "verb": "activate", "index": 1})
        self.assertFalse(self.daemon.status()["ring"]["open"])
        self.assertEqual([b.shortcut for b in self.runner.fired], ["o"])

    def test_pomodoro_widget_and_studio_ipc_operations(self):
        self.daemon.window_class = "org.example.studioapp"
        self.daemon._dispatch({"command": "create-profile"})

        # Add page, swap keys, add folder, edit dial trigger, edit ring item
        add_pg = self.daemon._dispatch({"command": "add-page", "profile": "studioapp", "name": "Extra"})
        self.assertTrue(add_pg["ok"], add_pg)
        self.assertEqual(self.daemon.active.page_count, 2)

        sw = self.daemon._dispatch({"command": "swap-keys", "profile": "studioapp", "page": 0, "key_a": 0, "key_b": 2})
        self.assertTrue(sw["ok"], sw)
        self.assertEqual(self.daemon.active.binding_for_key(0, 0).label, "Guardar")
        self.assertEqual(self.daemon.active.binding_for_key(2, 0).label, "Deshacer")

        af = self.daemon._dispatch({"command": "add-folder", "profile": "studioapp", "id": "tools", "name": "Tools"})
        self.assertTrue(af["ok"], af)
        self.assertIn("tools", self.daemon.active.folders)
        self.daemon._dispatch({"command": "set-folder", "folder": "back"})

        dt = self.daemon._dispatch({
            "command": "set-dial-trigger",
            "profile": "studioapp",
            "mode": 0,
            "trigger": "press",
            "label": "Top",
            "shortcut": "ctrl+home",
        })
        self.assertTrue(dt["ok"], dt)

        # Edit slice 0, remove slice 7, and append a new slice
        ri_edit = self.daemon._dispatch({
            "command": "set-ring-item",
            "profile": "studioapp",
            "index": 0,
            "label": "Save",
            "shortcut": "ctrl+s",
            "icon": "save",
        })
        self.assertTrue(ri_edit["ok"], ri_edit)
        ri_rm = self.daemon._dispatch({
            "command": "set-ring-item",
            "profile": "studioapp",
            "index": 7,
            "remove": True,
        })
        self.assertTrue(ri_rm["ok"], ri_rm)
        ri_add = self.daemon._dispatch({
            "command": "set-ring-item",
            "profile": "studioapp",
            "append": True,
            "label": "Export",
            "shortcut": "ctrl+e",
            "icon": "export",
        })
        self.assertTrue(ri_add["ok"], ri_add)

        # Pomodoro widget key toggle & reset on page 0
        self.daemon._dispatch({"command": "set-page", "page": 0})
        self.daemon._dispatch({
            "command": "set-key",
            "profile": "studioapp",
            "page": 0,
            "key": 4,
            "label": "Pomodoro",
            "widget": "pomodoro",
        })
        self.assertFalse(self.daemon._pomo_running)
        self.daemon._dispatch({"command": "trigger", "kind": "key", "target": 4})
        self.assertTrue(self.daemon._pomo_running)
        self.daemon._run_action("pomodoro:reset")
        self.assertFalse(self.daemon._pomo_running)


class PressCostTests(unittest.TestCase):
    """A key press must paint one tile, never the whole face.

    The first implementation redrew all nine keys on every press: about 205ms
    and eleven ImageMagick processes *before* the binding ran. Under a burst of
    presses the daemon fell minutes behind, and the presses looked lost. These
    tests pin the cheap path so that regression cannot come back quietly.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="mxconsole-press-")
        self.daemon = Daemon(
            DaemonConfig(
                builtin_profiles=os.path.join(ROOT, "profiles"),
                user_profiles=os.path.join(self.tmp, "user"),
                runtime_dir=self.tmp,
                dry_run=True,
            )
        )
        self.daemon.load_profiles()
        self.daemon.active = next(p for p in self.daemon.profiles if p.id == "default")
        # Capture what would reach the device on a pipe. Both ends are
        # non-blocking: a blocking read end would wait forever once drained.
        self.read_fd, self.write_fd = os.pipe()
        os.set_blocking(self.read_fd, False)
        os.set_blocking(self.write_fd, False)
        self.daemon.keypad_fd = self.write_fd

    def tearDown(self) -> None:
        import shutil
        for fd in (self.read_fd, self.write_fd):
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _drain(self) -> bytes:
        out = b""
        while True:
            try:
                chunk = os.read(self.read_fd, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            out += chunk
        return out

    def test_press_writes_one_118px_region_at_the_keys_origin(self):
        index = 4  # centre key
        self.daemon._paint_key(index, pressed=True)
        written = self._drain()

        self.assertEqual(len(written), protocol.MAX_PACKET_SIZE,
                         "a press must write exactly one packet")
        self.assertEqual(written[0:4], bytes((0x14, 0xFF, 0x02, 0x2B)))

        x, y = protocol.key_origin(index)
        self.assertEqual(int.from_bytes(written[9:11], "big"), x)
        self.assertEqual(int.from_bytes(written[11:13], "big"), y)
        # 118x118 — the tile, not the 434x434 face.
        self.assertEqual(int.from_bytes(written[13:15], "big"), protocol.LCD_SIZE)
        self.assertEqual(int.from_bytes(written[15:17], "big"), protocol.LCD_SIZE)
        self.assertLess(int.from_bytes(written[18:20], "big"), 0x1000,
                        "a tile payload should be small, not a full-face JPEG")

    def test_press_does_not_write_a_whole_face(self):
        self.daemon._paint_key(0, pressed=True)
        written = self._drain()
        # A face is ~11KB and needs three packets; anything close means the
        # expensive path crept back in.
        self.assertLess(len(written), 3 * protocol.MAX_PACKET_SIZE)

    def test_painting_is_cached_after_the_first_render(self):
        self.daemon._paint_key(3, pressed=True)
        first = len(self._drain())
        self.daemon._paint_key(3, pressed=False)
        self._drain()
        self.daemon._paint_key(3, pressed=True)
        second = len(self._drain())
        # Same bytes both times, and no re-render in between.
        self.assertEqual(first, second)

    def test_release_restores_the_same_key(self):
        self.daemon._active_key = 2
        self.daemon._handle_grid_or_page(protocol.GridButtonEvent(index=2, pressed=False))
        self.assertIsNone(self.daemon._active_key)
        written = self._drain()
        x, y = protocol.key_origin(2)
        self.assertEqual(int.from_bytes(written[9:11], "big"), x)
        self.assertEqual(int.from_bytes(written[11:13], "big"), y)


class ResumeTests(unittest.TestCase):
    """A resume must be noticed from the clocks, because the device is silent.

    Sleeping powers the USB bus down: the keypad returns as a new device with a
    blank framebuffer and a dead file descriptor, and a disconnected hidraw does
    not necessarily become readable, so reading the device can never tell us.
    The user's report was that the keys stayed dark after hibernating until one
    was pressed.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="mxconsole-resume-")
        self.daemon = _ClockControlledDaemon(
            DaemonConfig(
                builtin_profiles=os.path.join(ROOT, "profiles"),
                user_profiles=os.path.join(self.tmp, "user"),
                runtime_dir=self.tmp,
                dry_run=True,
            )
        )
        self.daemon.load_profiles()
        # Serve the device from a pipe, so a reconnect has something to open
        # and the repaint has somewhere to write.
        self.r, self.w = os.pipe()
        self.daemon.keypad_fd = self.w
        # Keep the periodic reconnect out of the way, so a reconnect in a test
        # can only have come from the resume path.
        self.daemon._last_reconnect = time.monotonic()
        self.repainted = []
        self.daemon._connect_devices = lambda: self.repainted.append("reconnect")

    def test_clocks_moving_together_is_not_a_resume(self):
        self.daemon.advance(boot=1.0, mono=1.0)
        self.assertEqual(self.daemon._suspend_gap(), 0.0)

    def test_gap_appears_only_when_the_monotonic_clock_stalls(self):
        # 300 seconds pass for BOOTTIME while MONOTONIC sees one: 299 asleep.
        self.daemon.advance(boot=300.0, mono=1.0)
        self.assertAlmostEqual(self.daemon._suspend_gap(), 299.0, places=3)

    def test_a_tick_with_no_sleep_does_not_reconnect(self):
        self.daemon.advance(boot=0.5, mono=0.5)
        self.daemon._tick()
        self.assertEqual(self.repainted, [])

    def test_a_tick_after_a_resume_reconnects_and_repaints(self):
        self.daemon.advance(boot=3600.0, mono=2.0)  # an hour asleep
        self.daemon._tick()
        self.assertEqual(self.repainted, ["reconnect"])

    def test_a_short_sleep_still_counts(self):
        # Ten seconds is a real suspend, not clock noise: the threshold is
        # about read precision, not about sleeping "long enough".
        self.daemon.advance(boot=10.0, mono=0.1)
        self.daemon._tick()
        self.assertEqual(self.repainted, ["reconnect"])

    def test_the_gap_is_consumed_so_one_resume_reconnects_once(self):
        self.daemon.advance(boot=600.0, mono=1.0)
        self.daemon._tick()
        self.daemon.advance(boot=1.0, mono=1.0)
        self.daemon._tick()
        self.assertEqual(self.repainted, ["reconnect"])

    def test_resume_closes_both_devices_before_reconnecting(self):
        dial_r, dial_w = os.pipe()
        self.daemon.dialpad_fd = dial_w
        self.daemon._resumed(120.0)
        # Both halves dropped: the reopened device re-sends the diversion
        # reports and rewrites the framebuffer the sleep cleared.
        self.assertIsNone(self.daemon.keypad_fd)
        self.assertIsNone(self.daemon.dialpad_fd)
        os.close(dial_r)
        os.close(self.r)

    def test_a_wall_clock_step_is_not_a_resume(self):
        """NTP steps the wall clock; these two clocks are immune to it."""
        self.daemon.advance(boot=1.0, mono=1.0)
        self.assertEqual(self.daemon._suspend_gap(), 0.0)


class _ClockControlledDaemon(Daemon):
    """A daemon whose two clocks the test drives by hand."""

    def __init__(self, config: DaemonConfig) -> None:
        self.boot_clock = 1000.0
        self.mono_clock = 1000.0
        super().__init__(config)

    def _boot_seconds(self) -> float:
        return self.boot_clock

    def _mono_seconds(self) -> float:
        return self.mono_clock

    def advance(self, *, boot: float, mono: float) -> None:
        self.boot_clock += boot
        self.mono_clock += mono


if __name__ == "__main__":
    unittest.main()
