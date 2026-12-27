"""Profiles: which physical control does what, in which application.

Supports:
* single-page (``keys``) or multi-page (``pages``, navigated via P1/P2),
* nested sub-menus (``folders``, opened with ``folder:open:<id>``),
* switchable ``dial_modes`` with optional velocity acceleration (``accel``),
* ``hold_dial`` temporary clutch layer on Dialpad buttons (*Hold & Turn*),
* ``cycle`` Multi-Toggle sequential state keys (2..8 states on one LCD key),
* ``macro`` (Smart Actions: multi-step sequences with optional ``sleep_ms``),
* ``long_press`` secondary bindings on dialpad buttons and keypad keys,
* ``ring`` radial Actions Ring items with nested ``submenu`` sub-rings,
* custom PNG/SVG ``image`` icons, auto-resolved ``app:<name>`` desktop icons,
  live system ``state`` toggles, and live LCD ``widget`` gauges,
* safe ``.tar.gz`` Profile Pack ``export_profile_pack`` / ``import_profile_pack``.

This module is pure logic (matching, validation, chord parsing, serialization);
executing an action lives in :mod:`mxconsole.actions` and :mod:`mxconsole.daemon`.
"""

from __future__ import annotations

import bz2
import dataclasses
import gzip
import io
import json
import lzma
import os
import re
import tarfile
import tempfile
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    "Binding",
    "HoldDial",
    "Page",
    "Folder",
    "DialMode",
    "Profile",
    "ProfileError",
    "DIALPAD_BUTTONS",
    "COLOR_ROLES",
    "LIVE_STATES",
    "LIVE_WIDGETS",
    "ACTION_CATALOG",
    "DEFAULT_DIAL_STEP",
    "DEFAULT_WHEEL_STEP",
    "parse_chord",
    "validate_action",
    "load_profiles",
    "match_profile",
    "save_profile",
    "delete_user_profile",
    "create_profile_for_window",
    "with_updated_key",
    "with_swapped_keys",
    "with_added_page",
    "with_removed_page",
    "with_renamed_page",
    "with_added_folder",
    "with_removed_folder",
    "with_updated_button",
    "with_updated_wheel",
    "with_updated_dial_mode_trigger",
    "with_updated_ring_item",
    "with_updated_step",
    "with_updated_accel",
    "export_profile_pack",
    "import_profile_pack",
]

_KEY_RE = re.compile(r"^[1-9]$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_TRIGGERS = ("cw", "ccw", "press")
_PAGE_KEYS = ("p1", "p2")
_WHEEL_TRIGGERS = ("cw", "ccw")

DEFAULT_DIAL_STEP = 12
DEFAULT_WHEEL_STEP = 1
_STEP_KEY = "step"

COLOR_ROLES = frozenset({
    "accent",
    "red",
    "green",
    "yellow",
    "blue",
    "purple",
    "cyan",
    "orange",
    "muted",
})

LIVE_STATES = frozenset({
    "mute",
    "mic_mute",
    "nightlight",
    "recording",
    "media_playing",
    "idle",
    "superwhisper",
})

LIVE_WIDGETS = frozenset({
    "dial_mode",
    "volume",
    "brightness",
    "pomodoro",
    "system",
    "clock",
    "superwhisper",
})

DIALPAD_BUTTONS = ("top_left", "top_right", "bottom_left", "bottom_right")

_STATIC_ACTIONS = frozenset({
    "page:next",
    "page:prev",
    "folder:back",
    "dial:next",
    "dial:prev",
    "profile:auto",
    "profile:next",
    "window:next",
    "window:prev",
    "ring:toggle",
    "ring:open",
    "ring:close",
    "ring:back",
    "brightness:up",
    "brightness:down",
    "brightness:cycle",
    "pomodoro:toggle",
    "pomodoro:reset",
    "scroll:up",
    "scroll:down",
    "scroll:fine_up",
    "scroll:fine_down",
    "scroll:page_up",
    "scroll:page_down",
    "scroll:left",
    "scroll:right",
    "reload",
    "repaint",
    "identify",
})

# Guided Action Picker presets exposed to BarWidget.qml for 1-click setup.
ACTION_CATALOG: Tuple[Dict[str, Any], ...] = (
    # Audio & Media
    {"category": "Media y Audio", "label": "Play/Pausa", "type": "command", "value": "omarchy-shell -q media playPause", "icon": "play_pause", "color": "accent"},
    {"category": "Media y Audio", "label": "Silencio", "type": "command", "value": "omarchy-audio-output-volume mute-toggle", "icon": "mute", "color": "yellow"},
    {"category": "Media y Audio", "label": "Cambiar Salida", "type": "command", "value": "omarchy-audio-output-switch", "icon": "audio_out", "color": "green"},
    {"category": "Media y Audio", "label": "Micrófono", "type": "command", "value": "omarchy-audio-input-mute", "icon": "mic_mute", "color": "orange"},
    # Captures, Voice & AI
    {"category": "Capturas y Voz", "label": "Dictar", "type": "command", "value": "superwhisper record", "icon": "mic", "color": "purple"},
    {"category": "Capturas y Voz", "label": "Captura Región", "type": "command", "value": "omarchy-capture-screenshot region save", "icon": "screenshot", "color": "cyan"},
    {"category": "Capturas y Voz", "label": "Cap. Pantalla", "type": "command", "value": "omarchy-capture-screenshot fullscreen save", "icon": "monitor", "color": "cyan"},
    {"category": "Capturas y Voz", "label": "Grabar Vídeo", "type": "command", "value": "omarchy-capture-screenrecording", "icon": "record", "color": "red"},
    {"category": "Capturas y Voz", "label": "Texto OCR", "type": "command", "value": "omarchy-capture-text", "icon": "ocr", "color": "blue"},
    {"category": "Capturas y Voz", "label": "Portapapeles", "type": "command", "value": "omarchy-menu-clipboard", "icon": "clipboard", "color": "purple"},
    # Windows & System
    {"category": "Ventanas", "label": "App Sig.", "type": "action", "value": "window:next", "icon": "next", "color": "accent"},
    {"category": "Ventanas", "label": "App Ant.", "type": "action", "value": "window:prev", "icon": "previous", "color": "accent"},
    {"category": "Ventanas", "label": "Pantalla Comp.", "type": "command", "value": "hyprctl dispatch 'hl.dsp.window.fullscreen({ mode = \"fullscreen\" })'", "icon": "fullscreen", "color": "accent"},
    {"category": "Ventanas", "label": "Flotante", "type": "command", "value": "hyprctl dispatch 'hl.dsp.window.float({ action = \"toggle\" })'", "icon": "float", "color": "cyan"},
    {"category": "Ventanas", "label": "Luz Noche", "type": "command", "value": "omarchy toggle nightlight", "icon": "nightlight", "color": "yellow"},
    {"category": "Ventanas", "label": "Bloquear", "type": "command", "value": "omarchy-system-lock", "icon": "lock", "color": "red"},
    # Console navigation
    {"category": "Consola", "label": "Actions Ring", "type": "action", "value": "ring:toggle", "icon": "ring", "color": "accent"},
    {"category": "Consola", "label": "Modo Dial", "type": "action", "value": "dial:next", "icon": "dial", "color": "purple"},
    {"category": "Consola", "label": "Pág. Sig.", "type": "action", "value": "page:next", "icon": "next_page", "color": "cyan"},
    {"category": "Consola", "label": "Brillo LCD", "type": "action", "value": "brightness:cycle", "icon": "brightness", "color": "yellow"},
    # Live LCD Widgets
    {"category": "Widgets LCD", "label": "Modo Dial", "type": "widget", "value": "dial_mode", "icon": "dial", "color": "accent"},
    {"category": "Widgets LCD", "label": "Volumen %", "type": "widget", "value": "volume", "icon": "volume", "color": "green"},
    {"category": "Widgets LCD", "label": "Brillo %", "type": "widget", "value": "brightness", "icon": "brightness", "color": "yellow"},
    {"category": "Widgets LCD", "label": "Pomodoro", "type": "widget", "value": "pomodoro", "icon": "clock", "color": "orange"},
    {"category": "Widgets LCD", "label": "CPU / RAM", "type": "widget", "value": "system", "icon": "analytics", "color": "cyan"},
    {"category": "Widgets LCD", "label": "Reloj", "type": "widget", "value": "clock", "icon": "clock", "color": "blue"},
    {"category": "Widgets LCD", "label": "Superwhisper", "type": "widget", "value": "superwhisper", "icon": "mic", "color": "purple"},
)

_MOD_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "meta": "logo",
    "super": "logo",
    "logo": "logo",
    "win": "logo",
    "cmd": "logo",
    "command": "logo",
    "altgr": "altgr",
}

