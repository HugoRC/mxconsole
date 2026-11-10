"""Profiles: which physical control does what, in which application.

A profile is a small JSON document. `mxconsole` ships one per supported
application and the user can override or add their own in
``~/.config/mxconsole/profiles/``. The daemon picks the profile whose
``match`` block fits the focused window and re-binds the keypad live, so the
same nine keys mean "crop", "brush size" and "export" in three different
editors without any mode switch.

Layout::

    {
      "id": "rapidraw",
      "name": "RapidRAW",
      "match": { "class": ["rapidraw", "com.rapidraw.rapidraw"] },
      "keys": {
        "1": { "label": "Undo", "shortcut": "ctrl+z" },
        "2": { "label": "Redo", "shortcut": "ctrl+shift+z" },
        "3": { "label": "Before/After", "shortcut": "b" }
      },
      "dial": {
        "cw":  { "shortcut": "ctrl+equal" },
        "ccw": { "shortcut": "ctrl+minus" },
        "press": { "shortcut": "0" }
      },
      "p1": { "label": "Panels", "shortcut": "ctrl+b" },
      "p2": { "label": "Fullscreen", "shortcut": "f" }
    }

Keys are numbered "1"-"9" as printed on the device, mapping to grid indices
0-8. A binding's action is one of:

* ``shortcut``  — a key chord sent to the focused window (via wtype).
* ``command``   — an argv array or a string, run detached.
* ``text``      — literal text typed into the focused window.

This module is pure logic (matching, validation, chord parsing); executing an
action lives in :mod:`mxconsole.actions`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional

__all__ = [
    "Binding",
    "Profile",
    "ProfileError",
    "DIALPAD_BUTTONS",
    "parse_chord",
    "load_profiles",
    "match_profile",
]

_KEY_RE = re.compile(r"^[1-9]$")
_TRIGGERS = ("cw", "ccw", "press")
_PAGE_KEYS = ("p1", "p2")
_WHEEL_TRIGGERS = ("cw", "ccw")

# Measured on real hardware: the dial is a smooth encoder emitting ~1 step per
# degree (~400 a turn), so one action per step makes volume or zoom jump to the
# limit. The roller is detented (~24 clicks a turn), where one step per action
# is already correct.
DEFAULT_DIAL_STEP = 12
DEFAULT_WHEEL_STEP = 1

# The dial and wheel sections accept their triggers plus this scalar.
_STEP_KEY = "step"

# The dialpad's four buttons. The names come from the upstream driver's
# DialpadButton enum; underneath they are mouse side buttons (BTN_SIDE,
# BTN_EXTRA, BTN_FORWARD, BTN_BACK).
DIALPAD_BUTTONS = ("top_left", "top_right", "bottom_left", "bottom_right")

# wtype spells modifiers differently from the shortcuts users copy out of an
# app's help page, so normalise the common aliases to its vocabulary.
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

# Friendly names for the keys a photo editor actually binds, so profiles stay
# readable ("escape", "left") instead of carrying xkb keysym names.
_KEY_ALIASES = {
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "space": "space",
    "spacebar": "space",
    "tab": "Tab",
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
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
}


class ProfileError(ValueError):
    """A profile file is malformed. The message names the offending field."""


@dataclasses.dataclass(frozen=True)
class Binding:
    """One physical control's action."""

    label: str = ""
    shortcut: Optional[str] = None
    command: Optional[List[str]] = None
    text: Optional[str] = None

    @property
    def is_empty(self) -> bool:
        return self.shortcut is None and self.command is None and self.text is None

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.label:
            out["label"] = self.label
        if self.shortcut is not None:
            out["shortcut"] = self.shortcut
        if self.command is not None:
            out["command"] = self.command
        if self.text is not None:
            out["text"] = self.text
        return out


def _step_from(value, where: str, default: int) -> int:
    """Validate a `"step"` scalar: a positive whole number of device steps.

    One action per raw step is right for a detented control but far too fast
    for the smooth dial, so profiles reduce it. Reject nonsense here rather
    than letting a 0 turn into a division by zero at event time.
    """
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"{where} must be a whole number of device steps")
    if value < 1:
        raise ProfileError(f"{where} must be at least 1 (got {value})")
    return value


def _binding_from(raw: Any, where: str) -> Binding:
    if raw is None:
        return Binding()
    if not isinstance(raw, dict):
        raise ProfileError(f"{where}: expected an object, got {type(raw).__name__}")

    unknown = set(raw) - {"label", "shortcut", "command", "text", "icon"}
    if unknown:
        raise ProfileError(f"{where}: unknown field(s): {', '.join(sorted(unknown))}")

    label = raw.get("label", "")
    if label and not isinstance(label, str):
        raise ProfileError(f"{where}.label: expected a string")

    shortcut = raw.get("shortcut")
    if shortcut is not None:
        if not isinstance(shortcut, str):
            raise ProfileError(f"{where}.shortcut: expected a string")
        parse_chord(shortcut)  # validate eagerly, so a bad profile fails loudly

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

    actions = [a for a in (shortcut, command, text) if a is not None]
    if len(actions) > 1:
        raise ProfileError(f"{where}: give exactly one of shortcut, command or text")

    return Binding(label=label, shortcut=shortcut, command=command, text=text)


def parse_chord(chord: str) -> "tuple[List[str], str]":
    """Split ``"ctrl+shift+z"`` into ``(["ctrl", "shift"], "z")``.

    The final component is the key; everything before it is a modifier. The
    key is returned in wtype's spelling (``"Return"``, ``"Left"``, ``"z"``).
    """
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
    elif key_raw.startswith("F") and key_raw[1:].isdigit():
        key = key_raw
    else:
        raise ProfileError(f"unknown key {key_raw!r} in {chord!r}")

    return mods, key


