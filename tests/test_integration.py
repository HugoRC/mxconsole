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
        self._emit("activewindow>>org.example.notepad,Untitled")
        self.assertTrue(self._wait_profile("default"),
                        f"status was {self._status().get('profile')}")

    def test_focusing_new_v3_profiles(self):
        for wclass, expected in (
            ("firefox", "firefox"),
            ("org.kde.kdenlive", "kdenlive"),
            ("omaview", "omaview"),
            ("obsidian", "obsidian"),
        ):
            self._emit(f"activewindow>>{wclass},{expected}")
            self.assertTrue(
                self._wait_profile(expected),
                f"{wclass} expected {expected}, got {self._status().get('profile')}",
            )

    def test_profile_switch_updates_the_key_labels(self):
        self._emit("activewindow>>rapidraw,RapidRAW")
        self.assertTrue(self._wait_profile("rapidraw"))
        status = self._status()
        labels = [k["label"] for k in status["keys"]]
        self.assertEqual(labels[0], "Speed Edit")
        self.assertEqual(len(labels), 9)

        self._emit("activewindow>>org.kde.digikam,digiKam")
        self.assertTrue(self._wait_profile("digikam"))
        labels = [k["label"] for k in self._status()["keys"]]
        # digiKam's first page is Selección, so key #1 is 1 Estrella and #3 is 3 Estrellas.
        self.assertEqual(labels[0], "1 Estrella")
        self.assertEqual(labels[2], "3 Estrellas")

    def test_focusing_darktable_selects_its_profile(self):
        self._emit("activewindow>>org.darktable.darktable,darktable")
        self.assertTrue(self._wait_profile("darktable"),
                        f"status was {self._status().get('profile')}")

    def test_title_containing_commas_is_handled(self):
        # Hyprland joins class and title with a comma, and titles may contain
        # their own commas; the class must still parse correctly.
        self._emit("activewindow>>rapidraw,photo.cr3 — edit, crop, export")
        self.assertTrue(self._wait_profile("rapidraw"))

    def test_quickshell_overlay_focus_preserves_app_profile(self):
        self._emit("activewindow>>rapidraw,RapidRAW")
        self.assertTrue(self._wait_profile("rapidraw"))
        # Opening BarWidget popup or Actions Ring makes Hyprland report org.quickshell;
        # the daemon must keep rapidraw active instead of dropping back to default.
        self._emit("activewindow>>org.quickshell,")
        time.sleep(0.15)
        self.assertEqual(self._status().get("profile"), "rapidraw")

    def test_browser_tab_subprofiles_switch_automatically_by_title(self):
        self._emit("activewindow>>firefox,Noticias — Mozilla Firefox")
        self._emit("activewindowv2>>55673aeec670")
        self.assertTrue(self._wait_profile("firefox"))

        self._emit("activewindow>>firefox,Edición RAW en Linux — YouTube — Mozilla Firefox")
        self.assertTrue(self._wait_profile("youtube"))

        self._emit("activewindow>>firefox,Prototipo — Figma — Mozilla Firefox")
        self.assertTrue(self._wait_profile("webapp-design"))

        # Dynamic SPA tab/title changes inside the focused browser window emit windowtitlev2>>
        self._emit("windowtitlev2>>55673aeec670,Inicio / X — Mozilla Firefox")
        self.assertTrue(self._wait_profile("x-social"))

        self._emit("windowtitlev2>>55673aeec670,Google Gemini — Mozilla Firefox")
        self.assertTrue(self._wait_profile("gemini-ai"))

        # Title changes from an unfocused background window must NOT hijack the active profile
        self._emit("windowtitlev2>>deadbeef9999,Curso RAW — YouTube — Mozilla Firefox")
        time.sleep(0.15)
        self.assertEqual(self._status().get("profile"), "gemini-ai")

        self._emit("windowtitlev2>>55673aeec670,Noticias — Mozilla Firefox")
        self.assertTrue(self._wait_profile("firefox"))


if __name__ == "__main__":
    unittest.main()