_KEY_ALIASES = {
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "space": "space",
    "spacebar": "space",
    "tab": "Tab",
    "iso_left_tab": "ISO_Left_Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pagedown": "Next",
    "pgup": "Prior",
    "pgdn": "Next",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "plus": "plus",
    "minus": "minus",
    "equal": "equal",
    "comma": "comma",
    "period": "period",
    "slash": "slash",
    "backslash": "backslash",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
    "braceleft": "braceleft",
    "braceright": "braceright",
    "semicolon": "semicolon",
    "colon": "colon",
    "apostrophe": "apostrophe",
    "grave": "grave",
    "less": "less",
    "greater": "greater",
    "underscore": "underscore",
    "asterisk": "asterisk",
    "hash": "numbersign",
    "numbersign": "numbersign",
    "kp_add": "KP_Add",
    "kp_subtract": "KP_Subtract",
}


class ProfileError(ValueError):
    """A profile file is malformed. The message names the offending field."""


def validate_action(action: str, where: str = "action") -> str:
    """Validate a built-in daemon action name."""
    if not isinstance(action, str) or not action.strip():
        raise ProfileError(f"{where}: action must be a non-empty string")
    act = action.strip()
    if act in _STATIC_ACTIONS:
        return act
    if act.startswith("page:"):
        arg = act.split(":", 1)[1]
        if arg.isdigit() and 1 <= int(arg) <= 16:
            return act
    if act.startswith("folder:open:") and act.split(":", 2)[2].strip():
        return act
    if act.startswith("ring:folder:") and act.split(":", 2)[2].strip():
        return act
    if act.startswith("dial:mode:") and act.split(":", 2)[2].strip():
        return act
    if act.startswith("profile:set:") and act.split(":", 2)[2].strip():
        return act
    if act.startswith("brightness:"):
        arg = act.split(":", 1)[1]
        if arg.isdigit() and 0 <= int(arg) <= 100:
            return act
    raise ProfileError(f"{where}: unknown action {action!r}")


def _validate_color(color: Any, where: str) -> str:
    if color is None or color == "":
        return ""
    if not isinstance(color, str):
        raise ProfileError(f"{where}.color: expected a string")
    cleaned = color.strip()
    if cleaned.lower() in COLOR_ROLES:
        return cleaned.lower()
    if _HEX_COLOR_RE.match(cleaned):
        return cleaned
    raise ProfileError(
        f"{where}.color: unknown color {color!r} "
        f"(use #rrggbb or one of {', '.join(sorted(COLOR_ROLES))})"
    )


def _validate_state(state: Any, where: str) -> str:
    if state is None or state == "":
        return ""
    if not isinstance(state, str):
        raise ProfileError(f"{where}.state: expected a string")
    cleaned = state.strip().lower()
    if cleaned not in LIVE_STATES:
        raise ProfileError(
            f"{where}.state: unknown state {state!r} "
            f"(expected {', '.join(sorted(LIVE_STATES))})"
        )
    return cleaned


def _validate_widget(widget: Any, where: str) -> str:
    if widget is None or widget == "":
        return ""
    if not isinstance(widget, str):
        raise ProfileError(f"{where}.widget: expected a string")
    cleaned = widget.strip().lower()
    if cleaned not in LIVE_WIDGETS:
        raise ProfileError(
            f"{where}.widget: unknown widget {widget!r} "
            f"(expected {', '.join(sorted(LIVE_WIDGETS))})"
        )
    return cleaned


def _parse_macro(raw: Any, where: str) -> Tuple[Dict[str, Any], ...]:
    if not isinstance(raw, list) or not raw:
        raise ProfileError(f"{where}.macro: expected a non-empty array of steps")
    if len(raw) > 32:
        raise ProfileError(f"{where}.macro: too many steps (max 32)")
    steps: List[Dict[str, Any]] = []
    for idx, step in enumerate(raw):
        sw = f"{where}.macro[{idx}]"
        if not isinstance(step, dict):
            raise ProfileError(f"{sw}: expected an object")
        unknown = set(step) - {"shortcut", "command", "text", "action", "sleep_ms"}
        if unknown:
            raise ProfileError(f"{sw}: unknown field(s): {', '.join(sorted(unknown))}")
        if len(step) != 1:
            raise ProfileError(f"{sw}: give exactly one of shortcut, command, text, action or sleep_ms")
        if "sleep_ms" in step:
            ms = step["sleep_ms"]
            if isinstance(ms, bool) or not isinstance(ms, int) or not (1 <= ms <= 10000):
                raise ProfileError(f"{sw}.sleep_ms: expected an integer 1..10000")
            steps.append({"sleep_ms": ms})
        elif "shortcut" in step:
            sc = step["shortcut"]
            if not isinstance(sc, str):
                raise ProfileError(f"{sw}.shortcut: expected a string")
            parse_chord(sc)
            steps.append({"shortcut": sc})
        elif "command" in step:
            cmd = step["command"]
            if isinstance(cmd, str):
                cmd = [cmd]
            if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
                raise ProfileError(f"{sw}.command: expected a non-empty string or array of strings")
            steps.append({"command": list(cmd)})
        elif "text" in step:
            tx = step["text"]
            if not isinstance(tx, str):
                raise ProfileError(f"{sw}.text: expected a string")
            steps.append({"text": tx})
        elif "action" in step:
            act = validate_action(step["action"], f"{sw}.action")
            steps.append({"action": act})
    return tuple(steps)


@dataclasses.dataclass(frozen=True)
class HoldDial:
    """Temporary dial layer active while a Dialpad button is held down (*Hold & Turn*)."""

    label: str = ""
    step: int = DEFAULT_DIAL_STEP
    accel: bool = False
    cw: "Binding" = dataclasses.field(default_factory=lambda: Binding())
    ccw: "Binding" = dataclasses.field(default_factory=lambda: Binding())

    @property
    def is_empty(self) -> bool:
        return self.cw.is_empty and self.ccw.is_empty

    def as_triggers(self) -> Dict[str, "Binding"]:
        return {"cw": self.cw, "ccw": self.ccw}

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.label:
            out["label"] = self.label
        if self.step != DEFAULT_DIAL_STEP:
            out["step"] = self.step
        if self.accel:
            out["accel"] = True
        if not self.cw.is_empty:
            out["cw"] = self.cw.to_json()
        if not self.ccw.is_empty:
            out["ccw"] = self.ccw.to_json()
        return out


@dataclasses.dataclass(frozen=True)
class Binding:
    """One physical control's action (with optional ``long_press``, ``hold_dial``, ``cycle``, ``submenu``, or ``widget``)."""

    label: str = ""
    shortcut: Optional[str] = None
    command: Optional[List[str]] = None
    text: Optional[str] = None
    action: Optional[str] = None
    macro: Optional[Tuple[Dict[str, Any], ...]] = None
    cycle: Optional[Tuple["Binding", ...]] = None
    submenu: Optional[Tuple["Binding", ...]] = None
    long_press: Optional["Binding"] = None
    hold_dial: Optional[HoldDial] = None
    icon: str = ""
    image: str = ""
    color: str = ""
    state: str = ""
    widget: str = ""
    active_icon: str = ""
    active_color: str = ""
    active_label: str = ""

    @property
    def is_empty(self) -> bool:
        return (
            self.shortcut is None
            and self.command is None
            and self.text is None
            and self.action is None
            and self.macro is None
            and self.cycle is None
            and self.submenu is None
            and not self.widget
        )

    @property
    def has_visual_or_action(self) -> bool:
        return (
            not self.is_empty
            or bool(self.label)
            or bool(self.icon)
            or bool(self.image)
            or self.has_long_press
            or self.has_hold_dial
        )

    @property
    def has_long_press(self) -> bool:
        return self.long_press is not None and not self.long_press.is_empty

    @property
    def has_hold_dial(self) -> bool:
        return self.hold_dial is not None and not self.hold_dial.is_empty

    @property
    def binding_type(self) -> str:
        if self.widget and (
            self.shortcut is None
            and self.command is None
            and self.text is None
            and self.action is None
            and self.macro is None
            and self.cycle is None
        ):
            return "widget"
        if self.shortcut is not None:
            return "shortcut"
        if self.command is not None:
            return "command"
        if self.text is not None:
            return "text"
        if self.action is not None:
            return "action"
        if self.macro is not None:
            return "macro"
        if self.cycle is not None:
            return "cycle"
        if self.submenu is not None:
            return "submenu"
        if self.widget:
            return "widget"
        return "none"

    @property
    def binding_value(self) -> str:
        if self.binding_type == "widget":
            return self.widget
        if self.shortcut is not None:
            return self.shortcut
        if self.command is not None:
            return " ".join(self.command)
        if self.text is not None:
            return self.text
        if self.action is not None:
            return self.action
        if self.macro is not None:
            return f"macro ({len(self.macro)} pasos)"
        if self.cycle is not None:
            return f"multi-toggle ({len(self.cycle)} estados)"
        if self.submenu is not None:
            return f"sub-anillo ({len(self.submenu)} opciones)"
        return ""

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.label:
            out["label"] = self.label
        if self.icon:
            out["icon"] = self.icon
        if self.image:
            out["image"] = self.image
        if self.color:
            out["color"] = self.color
        if self.state:
            out["state"] = self.state
        if self.widget:
            out["widget"] = self.widget
        if self.active_icon:
            out["active_icon"] = self.active_icon
        if self.active_color:
            out["active_color"] = self.active_color
        if self.active_label:
            out["active_label"] = self.active_label
        if self.shortcut is not None:
            out["shortcut"] = self.shortcut
        if self.command is not None:
            out["command"] = list(self.command)
        if self.text is not None:
            out["text"] = self.text
        if self.action is not None:
            out["action"] = self.action
        if self.macro is not None:
            out["macro"] = [dict(s) for s in self.macro]
        if self.cycle is not None:
            out["cycle"] = [s.to_json() for s in self.cycle]
        if self.submenu is not None:
            out["submenu"] = [s.to_json() for s in self.submenu]
        if self.long_press is not None and not self.long_press.is_empty:
            out["long_press"] = self.long_press.to_json()
        if self.hold_dial is not None and not self.hold_dial.is_empty:
            out["hold_dial"] = self.hold_dial.to_json()
        return out


