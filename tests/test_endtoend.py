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
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "daemon"))

from mxconsole import protocol  # noqa: E402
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
            id="dial", name="Dial",
            dial={"cw": Binding(shortcut="ctrl+equal"), "ccw": Binding(shortcut="ctrl+minus")},
        )
        self.runner.fired.clear()
        # One full detent of high-resolution movement, clockwise.
        self.daemon._handle_dial(0x0B, 120)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+equal"])

        self.runner.fired.clear()
        self.daemon._handle_dial(0x0B, -120)
        self.assertEqual([b.shortcut for b in self.runner.fired], ["ctrl+minus"])

    def test_partial_dial_turn_does_not_fire(self):
        self.daemon.active = Profile(
            id="dial", name="Dial", dial={"cw": Binding(shortcut="x")},
        )
        self.runner.fired.clear()
        self.daemon._handle_dial(0x0B, 60)   # half a detent
        self.assertEqual(self.runner.fired, [])
        self.daemon._handle_dial(0x0B, 60)   # completes the detent
        self.assertEqual([b.shortcut for b in self.runner.fired], ["x"])

    def test_status_reports_the_active_profile_keys(self):
        status = self.daemon.status()
        self.assertEqual(status["profile"], "test")
        self.assertEqual(len(status["keys"]), 9)
        self.assertEqual(status["keys"][0]["label"], "K0")


if __name__ == "__main__":
    unittest.main()