@dataclasses.dataclass(frozen=True)
class Profile:
    """A named set of bindings plus the rule that selects it."""

    id: str
    name: str
    match_class: tuple[str, ...] = ()
    match_title: tuple[str, ...] = ()
    keys: Dict[int, Binding] = dataclasses.field(default_factory=dict)
    dial: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    # The small roller, a separate control from the big dial.
    wheel: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    # The dialpad's four round buttons.
    buttons: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    page: Dict[str, Binding] = dataclasses.field(default_factory=dict)
    # Device steps that make up one action. The dial is a smooth encoder — a
    # single turn emits hundreds of steps — so it needs reducing or volume and
    # zoom fly to their limits. The roller is detented, so one step is already
    # one deliberate click and stays at 1.
    dial_step: int = DEFAULT_DIAL_STEP
    wheel_step: int = DEFAULT_WHEEL_STEP
    # A built-in profile loses to a user profile with the same id.
    builtin: bool = True

    def binding_for_key(self, index: int) -> Binding:
        return self.keys.get(index, Binding())

    def binding_for_button(self, name: str) -> Binding:
        return self.buttons.get(name, Binding())

    @property
    def is_catch_all(self) -> bool:
        return not self.match_class and not self.match_title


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

    keys_raw = raw.get("keys", {})
    if not isinstance(keys_raw, dict):
        raise ProfileError(f"{source}: 'keys' must be an object")
    keys: Dict[int, Binding] = {}
    for raw_key, value in keys_raw.items():
        if not _KEY_RE.match(str(raw_key)):
            raise ProfileError(f"{source}.keys: {raw_key!r} is not a key number 1-9")
        keys[int(raw_key) - 1] = _binding_from(value, f"{source}.keys.{raw_key}")

    dial_raw = raw.get("dial", {})
    if not isinstance(dial_raw, dict):
        raise ProfileError(f"{source}: 'dial' must be an object")
    unknown = set(dial_raw) - set(_TRIGGERS) - {_STEP_KEY}
    if unknown:
        raise ProfileError(f"{source}.dial: unknown trigger(s): {', '.join(sorted(unknown))}")
    dial = {t: _binding_from(dial_raw.get(t), f"{source}.dial.{t}") for t in _TRIGGERS}
    dial_step = _step_from(dial_raw.get(_STEP_KEY), f"{source}.dial.{_STEP_KEY}", DEFAULT_DIAL_STEP)

    wheel_raw = raw.get("wheel", {})
    if not isinstance(wheel_raw, dict):
        raise ProfileError(f"{source}: 'wheel' must be an object")
    unknown = set(wheel_raw) - set(_WHEEL_TRIGGERS) - {_STEP_KEY}
    if unknown:
        raise ProfileError(f"{source}.wheel: unknown trigger(s): {', '.join(sorted(unknown))}")
    wheel = {t: _binding_from(wheel_raw.get(t), f"{source}.wheel.{t}") for t in _WHEEL_TRIGGERS}
    wheel_step = _step_from(wheel_raw.get(_STEP_KEY), f"{source}.wheel.{_STEP_KEY}", DEFAULT_WHEEL_STEP)

    buttons_raw = raw.get("buttons", {})
    if not isinstance(buttons_raw, dict):
        raise ProfileError(f"{source}: 'buttons' must be an object")
    unknown = set(buttons_raw) - set(DIALPAD_BUTTONS)
    if unknown:
        raise ProfileError(
            f"{source}.buttons: unknown button(s): {', '.join(sorted(unknown))} "
            f"(expected {', '.join(DIALPAD_BUTTONS)})"
        )
    buttons = {
        name: _binding_from(buttons_raw.get(name), f"{source}.buttons.{name}")
        for name in DIALPAD_BUTTONS
    }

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
        builtin=builtin,
    )


def _class_matches(pattern: str, value: str) -> bool:
    """Match a window class, case-insensitively, on a whole dot-separated
    segment or the whole string. ``"rapidraw"`` matches both ``"rapidraw"`` and
    ``"com.rapidraw.rapidraw"`` but not ``"rapidrawplus"``."""
    pattern = pattern.lower()
    value = value.lower()
    if pattern == value:
        return True
    return pattern in value.split(".")


def match_profile(
    profiles: Iterable[Profile],
    window_class: str = "",
    window_title: str = "",
) -> Optional[Profile]:
    """Pick the best profile for a focused window.

    Scoring, highest first:

    1. a ``title`` match, which is the most specific thing a profile can say;
    2. a ``class`` match;
    3. the catch-all profile (no match rules at all).

    A user profile outranks a built-in of the same id, and the first profile
    with the winning score wins, so packaged order is the tie-breaker.
    """
    best: Optional[Profile] = None
    best_score = 0

    for profile in profiles:
        if profile.is_catch_all:
            score = 1
        elif profile.match_title and any(
            _class_matches(p, window_title) for p in profile.match_title
        ):
            score = 3
        elif profile.match_class and any(
            _class_matches(p, window_class) for p in profile.match_class
        ):
            score = 2
        else:
            continue

        if best is None or score > best_score:
            best, best_score = profile, score

    return best


def load_profiles(directories: Iterable[str]) -> List[Profile]:
    """Load every ``*.json`` profile from ``directories``, in order.

    Later directories override earlier ones by id, so passing the packaged
    profiles before the user's gives the user the last word.
    """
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