@dataclasses.dataclass(frozen=True)
class Page:
    """One page of up to nine LCD keys inside a profile."""

    name: str = ""
    keys: Dict[int, Binding] = dataclasses.field(default_factory=dict)
    dial: Optional[Dict[str, Binding]] = None
    wheel: Optional[Dict[str, Binding]] = None
    buttons: Optional[Dict[str, Binding]] = None

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.name:
            out["name"] = self.name
        out["keys"] = {
            str(idx + 1): binding.to_json()
            for idx, binding in sorted(self.keys.items())
            if binding.has_visual_or_action
        }
        if self.dial:
            d_obj = {k: v.to_json() for k, v in self.dial.items() if not v.is_empty}
            if d_obj:
                out["dial"] = d_obj
        if self.wheel:
            w_obj = {k: v.to_json() for k, v in self.wheel.items() if not v.is_empty}
            if w_obj:
                out["wheel"] = w_obj
        if self.buttons:
            b_obj = {k: v.to_json() for k, v in self.buttons.items() if v.has_visual_or_action}
            if b_obj:
                out["buttons"] = b_obj
        return out


@dataclasses.dataclass(frozen=True)
class Folder:
    """A nested sub-page opened from a key via ``folder:open:<id>``."""

    id: str
    name: str
    keys: Dict[int, Binding] = dataclasses.field(default_factory=dict)

    def binding_for_key(self, index: int) -> Binding:
        if index in self.keys:
            return self.keys[index]
        if index == 0:
            return Binding(label="Volver", icon="prev_page", color="muted", action="folder:back")
        return Binding()

    def to_json(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "keys": {
                str(idx + 1): binding.to_json()
                for idx, binding in sorted(self.keys.items())
                if binding.has_visual_or_action
            },
        }


@dataclasses.dataclass(frozen=True)
class DialMode:
    """One named mode for the smooth big dial (e.g. Scroll, Zoom, Brush, Volume)."""

    id: str
    name: str
    icon: str = ""
    step: int = DEFAULT_DIAL_STEP
    accel: bool = False
    cw: Binding = dataclasses.field(default_factory=Binding)
    ccw: Binding = dataclasses.field(default_factory=Binding)
    press: Binding = dataclasses.field(default_factory=Binding)

    def as_triggers(self) -> Dict[str, Binding]:
        return {"cw": self.cw, "ccw": self.ccw, "press": self.press}

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"id": self.id, "name": self.name}
        if self.icon:
            out["icon"] = self.icon
        if self.step != DEFAULT_DIAL_STEP:
            out["step"] = self.step
        if self.accel:
            out["accel"] = True
        if not self.cw.is_empty:
            out["cw"] = self.cw.to_json()
        if not self.ccw.is_empty:
            out["ccw"] = self.ccw.to_json()
        if not self.press.is_empty:
            out["press"] = self.press.to_json()
        return out


def _step_from(value, where: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"{where} must be a whole number of device steps")
    if value < 1:
        raise ProfileError(f"{where} must be at least 1 (got {value})")
    return value


def _hold_dial_from(raw: Any, where: str) -> HoldDial:
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: expected an object")
    unknown = set(raw) - {"label", "step", "accel", "cw", "ccw"}
    if unknown:
        raise ProfileError(f"{where}: unknown field(s): {', '.join(sorted(unknown))}")
    label = raw.get("label", "") or ""
    if not isinstance(label, str):
        raise ProfileError(f"{where}.label: expected a string")
    step = _step_from(raw.get("step"), f"{where}.step", DEFAULT_DIAL_STEP)
    accel = raw.get("accel", False)
    if not isinstance(accel, bool):
        raise ProfileError(f"{where}.accel: expected a boolean")
    cw = _binding_from(raw.get("cw"), f"{where}.cw", allow_long_press=False)
    ccw = _binding_from(raw.get("ccw"), f"{where}.ccw", allow_long_press=False)
    if cw.is_empty and ccw.is_empty:
        raise ProfileError(f"{where}: give at least cw or ccw")
    return HoldDial(label=label, step=step, accel=accel, cw=cw, ccw=ccw)


def _binding_from(
    raw: Any,
    where: str,
    *,
    allow_long_press: bool = True,
    allow_hold_dial: bool = False,
    allow_cycle: bool = True,
    allow_submenu_depth: int = 0,
) -> Binding:
    if raw is None:
        return Binding()
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: expected an object, got {type(raw).__name__}")

    allowed = {
        "label", "shortcut", "command", "text", "action", "macro",
        "icon", "image", "color", "state", "widget",
        "active_icon", "active_color", "active_label",
    }
    if allow_long_press:
        allowed.add("long_press")
    if allow_hold_dial:
        allowed.add("hold_dial")
    if allow_cycle:
        allowed.add("cycle")
    if allow_submenu_depth > 0:
        allowed.add("submenu")
    unknown = set(raw) - allowed
    if unknown:
        raise ProfileError(f"{where}: unknown field(s): {', '.join(sorted(unknown))}")

    label = raw.get("label", "")
    if label and not isinstance(label, str):
        raise ProfileError(f"{where}.label: expected a string")

    icon = raw.get("icon", "") or ""
    if not isinstance(icon, str):
        raise ProfileError(f"{where}.icon: expected a string")

    image = raw.get("image", "") or ""
    if not isinstance(image, str):
        raise ProfileError(f"{where}.image: expected a string")

    color = _validate_color(raw.get("color", ""), where)
    state = _validate_state(raw.get("state", ""), where)
    widget = _validate_widget(raw.get("widget", ""), where)

    active_icon = raw.get("active_icon", "") or ""
    if not isinstance(active_icon, str):
        raise ProfileError(f"{where}.active_icon: expected a string")
    active_color = _validate_color(raw.get("active_color", ""), f"{where}.active_color")
    active_label = raw.get("active_label", "") or ""
    if not isinstance(active_label, str):
        raise ProfileError(f"{where}.active_label: expected a string")

    shortcut = raw.get("shortcut")
    if shortcut is not None:
        if not isinstance(shortcut, str):
            raise ProfileError(f"{where}.shortcut: expected a string")
        parse_chord(shortcut)

    command = raw.get("command")
    if command is not None:
        if isinstance(command, str):
            command = [command]
        if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
            raise ProfileError(f"{where}.command: expected a string or an array of strings")
        if not command:
            raise ProfileError(f"{where}.command: empty command")

    text = raw.get("text")
    if text is not None and not isinstance(text, str):
        raise ProfileError(f"{where}.text: expected a string")

    action = raw.get("action")
    if action is not None:
        action = validate_action(action, f"{where}.action")

    macro = None
    if raw.get("macro") is not None:
        macro = _parse_macro(raw["macro"], where)

    cycle = None
    if allow_cycle and raw.get("cycle") is not None:
        raw_cycle = raw["cycle"]
        if not isinstance(raw_cycle, list) or not (2 <= len(raw_cycle) <= 8):
            raise ProfileError(f"{where}.cycle: expected an array of 2..8 bindings")
        parsed_steps = tuple(
            _binding_from(
                step,
                f"{where}.cycle[{idx}]",
                allow_long_press=False,
                allow_hold_dial=False,
                allow_cycle=False,
                allow_submenu_depth=0,
            )
            for idx, step in enumerate(raw_cycle)
        )
        if any(s.is_empty for s in parsed_steps):
            raise ProfileError(f"{where}.cycle: every step must define an action")
        cycle = parsed_steps

    submenu = None
    if allow_submenu_depth > 0 and raw.get("submenu") is not None:
        raw_sub = raw["submenu"]
        if not isinstance(raw_sub, list) or not (1 <= len(raw_sub) <= 8):
            raise ProfileError(f"{where}.submenu: expected an array of 1..8 ring items")
        submenu = tuple(
            _binding_from(
                item,
                f"{where}.submenu[{idx}]",
                allow_long_press=False,
                allow_hold_dial=False,
                allow_cycle=False,
                allow_submenu_depth=allow_submenu_depth - 1,
            )
            for idx, item in enumerate(raw_sub)
        )

    actions = [a for a in (shortcut, command, text, action, macro, cycle, submenu) if a is not None]
    if len(actions) > 1:
        raise ProfileError(
            f"{where}: give at most one of shortcut, command, text, action, macro, cycle or submenu"
        )

    long_press = None
    if allow_long_press and raw.get("long_press") is not None:
        long_press = _binding_from(
            raw["long_press"],
            f"{where}.long_press",
            allow_long_press=False,
            allow_hold_dial=False,
            allow_cycle=False,
        )

    hold_dial = None
    if allow_hold_dial and raw.get("hold_dial") is not None:
        hold_dial = _hold_dial_from(raw["hold_dial"], f"{where}.hold_dial")

    return Binding(
        label=label,
        shortcut=shortcut,
        command=command,
        text=text,
        action=action,
        macro=macro,
        cycle=cycle,
        submenu=submenu,
        long_press=long_press,
        hold_dial=hold_dial,
        icon=icon.strip(),
        image=image.strip(),
        color=color,
        state=state,
        widget=widget,
        active_icon=active_icon.strip(),
        active_color=active_color,
        active_label=active_label.strip(),
    )


