"""Integration test: does the daemon really follow the focused window?

Runs the real daemon against a stand-in for Hyprland's event socket, pushes
`activewindow<...>` events the way the compositor would, and asserts that the
daemon picks the matching profile and publishes it in its status file.

This exercises the part a unit test cannot: the socket read, the line
splitting, the profile re-selection, and the status-file write, all together.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DAEMON_BIN = os.path.join(ROOT, "daemon", "bin", "mxconsole-daemon")
PROFILES = os.path.join(ROOT, "profiles")


class WindowFollowingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="mxconsole-it-")
        self.runtime = os.path.join(self.tmp, "run")
        os.makedirs(self.runtime)

        # Hyprland is expected at $XDG_RUNTIME_DIR/hypr/<sig>/.socket2.sock
        self.sig = "test-signature"
        self.hyprdir = os.path.join(self.runtime, "hypr", self.sig)
        os.makedirs(self.hyprdir)
        self.hypr_path = os.path.join(self.hyprdir, ".socket2.sock")

        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.hypr_path)
        self.server.listen(1)

        self.env = dict(os.environ)
        self.env.update(
            XDG_RUNTIME_DIR=self.runtime,
            HYPRLAND_INSTANCE_SIGNATURE=self.sig,
        )
        self.proc = subprocess.Popen(
            [
                sys.executable, DAEMON_BIN,
                "--dry-run",
                "--profiles", PROFILES,
                "--user-profiles", os.path.join(self.tmp, "user"),
                "--runtime-dir", self.runtime,
            ],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        self.conn = None
        self._wait_for(lambda: self._accept_or_status(), timeout=10)

    def _accept_or_status(self) -> bool:
        if self.conn is not None:
            return True
        self.server.settimeout(0.2)
        try:
            self.conn, _ = self.server.accept()
            return True
        except (socket.timeout, BlockingIOError):
            return os.path.exists(os.path.join(self.runtime, "mxconsole-status.json"))

    def _wait_for(self, predicate, timeout=5.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def tearDown(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        if self.conn:
            self.conn.close()
        self.server.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------------- helpers

    def _emit(self, line: str) -> None:
        """Send one compositor event line to the daemon."""
        assert self.conn is not None, "daemon never connected to the Hyprland socket"
        self.conn.sendall((line + "\n").encode())

    def _status(self) -> dict:
        path = os.path.join(self.runtime, "mxconsole-status.json")
        try:
            with open(path) as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}

    def _wait_profile(self, expected: str, timeout=3.0) -> bool:
        return self._wait_for(lambda: self._status().get("profile") == expected, timeout)

    # ------------------------------------------------------------------ tests

    def test_connects_to_hyprland_socket(self):
        self.assertIsNotNone(self.conn, "daemon did not subscribe to the event socket")

    def test_focusing_rapidraw_selects_its_profile(self):
        self._emit("activewindow>>rapidraw,RapidRAW")
        self.assertTrue(self._wait_profile("rapidraw"),
                        f"status was {self._status().get('profile')}")

    def test_focusing_digikam_matches_reverse_domain_class(self):
        self._emit("activewindow>>org.kde.digikam,digiKam")
        self.assertTrue(self._wait_profile("digikam"),
                        f"status was {self._status().get('profile')}")

    def test_unknown_app_falls_back_to_default(self):
        self._emit("activewindow>>rapidraw,RapidRAW")
        self.assertTrue(self._wait_profile("rapidraw"))
        self._emit("activewindow>>firefox,Mozilla Firefox")
        self.assertTrue(self._wait_profile("default"),
                        f"status was {self._status().get('profile')}")

    def test_profile_switch_updates_the_key_labels(self):
        self._emit("activewindow>>rapidraw,RapidRAW")
        self.assertTrue(self._wait_profile("rapidraw"))
        status = self._status()
        labels = [k["label"] for k in status["keys"]]
        self.assertEqual(labels[0], "Undo")
        self.assertEqual(len(labels), 9)

        self._emit("activewindow>>org.kde.digikam,digiKam")
        self.assertTrue(self._wait_profile("digikam"))
        labels = [k["label"] for k in self._status()["keys"]]
        # digiKam's first key is also Undo, but its page buttons differ, so
        # compare something that actually changes between the two profiles.
        self.assertEqual(labels[2], "Previous")

    def test_title_containing_commas_is_handled(self):
        # Hyprland joins class and title with a comma, and titles may contain
        # their own commas; the class must still parse correctly.
        self._emit("activewindow>>rapidraw,photo.cr3 — edit, crop, export")
        self.assertTrue(self._wait_profile("rapidraw"))


if __name__ == "__main__":
    unittest.main()
