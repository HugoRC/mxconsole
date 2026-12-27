"""The daemon: one process that owns the console and keeps it in step.

Responsibilities, all in one loop:

* open the keypad (HID++ 4.5 brightness + LCD + buttons) and dialpad
  (with EVIOCGRAB + BLE battery readout), surviving unplug & suspend;
* run shortcuts (via /dev/uinput VirtualKeyboard), smooth wheel scroll
  (VirtualWheel), commands, text, multi-step Smart Actions (macros),
  Multi-Toggle sequential keys, Hold-and-Turn dial clutch, folders,
  nested Actions Ring sub-menus, and short/long-press bindings;
* watch Hyprland's focused window, session lock (auto-dimming the LCD),
  Omarchy's active theme, live toggle states, and live LCD telemetry widgets
  (dial_mode, volume, brightness, pomodoro, system CPU/RAM, clock, superwhisper);
* answer the plugin and CLI over a unix socket.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import select
import shutil
import socket
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from . import device, protocol
from .actions import ActionRunner, MissingToolError
from .i18n import (
    LANGUAGE_MODES,
    detect_language,
    month_name,
    omarchy_language_path,
    translate_catalog,
    translate_label,
    ui_text,
)
from .profiles import (
    ACTION_CATALOG,
    DIALPAD_BUTTONS,
    Binding,
    Profile,
    ProfileError,
    _binding_from,
    create_profile_for_window,
    delete_user_profile,
    export_profile_pack,
    import_profile_pack,
    load_profiles,
    match_profile,
    save_profile,
    with_added_folder,
    with_added_page,
    with_removed_folder,
    with_removed_page,
    with_renamed_page,
    with_swapped_keys,
    with_updated_accel,
    with_updated_button,
    with_updated_dial_mode_trigger,
    with_updated_key,
    with_updated_ring_item,
    with_updated_step,
    with_updated_wheel,
)
from .render import ICONS, Renderer, Theme, WidgetData, load_theme, resolve_icon

log = logging.getLogger("mxconsole.daemon")

__all__ = ["Daemon", "DaemonConfig"]

_HYPR_ACTIVEWINDOW = "activewindow>>"
_HYPR_ACTIVEWINDOW_V2 = "activewindowv2>>"
_HYPR_WINDOWTITLE_V2 = "windowtitlev2>>"


def _norm_addr(addr: str) -> str:
    cleaned = addr.strip().lower()
    return cleaned[2:] if cleaned.startswith("0x") else cleaned
_RECONNECT_SECONDS = 2.0
_RESUME_GAP_SECONDS = 1.0
_LONG_PRESS_SECONDS = 0.35
_BATTERY_POLL_SECONDS = 60.0
_LIVE_STATE_POLL_SECONDS = 2.0
_POMODORO_TOTAL_SECONDS = 25 * 60

_SPANISH_MONTHS = (
    "Ene", "Feb", "Mar", "Abr", "May", "Jun",
    "Jul", "Ago", "Sep", "Oct", "Nov", "Dic",
)

_BROWSER_CLASSES = frozenset({
    "firefox",
    "firefox-esr",
    "firefox-developer-edition",
    "zen",
    "zen-browser",
    "librewolf",
    "floorp",
    "waterfox",
    "chromium",
    "google-chrome",
    "brave-browser",
    "brave",
    "vivaldi-stable",
    "vivaldi",
    "opera",
    "helium",
    "epiphany",
})
_SCROLL_BURST_RESET_SECONDS = 0.6


def _safe_scroll_target(
    window: Dict[str, Any],
    cursor: Tuple[int, int],
) -> Optional[Tuple[int, int]]:
    """Return a target ``(x, y)`` inside the active window's main content area
    if ``cursor`` is outside the window or parked over a browser sidebar/chrome,
    otherwise return ``None`` (leave the cursor untouched).
    """
    at = window.get("at")
    size = window.get("size")
    if not (isinstance(at, list) and len(at) >= 2 and isinstance(size, list) and len(size) >= 2):
        return None
    wx, wy = int(at[0]), int(at[1])
    ww, wh = int(size[0]), int(size[1])
    if ww < 120 or wh < 120:
        return None

    wclass = str(window.get("class") or "").strip().lower()
    base_class = wclass.rsplit(".", 1)[-1]
    is_browser = wclass in _BROWSER_CLASSES or base_class in _BROWSER_CLASSES

    if is_browser:
        left_margin = min(320, int(ww * 0.20))
        right_margin = min(460, int(ww * 0.25))
        top_margin = min(150, int(wh * 0.16))
        bottom_margin = 24
    else:
        left_margin = 24
        right_margin = 24
        top_margin = 24
        bottom_margin = 24

    x1 = wx + left_margin
    x2 = wx + ww - right_margin
    y1 = wy + top_margin
    y2 = wy + wh - bottom_margin
    if x2 <= x1:
        x1, x2 = wx + ww // 3, wx + (2 * ww) // 3
    if y2 <= y1:
        y1, y2 = wy + wh // 3, wy + (2 * wh) // 3

    cx, cy = int(cursor[0]), int(cursor[1])
    if x1 <= cx <= x2 and y1 <= cy <= y2:
        return None
    return ((x1 + x2) // 2, (y1 + y2) // 2)


def _describe(binding: Binding) -> str:
    if binding.label:
        return binding.label
    if binding.widget:
        return f"widget:{binding.widget}"
    if binding.shortcut:
        return binding.shortcut
    if binding.action:
        return binding.action
    if binding.macro:
        return f"macro ({len(binding.macro)})"
    if binding.cycle:
        return f"cycle ({len(binding.cycle)})"
    if binding.submenu:
        return f"submenu ({len(binding.submenu)})"
    if binding.command:
        return " ".join(binding.command[:2])
    if binding.text:
        return f"text {binding.text[:20]!r}"
    return ""


def _read_cpu_times() -> Tuple[int, int]:
    """Return ``(idle, total)`` CPU jiffies from ``/proc/stat`` (0 subprocesses)."""
    try:
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            first = handle.readline()
        parts = [int(x) for x in first.split()[1:9]]
        if len(parts) >= 4:
            idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
            return idle, sum(parts)
    except (OSError, ValueError):
        pass
    return 0, 0


def _read_ram_percent() -> int:
    """Return used RAM percentage (0..100) from ``/proc/meminfo`` (0 subprocesses)."""
    try:
        total = 0
        avail = 0
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail = int(line.split()[1])
                if total and avail:
                    break
        if total > 0:
            return max(0, min(100, round((total - avail) * 100 / total)))
    except (OSError, ValueError):
        pass
    return 0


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

    @property
    def settings_path(self) -> str:
        return os.path.join(os.path.dirname(self.user_profiles), "settings.json")

    @property
    def icons_dir(self) -> str:
        return os.path.join(os.path.dirname(self.user_profiles), "icons")


class Daemon:
    def __init__(self, config: DaemonConfig) -> None:
        self.config = config
        self.profiles: List[Profile] = []
        self.active: Optional[Profile] = None
        self.pinned: Optional[str] = None

        self.window_class = ""
        self.window_title = ""
        self.window_address = ""
        self._last_focus_ignored = False

        # Per-profile remembered page, folder, dial mode, and multi-toggle cycle index.
        self._page_by_profile: Dict[str, int] = {}
        self._folder_by_profile: Dict[str, Optional[str]] = {}
        self._dial_mode_by_profile: Dict[str, int] = {}
        self._cycle_state: Dict[Tuple[str, int, str, int], int] = {}

        self.keypad_fd: Optional[int] = None
        self.dialpad_fd: Optional[int] = None
        self.keypad_path = ""
        self.dialpad_path = ""
        self.dialpad_name = ""
        self.dialpad_serial = ""
        self.dialpad_battery: Optional[int] = None
        self._last_battery_poll = 0.0

        # HID++ 0x8040 LCD brightness & display language state
        self._brightness_feat_idx: Optional[int] = None
        self.brightness: int = 75
        self.language_mode: str = "auto"
        self.language: str = detect_language("auto")
        self._lang_sig: Optional[Tuple[str, int]] = None
        self._session_locked = False
        self._session_lock_verified = True
        self._lock_warned = False
        self._saved_brightness: Optional[int] = None

        # Long-press and Hold-and-Turn (Dial clutch) tracking
        self._pending_long: Dict[str, Tuple[float, Binding, str]] = {}
        self._pending_short_only: Dict[str, Tuple[Binding, str]] = {}
        self._long_fired: set[str] = set()
        self._held_buttons: Dict[str, Binding] = {}
        self._clutch_used: set[str] = set()

        # Non-blocking Smart Action (macro) step queue: list of (run_at, step_dict)
        self._macro_queue: List[Tuple[float, Dict[str, Any]]] = []

        # Actions Ring radial overlay state (with nested sub-ring stack)
        self._ring_open = False
        self._ring_index = 0
        self._ring_x = 0
        self._ring_y = 0
        self._ring_monitor = ""
        self._ring_pending_hi = 0
        # Stack entries: (submenu_title, submenu_items, parent_selected_index)
        self._ring_stack: List[Tuple[str, Tuple[Binding, ...], int]] = []

        # Live system states & live LCD widget metrics
        self._live_states: Dict[str, bool] = {}
        self._last_state_poll = 0.0
        self._last_fast_tick = 0.0
        self._vol_pct: int = 50
        self._vol_muted: bool = False
        self._cpu_prev: Tuple[int, int] = _read_cpu_times()
        self._cpu_pct: int = 0
        self._ram_pct: int = 0
        self._sw_phase: str = "idle"
        self._clock_hm: str = ""

        # Pomodoro focus timer state
        self._pomo_running: bool = False
        self._pomo_remaining: int = _POMODORO_TOTAL_SECONDS
        self._pomo_end_mono: float = 0.0
        self._pomo_done: bool = False

        # Dial acceleration timestamp
        self._last_dial_ts = 0.0

        self.decoder = protocol.Decoder()
        self.virtual_keyboard = device.VirtualKeyboard(dry_run=config.dry_run)
        self.runner = ActionRunner(dry_run=config.dry_run, keyboard=self.virtual_keyboard)
        self.virtual_wheel = device.VirtualWheel(dry_run=config.dry_run)
        self.renderer = Renderer()

        self.control_sock: Optional[socket.socket] = None
        self.hypr_sock: Optional[socket.socket] = None
        self.hypr_buffer = b""

        self._running = False
        self._last_reconnect = 0.0
        self._pending_hi: Dict[str, int] = {}
        self._hires_seen: set[str] = set()
        self._last_boot = self._boot_seconds()
        self._last_mono = self._mono_seconds()
        self._active_key: Optional[int] = None
        self._permission_warned = False
        self._dialpad_permission_warned = False
        self._theme_sig: Optional[Tuple[str, int]] = None
        self._osd_bin = shutil.which("omarchy-osd") or ""
        self._last_page_scroll_ts = 0.0

    # ------------------------------------------------------------ settings

    def _tr(self, text: Optional[str]) -> str:
        return translate_label(text, self.language)

    def _load_settings(self) -> None:
        try:
            with open(self.config.settings_path, "r", encoding="utf-8") as h:
                data = json.load(h)
            if isinstance(data, dict):
                if isinstance(data.get("brightness"), int):
                    self.brightness = max(0, min(100, data["brightness"]))
                lang_mode = str(data.get("language") or "auto").strip().lower()
                if lang_mode in LANGUAGE_MODES:
                    self.language_mode = lang_mode
        except (OSError, ValueError):
            pass
        self.language = detect_language(self.language_mode)

    def _save_settings(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.config.settings_path), exist_ok=True)
            tmp = self.config.settings_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as h:
                json.dump({"brightness": self.brightness, "language": self.language_mode}, h)
            os.replace(tmp, self.config.settings_path)
        except OSError:
            pass

    def _language_signature(self) -> Optional[Tuple[str, int]]:
        path = omarchy_language_path()
        try:
            st = os.stat(path)
            return (path, st.st_mtime_ns)
        except OSError:
            return None

    def _refresh_language_if_changed(self, force: bool = False) -> bool:
        if self.language_mode != "auto":
            return False
        sig = self._language_signature()
        if not force and sig == self._lang_sig:
            return False
        self._lang_sig = sig
        new_lang = detect_language("auto")
        if new_lang == self.language and not force:
            return False
        self.language = new_lang
        self.renderer.invalidate()
        self._repaint()
        self._write_status()
        return True

    # ------------------------------------------------------------ helpers

    def current_page_index(self) -> int:
        if self.active is None:
            return 0
        count = self.active.page_count
        if count <= 1:
            return 0
        return self._page_by_profile.get(self.active.id, 0) % count

    def current_folder_id(self) -> Optional[str]:
        if self.active is None:
            return None
        fid = self._folder_by_profile.get(self.active.id)
        if fid and fid in self.active.folders:
            return fid
        return None

    def current_dial_mode_index(self) -> int:
        if self.active is None:
            return 0
        modes = self.active.effective_dial_modes()
        if not modes:
            return 0
        return self._dial_mode_by_profile.get(self.active.id, 0) % len(modes)

    def _active_clutch(self) -> Optional[Tuple[str, Binding]]:
        """Return ``(button_name, binding)`` if a held Dialpad button has ``hold_dial``."""
        for bname, bnd in self._held_buttons.items():
            if bnd.has_hold_dial:
                return bname, bnd
        return None

    def _global_media_ring_slice(self) -> Binding:
        """Built-in Music/MPRIS sub-ring so background players (Spotify, etc.)
        are always controllable from any app without switching windows."""
        return Binding(
            label="Música",
            icon="spotify",
            color="green",
            submenu=(
                Binding(label="Play/Pausa", icon="play_pause", color="accent", command=("omarchy-shell", "-q", "media", "playPause")),
                Binding(label="Siguiente", icon="next", color="green", command=("omarchy-shell", "-q", "media", "next")),
                Binding(label="Anterior", icon="previous", color="cyan", command=("omarchy-shell", "-q", "media", "previous")),
                Binding(label="Reproductor", icon="spotify", color="purple", command=("omarchy-shell", "-q", "media", "sourceSwitch")),
                Binding(label="Silencio", icon="mute", color="yellow", command=("omarchy-audio-output-volume", "mute-toggle")),
                Binding(label="Audio Out", icon="audio_out", color="blue", command=("omarchy-audio-output-switch",)),
            ),
        )

    def _root_ring_items(self) -> Tuple[Binding, ...]:
        if self.active and self.active.ring:
            items = self.active.ring
            if (
                self.active.id not in ("default", "music-web")
                and len(items) < 8
                and not any(
                    b.label.lower() in ("música", "musica", "music", "media") and b.submenu
                    for b in items
                )
            ):
                return (*items, self._global_media_ring_slice())
            return items
        default_prof = next((p for p in self.profiles if p.id == "default"), None)
        if default_prof and default_prof.ring:
            return default_prof.ring
        return ()

    def _saved_root_ring_items(self) -> Tuple[Binding, ...]:
        if self.active and self.active.ring:
            return self.active.ring
        default_prof = next((p for p in self.profiles if p.id == "default"), None)
        if default_prof and default_prof.ring:
            return default_prof.ring
        return ()

    def _active_ring_items(self) -> Tuple[Binding, ...]:
        if self._ring_stack:
            return self._ring_stack[-1][1]
        return self._root_ring_items()

    def _active_ring_title(self) -> str:
        if self._ring_stack:
            base = self.active.name if self.active else ""
            crumbs = [title for title, _, _ in self._ring_stack]
            return " › ".join([c for c in [base, *crumbs] if c])
        return self.active.name if self.active else ""

    def _cycle_key_tuple(self, key_index: int) -> Tuple[str, int, str, int]:
        pid = self.active.id if self.active else ""
        return (pid, self.current_page_index(), self.current_folder_id() or "", key_index)

    def _widget_data_for_binding(self, key_index: int, binding: Binding) -> Optional[WidgetData]:
        """Build dynamic WidgetData for a ``widget`` or ``cycle`` Multi-Toggle key."""
        if binding.cycle:
            ckey = self._cycle_key_tuple(key_index)
            cidx = self._cycle_state.get(ckey, 0) % len(binding.cycle)
            step_b = binding.cycle[cidx]
            return WidgetData(
                title=self._tr(step_b.label or binding.label) or f"#{cidx + 1}",
                icon=step_b.icon or binding.icon,
                color=step_b.color or binding.color or "accent",
                cycle_index=cidx,
                cycle_count=len(binding.cycle),
            )

        wkind = binding.widget
        if not wkind:
            return None

        if wkind == "dial_mode":
            mode = self.active.dial_mode_at(self.current_dial_mode_index()) if self.active else None
            mname = self._tr(mode.name) if mode else "Dial"
            micon = (mode.icon if mode and mode.icon else binding.icon) or "dial"
            return WidgetData(
                title=mname,
                subtitle=self._tr(binding.label) or ui_text("widget.dial_mode", self.language),
                icon=micon,
                color=binding.color or "accent",
            )

        if wkind == "volume":
            if self._vol_muted:
                return WidgetData(
                    title=ui_text("widget.muted", self.language),
                    icon="mute",
                    color="red",
                    progress=0.0,
                    highlighted=True,
                )
            return WidgetData(
                title=f"Vol {self._vol_pct}%",
                icon=binding.icon or "volume",
                color=binding.color or "green",
                progress=max(0.0, min(1.0, self._vol_pct / 100.0)),
            )

        if wkind == "brightness":
            return WidgetData(
                title=f"LCD {self.brightness}%",
                icon=binding.icon or "brightness",
                color=binding.color or "yellow",
                progress=max(0.0, min(1.0, self.brightness / 100.0)),
            )

        if wkind == "pomodoro":
            rem = max(0, self._pomo_remaining)
            mm, ss = divmod(rem, 60)
            if self._pomo_done:
                sub = ui_text("widget.pomo_done", self.language)
                col = "green"
            elif self._pomo_running:
                sub = ui_text("widget.pomo_focus", self.language)
                col = binding.color or "orange"
            else:
                sub = ui_text("widget.pomo_idle", self.language)
                col = "muted" if rem == _POMODORO_TOTAL_SECONDS else "yellow"
            return WidgetData(
                title=f"{mm:02d}:{ss:02d}",
                subtitle=sub,
                icon=binding.icon or "clock",
                color=col,
                progress=max(0.0, min(1.0, rem / _POMODORO_TOTAL_SECONDS)),
                highlighted=self._pomo_done,
            )

        if wkind == "system":
            col = "red" if self._cpu_pct >= 85 else ("yellow" if self._cpu_pct >= 60 else (binding.color or "cyan"))
            return WidgetData(
                title=f"CPU {self._cpu_pct}%",
                subtitle=f"RAM {self._ram_pct}%",
                icon=binding.icon or "cpu",
                color=col,
                progress=max(0.0, min(1.0, self._cpu_pct / 100.0)),
            )

        if wkind == "clock":
            lt = time.localtime()
            hm = time.strftime("%H:%M", lt)
            month = month_name(lt.tm_mon - 1, self.language)
            return WidgetData(
                title=hm,
                subtitle=f"{lt.tm_mday} {month}",
                icon="",
                color=binding.color or "blue",
            )

        if wkind == "superwhisper":
            if self._sw_phase == "recording":
                return WidgetData(
                    title=ui_text("widget.sw_recording", self.language),
                    subtitle="Superwhisper",
                    icon="mic",
                    color="red",
                    highlighted=True,
                )
            if self._sw_phase not in ("idle", ""):
                return WidgetData(
                    title=ui_text("widget.sw_transcribing", self.language),
                    subtitle="Superwhisper",
                    icon="mic",
                    color="yellow",
                )
            return WidgetData(
                title=self._tr(binding.label) or ui_text("widget.sw_idle", self.language),
                subtitle="Superwhisper",
                icon=binding.icon or "mic",
                color=binding.color or "purple",
            )

        return None

    def _current_widgets_map(self) -> Dict[int, WidgetData]:
        if self.active is None:
            return {}
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        out: Dict[int, WidgetData] = {}
        for idx in range(protocol.KEY_COUNT):
            b = self.active.binding_for_key(idx, page_idx, folder_id=folder_id)
            wd = self._widget_data_for_binding(idx, b)
            if wd is not None:
                out[idx] = wd
        return out

    def _active_key_indices(self) -> frozenset[int]:
        """Keys on the current page/folder that represent an active state."""
        if self.active is None:
            return frozenset()
        mode = self.active.dial_mode_at(self.current_dial_mode_index())
        target_action = f"dial:mode:{mode.id}" if mode else ""
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        active_set = set()
        for idx in range(protocol.KEY_COUNT):
            b = self.active.binding_for_key(idx, page_idx, folder_id=folder_id)
            if target_action and b.action == target_action:
                active_set.add(idx)
            elif b.state and self._live_states.get(b.state, False):
                active_set.add(idx)
        return frozenset(active_set)

    def _show_osd(self, message: str, icon: str = "") -> None:
        if self.config.dry_run or not self._osd_bin or not message:
            return
        argv = [self._osd_bin, "-m", message, "-d", "1100"]
        if icon:
            argv += ["-i", icon]
        try:
            subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass

    def _theme_signature(self) -> Optional[Tuple[str, int]]:
        directory = self.config.theme_dir or os.path.expanduser(
            "~/.local/state/omarchy/current/theme"
        )
        colors = os.path.join(directory, "colors.toml")
        try:
            resolved = os.path.realpath(colors)
            st = os.stat(resolved)
            return (resolved, st.st_mtime_ns)
        except OSError:
            return None

    def _refresh_theme_if_changed(self, force: bool = False) -> bool:
        sig = self._theme_signature()
        if not force and sig == self._theme_sig:
            return False
        self._theme_sig = sig
        self.renderer = Renderer(Theme(load_theme(self.config.theme_dir)))
        self._repaint()
        return True

    # ---------------------------------------- live system states & widgets

    def _page_needs_states_and_widgets(self) -> Tuple[set[str], set[str]]:
        if self.active is None:
            return set(), set()
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        states: set[str] = set()
        widgets: set[str] = set()
        for idx in range(protocol.KEY_COUNT):
            b = self.active.binding_for_key(idx, page_idx, folder_id=folder_id)
            if b.state:
                states.add(b.state)
            if b.widget:
                widgets.add(b.widget)
        return states, widgets

    def _query_volume_info(self) -> Tuple[int, bool]:
        wpctl = shutil.which("wpctl")
        if not wpctl:
            return self._vol_pct, self._vol_muted
        try:
            r = subprocess.run(
                [wpctl, "get-volume", "@DEFAULT_AUDIO_SINK@"],
                capture_output=True, text=True, timeout=0.6, check=False,
            )
            out = (r.stdout or "").strip()
            muted = "[MUTED]" in out
            pct = self._vol_pct
            for tok in out.replace("Volume:", "").split():
                try:
                    pct = max(0, min(150, round(float(tok) * 100)))
                    break
                except ValueError:
                    continue
            return pct, muted
        except (OSError, subprocess.SubprocessError):
            return self._vol_pct, self._vol_muted

    def _query_superwhisper_phase(self) -> str:
        sw = shutil.which("superwhisper")
        if not sw:
            return "idle"
        try:
            r = subprocess.run(
                [sw, "status"],
                capture_output=True, text=True, timeout=0.7, check=False,
            )
            data = json.loads(r.stdout or "{}")
            if isinstance(data, dict):
                return str(data.get("phase") or "idle").lower()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return "idle"

    def _query_live_state(self, state_name: str) -> bool:
        try:
            if state_name == "mute":
                pct, muted = self._query_volume_info()
                self._vol_pct, self._vol_muted = pct, muted
                return muted
            if state_name == "mic_mute":
                wpctl = shutil.which("wpctl")
                if not wpctl:
                    return False
                r = subprocess.run(
                    [wpctl, "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
                    capture_output=True, text=True, timeout=0.6, check=False,
                )
                return "[MUTED]" in (r.stdout or "")
            if state_name == "nightlight":
                om = shutil.which("omarchy")
                if not om:
                    return False
                r = subprocess.run(
                    [om, "toggle", "nightlight", "--status"],
                    capture_output=True, text=True, timeout=0.8, check=False,
                )
                return bool(json.loads(r.stdout or "{}").get("enabled"))
            if state_name == "recording":
                om = shutil.which("omarchy-capture-screenrecording")
                if not om:
                    return False
                r = subprocess.run(
                    [om, "--status"],
                    capture_output=True, text=True, timeout=0.8, check=False,
                )
                return bool((r.stdout or "").strip())
            if state_name == "idle":
                om = shutil.which("omarchy")
                if not om:
                    return False
                r = subprocess.run(
                    [om, "toggle", "idle", "status"],
                    capture_output=True, text=True, timeout=0.8, check=False,
                )
                return bool(json.loads(r.stdout or "{}").get("enabled"))
            if state_name == "media_playing":
                sh = shutil.which("omarchy-shell")
                if not sh:
                    return False
                r = subprocess.run(
                    [sh, "media", "status"],
                    capture_output=True, text=True, timeout=0.8, check=False,
                )
                return bool(json.loads(r.stdout or "{}").get("playing"))
            if state_name == "superwhisper":
                self._sw_phase = self._query_superwhisper_phase()
                return self._sw_phase == "recording"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return False

    def _tick_fast_widgets(self) -> None:
        """1-second lightweight tick for Pomodoro countdown and digital clock."""
        if self.active is None:
            return
        now = time.monotonic()
        if (now - self._last_fast_tick) < 0.95:
            return
        self._last_fast_tick = now

        dirty_widgets: set[str] = set()
        if self._pomo_running:
            rem = max(0, round(self._pomo_end_mono - now))
            if rem != self._pomo_remaining:
                self._pomo_remaining = rem
                dirty_widgets.add("pomodoro")
            if rem <= 0:
                self._pomo_running = False
                self._pomo_done = True
                dirty_widgets.add("pomodoro")
                self._show_osd("Pomodoro completado (25:00)")

        _, widgets = self._page_needs_states_and_widgets()
        if "clock" in widgets:
            hm = time.strftime("%H:%M")
            if hm != self._clock_hm:
                self._clock_hm = hm
                dirty_widgets.add("clock")

        if dirty_widgets and (dirty_widgets & widgets):
            self._repaint_matching_keys(widgets=dirty_widgets)
            self._write_status()

    def _repaint_matching_keys(
        self,
        *,
        states: Optional[set[str]] = None,
        widgets: Optional[set[str]] = None,
    ) -> None:
        if self.active is None:
            return
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        for idx in range(protocol.KEY_COUNT):
            b = self.active.binding_for_key(idx, page_idx, folder_id=folder_id)
            if (states and b.state in states) or (widgets and b.widget in widgets):
                self._paint_key(idx, pressed=(self._active_key == idx))

    def _poll_live_states(self, *, force: bool = False) -> None:
        if self.config.dry_run or self.active is None:
            return
        needed_states, needed_widgets = self._page_needs_states_and_widgets()
        if not needed_states and not needed_widgets:
            return
        now = time.monotonic()
        if not force and (now - self._last_state_poll) < _LIVE_STATE_POLL_SECONDS:
            return
        self._last_state_poll = now

        changed_states: set[str] = set()
        changed_widgets: set[str] = set()

        for st in needed_states:
            val = self._query_live_state(st)
            if self._live_states.get(st) != val:
                self._live_states[st] = val
                changed_states.add(st)

        if "volume" in needed_widgets and "mute" not in needed_states:
            pct, muted = self._query_volume_info()
            if (pct, muted) != (self._vol_pct, self._vol_muted):
                self._vol_pct, self._vol_muted = pct, muted
                changed_widgets.add("volume")
        elif "volume" in needed_widgets and "mute" in changed_states:
            changed_widgets.add("volume")

        if "system" in needed_widgets:
            idle, total = _read_cpu_times()
            p_idle, p_total = self._cpu_prev
            self._cpu_prev = (idle, total)
            dt = total - p_total
            cpu = max(0, min(100, round((dt - (idle - p_idle)) * 100 / dt))) if dt > 0 else self._cpu_pct
            ram = _read_ram_percent()
            if (cpu, ram) != (self._cpu_pct, self._ram_pct):
                self._cpu_pct, self._ram_pct = cpu, ram
                changed_widgets.add("system")

        if "superwhisper" in needed_widgets and "superwhisper" not in needed_states:
            phase = self._query_superwhisper_phase()
            if phase != self._sw_phase:
                self._sw_phase = phase
                changed_widgets.add("superwhisper")
        elif "superwhisper" in needed_widgets and "superwhisper" in changed_states:
            changed_widgets.add("superwhisper")

        if "clock" in needed_widgets:
            hm = time.strftime("%H:%M")
            if hm != self._clock_hm:
                self._clock_hm = hm
                changed_widgets.add("clock")

        if changed_states or changed_widgets:
            self._repaint_matching_keys(states=changed_states, widgets=changed_widgets)
            self._write_status()

    # ---------------------------------------------------- HID++ brightness

    def _hidpp_xfer(self, report: bytes, timeout: float = 0.25) -> List[bytes]:
        if self.keypad_fd is None or self.config.dry_run:
            return []
        try:
            os.write(self.keypad_fd, report)
        except OSError:
            return []
        replies: List[bytes] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.01, deadline - time.monotonic())
            try:
                r, _, _ = select.select([self.keypad_fd], [], [], min(0.05, remaining))
            except OSError:
                break
            if not r:
                continue
            try:
                data = os.read(self.keypad_fd, 256)
            except OSError:
                break
            if not data:
                continue
            replies.append(data)
            if data[0] in (0x10, 0x11):
                break
        return replies

    def _probe_brightness(self) -> None:
        """Discover HID++ 0x8040 feature index and apply saved brightness."""
        if self.keypad_fd is None or self.config.dry_run:
            return
        self._brightness_feat_idx = None
        req = protocol.hidpp_get_feature_report(protocol.BRIGHTNESS_FEATURE_ID)
        for rep in self._hidpp_xfer(req):
            idx = protocol.hidpp_parse_feature_index(rep)
            if idx is not None:
                self._brightness_feat_idx = idx
                break
        if self._brightness_feat_idx is None:
            return
        log.debug("keypad HID++ brightness feature at index 0x%02x", self._brightness_feat_idx)
        if os.path.exists(self.config.settings_path):
            self.set_brightness(self.brightness, persist=False)
        else:
            q = protocol.hidpp_get_brightness_report(self._brightness_feat_idx)
            for rep in self._hidpp_xfer(q):
                val = protocol.hidpp_parse_brightness(rep, self._brightness_feat_idx)
                if val is not None:
                    self.brightness = val
                    break

    def set_brightness(self, level: int, *, persist: bool = True) -> bool:
        clamped = max(0, min(100, int(level)))
        prev = self.brightness
        if persist:
            self.brightness = clamped
            self._save_settings()
        if persist and prev != clamped:
            self._repaint_matching_keys(widgets={"brightness"})
        if self.keypad_fd is None or self._brightness_feat_idx is None:
            return False
        report = protocol.hidpp_set_brightness_report(self._brightness_feat_idx, clamped)
        try:
            os.write(self.keypad_fd, report)
            return True
        except OSError as exc:
            log.warning("could not set keypad brightness: %s", exc)
            return False

    def _inputs_suspended(self) -> bool:
        """True when device input actions must be suspended (locked or unverifiable)."""
        return self._session_locked or not self._session_lock_verified

    def _clear_pending_inputs(self) -> None:
        self._pending_long.clear()
        self._pending_short_only.clear()
        self._long_fired.clear()
        self._held_buttons.clear()
        self._clutch_used.clear()
        self._macro_queue.clear()
        self._pending_hi.clear()
        self._active_key = None
        if self._ring_open:
            self._ring_open = False
            self._ring_stack.clear()
            self._ring_pending_hi = 0

    def _check_session_lock(self) -> None:
        """Track Hyprland session lock state (even without keypad) and gate inputs/LCD.

        ``omarchy-hyprland-session-locked`` exits 0 when locked, 1 when unlocked,
        and 2 when undetermined. Any non-(0, 1) result, timeout, or missing
        checker is treated fail-closed as unverified so hardware input actions
        are suspended until the session is confirmed unlocked.
        """
        if self.config.dry_run:
            return
        checker = shutil.which("omarchy-hyprland-session-locked")
        locked: Optional[bool] = None
        if checker:
            try:
                res = subprocess.run(
                    [checker],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=0.6,
                )
                if res.returncode == 0:
                    locked = True
                elif res.returncode == 1:
                    locked = False
            except (OSError, subprocess.SubprocessError):
                locked = None

        if locked is None:
            if self._session_lock_verified:
                self._session_lock_verified = False
                self._clear_pending_inputs()
                if not self._lock_warned:
                    log.warning("session lock state unverifiable -> suspending hardware input actions")
                    self._lock_warned = True
                self._write_status()
            return

        self._lock_warned = False
        was_unverified = not self._session_lock_verified
        self._session_lock_verified = True

        if locked and not self._session_locked:
            self._session_locked = True
            self._clear_pending_inputs()
            if self.keypad_fd is not None and self._brightness_feat_idx is not None:
                self._saved_brightness = self.brightness
                self.set_brightness(0, persist=False)
                log.info("session locked -> suspended inputs and dimmed keypad LCD to 0%%")
            else:
                log.info("session locked -> suspended hardware input actions")
            self._write_status()
        elif not locked and (self._session_locked or was_unverified):
            was_locked = self._session_locked
            self._session_locked = False
            if was_locked and self.keypad_fd is not None and self._brightness_feat_idx is not None:
                restore = self._saved_brightness if self._saved_brightness is not None else self.brightness
                self._saved_brightness = None
                self.set_brightness(restore, persist=False)
                log.info("session unlocked -> resumed inputs and restored keypad LCD to %d%%", restore)
            else:
                log.info("session unlocked -> resumed hardware input actions")
            self._write_status()

    # ------------------------------------------------------------ lifecycle

    def load_profiles(self) -> None:
        os.makedirs(self.config.user_profiles, exist_ok=True)
        self.profiles = load_profiles(
            [self.config.builtin_profiles, self.config.user_profiles]
        )
        log.info("loaded %d profile(s)", len(self.profiles))
        self._reselect(force_repaint=False)

    def _reselect(self, *, force_repaint: bool = False) -> None:
        if self.pinned:
            chosen = next((p for p in self.profiles if p.id == self.pinned), None)
        else:
            chosen = match_profile(self.profiles, self.window_class, self.window_title)
        if chosen is None and self.profiles:
            chosen = self.profiles[0]
        changed = chosen is not self.active
        if changed or force_repaint:
            self.active = chosen
            if changed and self._ring_open:
                self._ring_open = False
                self._ring_stack.clear()
            if chosen is not None:
                if chosen.page_count > 0:
                    self._page_by_profile[chosen.id] = (
                        self._page_by_profile.get(chosen.id, 0) % chosen.page_count
                    )
                modes = chosen.effective_dial_modes()
                if modes:
                    self._dial_mode_by_profile[chosen.id] = (
                        self._dial_mode_by_profile.get(chosen.id, 0) % len(modes)
                    )
                fid = self._folder_by_profile.get(chosen.id)
                if fid and fid not in chosen.folders:
                    self._folder_by_profile[chosen.id] = None
                if changed:
                    log.info(
                        "profile -> %s (%s)",
                        chosen.id,
                        self.window_class or "no window",
                    )
                self._poll_live_states(force=True)
                self._repaint()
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

    def _query_initial_hyprland_window(self) -> None:
        if self.config.dry_run:
            return
        hyprctl = shutil.which("hyprctl")
        if not hyprctl:
            return
        try:
            res = subprocess.run(
                [hyprctl, "activewindow", "-j"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return
            info = json.loads(res.stdout)
            if isinstance(info, dict):
                self.window_class = str(info.get("class") or "").strip()
                self.window_title = str(info.get("title") or "").strip()
                self.window_address = _norm_addr(str(info.get("address") or ""))
                if self.window_class or self.window_title:
                    self._reselect()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    def _connect_hyprland(self) -> None:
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
                self._query_initial_hyprland_window()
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
                            "denied. Re-run ./install.sh (or enable-device-access.sh) "
                            "and reconnect the dialpad.",
                            dial.path,
                        )
                        self._dialpad_permission_warned = True
                    fd = -1
                except OSError as exc:
                    log.warning("cannot open %s: %s", dial.path, exc)
                    fd = -1
                if fd >= 0:
                    grabbed = device.grab_input(fd, True)
                    self.dialpad_fd = fd
                    self.dialpad_path = dial.path
                    self.dialpad_name = dial.name
                    self.dialpad_serial = dial.serial
                    self.dialpad_battery = (
                        None if self.config.dry_run else device.read_dialpad_battery(dial.serial)
                    )
                    self._last_battery_poll = time.monotonic()
                    self._dialpad_permission_warned = False
                    log.info(
                        "dialpad connected on %s (%s, grab=%s, battery=%s)",
                        dial.path,
                        dial.name,
                        "exclusive" if grabbed else "shared",
                        f"{self.dialpad_battery}%" if self.dialpad_battery is not None else "?",
                    )
                    self._write_status()

    def _init_keypad(self) -> bool:
        if self.keypad_fd is None:
            return False
        ok = True
        for report in protocol.INIT_REPORTS:
            try:
                os.write(self.keypad_fd, report)
            except OSError as exc:
                log.warning("keypad init report failed: %s", exc)
                ok = False
        self._probe_brightness()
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
            device.grab_input(self.dialpad_fd, False)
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
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        active_keys = self._active_key_indices()
        widgets = self._current_widgets_map()
        try:
            face = self.renderer.face_for(
                self.active,
                page_index=page_idx,
                folder_id=folder_id,
                active_key=active_key,
                active_keys=active_keys,
                widgets=widgets,
                language=self.language,
            )
        except Exception as exc:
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

    def _paint_key(self, index: int, *, pressed: bool) -> None:
        if self.active is None or self.keypad_fd is None:
            return
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        is_active = index in self._active_key_indices()
        b = self.active.binding_for_key(index, page_idx, folder_id=folder_id)
        wdata = self._widget_data_for_binding(index, b)
        try:
            jpeg = self.renderer.tile_for(
                self.active,
                index,
                pressed=pressed,
                page_index=page_idx,
                folder_id=folder_id,
                active=is_active,
                widget_data=wdata,
                language=self.language,
            )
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

    # ---------------------------------------------------------------- input

    def _read_keypad(self) -> bool:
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

    def _effective_long_press(self, binding: Binding) -> Optional[Binding]:
        if binding.has_long_press:
            return binding.long_press
        if binding.widget == "pomodoro":
            return Binding(label="Reiniciar", action="pomodoro:reset")
        return None

    def _press_with_long_support(
        self,
        token: str,
        binding: Binding,
        what: str,
        *,
        key_index: Optional[int] = None,
    ) -> None:
        """Fire immediately when there is no ``long_press``/``hold_dial``, otherwise defer."""
        lp = self._effective_long_press(binding)
        if lp is None and not binding.has_hold_dial:
            self._activate_key_or_binding(binding, what, key_index=key_index)
            return
        self._long_fired.discard(token)
        if lp is not None:
            effective = binding if binding.has_long_press else Binding(
                label=binding.label,
                shortcut=binding.shortcut,
                command=binding.command,
                text=binding.text,
                action=binding.action,
                macro=binding.macro,
                cycle=binding.cycle,
                widget=binding.widget,
                icon=binding.icon,
                image=binding.image,
                color=binding.color,
                long_press=lp,
            )
            self._pending_long[token] = (time.monotonic() + _LONG_PRESS_SECONDS, effective, f"{what}|{key_index if key_index is not None else -1}")
        else:
            self._pending_short_only[token] = (binding, f"{what}|{key_index if key_index is not None else -1}")

    def _unpack_what_key(self, packed: str) -> Tuple[str, Optional[int]]:
        if "|" in packed:
            what, _, raw_idx = packed.rpartition("|")
            try:
                kidx = int(raw_idx)
                return what, (kidx if kidx >= 0 else None)
            except ValueError:
                return packed, None
        return packed, None

    def _release_with_long_support(self, token: str) -> None:
        pending = self._pending_long.pop(token, None)
        short_only = self._pending_short_only.pop(token, None)
        if token in self._long_fired:
            self._long_fired.discard(token)
            return
        if pending is not None:
            _, binding, packed = pending
            what, kidx = self._unpack_what_key(packed)
            self._activate_key_or_binding(binding, what, key_index=kidx)
        elif short_only is not None:
            binding, packed = short_only
            what, kidx = self._unpack_what_key(packed)
            self._activate_key_or_binding(binding, what, key_index=kidx)

    def _flush_long_presses(self) -> None:
        if self._inputs_suspended():
            if self._pending_long:
                self._pending_long.clear()
            return
        if not self._pending_long:
            return
        now = time.monotonic()
        due = [tok for tok, (deadline, _, _) in self._pending_long.items() if now >= deadline]
        for tok in due:
            _, binding, packed = self._pending_long.pop(tok)
            self._long_fired.add(tok)
            what, _ = self._unpack_what_key(packed)
            if binding.long_press is not None:
                self._run_binding(binding.long_press, f"{what} (long)")

    def _activate_key_or_binding(
        self,
        binding: Binding,
        what: str,
        *,
        key_index: Optional[int] = None,
    ) -> None:
        # Multi-Toggle sequential cycle key
        if binding.cycle and key_index is not None and self.active is not None:
            ckey = self._cycle_key_tuple(key_index)
            nxt_idx = (self._cycle_state.get(ckey, 0) + 1) % len(binding.cycle)
            self._cycle_state[ckey] = nxt_idx
            step_b = binding.cycle[nxt_idx]
            self._paint_key(key_index, pressed=False)
            self._write_status()
            self._run_binding(step_b, f"{what} [cycle {nxt_idx + 1}/{len(binding.cycle)}]")
            return
        self._run_binding(binding, what)

    def _handle_grid_or_page(self, event) -> None:
        if self._inputs_suspended():
            return
        if isinstance(event, protocol.PButtonEvent):
            if not event.pressed:
                return
            what = f"page P{event.which}"
            binding = (
                self.active.binding_for_page_button(event.which, folder_id=self.current_folder_id())
                if self.active
                else Binding()
            )
            self._run_binding(binding, what)
            return

        token = f"key:{event.index}"
        if not event.pressed:
            if self._active_key == event.index:
                self._paint_key(event.index, pressed=False)
                self._active_key = None
            self._release_with_long_support(token)
            return

        if self._active_key != event.index:
            if self._active_key is not None:
                self._paint_key(self._active_key, pressed=False)
            self._active_key = event.index
            self._paint_key(event.index, pressed=True)
        what = f"key #{event.index + 1}"
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        binding = (
            self.active.binding_for_key(event.index, page_idx, folder_id=folder_id)
            if self.active
            else Binding()
        )
        self._press_with_long_support(token, binding, what, key_index=event.index)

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
        """A dialpad button. Supports press (1), release (0), long_press, and Hold & Turn."""
        if self._inputs_suspended():
            return
        if value not in (0, 1):
            return
        name = device.dialpad_button_name(code)
        if name is None:
            if value == 1:
                log.debug("dialpad key: unmapped code %d", code)
            return

        # When Actions Ring is open, Dialpad right buttons confirm/drill in and
        # left buttons go back one sub-ring (or close from the root ring).
        if self._ring_open:
            if value == 1:
                if name in ("top_right", "bottom_right"):
                    self._activate_ring(self._ring_index)
                else:
                    self._ring_back()
            return

        token = f"btn:{name}"
        if value == 0:
            self._held_buttons.pop(name, None)
            was_clutch = name in self._clutch_used
            self._clutch_used.discard(name)
            if was_clutch:
                self._pending_long.pop(token, None)
                self._pending_short_only.pop(token, None)
                self._long_fired.discard(token)
                self._pending_hi["dial"] = 0
                self._write_status()
                return
            self._release_with_long_support(token)
            return

        page_idx = self.current_page_index()
        binding = (
            self.active.binding_for_button(name, page_idx) if self.active else Binding()
        )
        if binding.has_hold_dial:
            self._held_buttons[name] = binding
            self._clutch_used.discard(name)
        self._press_with_long_support(token, binding, f"dialpad {name}")

    def _handle_rotation(self, code: int, value: int) -> None:
        """Rotation from either rotary control: the big dial or the roller."""
        if self._inputs_suspended():
            return
        if self.active is None:
            return

        # While the Actions Ring overlay is open, rotating the dial or roller
        # highlights the radial slices so the ring is 100% usable one-handed!
        if self._ring_open:
            items = self._active_ring_items()
            if not items:
                return
            if code in device.HI_RES_AXES:
                self._hires_seen.add("wheel" if code == device.REL_WHEEL_HI_RES else "dial")
                self._ring_pending_hi += value
                step_units = device.UNITS_PER_STEP * (1 if code == device.REL_WHEEL_HI_RES else 10)
                moved = False
                while abs(self._ring_pending_hi) >= step_units:
                    d = 1 if self._ring_pending_hi > 0 else -1
                    self._ring_pending_hi -= d * step_units
                    self._ring_index = (self._ring_index + d) % len(items)
                    moved = True
                if moved:
                    self._write_status()
            elif code in device.DIAL_AXES or code in device.WHEEL_AXES:
                ctrl = "wheel" if code in device.WHEEL_AXES else "dial"
                if ctrl not in self._hires_seen:
                    d = 1 if value > 0 else -1
                    self._ring_index = (self._ring_index + d) % len(items)
                    self._write_status()
            return

        page_idx = self.current_page_index()
        dial_section, dial_step, dial_accel = self.active.dial_for_mode(
            self.current_dial_mode_index(), page_idx
        )
        wheel_section = self.active.wheel_for_page(page_idx)
        wheel_step = self.active.wheel_step

        is_dial_event = (code in device.HI_RES_AXES and code != device.REL_WHEEL_HI_RES) or (
            code in device.DIAL_AXES
        )
        clutch = self._active_clutch() if is_dial_event else None
        if clutch is not None:
            cname, cbinding = clutch
            assert cbinding.hold_dial is not None
            dial_section = cbinding.hold_dial.as_triggers()
            dial_step = cbinding.hold_dial.step
            dial_accel = cbinding.hold_dial.accel
            if cname not in self._clutch_used:
                self._clutch_used.add(cname)
                tok = f"btn:{cname}"
                self._pending_long.pop(tok, None)
                self._pending_short_only.pop(tok, None)
                self._long_fired.add(tok)
                self._pending_hi["dial"] = 0
                if cbinding.hold_dial.label:
                    self._show_osd(f"Embrague: {cbinding.hold_dial.label}")
                self._write_status()

        if code in device.HI_RES_AXES:
            control = "wheel" if code == device.REL_WHEEL_HI_RES else "dial"
            self._hires_seen.add(control)
            delta = value
            if control == "dial" and dial_accel:
                now = time.monotonic()
                dt = now - self._last_dial_ts
                self._last_dial_ts = now
                if 0 < dt < 0.018 or abs(value) >= 360:
                    delta = value * 3
                elif 0 < dt < 0.040 or abs(value) >= 240:
                    delta = value * 2

            pending = self._pending_hi.get(control, 0) + delta
            section = wheel_section if control == "wheel" else dial_section
            steps = wheel_step if control == "wheel" else dial_step
            step_units = device.UNITS_PER_STEP * steps
            while abs(pending) >= step_units:
                direction = 1 if pending > 0 else -1
                pending -= direction * step_units
                binding = section.get("cw" if direction > 0 else "ccw", Binding())
                self._run_binding(
                    binding, f"{control} {'cw' if direction > 0 else 'ccw'}"
                )
            self._pending_hi[control] = pending
            return

        if code in device.DIAL_AXES or code in device.WHEEL_AXES:
            control = "wheel" if code in device.WHEEL_AXES else "dial"
            if control in self._hires_seen:
                log.debug("dialpad: ignoring coarse %s echo (value %d)", control, value)
                return
            section = wheel_section if control == "wheel" else dial_section
            binding = section.get("cw" if value > 0 else "ccw", Binding())
            self._run_binding(binding, f"{control} {'cw' if value > 0 else 'ccw'}")
            return

        log.debug("dialpad axis: unmapped code %d value %d", code, value)

    # -------------------------------------------------------- Actions Ring

    def _open_ring(self) -> Dict[str, Any]:
        self._ring_stack.clear()
        items = self._active_ring_items()
        if not items:
            return {"ok": False, "error": "no Actions Ring items configured"}
        rx, ry, mon_name = 640, 400, ""
        if not self.config.dry_run:
            hyprctl = shutil.which("hyprctl")
            if hyprctl:
                try:
                    pos = json.loads(
                        subprocess.run([hyprctl, "cursorpos", "-j"], capture_output=True, text=True, timeout=1).stdout or "{}"
                    )
                    mons = json.loads(
                        subprocess.run([hyprctl, "monitors", "-j"], capture_output=True, text=True, timeout=1).stdout or "[]"
                    )
                    cx, cy = int(pos.get("x", 0)), int(pos.get("y", 0))
                    chosen = None
                    for m in mons:
                        if not isinstance(m, dict):
                            continue
                        mx, my = int(m.get("x", 0)), int(m.get("y", 0))
                        scale = float(m.get("scale", 1.0) or 1.0)
                        mw = int(m.get("width", 1920) / scale)
                        mh = int(m.get("height", 1080) / scale)
                        if m.get("transform", 0) in (1, 3, 5, 7):
                            mw, mh = mh, mw
                        if mx <= cx < mx + mw and my <= cy < my + mh:
                            chosen = (mx, my, str(m.get("name", "")))
                            break
                    if chosen is None and mons:
                        m = next((x for x in mons if x.get("focused")), mons[0])
                        chosen = (int(m.get("x", 0)), int(m.get("y", 0)), str(m.get("name", "")))
                    if chosen:
                        rx = max(140, cx - chosen[0])
                        ry = max(140, cy - chosen[1])
                        mon_name = chosen[2]
                except (OSError, ValueError, subprocess.SubprocessError):
                    pass
        self._ring_open = True
        self._ring_index = 0
        self._ring_x = rx
        self._ring_y = ry
        self._ring_monitor = mon_name
        self._ring_pending_hi = 0
        self._write_status()
        return {"ok": True, "open": True, "count": len(items)}

    def _close_ring(self) -> Dict[str, Any]:
        if self._ring_open or self._ring_stack:
            self._ring_open = False
            self._ring_stack.clear()
            self._ring_pending_hi = 0
            self._write_status()
        return {"ok": True, "open": False}

    def _ring_back(self) -> Dict[str, Any]:
        if not self._ring_open:
            return {"ok": True, "open": False}
        if self._ring_stack:
            _, _, parent_idx = self._ring_stack.pop()
            parent_items = self._active_ring_items()
            self._ring_index = parent_idx % len(parent_items) if parent_items else 0
            self._ring_pending_hi = 0
            self._write_status()
            return {"ok": True, "open": True, "depth": len(self._ring_stack)}
        return self._close_ring()

    def _activate_ring(self, index: Optional[int] = None) -> Dict[str, Any]:
        items = self._active_ring_items()
        if not items:
            self._close_ring()
            return {"ok": False, "error": "no Actions Ring items"}
        idx = self._ring_index if index is None else (int(index) % len(items))
        chosen = items[idx]

        # 1. Sub-ring drill-down (`submenu`) — stay open!
        if chosen.submenu:
            self._ring_stack.append((chosen.label or "Submenú", chosen.submenu, idx))
            self._ring_index = 0
            self._ring_pending_hi = 0
            self._write_status()
            return {"ok": True, "open": True, "submenu": chosen.label, "depth": len(self._ring_stack)}

        # 2. Sub-ring backed by a profile Folder (`ring:folder:<id>`) — stay open!
        if chosen.action and chosen.action.startswith("ring:folder:") and self.active:
            fid = chosen.action.split(":", 2)[2]
            fld = self.active.folders.get(fid)
            if fld is not None:
                sub_items = tuple(
                    b
                    for _, b in sorted(fld.keys.items())
                    if not b.is_empty and b.action != "folder:back"
                )[:8]
                if sub_items:
                    self._ring_stack.append((fld.name, sub_items, idx))
                    self._ring_index = 0
                    self._ring_pending_hi = 0
                    self._write_status()
                    return {"ok": True, "open": True, "submenu": fld.name, "depth": len(self._ring_stack)}

        if chosen.action == "ring:back":
            return self._ring_back()

        self._ring_open = False
        self._ring_stack.clear()
        self._ring_pending_hi = 0
        self._write_status()
        if not self.config.dry_run and (
            chosen.shortcut is not None or chosen.text is not None or chosen.macro is not None
        ):
            if chosen.macro is not None:
                steps = ({"sleep_ms": 90},) + chosen.macro
            elif chosen.shortcut is not None:
                steps = ({"sleep_ms": 90}, {"shortcut": chosen.shortcut})
            else:
                steps = ({"sleep_ms": 90}, {"text": chosen.text})
            self._enqueue_macro(steps, f"ring #{idx + 1}")
        else:
            self._run_binding(chosen, f"ring #{idx + 1}")
        return {"ok": True, "activated": idx, "label": chosen.label}

    # ------------------------------------------------------- Smart Actions

    def _enqueue_macro(self, steps: Tuple[Dict[str, Any], ...], what: str) -> None:
        """Schedule a multi-step Smart Action without blocking the main loop."""
        t = time.monotonic()
        for step in steps:
            if "sleep_ms" in step:
                t += step["sleep_ms"] / 1000.0
            else:
                self._macro_queue.append((t, step))
                t += 0.025
        self._flush_macro_queue()

    def _flush_macro_queue(self) -> None:
        if self._inputs_suspended():
            if self._macro_queue:
                self._macro_queue.clear()
            return
        if not self._macro_queue:
            return
        now = time.monotonic()
        remaining: List[Tuple[float, Dict[str, Any]]] = []
        due: List[Dict[str, Any]] = []
        for run_at, step in self._macro_queue:
            if run_at <= now:
                due.append(step)
            else:
                remaining.append((run_at, step))
        self._macro_queue = remaining
        for step in due:
            b = Binding(
                shortcut=step.get("shortcut"),
                command=step.get("command"),
                text=step.get("text"),
                action=step.get("action"),
            )
            self._run_binding(b, "macro step")

    # ------------------------------------------------------------- actions

    def _set_page(self, target: Any) -> Dict[str, Any]:
        if self.active is None:
            return {"ok": False, "error": "no active profile"}
        self._folder_by_profile[self.active.id] = None
        count = self.active.page_count
        if count <= 1:
            self._repaint()
            self._write_status()
            return {"ok": True, "page": 0, "pageName": self.active.page_at(0).name}
        cur = self.current_page_index()
        if target == "next":
            nxt = (cur + 1) % count
        elif target == "prev":
            nxt = (cur - 1) % count
        elif isinstance(target, int):
            nxt = target % count
        elif isinstance(target, str) and target.isdigit():
            nxt = int(target) % count
        else:
            return {"ok": False, "error": f"invalid page: {target!r}"}

        self._page_by_profile[self.active.id] = nxt
        self._active_key = None
        self._poll_live_states(force=True)
        self._repaint()
        self._write_status()
        pg = self.active.page_at(nxt)
        self._show_osd(f"{self.active.name} · {nxt + 1}/{count} {pg.name}")
        return {"ok": True, "page": nxt, "pageName": pg.name}

    def _set_folder(self, folder_id: Optional[str]) -> Dict[str, Any]:
        if self.active is None:
            return {"ok": False, "error": "no active profile"}
        if not folder_id or folder_id == "back":
            self._folder_by_profile[self.active.id] = None
            self._active_key = None
            self._poll_live_states(force=True)
            self._repaint()
            self._write_status()
            pg = self.active.page_at(self.current_page_index())
            self._show_osd(f"{self.active.name} · {pg.name}")
            return {"ok": True, "folder": None}
        if folder_id not in self.active.folders:
            return {"ok": False, "error": f"unknown folder: {folder_id}"}
        self._folder_by_profile[self.active.id] = folder_id
        self._active_key = None
        self._poll_live_states(force=True)
        self._repaint()
        self._write_status()
        fld = self.active.folders[folder_id]
        self._show_osd(f"{self.active.name} · {fld.name}")
        return {"ok": True, "folder": folder_id, "folderName": fld.name}

    def _set_dial_mode(self, target: Any) -> Dict[str, Any]:
        if self.active is None:
            return {"ok": False, "error": "no active profile"}
        modes = self.active.effective_dial_modes()
        if not modes:
            return {"ok": False, "error": "active profile has no dial modes"}
        cur = self.current_dial_mode_index()
        if target == "next":
            nxt = (cur + 1) % len(modes)
        elif target == "prev":
            nxt = (cur - 1) % len(modes)
        elif isinstance(target, int):
            nxt = target % len(modes)
        elif isinstance(target, str):
            found = next((i for i, m in enumerate(modes) if m.id == target), None)
            if found is not None:
                nxt = found
            elif target.isdigit():
                nxt = int(target) % len(modes)
            else:
                return {"ok": False, "error": f"unknown dial mode: {target!r}"}
        else:
            return {"ok": False, "error": f"invalid dial mode: {target!r}"}

        self._dial_mode_by_profile[self.active.id] = nxt
        self._pending_hi["dial"] = 0
        self._repaint()
        self._write_status()
        mode = modes[nxt]
        self._show_osd(f"{self.active.name} · Dial: {mode.name}")
        return {"ok": True, "mode": mode.id, "modeName": mode.name, "index": nxt}

    def _ensure_page_scroll_cursor(self) -> None:
        now = time.monotonic()
        last = self._last_page_scroll_ts
        self._last_page_scroll_ts = now
        if self.config.dry_run or (now - last) < _SCROLL_BURST_RESET_SECONDS:
            return
        hyprctl = shutil.which("hyprctl")
        if not hyprctl:
            return
        try:
            win_res = subprocess.run(
                [hyprctl, "activewindow", "-j"],
                capture_output=True, text=True, timeout=1, check=False,
            )
            pos_res = subprocess.run(
                [hyprctl, "cursorpos", "-j"],
                capture_output=True, text=True, timeout=1, check=False,
            )
            win = json.loads(win_res.stdout or "{}")
            pos = json.loads(pos_res.stdout or "{}")
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        if not isinstance(win, dict) or not isinstance(pos, dict):
            return
        if "x" not in pos or "y" not in pos:
            return
        target = _safe_scroll_target(win, (int(pos["x"]), int(pos["y"])))
        if target is None:
            return
        tx, ty = target
        try:
            subprocess.run(
                [hyprctl, "dispatch", f"hl.dsp.cursor.move({{ x = {tx}, y = {ty} }})"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _cycle_window_across_monitors(self, step: int) -> bool:
        if self.config.dry_run:
            return True
        hyprctl = shutil.which("hyprctl")
        if not hyprctl:
            return False
        try:
            clients_res = subprocess.run(
                [hyprctl, "clients", "-j"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            monitors_res = subprocess.run(
                [hyprctl, "monitors", "-j"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            active_res = subprocess.run(
                [hyprctl, "activewindow", "-j"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            clients = json.loads(clients_res.stdout or "[]")
            monitors = json.loads(monitors_res.stdout or "[]")
            active = json.loads(active_res.stdout or "{}")
        except (OSError, ValueError, subprocess.SubprocessError):
            return False

        if not isinstance(clients, list):
            return False

        mon_pos: Dict[int, Tuple[int, int]] = {}
        if isinstance(monitors, list):
            for m in monitors:
                if isinstance(m, dict) and "id" in m:
                    mon_pos[int(m["id"])] = (int(m.get("x", 0)), int(m.get("y", 0)))

        visible = []
        for c in clients:
            if not isinstance(c, dict):
                continue
            if not c.get("mapped") or c.get("hidden"):
                continue
            ws = c.get("workspace") or {}
            ws_id = int(ws.get("id", 0)) if isinstance(ws, dict) else 0
            if ws_id <= 0:
                continue
            addr = str(c.get("address") or "")
            if not addr:
                continue
            mon_id = int(c.get("monitor", 0))
            mx, my = mon_pos.get(mon_id, (0, 0))
            at = c.get("at") or [0, 0]
            ax = int(at[0]) if len(at) > 0 else 0
            ay = int(at[1]) if len(at) > 1 else 0
            visible.append(((mx, my, ws_id, ax, ay, addr), addr))

        if not visible:
            return False
        visible.sort(key=lambda item: item[0])
        ordered = [addr for _, addr in visible]
        cur_addr = str(active.get("address") or "") if isinstance(active, dict) else ""
        if cur_addr in ordered:
            nxt_idx = (ordered.index(cur_addr) + step) % len(ordered)
        else:
            nxt_idx = 0 if step >= 0 else len(ordered) - 1
        target_addr = ordered[nxt_idx]
        try:
            subprocess.Popen(
                [hyprctl, "dispatch", f'hl.dsp.focus({{ window = "address:{target_addr}" }})'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            return False

    def _toggle_pomodoro(self) -> bool:
        if self._pomo_done:
            self._pomo_done = False
            self._pomo_remaining = _POMODORO_TOTAL_SECONDS
        if self._pomo_running:
            self._pomo_remaining = max(0, round(self._pomo_end_mono - time.monotonic()))
            self._pomo_running = False
            self._show_osd(f"Pomodoro en pausa ({self._pomo_remaining // 60:02d}:{self._pomo_remaining % 60:02d})")
        else:
            if self._pomo_remaining <= 0:
                self._pomo_remaining = _POMODORO_TOTAL_SECONDS
            self._pomo_end_mono = time.monotonic() + self._pomo_remaining
            self._pomo_running = True
            self._show_osd("Pomodoro en marcha (25 min)")
        self._repaint_matching_keys(widgets={"pomodoro"})
        self._write_status()
        return True

    def _reset_pomodoro(self) -> bool:
        self._pomo_running = False
        self._pomo_done = False
        self._pomo_remaining = _POMODORO_TOTAL_SECONDS
        self._repaint_matching_keys(widgets={"pomodoro"})
        self._write_status()
        self._show_osd("Pomodoro reiniciado (25:00)")
        return True

    def _run_action(self, action: str) -> bool:
        if self._inputs_suspended():
            log.debug("action %s suppressed: session locked or unverifiable", action)
            return False
        if action == "page:next":
            return bool(self._set_page("next").get("ok"))
        if action == "page:prev":
            return bool(self._set_page("prev").get("ok"))
        if action.startswith("page:"):
            num = int(action.split(":", 1)[1]) - 1
            return bool(self._set_page(num).get("ok"))
        if action == "folder:back":
            return bool(self._set_folder(None).get("ok"))
        if action.startswith("folder:open:"):
            fid = action.split(":", 2)[2]
            return bool(self._set_folder(fid).get("ok"))
        if action == "dial:next":
            return bool(self._set_dial_mode("next").get("ok"))
        if action == "dial:prev":
            return bool(self._set_dial_mode("prev").get("ok"))
        if action.startswith("dial:mode:"):
            mode_id = action.split(":", 2)[2]
            return bool(self._set_dial_mode(mode_id).get("ok"))
        if action == "ring:toggle":
            return bool((self._close_ring() if self._ring_open else self._open_ring()).get("ok"))
        if action == "ring:open":
            return bool(self._open_ring().get("ok"))
        if action == "ring:close":
            return bool(self._close_ring().get("ok"))
        if action == "ring:back":
            return bool(self._ring_back().get("ok"))
        if action.startswith("ring:folder:"):
            fid = action.split(":", 2)[2]
            if not self._ring_open:
                self._open_ring()
            if self.active and fid in self.active.folders:
                fld = self.active.folders[fid]
                sub_items = tuple(
                    b for _, b in sorted(fld.keys.items()) if not b.is_empty and b.action != "folder:back"
                )[:8]
                if sub_items:
                    self._ring_stack.append((fld.name, sub_items, self._ring_index))
                    self._ring_index = 0
                    self._write_status()
                    return True
            return False
        if action == "pomodoro:toggle":
            return self._toggle_pomodoro()
        if action == "pomodoro:reset":
            return self._reset_pomodoro()
        if action == "brightness:cycle":
            nxt = 70 if self.brightness < 55 else (100 if self.brightness < 90 else 35)
            self.set_brightness(nxt)
            self._write_status()
            self._show_osd(f"Brillo LCD: {self.brightness}%")
            return True
        if action == "brightness:up":
            self.set_brightness(min(100, self.brightness + 15))
            self._write_status()
            self._show_osd(f"Brillo LCD: {self.brightness}%")
            return True
        if action == "brightness:down":
            self.set_brightness(max(0, self.brightness - 15))
            self._write_status()
            self._show_osd(f"Brillo LCD: {self.brightness}%")
            return True
        if action.startswith("brightness:"):
            lvl = int(action.split(":", 1)[1])
            self.set_brightness(lvl)
            self._write_status()
            self._show_osd(f"Brillo LCD: {self.brightness}%")
            return True
        if action == "window:next":
            return self._cycle_window_across_monitors(1)
        if action == "window:prev":
            return self._cycle_window_across_monitors(-1)
        if action == "profile:auto":
            self.pinned = None
            self._reselect()
            return True
        if action == "profile:next" and self.profiles:
            cur_idx = next(
                (i for i, p in enumerate(self.profiles) if self.active and p.id == self.active.id),
                -1,
            )
            nxt = self.profiles[(cur_idx + 1) % len(self.profiles)]
            self.pinned = nxt.id
            self._reselect()
            self._show_osd(f"MX Console · {nxt.name}")
            return True
        if action.startswith("profile:set:"):
            pid = action.split(":", 2)[2]
            if any(p.id == pid for p in self.profiles):
                self.pinned = pid
                self._reselect()
                if self.active:
                    self._show_osd(f"MX Console · {self.active.name}")
                return True
            return False
        if action == "scroll:up":
            return self.virtual_wheel.scroll(vertical_hi=device.UNITS_PER_STEP)
        if action == "scroll:down":
            return self.virtual_wheel.scroll(vertical_hi=-device.UNITS_PER_STEP)
        if action == "scroll:fine_up":
            return self.virtual_wheel.scroll(vertical_hi=48)
        if action == "scroll:fine_down":
            return self.virtual_wheel.scroll(vertical_hi=-48)
        if action == "scroll:page_up":
            self._ensure_page_scroll_cursor()
            return self.virtual_wheel.scroll(vertical_hi=48)
        if action == "scroll:page_down":
            self._ensure_page_scroll_cursor()
            return self.virtual_wheel.scroll(vertical_hi=-48)
        if action == "scroll:left":
            return self.virtual_wheel.scroll(horizontal_hi=-device.UNITS_PER_STEP)
        if action == "scroll:right":
            return self.virtual_wheel.scroll(horizontal_hi=device.UNITS_PER_STEP)
        if action == "reload":
            return bool(self._dispatch({"command": "reload"}).get("ok"))
        if action == "repaint":
            return bool(self._dispatch({"command": "repaint"}).get("ok"))
        if action == "identify":
            return bool(self._dispatch({"command": "identify"}).get("ok"))
        return False

    def _default_widget_binding(self, widget_name: str) -> Optional[Binding]:
        if widget_name == "dial_mode":
            return Binding(action="dial:next")
        if widget_name == "volume":
            return Binding(command=["omarchy-audio-output-volume", "mute-toggle"])
        if widget_name == "brightness":
            return Binding(action="brightness:cycle")
        if widget_name == "pomodoro":
            return Binding(action="pomodoro:toggle")
        if widget_name == "superwhisper":
            return Binding(command=["superwhisper", "record"])
        return None

    def _run_binding(self, binding: Binding, what: str = "") -> None:
        if self._inputs_suspended():
            log.debug("%s: suppressed while session is locked or unverifiable", what)
            return
        if binding is None or binding.is_empty:
            if what:
                log.debug("%s: no binding", what)
            return
        # Pure widget key with no explicit override uses its built-in interactive action.
        if (
            binding.widget
            and binding.shortcut is None
            and binding.command is None
            and binding.text is None
            and binding.action is None
            and binding.macro is None
        ):
            fallback = self._default_widget_binding(binding.widget)
            if fallback is not None:
                self._run_binding(fallback, what)
                if binding.widget in ("volume", "superwhisper"):
                    self._last_state_poll = time.monotonic() - _LIVE_STATE_POLL_SECONDS + 0.25
            return
        if binding.macro is not None:
            log.debug("%s -> macro (%d steps)", what, len(binding.macro))
            self._enqueue_macro(binding.macro, what)
            return
        if binding.action is not None:
            ok = self._run_action(binding.action)
            log.debug("%s -> action %s (%s)", what, binding.action, "ran" if ok else "no-op")
            return
        try:
            ok = self.runner.run(binding)
            log.debug("%s -> %s (%s)", what, _describe(binding), "ran" if ok else "no-op")
            if ok and (
                binding.state
                or binding.widget
                or (binding.command and binding.command[0] in ("omarchy-audio-output-volume", "superwhisper"))
            ):
                self._last_state_poll = time.monotonic() - _LIVE_STATE_POLL_SECONDS + 0.25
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
            if text.startswith(_HYPR_ACTIVEWINDOW):
                payload = text[len(_HYPR_ACTIVEWINDOW):]
                window_class, _, window_title = payload.partition(",")
                wclass = window_class.strip()
                wtitle = window_title.strip()
                if self._ring_open or wclass.lower() in (
                    "org.quickshell",
                    "quickshell",
                    "omarchy-shell",
                ):
                    self._last_focus_ignored = True
                    continue
                self._last_focus_ignored = False
                if wclass != self.window_class or wtitle != self.window_title:
                    self._last_page_scroll_ts = 0.0
                self.window_class = wclass
                self.window_title = wtitle
                if self.pinned:
                    self.pinned = None
                self._reselect()
            elif text.startswith(_HYPR_ACTIVEWINDOW_V2):
                if self._ring_open or self._last_focus_ignored:
                    continue
                addr = _norm_addr(text[len(_HYPR_ACTIVEWINDOW_V2):])
                if addr:
                    self.window_address = addr
            elif text.startswith(_HYPR_WINDOWTITLE_V2):
                if self._ring_open:
                    continue
                payload = text[len(_HYPR_WINDOWTITLE_V2):]
                raw_addr, _, new_title = payload.partition(",")
                addr = _norm_addr(raw_addr)
                if addr and self.window_address and addr == self.window_address:
                    ntitle = new_title.strip()
                    if ntitle != self.window_title:
                        self.window_title = ntitle
                        self._last_page_scroll_ts = 0.0
                        if not self.pinned:
                            self._reselect()

    # --------------------------------------------------------------- status

    def _has_dedicated_profile_for_window(self) -> bool:
        if not self.window_class and not self.window_title:
            return True
        matched = match_profile(self.profiles, self.window_class, self.window_title)
        return matched is not None and not matched.is_catch_all

    def _binding_summary(
        self,
        binding: Binding,
        *,
        active: bool = False,
        widget_data: Optional[WidgetData] = None,
    ) -> Dict[str, Any]:
        if widget_data is not None:
            lbl = f"{widget_data.title} · {widget_data.subtitle}" if widget_data.subtitle else widget_data.title
            col = widget_data.color or binding.color
            glyph = ICONS.get(widget_data.icon.lower(), "") if widget_data.icon else resolve_icon(binding)
            is_act = widget_data.highlighted or active
        else:
            lbl = self._tr(binding.active_label if (active and binding.active_label) else binding.label)
            col = binding.active_color if (active and binding.active_color) else binding.color
            glyph = resolve_icon(binding, active=active)
            is_act = active
        is_submenu = bool(binding.submenu) or bool(binding.action and binding.action.startswith("ring:folder:"))
        out: Dict[str, Any] = {
            "label": lbl,
            "rawLabel": self._tr(binding.label),
            "icon": binding.icon,
            "iconGlyph": glyph,
            "image": binding.image,
            "color": col,
            "state": binding.state,
            "widget": binding.widget,
            "bindingType": binding.binding_type,
            "bindingValue": binding.binding_value,
            "summary": self._tr(_describe(binding)),
            "active": is_act,
            "hasSubmenu": is_submenu,
        }
        if widget_data is not None and 0.0 <= widget_data.progress <= 1.0:
            out["progress"] = round(widget_data.progress, 3)
        if binding.has_long_press and binding.long_press is not None:
            out["longPressLabel"] = self._tr(_describe(binding.long_press))
            out["longPressType"] = binding.long_press.binding_type
            out["longPressValue"] = binding.long_press.binding_value
        if binding.has_hold_dial and binding.hold_dial is not None:
            out["holdDialLabel"] = self._tr(binding.hold_dial.label) or (
                f"{self._tr(_describe(binding.hold_dial.ccw))}/{self._tr(_describe(binding.hold_dial.cw))}"
            )
        return out

    def status(self) -> Dict[str, object]:
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        folder_name = (
            self.active.folders[folder_id].name
            if (self.active and folder_id and folder_id in self.active.folders)
            else ""
        )
        dial_mode_idx = self.current_dial_mode_index()
        pages_meta: List[Dict[str, Any]] = []
        page_name = ""
        page_count = 1
        dial_modes_meta: List[Dict[str, Any]] = []
        dial_mode_id = ""
        dial_mode_name = ""
        dial_step = 12
        dial_accel = False
        wheel_step = 1
        dial_info: Dict[str, Any] = {}
        wheel_info: Dict[str, Any] = {}
        p1_info: Dict[str, Any] = {}
        p2_info: Dict[str, Any] = {}
        folders_meta: List[Dict[str, str]] = []

        if self.active is not None:
            eff_pages = self.active.effective_pages()
            page_count = len(eff_pages)
            page_name = self._tr(self.active.page_at(page_idx).name)
            pages_meta = [{"index": i, "name": self._tr(pg.name)} for i, pg in enumerate(eff_pages)]
            folders_meta = [
                {"id": fid, "name": self._tr(fld.name)} for fid, fld in self.active.folders.items()
            ]

            eff_modes = self.active.effective_dial_modes()
            for idx, m in enumerate(eff_modes):
                dial_modes_meta.append({
                    "index": idx,
                    "id": m.id,
                    "name": self._tr(m.name),
                    "icon": m.icon,
                    "iconGlyph": resolve_icon(Binding(label=m.name, icon=m.icon)),
                    "step": m.step,
                    "accel": m.accel,
                    "cwLabel": self._tr(_describe(m.cw)),
                    "cwType": m.cw.binding_type,
                    "cwValue": m.cw.binding_value,
                    "ccwLabel": self._tr(_describe(m.ccw)),
                    "ccwType": m.ccw.binding_type,
                    "ccwValue": m.ccw.binding_value,
                    "pressLabel": self._tr(_describe(m.press)),
                    "pressType": m.press.binding_type,
                    "pressValue": m.press.binding_value,
                })
            if eff_modes:
                cur_m = eff_modes[dial_mode_idx % len(eff_modes)]
                dial_mode_id = cur_m.id
                dial_mode_name = self._tr(cur_m.name)

            dial_triggers, dial_step, dial_accel = self.active.dial_for_mode(dial_mode_idx, page_idx)
            cw_b = dial_triggers.get("cw", Binding())
            ccw_b = dial_triggers.get("ccw", Binding())
            pr_b = dial_triggers.get("press", Binding())
            dial_info = {
                "step": dial_step,
                "accel": dial_accel,
                "cw": self._tr(_describe(cw_b)),
                "cwType": cw_b.binding_type,
                "cwValue": cw_b.binding_value,
                "ccw": self._tr(_describe(ccw_b)),
                "ccwType": ccw_b.binding_type,
                "ccwValue": ccw_b.binding_value,
                "press": self._tr(_describe(pr_b)),
                "pressType": pr_b.binding_type,
                "pressValue": pr_b.binding_value,
            }
            wheel_triggers = self.active.wheel_for_page(page_idx)
            wheel_step = self.active.wheel_step
            wheel_info = {
                "step": wheel_step,
                "cw": self._tr(_describe(wheel_triggers.get("cw", Binding()))),
                "ccw": self._tr(_describe(wheel_triggers.get("ccw", Binding()))),
                "cwType": wheel_triggers.get("cw", Binding()).binding_type,
                "cwValue": wheel_triggers.get("cw", Binding()).binding_value,
                "ccwType": wheel_triggers.get("ccw", Binding()).binding_type,
                "ccwValue": wheel_triggers.get("ccw", Binding()).binding_value,
            }
            p1_info = self._binding_summary(self.active.binding_for_page_button(1, folder_id=folder_id))
            p2_info = self._binding_summary(self.active.binding_for_page_button(2, folder_id=folder_id))

        clutch = self._active_clutch()
        clutch_active = bool(clutch and clutch[0] in self._clutch_used)
        clutch_label = (
            clutch[1].hold_dial.label
            if (clutch and clutch[1].hold_dial is not None)
            else ""
        )

        ring_items = self._active_ring_items()
        root_ring_items = self._saved_root_ring_items()
        ring_meta = {
            "open": self._ring_open,
            "x": self._ring_x,
            "y": self._ring_y,
            "monitor": self._ring_monitor,
            "depth": len(self._ring_stack),
            "title": self._active_ring_title(),
            "selectedIndex": self._ring_index % len(ring_items) if ring_items else 0,
            "items": [
                {**self._binding_summary(item), "index": idx}
                for idx, item in enumerate(ring_items)
            ],
            "rootItems": [
                {**self._binding_summary(item), "index": idx}
                for idx, item in enumerate(root_ring_items)
            ],
        }

        return {
            "running": True,
            "keypad": {
                "connected": self.keypad_fd is not None,
                "path": self.keypad_path,
                "brightness": self.brightness,
                "brightnessSupported": self._brightness_feat_idx is not None,
            },
            "dialpad": {
                "connected": self.dialpad_fd is not None,
                "path": self.dialpad_path,
                "name": self.dialpad_name,
                "battery": self.dialpad_battery,
            },
            "profile": self.active.id if self.active else None,
            "profileName": self._tr(self.active.name) if self.active else None,
            "profileBuiltin": self.active.builtin if self.active else True,
            "language": self.language,
            "languageMode": self.language_mode,
            "pinned": self.pinned,
            "pageIndex": page_idx,
            "pageCount": page_count,
            "pageName": page_name,
            "pages": pages_meta,
            "folder": folder_id,
            "folderName": self._tr(folder_name),
            "folders": folders_meta,
            "dialModeIndex": dial_mode_idx,
            "dialModeId": dial_mode_id,
            "dialModeName": dial_mode_name,
            "dialModes": dial_modes_meta,
            "dialStep": dial_step,
            "dialAccel": dial_accel,
            "clutchActive": clutch_active,
            "clutchLabel": self._tr(clutch_label),
            "wheelStep": wheel_step,
            "dial": dial_info,
            "wheel": wheel_info,
            "p1": p1_info,
            "p2": p2_info,
            "ring": ring_meta,
            "window": {"class": self.window_class, "title": self.window_title},
            "hasProfileForWindow": self._has_dedicated_profile_for_window(),
            "profiles": [
                {
                    "id": p.id,
                    "name": self._tr(p.name),
                    "builtin": p.builtin,
                    "pageCount": p.page_count,
                    "dialModeCount": len(p.effective_dial_modes()),
                }
                for p in self.profiles
            ],
            "keys": self._keys_for_status(),
            "buttons": self._buttons_for_status(),
            "iconCatalog": [{"name": k, "glyph": v} for k, v in sorted(ICONS.items())],
            "actionCatalog": translate_catalog(ACTION_CATALOG, self.language),
            "wtype": self.runner.available,
        }

    def _keys_for_status(self) -> List[Dict[str, Any]]:
        if self.active is None:
            return []
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        active_set = self._active_key_indices()
        result = []
        for index in range(protocol.KEY_COUNT):
            b = self.active.binding_for_key(index, page_idx, folder_id=folder_id)
            wdata = self._widget_data_for_binding(index, b)
            item = self._binding_summary(b, active=(index in active_set), widget_data=wdata)
            item["index"] = str(index)
            result.append(item)
        return result

    def _buttons_for_status(self) -> List[Dict[str, Any]]:
        if self.active is None:
            return []
        page_idx = self.current_page_index()
        result = []
        for name in DIALPAD_BUTTONS:
            b = self.active.binding_for_button(name, page_idx)
            item = self._binding_summary(b)
            item["name"] = name
            result.append(item)
        return result

    def _write_status(self) -> None:
        tmp = self.config.status_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.status(), handle, ensure_ascii=False)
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

    def _target_profile_from_req(self, request: Dict[str, Any]) -> Optional[Profile]:
        pid = str(request.get("profile") or (self.active.id if self.active else ""))
        return next((p for p in self.profiles if p.id == pid), None)

    def _save_and_reload_profile(self, updated: Profile, *, repaint: bool = True) -> str:
        path = save_profile(updated, self.config.user_profiles)
        self.load_profiles()
        if repaint:
            self.renderer.invalidate()
        self._reselect(force_repaint=repaint)
        return path

    def _dispatch(self, request: Dict[str, Any]) -> Dict[str, Any]:
        command = str(request.get("command", ""))

        if command == "status":
            return {"ok": True, "status": self.status()}

        if command == "set-language":
            wanted = str(request.get("language") or "auto").strip().lower()
            if wanted not in LANGUAGE_MODES:
                return {"ok": False, "error": f"invalid language: {wanted!r} (expected auto, en, or es)"}
            self.language_mode = wanted
            self.language = detect_language(wanted)
            self._lang_sig = self._language_signature()
            self._save_settings()
            self.renderer.invalidate()
            self._repaint()
            self._show_osd(ui_text("osd.language", self.language, code=self.language.upper()))
            return {"ok": True, "language": self.language, "languageMode": self.language_mode}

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

        if command == "set-page":
            return self._set_page(request.get("page", "next"))

        if command == "add-page":
            target = self._target_profile_from_req(request)
            if target is None:
                return {"ok": False, "error": "no active profile"}
            try:
                updated = with_added_page(target, str(request.get("name") or ""))
                new_idx = updated.page_count - 1
                self._page_by_profile[updated.id] = new_idx
                self._folder_by_profile[updated.id] = None
                path = self._save_and_reload_profile(updated, repaint=True)
                return {"ok": True, "page": new_idx, "path": path}
            except (ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "remove-page":
            target = self._target_profile_from_req(request)
            if target is None:
                return {"ok": False, "error": "no active profile"}
            try:
                pidx = int(request.get("page") if request.get("page") is not None else self.current_page_index())
                updated = with_removed_page(target, pidx)
                self._page_by_profile[updated.id] = min(pidx, updated.page_count - 1)
                path = self._save_and_reload_profile(updated, repaint=True)
                return {"ok": True, "pageCount": updated.page_count, "path": path}
            except (TypeError, ValueError, ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "rename-page":
            target = self._target_profile_from_req(request)
            if target is None:
                return {"ok": False, "error": "no active profile"}
            try:
                pidx = int(request.get("page") if request.get("page") is not None else self.current_page_index())
                updated = with_renamed_page(target, pidx, str(request.get("name") or ""))
                path = self._save_and_reload_profile(updated, repaint=False)
                return {"ok": True, "path": path}
            except (TypeError, ValueError, ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "add-folder":
            target = self._target_profile_from_req(request)
            if target is None:
                return {"ok": False, "error": "no active profile"}
            try:
                fid = str(request.get("id") or request.get("name") or "")
                fname = str(request.get("name") or fid)
                updated = with_added_folder(target, fid, fname)
                slug = next((k for k in updated.folders if k not in target.folders), fid.strip().lower())
                self._folder_by_profile[updated.id] = slug if slug in updated.folders else None
                path = self._save_and_reload_profile(updated, repaint=True)
                return {"ok": True, "folder": self._folder_by_profile.get(updated.id), "path": path}
            except (ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "remove-folder":
            target = self._target_profile_from_req(request)
            if target is None:
                return {"ok": False, "error": "no active profile"}
            try:
                fid = str(request.get("id") or self.current_folder_id() or "")
                updated = with_removed_folder(target, fid)
                if self._folder_by_profile.get(updated.id) == fid:
                    self._folder_by_profile[updated.id] = None
                path = self._save_and_reload_profile(updated, repaint=True)
                return {"ok": True, "path": path}
            except (ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "swap-keys":
            target = self._target_profile_from_req(request)
            if target is None:
                return {"ok": False, "error": "no active profile"}
            try:
                ka = int(request.get("key_a"))
                kb = int(request.get("key_b"))
                pidx = int(request.get("page") if request.get("page") is not None else self.current_page_index())
                fid = request.get("folder") or self.current_folder_id()
                updated = with_swapped_keys(target, pidx, ka, kb, folder_id=fid)
                path = self._save_and_reload_profile(updated, repaint=True)
                return {"ok": True, "path": path}
            except (TypeError, ValueError, ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "set-folder":
            return self._set_folder(request.get("folder"))

        if command == "set-dial-mode":
            return self._set_dial_mode(request.get("mode", "next"))

        if command == "brightness":
            val = request.get("level")
            if val is None or val == "":
                return {"ok": True, "brightness": self.brightness}
            if val == "up":
                self.set_brightness(min(100, self.brightness + 15))
            elif val == "down":
                self.set_brightness(max(0, self.brightness - 15))
            elif val == "cycle":
                self._run_action("brightness:cycle")
            else:
                try:
                    self.set_brightness(int(val))
                except (TypeError, ValueError):
                    return {"ok": False, "error": f"invalid brightness: {val!r}"}
            return {"ok": True, "brightness": self.brightness}

        if command == "ring":
            verb = str(request.get("verb", "toggle"))
            if verb == "open":
                return self._open_ring()
            if verb == "close":
                return self._close_ring()
            if verb == "back":
                return self._ring_back()
            if verb == "toggle":
                return self._close_ring() if self._ring_open else self._open_ring()
            if verb == "activate":
                return self._activate_ring(request.get("index"))
            return {"ok": False, "error": f"unknown ring verb: {verb}"}

        if command == "trigger":
            return self._trigger_control(
                str(request.get("kind", "")), request.get("target")
            )

        if command == "set-step":
            return self._update_step(
                str(request.get("control", "dial")),
                request.get("step"),
            )

        if command == "set-accel":
            return self._update_accel(bool(request.get("accel", False)))

        if command == "set-key":
            return self._update_key(request)

        if command == "set-button":
            return self._update_button(request)

        if command == "set-wheel":
            return self._update_wheel(request)

        if command == "set-dial-trigger":
            return self._update_dial_trigger(request)

        if command == "set-ring-item":
            return self._update_ring_item(request)

        if command == "export-pack":
            try:
                dest = str(request.get("path") or "").strip()
                if not dest:
                    stamp = time.strftime("%Y%m%d-%H%M%S")
                    dest = os.path.expanduser(f"~/.config/mxconsole/backups/mxconsole-{stamp}.tar.gz")
                pid = str(request.get("profile") or "").strip() or None
                res = export_profile_pack(
                    dest,
                    user_dir=self.config.user_profiles,
                    icons_dir=self.config.icons_dir,
                    builtin_dir=self.config.builtin_profiles,
                    profile_id=pid,
                )
                self._show_osd(f"Backup guardado ({len(res['profiles'])} perfil(es))")
                return {"ok": True, **res}
            except (ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "import-pack":
            try:
                src = str(request.get("path") or "").strip()
                res = import_profile_pack(
                    src,
                    user_dir=self.config.user_profiles,
                    icons_dir=self.config.icons_dir,
                )
                self.load_profiles()
                self.renderer.invalidate()
                self._reselect(force_repaint=True)
                self._show_osd(f"Importados {len(res['profiles'])} perfil(es)")
                return {"ok": True, **res}
            except (ProfileError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

        if command == "create-profile":
            return self._create_profile(
                str(request.get("window_class") or self.window_class),
                request.get("name"),
            )

        if command == "reset-profile":
            pid = str(request.get("id") or (self.active.id if self.active else ""))
            if not pid:
                return {"ok": False, "error": "no profile id"}
            removed = delete_user_profile(pid, self.config.user_profiles)
            self.load_profiles()
            self.renderer.invalidate()
            self._reselect(force_repaint=True)
            return {"ok": True, "reset": removed, "profile": pid}

        if command == "reload":
            try:
                self.load_profiles()
            except ProfileError as exc:
                return {"ok": False, "error": str(exc)}
            self._refresh_theme_if_changed(force=True)
            self._reselect(force_repaint=True)
            return {"ok": True, "profiles": len(self.profiles)}

        if command == "reload-theme":
            self._refresh_theme_if_changed(force=True)
            return {"ok": True}

        if command == "identify":
            for index in range(protocol.KEY_COUNT):
                self._repaint(index)
                time.sleep(0.08)
            self._repaint(None)
            return {"ok": True}

        if command == "repaint":
            self._reconnect_console()
            return {
                "ok": True,
                "keypad": self.keypad_fd is not None,
                "dialpad": self.dialpad_fd is not None,
            }

        return {"ok": False, "error": f"unknown command: {command}"}

    def _trigger_control(self, kind: str, target: Any) -> Dict[str, Any]:
        if self.active is None:
            return {"ok": False, "error": "no active profile"}
        page_idx = self.current_page_index()
        folder_id = self.current_folder_id()
        if kind == "key":
            try:
                idx = int(target)
            except (TypeError, ValueError):
                return {"ok": False, "error": f"invalid key index: {target!r}"}
            if not 0 <= idx < protocol.KEY_COUNT:
                return {"ok": False, "error": f"key index out of range: {idx}"}
            binding = self.active.binding_for_key(idx, page_idx, folder_id=folder_id)
            self._activate_key_or_binding(binding, f"ipc key #{idx + 1}", key_index=idx)
            return {"ok": True}
        if kind == "button":
            name = str(target or "")
            if name not in DIALPAD_BUTTONS:
                return {"ok": False, "error": f"unknown button: {name!r}"}
            binding = self.active.binding_for_button(name, page_idx)
            self._run_binding(binding, f"ipc button {name}")
            return {"ok": True}
        if kind in ("p1", "p2"):
            which = 1 if kind == "p1" else 2
            binding = self.active.binding_for_page_button(which, folder_id=folder_id)
            self._run_binding(binding, f"ipc {kind}")
            return {"ok": True}
        if kind == "dial":
            direction = str(target or "press")
            triggers, _, _ = self.active.dial_for_mode(self.current_dial_mode_index(), page_idx)
            binding = triggers.get(direction, Binding())
            self._run_binding(binding, f"ipc dial {direction}")
            return {"ok": True}
        if kind == "wheel":
            direction = str(target or "cw")
            triggers = self.active.wheel_for_page(page_idx)
            binding = triggers.get(direction, Binding())
            self._run_binding(binding, f"ipc wheel {direction}")
            return {"ok": True}
        return {"ok": False, "error": f"unknown trigger kind: {kind!r}"}

    def _build_binding_from_request(self, request: Dict[str, Any], where: str) -> Binding:
        raw_binding: Dict[str, Any] = {}
        for field in ("label", "icon", "image", "color", "state", "widget", "shortcut", "text", "action"):
            val = request.get(field)
            if val is not None and val != "":
                raw_binding[field] = val
        exec_cmd = request.get("exec")
        if exec_cmd is not None and exec_cmd != "":
            raw_binding["command"] = exec_cmd
        if request.get("long_press"):
            raw_binding["long_press"] = request["long_press"]
        if request.get("cycle"):
            raw_binding["cycle"] = request["cycle"]
        return _binding_from(raw_binding, where)

    def _update_step(self, control: str, step_raw: Any) -> Dict[str, Any]:
        if self.active is None:
            return {"ok": False, "error": "no active profile"}
        try:
            step = int(step_raw)
            updated = with_updated_step(
                self.active,
                control,
                step,
                dial_mode_index=self.current_dial_mode_index(),
            )
            path = self._save_and_reload_profile(updated, repaint=False)
            return {"ok": True, "step": step, "path": path}
        except (TypeError, ValueError, ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _update_accel(self, accel: bool) -> Dict[str, Any]:
        if self.active is None:
            return {"ok": False, "error": "no active profile"}
        try:
            updated = with_updated_accel(
                self.active,
                accel,
                dial_mode_index=self.current_dial_mode_index(),
            )
            path = self._save_and_reload_profile(updated, repaint=False)
            return {"ok": True, "accel": accel, "path": path}
        except (ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _update_key(self, request: Dict[str, Any]) -> Dict[str, Any]:
        target_profile = self._target_profile_from_req(request)
        if target_profile is None:
            return {"ok": False, "error": "unknown profile"}
        try:
            key_idx = int(request.get("key"))
            page_idx = int(request.get("page") if request.get("page") is not None else self.current_page_index())
            folder_id = request.get("folder") or self.current_folder_id()
            binding = self._build_binding_from_request(request, f"set-key.{key_idx + 1}")
            updated = with_updated_key(
                target_profile, page_idx, key_idx, binding, folder_id=folder_id
            )
            path = self._save_and_reload_profile(updated, repaint=True)
            return {"ok": True, "path": path, "profile": updated.id}
        except (TypeError, ValueError, ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _update_button(self, request: Dict[str, Any]) -> Dict[str, Any]:
        target_profile = self._target_profile_from_req(request)
        if target_profile is None:
            return {"ok": False, "error": "unknown profile"}
        try:
            name = str(request.get("name", ""))
            binding = self._build_binding_from_request(request, f"set-button.{name}")
            updated = with_updated_button(target_profile, name, binding)
            path = self._save_and_reload_profile(updated, repaint=False)
            return {"ok": True, "path": path, "profile": updated.id}
        except (TypeError, ValueError, ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _update_wheel(self, request: Dict[str, Any]) -> Dict[str, Any]:
        target_profile = self._target_profile_from_req(request)
        if target_profile is None:
            return {"ok": False, "error": "unknown profile"}
        try:
            direction = str(request.get("direction", ""))
            binding = self._build_binding_from_request(request, f"set-wheel.{direction}")
            updated = with_updated_wheel(target_profile, direction, binding)
            path = self._save_and_reload_profile(updated, repaint=False)
            return {"ok": True, "path": path, "profile": updated.id}
        except (TypeError, ValueError, ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _update_dial_trigger(self, request: Dict[str, Any]) -> Dict[str, Any]:
        target_profile = self._target_profile_from_req(request)
        if target_profile is None:
            return {"ok": False, "error": "unknown profile"}
        try:
            trigger = str(request.get("trigger", ""))
            midx = int(request.get("mode") if request.get("mode") is not None else self.current_dial_mode_index())
            binding = self._build_binding_from_request(request, f"set-dial-trigger.{trigger}")
            updated = with_updated_dial_mode_trigger(target_profile, midx, trigger, binding)
            path = self._save_and_reload_profile(updated, repaint=False)
            return {"ok": True, "path": path, "profile": updated.id}
        except (TypeError, ValueError, ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _update_ring_item(self, request: Dict[str, Any]) -> Dict[str, Any]:
        target_profile = self._target_profile_from_req(request)
        if target_profile is None:
            return {"ok": False, "error": "unknown profile"}
        try:
            idx = int(request.get("index", 0))
            append = bool(request.get("append", False))
            remove = bool(request.get("remove", False))
            binding = None if remove else self._build_binding_from_request(request, f"set-ring.{idx}")
            # If editing a profile that fell back to default's ring, seed from current root ring first.
            base_prof = target_profile
            if not base_prof.ring and self._root_ring_items():
                import dataclasses as _dc
                base_prof = _dc.replace(base_prof, ring=self._root_ring_items())
            updated = with_updated_ring_item(base_prof, idx, binding, append=append, remove=remove)
            path = self._save_and_reload_profile(updated, repaint=False)
            return {"ok": True, "path": path, "profile": updated.id}
        except (TypeError, ValueError, ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def _create_profile(self, window_class: str, name: Optional[str]) -> Dict[str, Any]:
        try:
            profile = create_profile_for_window(window_class, name=name)
            path = save_profile(profile, self.config.user_profiles)
            self.load_profiles()
            self.pinned = profile.id
            self.renderer.invalidate()
            self._reselect(force_repaint=True)
            return {"ok": True, "profile": profile.id, "path": path}
        except (ProfileError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------ run

    def run(self) -> None:
        self._running = True
        self._load_settings()
        self.load_profiles()
        self._theme_sig = self._theme_signature()
        self.renderer = Renderer(Theme(load_theme(self.config.theme_dir)))
        self.virtual_keyboard.open()
        self.virtual_wheel.open()
        self._open_control_socket()
        self._connect_hyprland()
        self._connect_devices()
        self._check_session_lock()
        self._poll_live_states(force=True)
        self._write_status()

        log.info("mxconsole daemon ready")
        try:
            while self._running:
                self._tick()
        finally:
            self._shutdown()

    def _tick(self) -> None:
        gap = self._suspend_gap()
        if gap >= _RESUME_GAP_SECONDS:
            self._resumed(gap)

        self._flush_long_presses()
        self._flush_macro_queue()
        self._tick_fast_widgets()

        now = time.monotonic()
        if now - self._last_reconnect >= _RECONNECT_SECONDS:
            self._last_reconnect = now
            if self.keypad_fd is None or self.dialpad_fd is None:
                self._connect_devices()
            if self.hypr_sock is None:
                self._connect_hyprland()
            self._refresh_theme_if_changed(force=False)
            self._refresh_language_if_changed(force=False)
            self._check_session_lock()
            self._poll_live_states(force=False)
            if (
                not self.config.dry_run
                and self.dialpad_fd is not None
                and (now - self._last_battery_poll) >= _BATTERY_POLL_SECONDS
            ):
                self._last_battery_poll = now
                bat = device.read_dialpad_battery(self.dialpad_serial)
                if bat != self.dialpad_battery:
                    self.dialpad_battery = bat
                    self._write_status()

        readers: List[Tuple[int, str]] = []
        if self.keypad_fd is not None:
            readers.append((self.keypad_fd, "keypad"))
        if self.dialpad_fd is not None:
            readers.append((self.dialpad_fd, "dialpad"))
        if self.hypr_sock is not None:
            readers.append((self.hypr_sock.fileno(), "hypr"))
        if self.control_sock is not None:
            readers.append((self.control_sock.fileno(), "control"))

        timeout = 1.0
        if self._pending_long or self._macro_queue:
            timeout = 0.04

        if not readers:
            time.sleep(min(0.2, timeout))
            return

        try:
            ready, _, _ = select.select([fd for fd, _ in readers], [], [], timeout)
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
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    def _mono_seconds(self) -> float:
        return time.monotonic()

    def _suspend_gap(self) -> float:
        boot = self._boot_seconds()
        mono = self._mono_seconds()
        gap = (boot - self._last_boot) - (mono - self._last_mono)
        self._last_boot = boot
        self._last_mono = mono
        return gap

    def _resumed(self, gap: float) -> None:
        log.info(
            "resumed from sleep (%.0fs unaccounted for); reconnecting the console", gap
        )
        self._reconnect_console()

    def _reconnect_console(self) -> None:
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
        self._brightness_feat_idx = None
        self.renderer.invalidate()
        self._write_status()

    def _lose_dialpad(self) -> None:
        log.info("dialpad disconnected")
        if self.dialpad_fd is not None:
            device.grab_input(self.dialpad_fd, False)
            try:
                os.close(self.dialpad_fd)
            except OSError:
                pass
        self.dialpad_fd = None
        self.dialpad_path = ""
        self.dialpad_name = ""
        self.dialpad_serial = ""
        self.dialpad_battery = None
        self._held_buttons.clear()
        self._clutch_used.clear()
        self._pending_hi.clear()
        self._hires_seen.clear()
        self._write_status()

    def _shutdown(self) -> None:
        self._close_devices()
        self.virtual_keyboard.close()
        self.virtual_wheel.close()
        self._close_control_socket()
        if self.hypr_sock is not None:
            self.hypr_sock.close()
            self.hypr_sock = None

    def stop(self) -> None:
        self._running = False