def parse_chord(chord: str) -> Tuple[List[str], str]:
    """Split ``"ctrl+shift+z"`` into ``(["ctrl", "shift"], "z")``."""
    if not isinstance(chord, str) or not chord.strip():
        raise ProfileError("empty shortcut")

    parts = [p.strip() for p in chord.split("+")]
    if any(not p for p in parts):
        raise ProfileError(f"malformed shortcut {chord!r}")

    *mods_raw, key_raw = parts
    mods: List[str] = []
    for mod in mods_raw:
        resolved = _MOD_ALIASES.get(mod.lower())
        if resolved is None:
            raise ProfileError(f"unknown modifier {mod!r} in {chord!r}")
        if resolved not in mods:
            mods.append(resolved)

    lowered = key_raw.lower()
    if lowered in _KEY_ALIASES:
        key = _KEY_ALIASES[lowered]
    elif len(key_raw) == 1:
        key = key_raw
    elif lowered.startswith("f") and lowered[1:].isdigit() and 1 <= int(lowered[1:]) <= 24:
        key = "F" + lowered[1:]
    else:
        raise ProfileError(f"unknown key {key_raw!r} in {chord!r}")

    return mods, key


def _parse_keys_dict(raw: Any, where: str) -> Dict[int, Binding]:
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: must be an object")
    keys: Dict[int, Binding] = {}
    for raw_key, value in raw.items():
        if not _KEY_RE.match(str(raw_key)):
            raise ProfileError(f"{where}: {raw_key!r} is not a key number 1-9")
        keys[int(raw_key) - 1] = _binding_from(value, f"{where}.{raw_key}")
    return keys


def _parse_dial_section(raw: Any, where: str) -> Tuple[Dict[str, Binding], int]:
    if raw is None:
        return {t: Binding() for t in _TRIGGERS}, DEFAULT_DIAL_STEP
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: must be an object")
    unknown = set(raw) - set(_TRIGGERS) - {_STEP_KEY}
    if unknown:
        raise ProfileError(f"{where}: unknown trigger(s): {', '.join(sorted(unknown))}")
    dial = {t: _binding_from(raw.get(t), f"{where}.{t}") for t in _TRIGGERS}
    step = _step_from(raw.get(_STEP_KEY), f"{where}.{_STEP_KEY}", DEFAULT_DIAL_STEP)
    return dial, step


def _parse_wheel_section(raw: Any, where: str) -> Tuple[Dict[str, Binding], int]:
    if raw is None:
        return {t: Binding() for t in _WHEEL_TRIGGERS}, DEFAULT_WHEEL_STEP
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: must be an object")
    unknown = set(raw) - set(_WHEEL_TRIGGERS) - {_STEP_KEY}
    if unknown:
        raise ProfileError(f"{where}: unknown trigger(s): {', '.join(sorted(unknown))}")
    wheel = {t: _binding_from(raw.get(t), f"{where}.{t}") for t in _WHEEL_TRIGGERS}
    step = _step_from(raw.get(_STEP_KEY), f"{where}.{_STEP_KEY}", DEFAULT_WHEEL_STEP)
    return wheel, step


def _parse_buttons_section(raw: Any, where: str) -> Dict[str, Binding]:
    if raw is None:
        return {name: Binding() for name in DIALPAD_BUTTONS}
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: must be an object")
    unknown = set(raw) - set(DIALPAD_BUTTONS)
    if unknown:
        raise ProfileError(
            f"{where}: unknown button(s): {', '.join(sorted(unknown))} "
            f"(expected {', '.join(DIALPAD_BUTTONS)})"
        )
    return {
        name: _binding_from(raw.get(name), f"{where}.{name}", allow_hold_dial=True)
        for name in DIALPAD_BUTTONS
    }


def _parse_dial_modes(raw: Any, where: str) -> Tuple[DialMode, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ProfileError(f"{where}: must be an array")
    modes: List[DialMode] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw):
        item_where = f"{where}[{idx}]"
        if not isinstance(entry, dict):
            raise ProfileError(f"{item_where}: expected an object")
        unknown = set(entry) - {"id", "name", "icon", "step", "accel", "cw", "ccw", "press"}
        if unknown:
            raise ProfileError(f"{item_where}: unknown field(s): {', '.join(sorted(unknown))}")
        mid = entry.get("id")
        if not isinstance(mid, str) or not mid.strip():
            raise ProfileError(f"{item_where}: missing or empty 'id'")
        mid = mid.strip()
        if mid in seen_ids:
            raise ProfileError(f"{item_where}: duplicate dial mode id {mid!r}")
        seen_ids.add(mid)
        mname = entry.get("name", mid)
        if not isinstance(mname, str):
            raise ProfileError(f"{item_where}.name: expected a string")
        micon = entry.get("icon", "")
        if not isinstance(micon, str):
            raise ProfileError(f"{item_where}.icon: expected a string")
        mstep = _step_from(entry.get("step"), f"{item_where}.step", DEFAULT_DIAL_STEP)
        maccel = entry.get("accel", False)
        if not isinstance(maccel, bool):
            raise ProfileError(f"{item_where}.accel: expected a boolean")
        modes.append(
            DialMode(
                id=mid,
                name=mname,
                icon=micon.strip(),
                step=mstep,
                accel=maccel,
                cw=_binding_from(entry.get("cw"), f"{item_where}.cw"),
                ccw=_binding_from(entry.get("ccw"), f"{item_where}.ccw"),
                press=_binding_from(entry.get("press"), f"{item_where}.press"),
            )
        )
    return tuple(modes)


