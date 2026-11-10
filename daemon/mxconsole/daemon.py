"""The daemon: one process that owns the console and keeps it in step.

Responsibilities, all in one loop:

* open the keypad and dialpad, and survive either being unplugged;
* read hidraw reports, decode them, and run the binding the active profile
  assigns to the control that moved;
* watch Hyprland's focused window and switch profiles when the user changes
  application, repainting the LCD keys to match;
* answer the plugin over a unix socket (status, profile switch, reload).

The loop is a single ``select`` over the device fds, the Hyprland event
socket, and the control socket, so nothing polls and nothing blocks on one
source while another has data.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import select
import socket
import time
from typing import Dict, List, Optional, Tuple

from . import device, protocol
from .actions import ActionRunner, MissingToolError
from .profiles import (
    DIALPAD_BUTTONS,
    Binding,
    Profile,
    ProfileError,
    load_profiles,
    match_profile,
)
from .render import Renderer, Theme, load_theme

log = logging.getLogger("mxconsole.daemon")

__all__ = ["Daemon", "DaemonConfig"]

# Hyprland publishes one JSON line per event on socket2; the focused window
# arrives as `activewindow>>class,title`.
_HYPR_ACTIVEWINDOW = "activewindow>>"

# Re-check for a replugged device this often while disconnected.
_RECONNECT_SECONDS = 2.0

# Any unaccounted-for gap at all means the machine slept: CLOCK_BOOTTIME and
# CLOCK_MONOTONIC differ only by time spent suspended, so this threshold is
# about clock_read noise (sub-millisecond) rather than about sleeping "long
# enough". A resume is a resume whether it lasted ten seconds or ten hours.
_RESUME_GAP_SECONDS = 1.0


def _describe(binding: Binding) -> str:
    """Short human description of a binding, for the log.

    A labelled binding uses its label; an unlabelled one would otherwise log as
    "?", which tells you nothing when the question is "what did that key just
    do?".
    """
    if binding.label:
        return binding.label
    if binding.shortcut:
        return binding.shortcut
    if binding.command:
        return " ".join(binding.command[:2])
    if binding.text:
        return f"text {binding.text[:20]!r}"
    return "?"


class DaemonConfig:
    """Where things live. Kept explicit so tests can point it at a tempdir."""

    def __init__(
        self,
        *,
        builtin_profiles: str,
        user_profiles: str,
        runtime_dir: str,
        theme_dir: Optional[str] = None,
        dry_run: bool = False,
    ) -> None:
        self.builtin_profiles = builtin_profiles
        self.user_profiles = user_profiles
        self.runtime_dir = runtime_dir
        self.theme_dir = theme_dir
        self.dry_run = dry_run

    @property
    def control_socket(self) -> str:
        return os.path.join(self.runtime_dir, "mxconsole.sock")

    @property
    def status_path(self) -> str:
        return os.path.join(self.runtime_dir, "mxconsole-status.json")


class Daemon:
    def __init__(self, config: DaemonConfig) -> None:
        self.config = config
        self.profiles: List[Profile] = []
        self.active: Optional[Profile] = None
        # A manual choice from the plugin pins a profile until the user
        # switches applications, which is how "pick RapidRAW now" is expected
        # to behave rather than snapping back on the next focus event.
        self.pinned: Optional[str] = None

        self.window_class = ""
        self.window_title = ""

        self.keypad_fd: Optional[int] = None
        self.dialpad_fd: Optional[int] = None
        self.keypad_path = ""
        self.dialpad_path = ""
        self.dialpad_name = ""

        self.decoder = protocol.Decoder()
        self.runner = ActionRunner(dry_run=config.dry_run)
        self.renderer = Renderer()

        self.control_sock: Optional[socket.socket] = None
        self.hypr_sock: Optional[socket.socket] = None
        self.hypr_buffer = b""

        self._running = False
        self._last_reconnect = 0.0
        # Leftover hi-res units per rotary control ("dial" / "wheel").
        self._pending_hi: Dict[str, int] = {}
        # Rotary controls which have proved they report a hi-res axis, so
        # their coarse twin can be ignored instead of double-counting.
        self._hires_seen: set[str] = set()
        # Two clocks, to notice a suspend. CLOCK_BOOTTIME counts while the
        # machine is asleep and CLOCK_MONOTONIC does not, so the difference
        # between how far each has moved since the last tick is exactly how
        # long the machine slept.
        self._last_boot = self._boot_seconds()
        self._last_mono = self._mono_seconds()
        self._active_key: Optional[int] = None
        # A permission failure will not fix itself within a session, so say it
        # once and then stop shouting: the user has to install the udev rule.
        self._permission_warned = False
        self._dialpad_permission_warned = False

    # ------------------------------------------------------------ lifecycle

    def load_profiles(self) -> None:
        os.makedirs(self.config.user_profiles, exist_ok=True)
        self.profiles = load_profiles(
            [self.config.builtin_profiles, self.config.user_profiles]
        )
        log.info("loaded %d profile(s)", len(self.profiles))
        self._reselect()

    def _reselect(self) -> None:
        if self.pinned:
            chosen = next((p for p in self.profiles if p.id == self.pinned), None)
        else:
            chosen = match_profile(self.profiles, self.window_class, self.window_title)
        if chosen is None and self.profiles:
            chosen = self.profiles[0]
        if chosen is not self.active:
            self.active = chosen
            if chosen is not None:
                log.info(
                    "profile -> %s (%s)",
                    chosen.id,
                    self.window_class or "no window",
                )
                self._repaint()
            # The plugin only ever sees this file, so a profile change that is
            # not published here never reaches the bar.
            self._write_status()

    # ---------------------------------------------------------------- setup

    def _open_control_socket(self) -> None:
        os.makedirs(self.config.runtime_dir, exist_ok=True)
        path = self.config.control_socket
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(path)
        os.chmod(path, 0o600)
        sock.listen(8)
        sock.setblocking(False)
        self.control_sock = sock

    def _close_control_socket(self) -> None:
        if self.control_sock is not None:
            self.control_sock.close()
            self.control_sock = None
        try:
            os.unlink(self.config.control_socket)
        except OSError:
            pass

    def _connect_hyprland(self) -> None:
        """Subscribe to Hyprland's event socket, if we can find it."""
        signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        candidates = [
            os.path.join(runtime, "hypr", signature, ".socket2.sock"),
            f"/tmp/hypr/{signature}/.socket2.sock",
        ]
        for path in candidates:
            if not signature or not os.path.exists(path):
                continue
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.connect(path)
                sock.setblocking(False)
                self.hypr_sock = sock
                log.info("following Hyprland window focus from %s", path)
                return
            except OSError:
                continue
        log.warning("Hyprland event socket not found; profile switching by window is off")
        self.hypr_sock = None

    def _connect_devices(self) -> None:
        if self.keypad_fd is None:
            node = device.find_keypad()
            if node is not None:
                try:
                    fd = os.open(node.path, os.O_RDWR | os.O_NONBLOCK)
                except PermissionError:
                    if not self._permission_warned:
                        log.error(
                            "cannot open %s: permission denied. Install the udev rule "
                            "(./install.sh) and replug the keypad.",
                            node.path,
                        )
                        self._permission_warned = True
                    fd = -1
                except OSError as exc:
                    log.warning("cannot open %s: %s", node.path, exc)
                    fd = -1
                if fd >= 0:
                    self.keypad_fd = fd
                    self.keypad_path = node.path
                    self._permission_warned = False
                    log.info("keypad connected on %s", node.path)
                    self._init_keypad()

        if self.dialpad_fd is None:
            dial = device.find_dialpad()
            if dial is not None:
                try:
                    fd = os.open(dial.path, os.O_RDONLY | os.O_NONBLOCK)
                except PermissionError:
                    if not self._dialpad_permission_warned:
                        log.error(
                            "found the dialpad at %s but cannot read it: permission "
                            "denied. Over Bluetooth there are no USB ids for the udev "
                            "rule to match, so it needs the name-based rule; re-run "
                            "./install.sh (or enable-device-access.sh) and replug.",
                            dial.path,
                        )
                        self._dialpad_permission_warned = True
                    fd = -1
                except OSError as exc:
                    log.warning("cannot open %s: %s", dial.path, exc)
                    fd = -1
                if fd >= 0:
                    self.dialpad_fd = fd
                    self.dialpad_path = dial.path
                    self.dialpad_name = dial.name
                    self._dialpad_permission_warned = False
                    log.info("dialpad connected on %s (%s)", dial.path, dial.name)
                    self._write_status()

    def _init_keypad(self) -> bool:
        """Send the diversion reports so the P buttons reach us."""
        if self.keypad_fd is None:
            return False
        ok = True
        for report in protocol.INIT_REPORTS:
            try:
                os.write(self.keypad_fd, report)
            except OSError as exc:
                log.warning("keypad init report failed: %s", exc)
                ok = False
        if ok:
            self.renderer.invalidate()
            self._repaint()
        return ok

    def _close_devices(self) -> None:
        if self.keypad_fd is not None:
            try:
                os.close(self.keypad_fd)
            except OSError:
                pass
            self.keypad_fd = None
        if self.dialpad_fd is not None:
            try:
                os.close(self.dialpad_fd)
            except OSError:
                pass
            self.dialpad_fd = None

    # ------------------------------------------------------------- drawing

    def _repaint(self, active_key: Optional[int] = None) -> None:
        if self.active is None or self.keypad_fd is None:
            return
        self._active_key = active_key
        try:
            face = self.renderer.face_for(self.active, active_key=active_key)
        except Exception as exc:  # rendering must never kill the loop
            log.warning("could not render the keypad face: %s", exc)
            return
        if face is None:
            return
        packets = protocol.screen_packets(face)
        try:
            for packet in packets:
                os.write(self.keypad_fd, packet)
        except OSError as exc:
            log.warning("could not upload the keypad face: %s", exc)

    # ---------------------------------------------------------------- input

    def _read_keypad(self) -> bool:
        """Read pending reports. Returns False when the node went away."""
        if self.keypad_fd is None:
            return False
        while True:
            try:
                data = os.read(self.keypad_fd, 256)
            except BlockingIOError:
                return True
            except OSError as exc:
                if exc.errno in (errno.ENODEV, errno.EIO):
                    return False
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return True
                log.warning("keypad read failed: %s", exc)
                return False
            if not data:
                return True
            log.debug("keypad report: %s", data[:8].hex(" "))
            for event in self.decoder.feed(data):
                self._handle_grid_or_page(event)

    def _paint_key(self, index: int, *, pressed: bool) -> None:
        """Upload a single key's tile.

        Deliberately cheap: a key press must not trigger a full-face redraw,
        because that blocks the device loop for long enough to drop the presses
        arriving behind it. The tile is uploaded at its framebuffer position,
        which is the coordinate space this region actually lands in.
        """
        if self.active is None or self.keypad_fd is None:
            return
        try:
            jpeg = self.renderer.tile_for(self.active, index, pressed=pressed)
        except Exception as exc:
            log.warning("could not render key %d: %s", index + 1, exc)
            return
        x, y = protocol.key_origin(index)
        packets = protocol.image_packets(x, y, protocol.LCD_SIZE, protocol.LCD_SIZE, jpeg)
        try:
            for packet in packets:
                os.write(self.keypad_fd, packet)
        except OSError as exc:
            log.warning("could not draw key %d: %s", index + 1, exc)

    def _handle_grid_or_page(self, event) -> None:
        if isinstance(event, protocol.PButtonEvent):
            if not event.pressed:
                return
            what = f"page P{event.which}"
            binding = self.active.page.get(f"p{event.which}", Binding()) if self.active else Binding()
        else:
            if not event.pressed:
                if self._active_key == event.index:
                    self._paint_key(event.index, pressed=False)
                    self._active_key = None
                return
            if self._active_key != event.index:
                if self._active_key is not None:
                    self._paint_key(self._active_key, pressed=False)
                self._active_key = event.index
                self._paint_key(event.index, pressed=True)
            what = f"key #{event.index + 1}"
            binding = self.active.binding_for_key(event.index) if self.active else Binding()

        self._run_binding(binding, what)

    def _read_dialpad(self) -> bool:
        if self.dialpad_fd is None:
            return False
        while True:
            try:
                data = os.read(self.dialpad_fd, 24 * 64)
            except BlockingIOError:
                return True
            except OSError:
                return False
            if not data:
                return True
            for ev_type, code, value in device.iter_events(data):
                if ev_type == device.EV_REL and value:
                    log.debug("dialpad raw rel: code=%d value=%d", code, value)
                    self._handle_rotation(code, value)
                elif ev_type == device.EV_KEY:
                    if value:
                        log.debug("dialpad raw key: code=%d value=%d", code, value)
                    self._handle_dialpad_key(code, value)

    def _handle_dialpad_key(self, code: int, value: int) -> None:
        """A dialpad button. The four round ones arrive as mouse side buttons."""
        if value != 1:  # 1 = press, 0 = release, 2 = autorepeat
            return
        name = device.dialpad_button_name(code)
        if name is None:
            # Log it rather than swallow it: if the dial's own press turns out
            # to have a code we do not know yet, this is how we find out.
            log.debug("dialpad key: unmapped code %d", code)
            return
        binding = self.active.binding_for_button(name) if self.active else Binding()
        self._run_binding(binding, f"dialpad {name}")

    def _handle_rotation(self, code: int, value: int) -> None:
        """Rotation from either rotary control: the big dial or the roller.

        The two are separate axes on the same node, so they get separate
        bindings rather than being collapsed into one "turn" action.
        """
        if self.active is None:
            return

        if code in device.HI_RES_AXES:
            control = "wheel" if code == device.REL_WHEEL_HI_RES else "dial"
            # Remember that this control really does report hi-res, so its
            # coarse twin can be ignored below.
            self._hires_seen.add(control)
            # Accumulate per control: mixing the dial's remainder with the
            # roller's would make both feel jumpy.
            pending = self._pending_hi.get(control, 0) + value
            section = self.active.wheel if control == "wheel" else self.active.dial
            steps = self.active.wheel_step if control == "wheel" else self.active.dial_step
            step_units = device.UNITS_PER_STEP * steps
            # Fire once per `steps` whole steps, so a slow turn stays smooth
            # instead of stepping and a fast one does not fire hundreds of
            # times.
            while abs(pending) >= step_units:
                direction = 1 if pending > 0 else -1
                pending -= direction * step_units
                binding = section.get("cw" if direction > 0 else "ccw", Binding())
                self._run_binding(binding, f"{control} {'cw' if direction > 0 else 'ccw'}")
            self._pending_hi[control] = pending
            return

        if code in device.DIAL_AXES or code in device.WHEEL_AXES:
            control = "wheel" if code in device.WHEEL_AXES else "dial"
            # The device reports a coarse step *and* its 120 hi-res units for
            # the same movement. Acting on both would double every step, so
            # once the hi-res axis has been seen, the coarse one is just the
            # echo of a turn the hi-res path already counted.
            if control in self._hires_seen:
                log.debug("dialpad: ignoring coarse %s echo (value %d)", control, value)
                return
            section = self.active.wheel if control == "wheel" else self.active.dial
            binding = section.get("cw" if value > 0 else "ccw", Binding())
            self._run_binding(binding, f"{control} {'cw' if value > 0 else 'ccw'}")
            return

        log.debug("dialpad axis: unmapped code %d value %d", code, value)

    def _run_binding(self, binding: Binding, what: str = "") -> None:
        if binding is None or binding.is_empty:
            if what:
                log.debug("%s: no binding", what)
            return
        try:
            ok = self.runner.run(binding)
            log.debug("%s -> %s (%s)", what, _describe(binding), "ran" if ok else "no-op")
        except MissingToolError as exc:
            log.warning("%s: %s", what, exc)

    # ------------------------------------------------------------ hyprland

    def _read_hyprland(self) -> None:
        if self.hypr_sock is None:
            return
        try:
            chunk = self.hypr_sock.recv(8192)
        except BlockingIOError:
            return
        except OSError:
            self.hypr_sock.close()
            self.hypr_sock = None
            return
        if not chunk:
            self.hypr_sock.close()
            self.hypr_sock = None
            return

        self.hypr_buffer += chunk
        while b"\n" in self.hypr_buffer:
            line, _, self.hypr_buffer = self.hypr_buffer.partition(b"\n")
            text = line.decode("utf-8", "replace")
            if not text.startswith(_HYPR_ACTIVEWINDOW):
                continue
            payload = text[len(_HYPR_ACTIVEWINDOW) :]
            # Format is "CLASS,TITLE"; the title may itself contain commas.
            window_class, _, window_title = payload.partition(",")
            self.window_class = window_class.strip()
            self.window_title = window_title.strip()
            if self.pinned:
                # A focus change means the user moved on, so drop the pin.
                self.pinned = None
            self._reselect()

    # --------------------------------------------------------------- status

    def status(self) -> Dict[str, object]:
        return {
            "running": True,
            "keypad": {
                "connected": self.keypad_fd is not None,
                "path": self.keypad_path,
            },
            "dialpad": {
                "connected": self.dialpad_fd is not None,
                "path": self.dialpad_path,
                "name": self.dialpad_name,
            },
            "profile": self.active.id if self.active else None,
            "profileName": self.active.name if self.active else None,
            "pinned": self.pinned,
            "window": {"class": self.window_class, "title": self.window_title},
            "profiles": [
                {"id": p.id, "name": p.name, "builtin": p.builtin} for p in self.profiles
            ],
            "keys": self._keys_for_status(),
            "buttons": self._buttons_for_status(),
            "wtype": self.runner.available,
        }

    def _keys_for_status(self) -> List[Dict[str, str]]:
        if self.active is None:
            return []
        return [
            {
                "index": str(index),
                "label": self.active.binding_for_key(index).label,
            }
            for index in range(protocol.KEY_COUNT)
        ]

    def _buttons_for_status(self) -> List[Dict[str, str]]:
        if self.active is None:
            return []
        return [
            {"name": name, "label": self.active.binding_for_button(name).label}
            for name in DIALPAD_BUTTONS
        ]

    def _write_status(self) -> None:
        """Mirror state to a small JSON file the plugin can read cheaply."""
        tmp = self.config.status_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.status(), handle)
            # The status names the focused window's title, so keep it private.
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.config.status_path)
        except OSError as exc:
            log.debug("could not write status file: %s", exc)

    # ------------------------------------------------------------------ ipc

    def _accept(self) -> None:
        if self.control_sock is None:
            return
        try:
            conn, _ = self.control_sock.accept()
        except BlockingIOError:
            return
        except OSError:
            return
        with conn:
            conn.settimeout(2.0)
            try:
                raw = conn.recv(65536)
                request = json.loads(raw.decode("utf-8") or "{}")
            except (OSError, ValueError):
                return
            try:
                reply = self._dispatch(request)
            except Exception as exc:
                log.warning("control request failed: %s", exc)
                reply = {"ok": False, "error": str(exc)}
            try:
                conn.sendall(json.dumps(reply).encode("utf-8"))
            except OSError:
                pass
        self._write_status()

    def _dispatch(self, request: Dict[str, object]) -> Dict[str, object]:
        command = str(request.get("command", ""))

        if command == "status":
            return {"ok": True, "status": self.status()}

        if command == "set-profile":
            wanted = request.get("id")
            if wanted in (None, "", "auto"):
                self.pinned = None
                self._reselect()
                return {"ok": True, "profile": self.active.id if self.active else None}
            profile = next((p for p in self.profiles if p.id == wanted), None)
            if profile is None:
                return {"ok": False, "error": f"unknown profile: {wanted}"}
            self.pinned = profile.id
            self._reselect()
            return {"ok": True, "profile": profile.id}

        if command == "reload":
            try:
                self.load_profiles()
            except ProfileError as exc:
                return {"ok": False, "error": str(exc)}
            self.renderer = Renderer(Theme(load_theme(self.config.theme_dir)))
            self._repaint()
            return {"ok": True, "profiles": len(self.profiles)}

        if command == "identify":
            # Light every key in turn so a user can confirm which is which.
            for index in range(protocol.KEY_COUNT):
                self._repaint(index)
                time.sleep(0.08)
            self._repaint(None)
            return {"ok": True}

        if command == "repaint":
            # The same path a resume takes, on demand: used to check a fix, to
            # recover by hand, and to prove the reconnect really repaints.
            self._reconnect_console()
            return {
                "ok": True,
                "keypad": self.keypad_fd is not None,
                "dialpad": self.dialpad_fd is not None,
            }

        return {"ok": False, "error": f"unknown command: {command}"}

    # ------------------------------------------------------------------ run

    def run(self) -> None:
        self._running = True
        self.load_profiles()
        self.renderer = Renderer(Theme(load_theme(self.config.theme_dir)))
        self._open_control_socket()
        self._connect_hyprland()
        self._connect_devices()
        self._write_status()

        log.info("mxconsole daemon ready")
        try:
            while self._running:
                self._tick()
        finally:
            self._shutdown()

    def _tick(self) -> None:
        # Checked first, because a resume invalidates the devices: everything
        # below would otherwise work off dead file descriptors and an unlit
        # keypad until something else happened to go wrong.
        gap = self._suspend_gap()
        if gap >= _RESUME_GAP_SECONDS:
            self._resumed(gap)

        now = time.monotonic()
        if now - self._last_reconnect >= _RECONNECT_SECONDS:
            self._last_reconnect = now
            # One pass covers all three, so a replug reconnects both halves at
            # the same moment instead of two timers racing each other.
            if self.keypad_fd is None or self.dialpad_fd is None:
                self._connect_devices()
            if self.hypr_sock is None:
                self._connect_hyprland()

        readers: List[Tuple[int, str]] = []
        if self.keypad_fd is not None:
            readers.append((self.keypad_fd, "keypad"))
        if self.dialpad_fd is not None:
            readers.append((self.dialpad_fd, "dialpad"))
        if self.hypr_sock is not None:
            readers.append((self.hypr_sock.fileno(), "hypr"))
        if self.control_sock is not None:
            readers.append((self.control_sock.fileno(), "control"))

        if not readers:
            time.sleep(0.2)
            return

        try:
            ready, _, _ = select.select([fd for fd, _ in readers], [], [], 1.0)
        except InterruptedError:
            return
        except OSError:
            return

        for fd in ready:
            kind = next((k for f, k in readers if f == fd), "")
            if kind == "keypad" and not self._read_keypad():
                self._lose_keypad()
            elif kind == "dialpad" and not self._read_dialpad():
                self._lose_dialpad()
            elif kind == "hypr":
                self._read_hyprland()
            elif kind == "control":
                self._accept()

    def _boot_seconds(self) -> float:
        """Time since boot including suspend — keeps counting while asleep."""
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    def _mono_seconds(self) -> float:
        """Time since boot excluding suspend — stops while asleep."""
        return time.monotonic()

    def _suspend_gap(self) -> float:
        """Seconds the machine spent asleep since this was last asked.

        The device gives no signal of its own: a hidraw node whose USB device
        re-enumerated somewhere else does not necessarily become readable, so
        the daemon can sit forever on a dead descriptor with a dark keypad and
        never be told. Two clocks answer it instead — CLOCK_BOOTTIME counts
        through a suspend and CLOCK_MONOTONIC does not, so the difference
        between how far each moved is exactly the sleep. Deliberately not the
        wall clock, which also jumps on an NTP correction, and that is not a
        resume.
        """
        boot = self._boot_seconds()
        mono = self._mono_seconds()
        gap = (boot - self._last_boot) - (mono - self._last_mono)
        self._last_boot = boot
        self._last_mono = mono
        return gap

    def _resumed(self, gap: float) -> None:
        """Put the console back after the machine has slept."""
        log.info(
            "resumed from sleep (%.0fs unaccounted for); reconnecting the console", gap
        )
        self._reconnect_console()

    def _reconnect_console(self) -> None:
        """Drop both device halves and take them back, repainting on the way.

        Reconnecting is not merely a retry. Sleeping powers the USB bus down,
        so the keypad returns as a new device with a blank framebuffer and no
        memory of the diversion reports that make the P buttons reach us —
        reopening is what re-sends those and rewrites the keys.
        """
        self._close_devices()
        self.renderer.invalidate()
        self._connect_devices()

    def _lose_keypad(self) -> None:
        log.info("keypad disconnected")
        if self.keypad_fd is not None:
            try:
                os.close(self.keypad_fd)
            except OSError:
                pass
        self.keypad_fd = None
        self.keypad_path = ""
        self.renderer.invalidate()
        self._write_status()

    def _lose_dialpad(self) -> None:
        log.info("dialpad disconnected")
        if self.dialpad_fd is not None:
            try:
                os.close(self.dialpad_fd)
            except OSError:
                pass
        self.dialpad_fd = None
        self.dialpad_path = ""
        self.dialpad_name = ""
        self._pending_hi.clear()
        # A different unit may not report hi-res at all, so relearn it.
        self._hires_seen.clear()
        self._write_status()

    def _shutdown(self) -> None:
        self._close_devices()
        self._close_control_socket()
        if self.hypr_sock is not None:
            self.hypr_sock.close()
            self.hypr_sock = None

    def stop(self) -> None:
        self._running = False
