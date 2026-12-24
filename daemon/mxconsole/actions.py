"""Executing a binding: sending a chord, running a command, or typing text.

Everything here shells out to small, well-understood tools rather than
injecting input itself:

* **wtype** sends key chords and text over the Wayland virtual-keyboard
  protocol, which is what Hyprland listens to.
* **subprocess** runs a ``command`` binding detached, so a slow action never
  stalls the device loop.

Chords are passed to wtype as an argv array (``-M``/``-k``/``-m``), never
through a shell, so nothing in a profile can turn into shell syntax.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from typing import List, Optional, Sequence

from .device import VirtualKeyboard
from .profiles import Binding, parse_chord

log = logging.getLogger("mxconsole.actions")

__all__ = ["ActionRunner", "MissingToolError"]

# wtype's modifier flags. `-M` presses, `-m` releases; wtype releases anything
# still held when it exits, but being explicit keeps chords from leaking into
# the next keystroke.
_KEY_PRESS = "-k"


class MissingToolError(RuntimeError):
    """A binding needed an external tool that is not installed."""


class ActionRunner:
    """Runs bindings against the focused window."""

    def __init__(
        self,
        wtype: str = "wtype",
        dry_run: bool = False,
        keyboard: Optional[VirtualKeyboard] = None,
    ) -> None:
        self._wtype = shutil.which(wtype) or ""
        self._dry_run = dry_run
        self._keyboard = keyboard
        if not self._wtype and not (keyboard and keyboard.available) and not dry_run:
            log.warning("neither /dev/uinput nor wtype available; key bindings will not fire")

    @property
    def available(self) -> bool:
        return bool(self._wtype) or bool(self._keyboard and self._keyboard.available) or self._dry_run

    def run(self, binding: Binding) -> bool:
        """Execute one binding. Returns False when it had nothing to do."""
        if binding.is_empty:
            return False
        if binding.shortcut is not None:
            return self.send_chord(binding.shortcut)
        if binding.text is not None:
            return self.type_text(binding.text)
        if binding.command is not None:
            return self.run_command(binding.command)
        return False

    # ------------------------------------------------------------ chords

    def send_chord(self, chord: str) -> bool:
        mods, key = parse_chord(chord)
        # Prefer real evdev keycodes over /dev/uinput when available: wtype
        # maps every key to evdev keycode 1 (KEY_ESC), which breaks WebKitGTK
        # / Tauri apps (e.g. RapidRAW) that inspect KeyboardEvent.code.
        if self._keyboard is not None and self._keyboard.available:
            if self._keyboard.send_chord(mods, key):
                return True
        argv = self._chord_argv(mods, key)
        return self._spawn("chord", argv)

    @staticmethod
    def _chord_argv(mods: Sequence[str], key: str) -> List[str]:
        argv: List[str] = []
        for mod in mods:
            argv += ["-M", mod]
        argv += [_KEY_PRESS, key]
        for mod in reversed(mods):
            argv += ["-m", mod]
        return argv

    def type_text(self, text: str) -> bool:
        if not text:
            return False
        # "-" makes wtype read the payload from stdin, so text with quotes,
        # newlines or leading dashes cannot be mistaken for options.
        return self._spawn("text", ["-"], stdin=text.encode("utf-8"))

    # ---------------------------------------------------------- commands

    def run_command(self, argv: Sequence[str]) -> bool:
        if not argv:
            return False
        return self._spawn("command", list(argv), detached=True)

    # ------------------------------------------------------------- plumbing

    def _spawn(
        self,
        kind: str,
        argv: List[str],
        *,
        stdin: Optional[bytes] = None,
        detached: bool = False,
    ) -> bool:
        needs_wtype = kind in ("chord", "text")
        if needs_wtype:
            if not self._wtype:
                if self._dry_run:
                    log.info("[dry-run] would send %s: %s", kind, argv)
                    return True
                raise MissingToolError(
                    f"{kind} binding needs 'wtype' (package: wtype)"
                )
            argv = [self._wtype, *argv]

        if self._dry_run:
            log.info("[dry-run] would run %s: %s", kind, argv)
            return True

        try:
            if stdin is not None:
                subprocess.run(
                    argv,
                    input=stdin,
                    check=False,
                    timeout=5,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
            else:
                subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=detached,
                )
        except FileNotFoundError:
            raise MissingToolError(f"{kind} binding needs {argv[0]!r}, which is not installed")
        except subprocess.SubprocessError as exc:
            log.warning("%s binding failed: %s", kind, exc)
            return False
        return True