def _parse_pages(raw: Any, where: str) -> Tuple[Page, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise ProfileError(f"{where}: must be a non-empty array")
    pages: List[Page] = []
    for idx, entry in enumerate(raw):
        item_where = f"{where}[{idx}]"
        if not isinstance(entry, dict):
            raise ProfileError(f"{item_where}: expected an object")
        unknown = set(entry) - {"name", "keys", "dial", "wheel", "buttons"}
        if unknown:
            raise ProfileError(f"{item_where}: unknown field(s): {', '.join(sorted(unknown))}")
        pname = entry.get("name", f"Page {idx + 1}")
        if not isinstance(pname, str):
            raise ProfileError(f"{item_where}.name: expected a string")
        pkeys = _parse_keys_dict(entry.get("keys", {}), f"{item_where}.keys")
        pdial = None
        if "dial" in entry:
            pdial, _ = _parse_dial_section(entry["dial"], f"{item_where}.dial")
        pwheel = None
        if "wheel" in entry:
            pwheel, _ = _parse_wheel_section(entry["wheel"], f"{item_where}.wheel")
        pbuttons = None
        if "buttons" in entry:
            pbuttons = _parse_buttons_section(entry["buttons"], f"{item_where}.buttons")
        pages.append(Page(name=pname, keys=pkeys, dial=pdial, wheel=pwheel, buttons=pbuttons))
    return tuple(pages)


def _parse_folders(raw: Any, where: str) -> Dict[str, Folder]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: must be an object mapping folder id -> folder")
    folders: Dict[str, Folder] = {}
    for fid, entry in raw.items():
        if not isinstance(fid, str) or not fid.strip():
            raise ProfileError(f"{where}: empty folder id")
        item_where = f"{where}.{fid}"
        if not isinstance(entry, dict):
            raise ProfileError(f"{item_where}: expected an object")
        unknown = set(entry) - {"name", "keys"}
        if unknown:
            raise ProfileError(f"{item_where}: unknown field(s): {', '.join(sorted(unknown))}")
        fname = entry.get("name", fid)
        if not isinstance(fname, str):
            raise ProfileError(f"{item_where}.name: expected a string")
        fkeys = _parse_keys_dict(entry.get("keys", {}), f"{item_where}.keys")
        folders[fid.strip()] = Folder(id=fid.strip(), name=fname, keys=fkeys)
    return folders


def _parse_ring(raw: Any, where: str) -> Tuple[Binding, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ProfileError(f"{where}: must be an array")
    if len(raw) > 8:
        raise ProfileError(f"{where}: at most 8 items allowed in the Actions Ring")
    return tuple(
        _binding_from(
            item,
            f"{where}[{idx}]",
            allow_long_press=False,
            allow_cycle=False,
            allow_submenu_depth=2,
        )
        for idx, item in enumerate(raw)
    )


_DEFAULT_P1 = Binding(label="Pág. Ant.", action="page:prev", icon="prev_page")
_DEFAULT_P2 = Binding(label="Pág. Sig.", action="page:next", icon="next_page")
_FOLDER_BACK = Binding(label="Volver", action="folder:back", icon="prev_page")


@dataclasses.dataclass(frozen=True)
class Profile:
    """A named set of bindings plus the rule that selects it."""

    id: str
    name: str
    match_class: tuple[str, ...] = ()
    match_title: tuple[str, ...] = ()
    keys: Dict[int, Binding] = dataclasses.field(default_factory=dict)
    dial: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    wheel: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    buttons: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    page: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    dial_step: int = DEFAULT_DIAL_STEP
    wheel_step: int = DEFAULT_WHEEL_STEP
    pages: tuple[Page, ...] = ()
    folders: Dict[str, Folder] = dataclasses.field(default_factory=dict)
    dial_modes: tuple[DialMode, ...] = ()
    ring: tuple[Binding, ...] = ()
    builtin: bool = True

    def effective_pages(self) -> tuple[Page, ...]:
        if self.pages:
            return self.pages
        return (Page(name=self.name, keys=self.keys),)

    @property
    def page_count(self) -> int:
        return len(self.effective_pages())

    def page_at(self, page_index: int = 0) -> Page:
        all_pages = self.effective_pages()
        if not all_pages:
            return Page(name=self.name, keys={})
        return all_pages[page_index % len(all_pages)]

    def binding_for_key(
        self,
        index: int,
        page_index: int = 0,
        folder_id: Optional[str] = None,
    ) -> Binding:
        if folder_id and folder_id in self.folders:
            return self.folders[folder_id].binding_for_key(index)
        return self.page_at(page_index).keys.get(index, Binding())

    def binding_for_button(self, name: str, page_index: int = 0) -> Binding:
        pg = self.page_at(page_index)
        if pg.buttons and name in pg.buttons and pg.buttons[name].has_visual_or_action:
            return pg.buttons[name]
        return self.buttons.get(name, Binding())

    def wheel_for_page(self, page_index: int = 0) -> Dict[str, Binding]:
        pg = self.page_at(page_index)
        if pg.wheel:
            return pg.wheel
        return self.wheel

    def binding_for_page_button(self, which: int, folder_id: Optional[str] = None) -> Binding:
        if folder_id and folder_id in self.folders and which == 1:
            return _FOLDER_BACK
        explicit = self.page.get(f"p{which}", Binding())
        if not explicit.is_empty:
            return explicit
        if self.page_count > 1:
            return _DEFAULT_P1 if which == 1 else _DEFAULT_P2
        return Binding()

    def effective_dial_modes(self) -> tuple[DialMode, ...]:
        if self.dial_modes:
            return self.dial_modes
        has_dial = any(not b.is_empty for b in self.dial.values())
        if not has_dial:
            return ()
        return (
            DialMode(
                id="default",
                name="Dial",
                step=self.dial_step,
                cw=self.dial.get("cw", Binding()),
                ccw=self.dial.get("ccw", Binding()),
                press=self.dial.get("press", Binding()),
            ),
        )

    def dial_for_mode(
        self, mode_index: int = 0, page_index: int = 0
    ) -> Tuple[Dict[str, Binding], int, bool]:
        pg = self.page_at(page_index)
        if pg.dial:
            return pg.dial, self.dial_step, False
        modes = self.effective_dial_modes()
        if modes:
            mode = modes[mode_index % len(modes)]
            return mode.as_triggers(), mode.step, mode.accel
        return self.dial, self.dial_step, False

    def dial_mode_at(self, mode_index: int = 0) -> Optional[DialMode]:
        modes = self.effective_dial_modes()
        if not modes:
            return None
        return modes[mode_index % len(modes)]

    def all_bindings(self) -> List[Binding]:
        """Every Binding in this profile (pages, folders, dial modes, ring/submenus, cycles, hold_dial, wheel, buttons, P1/P2)."""
        items: List[Binding] = []

        def _collect(b: Binding) -> None:
            items.append(b)
            if b.long_press is not None:
                _collect(b.long_press)
            if b.hold_dial is not None:
                _collect(b.hold_dial.cw)
                _collect(b.hold_dial.ccw)
            if b.cycle is not None:
                for step in b.cycle:
                    _collect(step)
            if b.submenu is not None:
                for sub in b.submenu:
                    _collect(sub)

        for pg in self.effective_pages():
            for b in pg.keys.values():
                _collect(b)
            if pg.dial:
                for b in pg.dial.values():
                    _collect(b)
            if pg.wheel:
                for b in pg.wheel.values():
                    _collect(b)
            if pg.buttons:
                for b in pg.buttons.values():
                    _collect(b)
        for fld in self.folders.values():
            for b in fld.keys.values():
                _collect(b)
        for dm in self.dial_modes:
            for b in (dm.cw, dm.ccw, dm.press):
                _collect(b)
        for b in self.ring:
            _collect(b)
        for b in self.dial.values():
            _collect(b)
        for b in self.wheel.values():
            _collect(b)
        for b in self.buttons.values():
            _collect(b)
        for b in self.page.values():
            _collect(b)
        return items

    @property
    def is_catch_all(self) -> bool:
        return not self.match_class and not self.match_title

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"id": self.id, "name": self.name}
        match: Dict[str, Any] = {}
        if self.match_class:
            match["class"] = list(self.match_class)
        if self.match_title:
            match["title"] = list(self.match_title)
        out["match"] = match

        if self.pages:
            out["pages"] = [pg.to_json() for pg in self.pages]
        else:
            out["keys"] = {
                str(idx + 1): binding.to_json()
                for idx, binding in sorted(self.keys.items())
                if binding.has_visual_or_action
            }

        if self.folders:
            out["folders"] = {fid: fld.to_json() for fid, fld in self.folders.items()}

        if self.dial_modes:
            out["dial_modes"] = [dm.to_json() for dm in self.dial_modes]
        else:
            dial_obj: Dict[str, Any] = {}
            if self.dial_step != DEFAULT_DIAL_STEP:
                dial_obj["step"] = self.dial_step
            for trigger in _TRIGGERS:
                b = self.dial.get(trigger, Binding())
                if not b.is_empty:
                    dial_obj[trigger] = b.to_json()
            if dial_obj:
                out["dial"] = dial_obj

        wheel_obj: Dict[str, Any] = {}
        if self.wheel_step != DEFAULT_WHEEL_STEP:
            wheel_obj["step"] = self.wheel_step
        for trigger in _WHEEL_TRIGGERS:
            b = self.wheel.get(trigger, Binding())
            if not b.is_empty:
                wheel_obj[trigger] = b.to_json()
        if wheel_obj:
            out["wheel"] = wheel_obj

        for page_key in _PAGE_KEYS:
            b = self.page.get(page_key, Binding())
            if not b.is_empty:
                out[page_key] = b.to_json()

        buttons_obj = {
            name: self.buttons[name].to_json()
            for name in DIALPAD_BUTTONS
            if name in self.buttons and self.buttons[name].has_visual_or_action
        }
        if buttons_obj:
            out["buttons"] = buttons_obj

        if self.ring:
            out["ring"] = [item.to_json() for item in self.ring]

        return out


def _profile_from(raw: Any, *, builtin: bool, source: str) -> Profile:
    if not isinstance(raw, dict):
        raise ProfileError(f"{source}: expected a JSON object")

    pid = raw.get("id")
    if not isinstance(pid, str) or not pid.strip():
        raise ProfileError(f"{source}: missing or empty 'id'")

    name = raw.get("name", pid)
    if not isinstance(name, str):
        raise ProfileError(f"{source}: 'name' must be a string")

    match = raw.get("match", {})
    if not isinstance(match, dict):
        raise ProfileError(f"{source}: 'match' must be an object")
    unknown = set(match) - {"class", "title"}
    if unknown:
        raise ProfileError(f"{source}.match: unknown field(s): {', '.join(sorted(unknown))}")

    def as_tuple(key: str) -> tuple[str, ...]:
        value = match.get(key, [])
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ProfileError(f"{source}.match.{key}: expected a string or array of strings")
        return tuple(value)

    pages: tuple[Page, ...] = ()
    if "pages" in raw:
        pages = _parse_pages(raw["pages"], f"{source}.pages")
        keys = dict(pages[0].keys)
    else:
        keys = _parse_keys_dict(raw.get("keys", {}), f"{source}.keys")

    folders = _parse_folders(raw.get("folders"), f"{source}.folders")
    dial_modes = _parse_dial_modes(raw.get("dial_modes"), f"{source}.dial_modes")
    ring = _parse_ring(raw.get("ring"), f"{source}.ring")

    if "dial" in raw:
        dial, dial_step = _parse_dial_section(raw.get("dial"), f"{source}.dial")
    elif dial_modes:
        dial = dial_modes[0].as_triggers()
        dial_step = dial_modes[0].step
    else:
        dial, dial_step = {t: Binding() for t in _TRIGGERS}, DEFAULT_DIAL_STEP

    wheel, wheel_step = _parse_wheel_section(raw.get("wheel"), f"{source}.wheel")
    buttons = _parse_buttons_section(raw.get("buttons"), f"{source}.buttons")

    page: Dict[str, Binding] = {}
    for page_key in _PAGE_KEYS:
        page[page_key] = _binding_from(raw.get(page_key), f"{source}.{page_key}")

    return Profile(
        id=pid,
        name=name,
        match_class=as_tuple("class"),
        match_title=as_tuple("title"),
        keys=keys,
        dial=dial,
        wheel=wheel,
        buttons=buttons,
        page=page,
        dial_step=dial_step,
        wheel_step=wheel_step,
        pages=pages,
        folders=folders,
        dial_modes=dial_modes,
        ring=ring,
        builtin=builtin,
    )


def _class_matches(pattern: str, value: str) -> bool:
    pattern = pattern.lower()
    value = value.lower()
    if pattern == value:
        return True
    return pattern in value.split(".")


def _title_matches(pattern: str, value: str) -> bool:
    if not pattern or not value:
        return False
    return pattern.lower() in value.lower()


def match_profile(
    profiles: Iterable[Profile],
    window_class: str = "",
    window_title: str = "",
) -> Optional[Profile]:
    """Pick the best profile for a focused window.

    Specificity order:
    * 4 — both ``match.class`` AND ``match.title`` specified and both match
          (e.g. a browser tab sub-profile like YouTube or Figma inside Firefox),
    * 3 — only ``match.title`` specified and matches,
    * 2 — only ``match.class`` specified and matches,
    * 1 — catch-all (neither specified).
    """
    best: Optional[Profile] = None
    best_score = 0

    for profile in profiles:
        if profile.is_catch_all:
            score = 1
        elif profile.match_class and profile.match_title:
            if any(_class_matches(c, window_class) for c in profile.match_class) and any(
                _title_matches(t, window_title) for t in profile.match_title
            ):
                score = 4
            else:
                continue
        elif profile.match_title:
            if any(_title_matches(t, window_title) for t in profile.match_title):
                score = 3
            else:
                continue
        elif profile.match_class and any(
            _class_matches(c, window_class) for c in profile.match_class
        ):
            score = 2
        else:
            continue

        if best is None or score > best_score:
            best, best_score = profile, score

    return best


def load_profiles(directories: Iterable[str]) -> List[Profile]:
    """Load every ``*.json`` profile from ``directories``, in order."""
    by_id: Dict[str, Profile] = {}
    order: List[str] = []

    dirs = list(directories)
    user_dir = dirs[-1] if dirs else None

    for directory in dirs:
        if not os.path.isdir(directory):
            continue
        for entry in sorted(os.listdir(directory)):
            if not entry.endswith(".json"):
                continue
            path = os.path.join(directory, entry)
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = json.load(handle)
            except (OSError, json.JSONDecodeError) as exc:
                raise ProfileError(f"{path}: {exc}") from exc
            profile = _profile_from(raw, builtin=directory != user_dir, source=path)
            if profile.id not in by_id:
                order.append(profile.id)
            by_id[profile.id] = profile

    return [by_id[pid] for pid in order]


def _write_private_atomic(dst: str, data: bytes, *, prefix: str) -> None:
    """Write ``data`` into a private, exclusively created temp file and atomically replace ``dst``."""
    directory = os.path.dirname(os.path.abspath(dst))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if os.path.islink(dst):
        raise ProfileError(f"refusing to overwrite symlink: {dst}")
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, dir=directory)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(tmp_path, dst)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def save_profile(profile: Profile, user_dir: str) -> str:
    """Persist ``profile`` to ``user_dir/<id>.json`` atomically in a private temp file."""
    os.makedirs(user_dir, mode=0o700, exist_ok=True)
    safe_id = _SLUG_RE.sub("-", profile.id.lower()).strip("-") or "profile"
    path = os.path.join(user_dir, f"{safe_id}.json")
    payload = profile.to_json()
    raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_private_atomic(path, raw, prefix=".mxconsole-prof-")
    return path


def delete_user_profile(profile_id: str, user_dir: str) -> bool:
    """Remove a user override file so a built-in profile reverts to defaults."""
    safe_id = _SLUG_RE.sub("-", profile_id.lower()).strip("-") or "profile"
    path = os.path.join(user_dir, f"{safe_id}.json")
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def create_profile_for_window(window_class: str, name: Optional[str] = None) -> Profile:
    """Create a sensible starter profile for a detected Hyprland window class."""
    cleaned = window_class.strip()
    if not cleaned:
        raise ProfileError("cannot create profile: no active window class")
    base = cleaned.rsplit(".", 1)[-1]
    pid = _SLUG_RE.sub("-", base.lower()).strip("-") or "app"
    display = (name or "").strip() or base[:1].upper() + base[1:]
    starter_keys: Dict[int, Binding] = {
        0: Binding(label="Deshacer", shortcut="ctrl+z", icon="undo"),
        1: Binding(label="Rehacer", shortcut="ctrl+shift+z", icon="redo"),
        2: Binding(label="Guardar", shortcut="ctrl+s", icon="save", color="green"),
        3: Binding(label="Copiar", shortcut="ctrl+c", icon="copy"),
        4: Binding(label="Pegar", shortcut="ctrl+v", icon="paste"),
        5: Binding(label="Buscar", shortcut="ctrl+f", icon="search"),
        6: Binding(label="Zoom -", shortcut="ctrl+minus", icon="zoom_out"),
        7: Binding(label="Zoom +", shortcut="ctrl+equal", icon="zoom_in"),
        8: Binding(label="Pantalla", shortcut="F11", icon="fullscreen"),
    }
    dial_modes = (
        DialMode(
            id="scroll",
            name="Scroll",
            icon="scroll",
            step=2,
            accel=True,
            cw=Binding(label="Bajar", action="scroll:page_down"),
            ccw=Binding(label="Subir", action="scroll:page_up"),
            press=Binding(label="Inicio", shortcut="home"),
        ),
        DialMode(
            id="zoom",
            name="Zoom",
            icon="zoom",
            step=10,
            cw=Binding(label="Zoom +", shortcut="ctrl+equal"),
            ccw=Binding(label="Zoom -", shortcut="ctrl+minus"),
            press=Binding(label="Reset", shortcut="ctrl+0"),
        ),
        DialMode(
            id="volume",
            name="Volumen",
            icon="volume",
            step=10,
            cw=Binding(label="Vol +", command=["omarchy-audio-output-volume", "raise"]),
            ccw=Binding(label="Vol -", command=["omarchy-audio-output-volume", "lower"]),
            press=Binding(label="Silencio", command=["omarchy-audio-output-volume", "mute-toggle"]),
        ),
    )
    return Profile(
        id=pid,
        name=display,
        match_class=(cleaned,) if cleaned == base else (base, cleaned),
        keys=starter_keys,
        dial=dial_modes[0].as_triggers(),
        dial_step=dial_modes[0].step,
        dial_modes=dial_modes,
        wheel={
            "cw": Binding(label="Vol +", command=["omarchy-audio-output-volume", "raise"]),
            "ccw": Binding(label="Vol -", command=["omarchy-audio-output-volume", "lower"]),
        },
        buttons={
            "top_left": Binding(
                label="Modo Dial",
                action="dial:next",
                icon="dial",
                long_press=Binding(label="Actions Ring", action="ring:toggle", icon="ring"),
                hold_dial=HoldDial(
                    label="Zoom",
                    step=10,
                    cw=Binding(label="Zoom +", shortcut="ctrl+plus"),
                    ccw=Binding(label="Zoom -", shortcut="ctrl+minus"),
                ),
            ),
            "top_right": Binding(label="Pantalla", shortcut="F11", icon="fullscreen"),
            "bottom_left": Binding(label="App Ant.", action="window:prev", icon="previous"),
            "bottom_right": Binding(label="App Sig.", action="window:next", icon="next"),
        },
        builtin=False,
    )


def with_updated_key(
    profile: Profile,
    page_index: int,
    key_index: int,
    binding: Binding,
    *,
    folder_id: Optional[str] = None,
) -> Profile:
    """Return a copy of ``profile`` with one key binding replaced."""
    if not 0 <= key_index < 9:
        raise ProfileError(f"key index out of range: {key_index}")
    if folder_id and folder_id in profile.folders:
        folders = dict(profile.folders)
        old_folder = folders[folder_id]
        new_keys = dict(old_folder.keys)
        if not binding.has_visual_or_action:
            new_keys.pop(key_index, None)
        else:
            new_keys[key_index] = binding
        folders[folder_id] = dataclasses.replace(old_folder, keys=new_keys)
        return dataclasses.replace(profile, folders=folders, builtin=False)
    if profile.pages:
        idx = page_index % len(profile.pages)
        pages = list(profile.pages)
        old_page = pages[idx]
        new_keys = dict(old_page.keys)
        if not binding.has_visual_or_action:
            new_keys.pop(key_index, None)
        else:
            new_keys[key_index] = binding
        pages[idx] = dataclasses.replace(old_page, keys=new_keys)
        return dataclasses.replace(
            profile,
            pages=tuple(pages),
            keys=dict(pages[0].keys),
            builtin=False,
        )
    new_keys = dict(profile.keys)
    if not binding.has_visual_or_action:
        new_keys.pop(key_index, None)
    else:
        new_keys[key_index] = binding
    return dataclasses.replace(profile, keys=new_keys, builtin=False)


def with_swapped_keys(
    profile: Profile,
    page_index: int,
    key_a: int,
    key_b: int,
    *,
    folder_id: Optional[str] = None,
) -> Profile:
    """Swap two key bindings on the same page or folder."""
    if not (0 <= key_a < 9 and 0 <= key_b < 9):
        raise ProfileError("key index out of range (expected 0..8)")
    if key_a == key_b:
        return profile
    ba = profile.binding_for_key(key_a, page_index, folder_id=folder_id)
    bb = profile.binding_for_key(key_b, page_index, folder_id=folder_id)
    updated = with_updated_key(profile, page_index, key_a, bb, folder_id=folder_id)
    return with_updated_key(updated, page_index, key_b, ba, folder_id=folder_id)


def with_added_page(profile: Profile, name: str = "") -> Profile:
    """Append a new 9-key page (up to 15 pages, matching Logi Options+)."""
    pages = list(profile.effective_pages())
    if len(pages) >= 15:
        raise ProfileError("at most 15 pages allowed per profile")
    pname = name.strip() or f"Página {len(pages) + 1}"
    pages.append(Page(name=pname, keys={}))
    return dataclasses.replace(
        profile,
        pages=tuple(pages),
        keys=dict(pages[0].keys),
        builtin=False,
    )


def with_removed_page(profile: Profile, page_index: int) -> Profile:
    """Remove a page by index (at least 1 page must remain)."""
    pages = list(profile.effective_pages())
    if len(pages) <= 1:
        raise ProfileError("cannot remove the last page of a profile")
    idx = page_index % len(pages)
    pages.pop(idx)
    return dataclasses.replace(
        profile,
        pages=tuple(pages),
        keys=dict(pages[0].keys),
        builtin=False,
    )


def with_renamed_page(profile: Profile, page_index: int, name: str) -> Profile:
    pages = list(profile.effective_pages())
    idx = page_index % len(pages)
    cleaned = name.strip() or f"Página {idx + 1}"
    pages[idx] = dataclasses.replace(pages[idx], name=cleaned)
    return dataclasses.replace(
        profile,
        pages=tuple(pages),
        keys=dict(pages[0].keys),
        builtin=False,
    )


def with_added_folder(profile: Profile, folder_id: str, name: str = "") -> Profile:
    fid = _SLUG_RE.sub("-", folder_id.strip().lower()).strip("-")
    if not fid:
        raise ProfileError("invalid folder id")
    folders = dict(profile.folders)
    fname = name.strip() or fid.capitalize()
    if fid not in folders:
        folders[fid] = Folder(
            id=fid,
            name=fname,
            keys={8: Binding(label="Volver", icon="back", color="red", action="folder:back")},
        )
    else:
        folders[fid] = dataclasses.replace(folders[fid], name=fname)
    return dataclasses.replace(profile, folders=folders, builtin=False)


def with_removed_folder(profile: Profile, folder_id: str) -> Profile:
    if folder_id not in profile.folders:
        raise ProfileError(f"unknown folder: {folder_id!r}")
    folders = dict(profile.folders)
    folders.pop(folder_id, None)
    return dataclasses.replace(profile, folders=folders, builtin=False)


def with_updated_button(
    profile: Profile,
    button_name: str,
    binding: Binding,
) -> Profile:
    """Return a copy of ``profile`` with one Dialpad button binding replaced."""
    if button_name not in DIALPAD_BUTTONS:
        raise ProfileError(f"unknown dialpad button: {button_name!r}")
    # Preserve existing hold_dial if caller did not explicitly replace it.
    prev = profile.buttons.get(button_name)
    if prev and prev.has_hold_dial and not binding.has_hold_dial:
        binding = dataclasses.replace(binding, hold_dial=prev.hold_dial)
    new_buttons = dict(profile.buttons)
    new_buttons[button_name] = binding
    return dataclasses.replace(profile, buttons=new_buttons, builtin=False)


def with_updated_wheel(
    profile: Profile,
    direction: str,
    binding: Binding,
) -> Profile:
    """Return a copy of ``profile`` with one roller direction replaced."""
    if direction not in _WHEEL_TRIGGERS:
        raise ProfileError(f"unknown wheel direction: {direction!r}")
    new_wheel = dict(profile.wheel)
    new_wheel[direction] = binding
    return dataclasses.replace(profile, wheel=new_wheel, builtin=False)


def with_updated_dial_mode_trigger(
    profile: Profile,
    mode_index: int,
    trigger: str,
    binding: Binding,
) -> Profile:
    """Update ``cw``, ``ccw`` or ``press`` on one DialMode."""
    if trigger not in _TRIGGERS:
        raise ProfileError(f"unknown dial trigger: {trigger!r}")
    modes = list(profile.effective_dial_modes())
    if not modes:
        modes = [DialMode(id="default", name="Dial", step=profile.dial_step)]
    idx = mode_index % len(modes)
    modes[idx] = dataclasses.replace(modes[idx], **{trigger: binding})
    return dataclasses.replace(
        profile,
        dial_modes=tuple(modes),
        dial=modes[0].as_triggers(),
        dial_step=modes[0].step,
        builtin=False,
    )


def with_updated_ring_item(
    profile: Profile,
    index: int,
    binding: Optional[Binding] = None,
    *,
    append: bool = False,
    remove: bool = False,
) -> Profile:
    """Update, append, or remove an Actions Ring slice on ``profile``."""
    items = list(profile.ring)
    if append:
        if len(items) >= 8:
            raise ProfileError("at most 8 items allowed in the Actions Ring")
        if binding is None:
            raise ProfileError("missing binding for ring append")
        items.append(binding)
    elif remove:
        if not 0 <= index < len(items):
            raise ProfileError(f"ring index out of range: {index}")
        items.pop(index)
    else:
        if not 0 <= index < len(items):
            raise ProfileError(f"ring index out of range: {index}")
        if binding is None:
            raise ProfileError("missing binding for ring update")
        items[index] = binding
    return dataclasses.replace(profile, ring=tuple(items), builtin=False)


def with_updated_step(
    profile: Profile,
    control: str,
    step: int,
    dial_mode_index: int = 0,
) -> Profile:
    """Return a copy of ``profile`` with a new dial or wheel sensitivity step."""
    step = _step_from(step, f"{control}.step", DEFAULT_DIAL_STEP)
    if control == "wheel":
        return dataclasses.replace(profile, wheel_step=step, builtin=False)
    if control == "dial":
        if profile.dial_modes:
            idx = dial_mode_index % len(profile.dial_modes)
            modes = list(profile.dial_modes)
            modes[idx] = dataclasses.replace(modes[idx], step=step)
            return dataclasses.replace(
                profile,
                dial_modes=tuple(modes),
                dial_step=modes[0].step,
                builtin=False,
            )
        return dataclasses.replace(profile, dial_step=step, builtin=False)
    raise ProfileError(f"unknown rotary control: {control!r}")


def with_updated_accel(
    profile: Profile,
    accel: bool,
    dial_mode_index: int = 0,
) -> Profile:
    """Return a copy of ``profile`` with velocity acceleration toggled on a dial mode."""
    if not profile.dial_modes:
        return profile
    idx = dial_mode_index % len(profile.dial_modes)
    modes = list(profile.dial_modes)
    modes[idx] = dataclasses.replace(modes[idx], accel=bool(accel))
    return dataclasses.replace(profile, dial_modes=tuple(modes), builtin=False)


# --------------------------------------------------- Profile Pack Backup/Share


def export_profile_pack(
    dest_path: str,
    *,
    user_dir: str,
    icons_dir: str,
    builtin_dir: Optional[str] = None,
    profile_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Bundle user profiles (or one profile) + referenced custom icons into ``.tar.gz``."""
    dirs = [d for d in (builtin_dir, user_dir) if d]
    all_profiles = load_profiles(dirs) if dirs else []
    if profile_id:
        selected = [p for p in all_profiles if p.id == profile_id]
        if not selected:
            raise ProfileError(f"unknown profile to export: {profile_id!r}")
    else:
        selected = [p for p in all_profiles if not p.builtin]
        if not selected:
            selected = all_profiles

    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    exported_icons: List[str] = []
    seen_icons: set[str] = set()

    with tarfile.open(dest_path, "w:gz") as tar:
        manifest_bytes = json.dumps(
            {
                "format": "mxconsole-pack-v1",
                "created": int(time.time()),
                "profiles": [p.id for p in selected],
            },
            indent=2,
        ).encode("utf-8")
        minfo = tarfile.TarInfo("manifest.json")
        minfo.size = len(manifest_bytes)
        minfo.mtime = int(time.time())
        tar.addfile(minfo, io.BytesIO(manifest_bytes))

        for prof in selected:
            safe_id = _SLUG_RE.sub("-", prof.id.lower()).strip("-") or "profile"
            pbytes = (json.dumps(prof.to_json(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            pinfo = tarfile.TarInfo(f"profiles/{safe_id}.json")
            pinfo.size = len(pbytes)
            pinfo.mtime = int(time.time())
            tar.addfile(pinfo, io.BytesIO(pbytes))

            for b in prof.all_bindings():
                if not b.image:
                    continue
                bname = os.path.basename(b.image)
                if not bname or bname in seen_icons:
                    continue
                candidate = (
                    b.image
                    if os.path.isabs(b.image) and os.path.isfile(b.image)
                    else os.path.join(icons_dir, bname)
                )
                if os.path.isfile(candidate):
                    seen_icons.add(bname)
                    exported_icons.append(bname)
                    tar.add(candidate, arcname=f"icons/{bname}", recursive=False)

    return {
        "path": os.path.abspath(dest_path),
        "profiles": [p.id for p in selected],
        "icons": exported_icons,
    }


_PACK_MAX_ENTRIES = 256
_PACK_MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
_PACK_MAX_STREAM_BYTES = 20 * 1024 * 1024
_PACK_MAX_MEMBER_BYTES = 2 * 1024 * 1024
_PACK_MAX_TOTAL_BYTES = 16 * 1024 * 1024
_PACK_MAX_PROFILES = 64
_PACK_MAX_ICONS = 128


class _BoundedStream:
    """File-like reader enforcing a hard upper bound on total bytes read.

    Sits directly underneath ``tarfile.open(..., mode="r|")`` so every byte
    decompressed from the archive — including PAX extended headers, GNU
    longnames, tar metadata blocks, padding, and payloads — is accounted for
    *before* ``tarfile`` can parse or buffer it.
    """

    def __init__(self, raw, max_bytes: int) -> None:
        self._raw = raw
        self._max_bytes = max_bytes
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        remaining = self._max_bytes - self.bytes_read
        if size is None or size < 0 or size > remaining + 1:
            to_read = remaining + 1
        else:
            to_read = size
        chunk = self._raw.read(to_read)
        self.bytes_read += len(chunk)
        if self.bytes_read > self._max_bytes:
            raise ProfileError(
                f"profile pack exceeds maximum expanded stream size ({self._max_bytes} bytes)"
            )
        return chunk


def _open_decompressed_pack(archive_path: str):
    """Open ``archive_path`` as a decompressed binary stream based on magic bytes."""
    with open(archive_path, "rb") as probe:
        magic = probe.read(6)
    if magic.startswith(b"\x1f\x8b"):
        return gzip.open(archive_path, "rb")
    if magic.startswith(b"BZh"):
        return bz2.open(archive_path, "rb")
    if magic.startswith(b"\xfd7zXZ\x00"):
        return lzma.open(archive_path, "rb")
    return open(archive_path, "rb")


def import_profile_pack(
    archive_path: str,
    *,
    user_dir: str,
    icons_dir: str,
) -> Dict[str, Any]:
    """Validate and unpack a ``.tar.gz`` Profile Pack into ``user_dir`` and ``icons_dir``.

    Enforces a hard byte budget on the underlying decompressed stream *before*
    tar header/PAX metadata parsing, bounds total archive entries, per-member
    size, total expanded bytes, and profile/icon counts, and stages all writes
    into private, exclusively created temporary files before atomic replacement.
    """
    if not os.path.isfile(archive_path):
        raise ProfileError(f"backup file not found: {archive_path}")
    if os.path.getsize(archive_path) > _PACK_MAX_ARCHIVE_BYTES:
        raise ProfileError(
            f"profile pack archive exceeds maximum compressed size ({_PACK_MAX_ARCHIVE_BYTES} bytes)"
        )

    staged_profiles: List[Profile] = []
    staged_icons: List[Tuple[str, bytes]] = []
    seen_entries = 0
    total_bytes = 0

    try:
        with _open_decompressed_pack(archive_path) as raw_stream:
            bounded = _BoundedStream(raw_stream, _PACK_MAX_STREAM_BYTES)
            with tarfile.open(fileobj=bounded, mode="r|") as tar:
                for member in tar:
                    seen_entries += 1
                    if seen_entries > _PACK_MAX_ENTRIES:
                        raise ProfileError(
                            f"profile pack exceeds maximum entry count ({_PACK_MAX_ENTRIES})"
                        )
                    if member.issym() or member.islnk():
                        raise ProfileError(f"unsafe link in archive: {member.name!r}")
                    if not member.isfile():
                        continue
                    norm = os.path.normpath(member.name).lstrip("/")
                    if ".." in norm.split("/") or norm.startswith("/"):
                        raise ProfileError(f"unsafe path in archive: {member.name!r}")
                    if member.size < 0 or member.size > _PACK_MAX_MEMBER_BYTES:
                        raise ProfileError(f"member too large in archive: {member.name!r}")
                    if total_bytes + member.size > _PACK_MAX_TOTAL_BYTES:
                        raise ProfileError(
                            f"profile pack exceeds maximum expanded size ({_PACK_MAX_TOTAL_BYTES} bytes)"
                        )
                    fobj = tar.extractfile(member)
                    if fobj is None:
                        continue
                    data = fobj.read(_PACK_MAX_MEMBER_BYTES + 1)
                    if len(data) > _PACK_MAX_MEMBER_BYTES:
                        raise ProfileError(f"member too large in archive: {member.name!r}")
                    total_bytes += len(data)
                    if total_bytes > _PACK_MAX_TOTAL_BYTES:
                        raise ProfileError(
                            f"profile pack exceeds maximum expanded size ({_PACK_MAX_TOTAL_BYTES} bytes)"
                        )
                    if norm.startswith("profiles/") and norm.endswith(".json"):
                        if len(staged_profiles) >= _PACK_MAX_PROFILES:
                            raise ProfileError(
                                f"profile pack exceeds maximum profile count ({_PACK_MAX_PROFILES})"
                            )
                        raw = json.loads(data.decode("utf-8"))
                        prof = _profile_from(raw, builtin=False, source=norm)
                        staged_profiles.append(prof)
                    elif norm.startswith("icons/"):
                        bname = os.path.basename(norm)
                        ext = os.path.splitext(bname)[1].lower()
                        if bname and ext in (".png", ".svg", ".jpg", ".jpeg", ".webp"):
                            if len(staged_icons) >= _PACK_MAX_ICONS:
                                raise ProfileError(
                                    f"profile pack exceeds maximum icon count ({_PACK_MAX_ICONS})"
                                )
                            staged_icons.append((bname, data))
    except (tarfile.TarError, OSError, EOFError, lzma.LZMAError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProfileError(f"invalid profile pack {archive_path}: {exc}") from exc

    if not staged_profiles:
        raise ProfileError(f"no valid profiles found in {archive_path}")

    os.makedirs(user_dir, mode=0o700, exist_ok=True)
    os.makedirs(icons_dir, mode=0o700, exist_ok=True)

    for bname, data in staged_icons:
        dst = os.path.join(icons_dir, bname)
        _write_private_atomic(dst, data, prefix=".mxconsole-icon-")

    imported_ids: List[str] = []
    for prof in staged_profiles:
        save_profile(prof, user_dir)
        imported_ids.append(prof.id)

    return {
        "profiles": imported_ids,
        "icons": [name for name, _ in staged_icons],
    }
