"""Drawing the keypad's LCD: what each of the nine keys does, written on it.

The device takes a JPEG, so the whole 434x434 face is composed in a single
ImageMagick invocation and uploaded in one go — fast (~35ms) and steady across
page and profile switches. Labels, icons, live telemetry gauges, full-color
desktop application icons, and semantic colours come from the active profile
and Omarchy's current theme palette.

ImageMagick is used through an argv array built here, never a shell string,
so a profile label cannot smuggle in extra arguments.
"""

from __future__ import annotations

import dataclasses
import glob
import logging
import os
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

from . import protocol
from .i18n import translate_label
from .profiles import Binding, Profile

log = logging.getLogger("mxconsole.render")

__all__ = [
    "Theme",
    "WidgetData",
    "ICONS",
    "resolve_icon",
    "resolve_app_icon",
    "resolve_image_path",
    "render_screen",
    "render_tile",
    "Renderer",
    "load_theme",
]

_JPEG_QUALITY = 82
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_FALLBACK_THEME = {
    "background": "#191c23",
    "foreground": "#d8dee9",
    "accent": "#81a1c1",
    "muted": "#3b4252",
    "red": "#bf616a",
    "green": "#a3be8c",
    "yellow": "#ebcb8b",
    "blue": "#81a1c1",
    "purple": "#b48ead",
    "cyan": "#88c0d0",
    "orange": "#d08770",
}

# Nerd Font glyphs (JetBrainsMono Nerd Font). Every glyph below is verified
# against JetBrainsMono-NF-Regular by ProfileLoadingTests.test_all_render_icons_exist_in_font.
ICONS: Dict[str, str] = {
    # Navigation & media
    "previous": "\uf048",
    "prev": "\uf048",
    "play": "\uf04b",
    "pause": "\uf04c",
    "play_pause": "\uf04b",
    "next": "\uf051",
    "volume": "\uf028",
    "volume_up": "\uf028",
    "volume_down": "\uf027",
    "mute": "\U000f0581",
    "mic": "\uf130",
    "mic_mute": "\uf131",
    "audio_out": "\uf025",
    "spotify": "\uf1bc",
    "youtube": "\uf16a",
    # Desktop & Hyprland
    "terminal": "\uf120",
    "browser": "\uf268",
    "files": "\uf07b",
    "editor": "\uf044",
    "menu": "\uf0c9",
    "lock": "\uf023",
    "window": "\uf2d0",
    "float": "\uf2d2",
    "fullscreen": "\uf065",
    "split": "\uf0db",
    "layout": "\uf009",
    "popout": "\uf08e",
    "gaps": "\uf0b2",
    "minimize": "\uf2d1",
    "close": "\uf00d",
    "workspace": "\uf24d",
    "monitor": "\uf108",
    "scratchpad": "\uf249",
    "clipboard": "\uf0ea",
    "nightlight": "\uf186",
    "idle": "\uf0f4",
    "screenshot": "\uf030",
    "record": "\uf111",
    "ocr": "\uf031",
    "qr": "\uf029",
    "home": "\uf015",
    "search": "\uf002",
    "copy": "\uf0c5",
    "paste": "\uf0ea",
    # Paging, dial & telemetry
    "dial": "\uf013",
    "scroll": "\uf07d",
    "ring": "\uf192",
    "macro": "\uf0e7",
    "folder": "\uf07b",
    "brightness": "\uf185",
    "clock": "\uf017",
    "cpu": "\uf2db",
    "cogs": "\uf085",
    "swap": "\uf0ec",
    "download": "\uf019",
    "upload": "\uf093",
    "cut": "\uf0c4",
    "video": "\uf03d",
    "photo": "\uf03e",
    "bookmark": "\uf02e",
    "book": "\uf02d",
    "plus": "\uf067",
    "back": "\uf060",
    "forward": "\uf061",
    "prev_page": "\uf104",
    "next_page": "\uf105",
    # Photo & design editing
    "undo": "\uf0e2",
    "redo": "\uf01e",
    "before_after": "\uf042",
    "compare": "\uf042",
    "crop": "\uf125",
    "straighten": "\U000f0453",
    "rotate": "\uf2ea",
    "rotate_left": "\uf0e2",
    "rotate_right": "\uf01e",
    "zoom": "\uf00e",
    "zoom_in": "\uf00e",
    "zoom_out": "\uf010",
    "zoom_fit": "\uf066",
    "zoom_100": "\uf002",
    "brush": "\uf1fc",
    "eraser": "\uf12d",
    "heal": "\uf0fa",
    "clone": "\uf24d",
    "mask": "\uf042",
    "preset": "\uf0d0",
    "adjust": "\uf1de",
    "exposure": "\uf185",
    "contrast": "\uf042",
    "color": "\U000f03d8",
    "wb": "\uf0eb",
    "shadows": "\uf186",
    "highlights": "\uf185",
    "detail": "\uf06e",
    "sharpen": "\uf0d0",
    "export": "\U000f0207",
    "save": "\uf0c7",
    "delete": "\uf2ed",
    "star": "\uf005",
    "star_off": "\uf006",
    "reject": "\uf057",
    "pick": "\uf058",
    "flag": "\uf024",
    "info": "\uf05a",
    "histogram": "\uf080",
    "light_table": "\uf00a",
    "darkroom": "\uf03e",
    "panels": "\uf0db",
    "hand": "\uf256",
    "select": "\uf247",
    "lasso": "\uf1fc",
    "wand": "\uf0d0",
    "move": "\uf047",
    "levels": "\uf1de",
    "text": "\uf031",
    "reset": "\uf021",
    "reload": "\uf021",
    "analytics": "\uf080",
    "sources": "\uf07c",
}

_KEYWORD_ICONS: Tuple[Tuple[str, str], ...] = (
    ("undo", "undo"),
    ("deshacer", "undo"),
    ("redo", "redo"),
    ("rehacer", "redo"),
    ("before", "before_after"),
    ("antes", "before_after"),
    ("play", "play_pause"),
    ("prev", "previous"),
    ("anter", "previous"),
    ("next", "next"),
    ("sigu", "next"),
    ("vol +", "volume_up"),
    ("vol+", "volume_up"),
    ("volume +", "volume_up"),
    ("vol -", "volume_down"),
    ("vol-", "volume_down"),
    ("volume -", "volume_down"),
    ("dicta", "mic"),
    ("superwhisper", "mic"),
    ("mic", "mic"),
    ("mute", "mute"),
    ("silenc", "mute"),
    ("audio", "audio_out"),
    ("term", "terminal"),
    ("brows", "browser"),
    ("naveg", "browser"),
    ("file", "files"),
    ("archiv", "files"),
    ("crop", "crop"),
    ("recort", "crop"),
    ("zoom +", "zoom_in"),
    ("zoom in", "zoom_in"),
    ("zoom -", "zoom_out"),
    ("zoom out", "zoom_out"),
    ("zoom", "zoom"),
    ("fit", "zoom_fit"),
    ("ajust", "adjust"),
    ("export", "export"),
    ("save", "save"),
    ("guard", "save"),
    ("full", "fullscreen"),
    ("pantall", "fullscreen"),
    ("rotat", "rotate"),
    ("rotar", "rotate"),
    ("brush", "brush"),
    ("pincel", "brush"),
    ("mask", "mask"),
    ("másc", "mask"),
    ("preset", "preset"),
    ("color", "color"),
    ("expos", "exposure"),
    ("lock", "lock"),
    ("bloq", "lock"),
    ("screen", "screenshot"),
    ("captur", "screenshot"),
    ("grab", "record"),
    ("rec", "record"),
    ("clos", "close"),
    ("cerr", "close"),
    ("del", "delete"),
    ("rechaz", "reject"),
    ("acept", "pick"),
    ("star", "star"),
    ("dial", "dial"),
    ("panel", "panels"),
    ("pomodoro", "clock"),
    ("reloj", "clock"),
    ("cpu", "cpu"),
)


@dataclasses.dataclass(frozen=True)
class WidgetData:
    """Dynamic live readout rendered onto a single 118x118 LCD tile."""

    title: str = ""
    subtitle: str = ""
    icon: str = ""
    color: str = ""
    progress: float = -1.0  # 0.0..1.0 draws a bottom progress bar; < 0 hides it
    highlighted: bool = False
    cycle_index: int = -1
    cycle_count: int = 0


def resolve_icon(binding: Binding, *, active: bool = False) -> str:
    """Return the Nerd Font glyph for ``binding``, or empty string."""
    icon_spec = binding.active_icon if (active and binding.active_icon) else binding.icon
    if icon_spec:
        named = ICONS.get(icon_spec.lower())
        if named:
            return named
        if len(icon_spec) <= 2 and ord(icon_spec[0]) > 127:
            return icon_spec
    if binding.widget:
        w_icon = {
            "dial_mode": "dial",
            "volume": "volume",
            "brightness": "brightness",
            "pomodoro": "clock",
            "system": "cpu",
            "clock": "clock",
            "superwhisper": "mic",
        }.get(binding.widget, "")
        if w_icon in ICONS:
            return ICONS[w_icon]
    label = binding.active_label if (active and binding.active_label) else binding.label
    lowered = label.strip().lower()
    if not lowered:
        return ""
    if lowered in ICONS:
        return ICONS[lowered]
    for needle, icon_name in _KEYWORD_ICONS:
        if needle in lowered:
            return ICONS[icon_name]
    return ""


_APP_ICON_CACHE: Dict[str, str] = {}

_ICON_SIZE_DIRS = (
    "256x256",
    "512x512",
    "128x128",
    "96x96",
    "64x64",
    "48x48",
    "scalable",
)


def _find_icon_file(icon_name: str) -> str:
    if not icon_name:
        return ""
    if os.path.isabs(icon_name):
        if os.path.isfile(icon_name) and not icon_name.lower().endswith(".svgz"):
            return icon_name
        icon_name = os.path.splitext(os.path.basename(icon_name))[0]

    roots = [
        os.path.expanduser("~/.local/share/icons/hicolor"),
        "/usr/share/icons/hicolor",
    ]
    # Prefer clean raster PNGs first for fast, zero-delegate ImageMagick compositing,
    # then plain SVG (avoiding gzipped .svgz).
    for ext in (".png", ".svg"):
        for root in roots:
            for sdir in _ICON_SIZE_DIRS:
                candidate = os.path.join(root, sdir, "apps", icon_name + ext)
                if os.path.isfile(candidate):
                    return candidate
        pix = os.path.join("/usr/share/pixmaps", icon_name + ext)
        if os.path.isfile(pix):
            return pix
    return ""


def resolve_app_icon(app_name: str) -> str:
    """Locate a full-color PNG/SVG icon for an installed Linux desktop app."""
    key = app_name.strip()
    if not key:
        return ""
    if key in _APP_ICON_CACHE:
        return _APP_ICON_CACHE[key]

    # 1. Direct icon lookup by name (fast path: e.g. RapidRAW, digikam, kdenlive, firefox)
    found = _find_icon_file(key) or _find_icon_file(key.lower())

    # 2. Scan .desktop entries for Icon= matching desktop filename or Exec= binary
    if not found:
        desktop_dirs = [
            os.path.expanduser("~/.local/share/applications"),
            "/usr/share/applications",
        ]
        lowered = key.lower()
        candidates: List[str] = []
        for ddir in desktop_dirs:
            if not os.path.isdir(ddir):
                continue
            for path in sorted(glob.glob(os.path.join(ddir, "*.desktop"))):
                bname = os.path.basename(path).lower()
                if lowered in bname:
                    candidates.insert(0, path)
                else:
                    candidates.append(path)

        for dpath in candidates:
            icon_val = ""
            exec_match = False
            bname_match = lowered in os.path.basename(dpath).lower()
            try:
                with open(dpath, "r", encoding="utf-8", errors="ignore") as handle:
                    for line in handle:
                        s = line.strip()
                        if s.startswith("Icon=") and not icon_val:
                            icon_val = s.split("=", 1)[1].strip()
                        elif s.startswith("Exec="):
                            first_tok = s.split("=", 1)[1].strip().split()[0].strip('"')
                            if os.path.basename(first_tok).lower() == lowered:
                                exec_match = True
            except OSError:
                continue
            if icon_val and (bname_match or exec_match):
                found = _find_icon_file(icon_val)
                if found:
                    break

    _APP_ICON_CACHE[key] = found
    return found


def resolve_image_path(binding: Binding) -> str:
    """Resolve an optional PNG/SVG or ``app:<name>`` icon path for a binding."""
    spec = binding.image.strip()
    if spec.lower().startswith("app:"):
        return resolve_app_icon(spec[4:])
    if not spec and binding.icon.lower().startswith("app:"):
        return resolve_app_icon(binding.icon[4:])
    if not spec:
        return ""
    raw = os.path.expanduser(spec)
    if os.path.isabs(raw) and os.path.isfile(raw):
        return raw
    icons_dir = os.path.expanduser("~/.config/mxconsole/icons")
    candidate = os.path.join(icons_dir, raw)
    if os.path.isfile(candidate):
        return candidate
    return ""


def _parse_hex(color: str) -> Tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _blend(a: str, b: str, ratio: float) -> str:
    """Mix hex color ``a`` toward ``b`` by ``ratio`` (0..1)."""
    if not (_HEX_RE.match(a) and _HEX_RE.match(b)):
        return a
    r1, g1, b1 = _parse_hex(a)
    r2, g2, b2 = _parse_hex(b)
    r = max(0, min(255, round(r1 + (r2 - r1) * ratio)))
    g = max(0, min(255, round(g1 + (g2 - g1) * ratio)))
    bl = max(0, min(255, round(b1 + (b2 - b1) * ratio)))
    return f"#{r:02x}{g:02x}{bl:02x}"


def load_theme(theme_dir: Optional[str] = None) -> dict[str, str]:
    """Read Omarchy's current theme colours, falling back to Nord-ish values."""
    theme = dict(_FALLBACK_THEME)
    directory = theme_dir or os.path.expanduser("~/.local/state/omarchy/current/theme")
    colors = os.path.join(directory, "colors.toml")
    named: Dict[str, str] = {}
    try:
        with open(colors, "r", encoding="utf-8") as handle:
            for line in handle:
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and _HEX_RE.match(value):
                    named[key] = value
    except OSError:
        return theme

    def pick(*keys: str, fallback: str) -> str:
        for k in keys:
            if k in named:
                return named[k]
        return fallback

    theme["background"] = pick("background", "color0", fallback=theme["background"])
    theme["foreground"] = pick("foreground", "color7", fallback=theme["foreground"])
    theme["accent"] = pick("accent", "color4", fallback=theme["accent"])
    theme["muted"] = pick("muted", "color8", fallback=_blend(theme["background"], theme["foreground"], 0.18))
    theme["red"] = pick("red", "color1", fallback=theme["red"])
    theme["green"] = pick("green", "color2", fallback=theme["green"])
    theme["yellow"] = pick("yellow", "color3", fallback=theme["yellow"])
    theme["blue"] = pick("blue", "color4", fallback=theme["blue"])
    theme["purple"] = pick("purple", "magenta", "color5", fallback=theme["purple"])
    theme["cyan"] = pick("cyan", "color6", fallback=theme["cyan"])
    theme["orange"] = pick("orange", fallback=_blend(theme["red"], theme["yellow"], 0.5))
    return theme


class Theme:
    """Colours for the LCD face."""

    def __init__(self, colors: Optional[dict[str, str]] = None) -> None:
        merged = dict(_FALLBACK_THEME)
        merged.update(colors or {})
        self.background = merged["background"]
        self.foreground = merged["foreground"]
        self.accent = merged["accent"]
        self.muted = merged["muted"]
        self.red = merged["red"]
        self.green = merged["green"]
        self.yellow = merged["yellow"]
        self.blue = merged["blue"]
        self.purple = merged["purple"]
        self.cyan = merged["cyan"]
        self.orange = merged["orange"]
        self.surface = _blend(self.background, self.foreground, 0.11)
        self.border = _blend(self.background, self.foreground, 0.24)

    def resolve_color(self, role: str) -> str:
        if not role:
            return self.accent
        if _HEX_RE.match(role):
            return role
        return {
            "accent": self.accent,
            "red": self.red,
            "green": self.green,
            "yellow": self.yellow,
            "blue": self.blue,
            "purple": self.purple,
            "cyan": self.cyan,
            "orange": self.orange,
            "muted": self.muted,
        }.get(role.lower(), self.accent)


def _escape_draw_text(text: str) -> str:
    """Escape a label for ImageMagick's ``-annotate`` argument."""
    return text.replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"').replace("%", "%%")


def wrap_words(text: str, *, max_lines: int, width: int) -> List[str]:
    """Greedy word wrap to ``max_lines`` lines of at most ``width`` chars."""
    words = text.split()
    if not words:
        return []

    lines: List[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if not current or len(candidate) <= width:
            current = candidate
        else:
            lines.append(current)
            current = word
        if len(lines) == max_lines - 1:
            break
    if current:
        lines.append(current)

    placed = " ".join(lines).split()
    remaining = words[len(placed):]
    if remaining and lines:
        lines[-1] = " ".join([lines[-1], *remaining])
    elif remaining:
        lines.append(" ".join(remaining))

    return lines


def _label_lines(binding_label: str, icon: Optional[str]) -> List[str]:
    label = " ".join(binding_label.split())
    if not label:
        return [icon] if icon else []
    if icon:
        return [icon, *wrap_words(label, max_lines=2, width=11)]
    return wrap_words(label, max_lines=2, width=11)


_CHAR_WIDTH_RATIO = 0.66


def _fit_pointsize(lines: List[str], inner_width: float, preferred: int, minimum: int) -> int:
    if not lines:
        return preferred
    widest = max(len(line) for line in lines)
    if widest == 0:
        return preferred
    fits = int(inner_width / (_CHAR_WIDTH_RATIO * widest))
    return max(minimum, min(preferred, fits))


def _draw_dots(
    args: List[str],
    current: int,
    total: int,
    size: int,
    cy: int,
    highlighted: bool,
    theme: Theme,
    accent: str,
) -> None:
    if total <= 1:
        return
    dot_r = 3
    spacing = min(12, max(7, (size - 28) // max(1, total - 1)))
    total_w = (total - 1) * spacing
    start_x = (size - total_w) // 2
    for idx in range(total):
        cx = start_x + idx * spacing
        dot_color = (
            theme.background
            if highlighted
            else (accent if idx == current else theme.border)
        )
        args += [
            "-fill", dot_color,
            "-draw", f"circle {cx},{cy} {cx + dot_r},{cy}",
        ]


def _widget_tile_args(
    wdata: WidgetData,
    theme: Theme,
    *,
    pressed: bool = False,
    page_dots: Optional[Tuple[int, int]] = None,
) -> List[str]:
    """Draw a live telemetry / timer / dial-mode widget tile (118x118)."""
    size = protocol.LCD_SIZE
    inner = size - 18
    accent = theme.resolve_color(wdata.color) if wdata.color else theme.accent
    highlighted = pressed or wdata.highlighted

    if highlighted:
        fill = accent
        stroke = theme.foreground if pressed else accent
        fg = theme.background
        sub_fg = _blend(theme.background, theme.foreground, 0.22)
        icon_fg = theme.background
    else:
        fill = _blend(theme.surface, accent, 0.14)
        stroke = _blend(theme.border, accent, 0.55)
        fg = theme.foreground
        sub_fg = _blend(theme.foreground, theme.background, 0.30)
        icon_fg = accent

    args: List[str] = [
        "-size", f"{size}x{size}", f"xc:{theme.background}",
        "-fill", fill,
        "-stroke", stroke,
        "-strokewidth", "2",
        "-draw", f"roundrectangle 2,2 {size - 3},{size - 3} 14,14",
        "-stroke", "none",
    ]

    if not highlighted:
        args += [
            "-fill", accent,
            "-draw", f"roundrectangle 26,6 {size - 27},10 2,2",
        ]

    has_bar = 0.0 <= wdata.progress <= 1.0
    if has_bar:
        pct = max(0.0, min(1.0, wdata.progress))
        bar_y1 = 96 if page_dots else 100
        bar_y2 = bar_y1 + 6
        track_col = _blend(theme.background, theme.foreground, 0.25) if highlighted else theme.border
        fill_col = theme.background if highlighted else accent
        args += [
            "-fill", track_col,
            "-draw", f"roundrectangle 14,{bar_y1} {size - 15},{bar_y2} 3,3",
        ]
        bar_w = int((size - 29) * pct)
        if bar_w >= 3:
            args += [
                "-fill", fill_col,
                "-draw", f"roundrectangle 14,{bar_y1} {14 + bar_w},{bar_y2} 3,3",
            ]

    if wdata.cycle_count > 1 and not page_dots:
        _draw_dots(
            args,
            wdata.cycle_index % wdata.cycle_count,
            wdata.cycle_count,
            size,
            size - 9,
            highlighted,
            theme,
            accent,
        )

    if page_dots is not None:
        _draw_dots(args, page_dots[0], page_dots[1], size, size - 8, highlighted, theme, theme.accent)

    glyph = ICONS.get(wdata.icon.lower(), "") if wdata.icon else ""
    y_shift = -5 if (has_bar or page_dots or wdata.cycle_count > 1) else 0

    if glyph and wdata.title and wdata.subtitle:
        t_pt = _fit_pointsize([wdata.title], inner, 15, 9)
        s_pt = _fit_pointsize([wdata.subtitle], inner, 12, 8)
        args += [
            "-fill", icon_fg,
            "-font", "JetBrainsMono-NF-Regular",
            "-pointsize", "26",
            "-gravity", "center",
            "-annotate", f"+0{-24 + y_shift:+d}", _escape_draw_text(glyph),
            "-fill", fg,
            "-font", "JetBrainsMono-NF-Bold",
            "-pointsize", str(t_pt),
            "-gravity", "center",
            "-annotate", f"+0{8 + y_shift:+d}", _escape_draw_text(wdata.title),
            "-fill", sub_fg,
            "-font", "JetBrainsMono-NF-Regular",
            "-pointsize", str(s_pt),
            "-gravity", "center",
            "-annotate", f"+0{27 + y_shift:+d}", _escape_draw_text(wdata.subtitle),
        ]
    elif glyph and wdata.title:
        t_pt = _fit_pointsize([wdata.title], inner, 16, 9)
        args += [
            "-fill", icon_fg,
            "-font", "JetBrainsMono-NF-Regular",
            "-pointsize", "32",
            "-gravity", "center",
            "-annotate", f"+0{-15 + y_shift:+d}", _escape_draw_text(glyph),
            "-fill", fg,
            "-font", "JetBrainsMono-NF-Bold",
            "-pointsize", str(t_pt),
            "-gravity", "center",
            "-annotate", f"+0{23 + y_shift:+d}", _escape_draw_text(wdata.title),
        ]
    elif wdata.title and wdata.subtitle:
        # Big digital readout (e.g. Clock 23:18 + 23 Dic)
        t_pt = _fit_pointsize([wdata.title], inner, 24, 12)
        s_pt = _fit_pointsize([wdata.subtitle], inner, 13, 9)
        args += [
            "-fill", icon_fg if not highlighted else fg,
            "-font", "JetBrainsMono-NF-Bold",
            "-pointsize", str(t_pt),
            "-gravity", "center",
            "-annotate", f"+0{-10 + y_shift:+d}", _escape_draw_text(wdata.title),
            "-fill", sub_fg,
            "-font", "JetBrainsMono-NF-Regular",
            "-pointsize", str(s_pt),
            "-gravity", "center",
            "-annotate", f"+0{20 + y_shift:+d}", _escape_draw_text(wdata.subtitle),
        ]
    elif wdata.title:
        t_pt = _fit_pointsize([wdata.title], inner, 20, 10)
        args += [
            "-fill", fg,
            "-font", "JetBrainsMono-NF-Bold",
            "-pointsize", str(t_pt),
            "-gravity", "center",
            "-annotate", f"+0{y_shift:+d}", _escape_draw_text(wdata.title),
        ]

    return args


def _tile_args(
    binding: Binding,
    theme: Theme,
    *,
    pressed: bool = False,
    active: bool = False,
    page_dots: Optional[Tuple[int, int]] = None,
    widget_data: Optional[WidgetData] = None,
    language: str = "es",
) -> List[str]:
    """ImageMagick arguments that draw one 118x118 key tile."""
    if widget_data is not None:
        return _widget_tile_args(widget_data, theme, pressed=pressed, page_dots=page_dots)

    img_path = resolve_image_path(binding)
    icon = "" if img_path else resolve_icon(binding, active=active)
    raw_label = binding.active_label if (active and binding.active_label) else binding.label
    label_text = translate_label(raw_label, language)
    lines = _label_lines(label_text, icon or None)
    size = protocol.LCD_SIZE
    color_role = binding.active_color if (active and binding.active_color) else binding.color
    accent = theme.resolve_color(color_role) if color_role else theme.accent
    highlighted = pressed or active

    if highlighted:
        fill = accent
        stroke = theme.foreground if pressed else accent
        fg = theme.background
        icon_fg = theme.background
    elif binding.is_empty and not label_text:
        fill = _blend(theme.background, theme.foreground, 0.04)
        stroke = _blend(theme.background, theme.foreground, 0.10)
        fg = theme.muted
        icon_fg = theme.muted
    else:
        fill = _blend(theme.surface, accent, 0.14) if color_role else theme.surface
        stroke = _blend(theme.border, accent, 0.55) if color_role else theme.border
        fg = theme.foreground
        icon_fg = accent if color_role else theme.accent

    args: List[str] = [
        "-size", f"{size}x{size}", f"xc:{theme.background}",
        "-fill", fill,
        "-stroke", stroke,
        "-strokewidth", "2",
        "-draw", f"roundrectangle 2,2 {size - 3},{size - 3} 14,14",
        "-stroke", "none",
    ]

    if color_role and not highlighted:
        args += [
            "-fill", accent,
            "-draw", f"roundrectangle 26,6 {size - 27},10 2,2",
        ]

    if binding.action and binding.action.startswith("folder:open:") and not highlighted:
        args += [
            "-fill", accent,
            "-draw", f"roundrectangle {size - 18},10 {size - 10},16 2,2",
        ]

    if page_dots is not None:
        _draw_dots(args, page_dots[0], page_dots[1], size, size - 9, highlighted, theme, theme.accent)

    y_shift = -4 if page_dots is not None else 0

    if img_path:
        img_box = "54x54" if label_text else "76x76"
        img_y = (-16 + y_shift) if label_text else y_shift
        args += [
            "(", "-background", "none", img_path, "-resize", f"{img_box}>", ")",
            "-gravity", "center", "-geometry", f"+0{img_y:+d}", "-composite",
        ]
        if label_text:
            wrapped = wrap_words(" ".join(label_text.split()), max_lines=1, width=11)
            pt = _fit_pointsize(wrapped, size - 18, 14, 9)
            args += [
                "-fill", fg,
                "-font", "JetBrainsMono-NF-Bold",
                "-pointsize", str(pt),
                "-gravity", "center",
                "-annotate", f"+0{30 + y_shift:+d}", _escape_draw_text(wrapped[0]),
            ]
        return args

    if not lines:
        return args

    inner = size - 18

    if len(lines) == 1:
        pt = 36 if icon else _fit_pointsize(lines, inner, 21, 10)
        args += [
            "-fill", icon_fg if icon else fg,
            "-font", "JetBrainsMono-NF-Bold" if not icon else "JetBrainsMono-NF-Regular",
            "-pointsize", str(pt),
            "-gravity", "center",
            "-annotate", f"+0{y_shift:+d}", _escape_draw_text(lines[0]),
        ]
    elif len(lines) == 2:
        if icon:
            top_pt = 34
            bottom_pt = _fit_pointsize([lines[1]], inner, 15, 9)
            args += [
                "-fill", icon_fg,
                "-font", "JetBrainsMono-NF-Regular",
                "-pointsize", str(top_pt),
                "-gravity", "center",
                "-annotate", f"+0{-16 + y_shift:+d}", _escape_draw_text(lines[0]),
                "-fill", fg,
                "-font", "JetBrainsMono-NF-Bold",
                "-pointsize", str(bottom_pt),
                "-gravity", "center",
                "-annotate", f"+0{26 + y_shift:+d}", _escape_draw_text(lines[1]),
            ]
        else:
            top_pt = _fit_pointsize([lines[0]], inner, 17, 9)
            bottom_pt = _fit_pointsize([lines[1]], inner, 15, 9)
            args += [
                "-fill", fg,
                "-font", "JetBrainsMono-NF-Bold",
                "-pointsize", str(top_pt),
                "-gravity", "center",
                "-annotate", f"+0{-11 + y_shift:+d}", _escape_draw_text(lines[0]),
                "-font", "JetBrainsMono-NF-Regular",
                "-pointsize", str(bottom_pt),
                "-gravity", "center",
                "-annotate", f"+0{15 + y_shift:+d}", _escape_draw_text(lines[1]),
            ]
    else:
        top_pt = 30
        l1_pt = _fit_pointsize([lines[1]], inner, 13, 8)
        l2_pt = _fit_pointsize([lines[2]], inner, 13, 8)
        args += [
            "-fill", icon_fg,
            "-font", "JetBrainsMono-NF-Regular",
            "-pointsize", str(top_pt),
            "-gravity", "center",
            "-annotate", f"+0{-22 + y_shift:+d}", _escape_draw_text(lines[0]),
            "-fill", fg,
            "-font", "JetBrainsMono-NF-Bold",
            "-pointsize", str(l1_pt),
            "-gravity", "center",
            "-annotate", f"+0{14 + y_shift:+d}", _escape_draw_text(lines[1]),
            "-font", "JetBrainsMono-NF-Regular",
            "-pointsize", str(l2_pt),
            "-gravity", "center",
            "-annotate", f"+0{32 + y_shift:+d}", _escape_draw_text(lines[2]),
        ]
    return args


def render_tile(
    binding: Binding,
    theme: Theme,
    *,
    pressed: bool = False,
    active: bool = False,
    page_dots: Optional[Tuple[int, int]] = None,
    widget_data: Optional[WidgetData] = None,
    magick: Optional[str] = None,
    language: str = "es",
) -> bytes:
    """Render one key's tile as JPEG."""
    tool = magick or shutil.which("magick") or shutil.which("convert")
    if not tool:
        raise RuntimeError("ImageMagick (magick) is required to draw the keypad LCD")

    workdir = tempfile.mkdtemp(prefix="mxconsole-tile-")
    try:
        path = os.path.join(workdir, "tile.jpg")
        _run(
            tool,
            _tile_args(
                binding,
                theme,
                pressed=pressed,
                active=active,
                page_dots=page_dots,
                widget_data=widget_data,
                language=language,
            )
            + ["-quality", str(_JPEG_QUALITY), path],
        )
        with open(path, "rb") as handle:
            return handle.read()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def render_screen(
    profile: Profile,
    theme: Theme,
    *,
    page_index: int = 0,
    folder_id: Optional[str] = None,
    active_keys: Optional[frozenset[int]] = None,
    widgets: Optional[Dict[int, WidgetData]] = None,
    magick: Optional[str] = None,
    active_key: Optional[int] = None,
    language: str = "es",
) -> bytes:
    """Render the whole 434x434 keypad face in a single ImageMagick call."""
    tool = magick or shutil.which("magick") or shutil.which("convert")
    if not tool:
        raise RuntimeError("ImageMagick (magick) is required to draw the keypad LCD")

    width, height = protocol.SCREEN_SIZE
    page_count = profile.page_count
    highlighted = active_keys or frozenset()
    wmap = widgets or {}
    in_folder = bool(folder_id and folder_id in profile.folders)
    workdir = tempfile.mkdtemp(prefix="mxconsole-lcd-")
    try:
        out_path = os.path.join(workdir, "face.jpg")
        args: List[str] = ["-size", f"{width}x{height}", f"xc:{theme.background}"]
        for index in range(protocol.KEY_COUNT):
            x, y = protocol.key_origin_in_screen(index)
            binding = profile.binding_for_key(index, page_index, folder_id=folder_id)
            dots = (
                (page_index % page_count, page_count)
                if (not in_folder and page_count > 1 and index == 7)
                else None
            )
            tile = _tile_args(
                binding,
                theme,
                pressed=(active_key == index),
                active=(index in highlighted),
                page_dots=dots,
                widget_data=wmap.get(index),
                language=language,
            )
            args += ["(", *tile, ")", "-gravity", "northwest", "-geometry", f"+{x}+{y}", "-composite"]

        args += ["-quality", str(_JPEG_QUALITY), out_path]
        _run(tool, args)
        with open(out_path, "rb") as handle:
            return handle.read()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _run(tool: str, args: Sequence[str]) -> None:
    result = subprocess.run(
        [tool, *args], capture_output=True, text=False, timeout=20, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(
            "magick failed to render the keypad LCD: "
            + result.stderr.decode("utf-8", "replace").strip()
        )


class Renderer:
    """Caches what is already on the LCD so a redraw only happens on change."""

    def __init__(self, theme: Optional[Theme] = None) -> None:
        self.theme = theme or Theme()
        self._last_face_key: Optional[str] = None
        self._faces: dict[str, bytes] = {}
        self._tiles: dict[tuple, bytes] = {}

    def invalidate(self) -> None:
        self._last_face_key = None
        self._faces.clear()
        self._tiles.clear()

    def face_for(
        self,
        profile: Profile,
        *,
        page_index: int = 0,
        folder_id: Optional[str] = None,
        active_key: Optional[int] = None,
        active_keys: Optional[frozenset[int]] = None,
        widgets: Optional[Dict[int, WidgetData]] = None,
        language: str = "es",
    ) -> Optional[bytes]:
        """JPEG for this profile/page/folder, or None when already on screen."""
        active_sig = ",".join(str(i) for i in sorted(active_keys)) if active_keys else ""
        w_sig = repr(sorted(widgets.items())) if widgets else ""
        fld = folder_id or ""
        cache_key = f"{language}:{profile.id}:{page_index}:{fld}:{active_key}:{active_sig}:{w_sig}"
        if cache_key == self._last_face_key and cache_key in self._faces:
            return None
        cached = self._faces.get(cache_key)
        if cached is not None:
            self._last_face_key = cache_key
            return cached
        data = render_screen(
            profile,
            self.theme,
            page_index=page_index,
            folder_id=folder_id,
            active_key=active_key,
            active_keys=active_keys,
            widgets=widgets,
            language=language,
        )
        if len(self._faces) >= 24:
            self._faces.clear()
        self._faces[cache_key] = data
        self._last_face_key = cache_key
        return data

    def tile_for(
        self,
        profile: Profile,
        index: int,
        *,
        pressed: bool,
        page_index: int = 0,
        folder_id: Optional[str] = None,
        active: bool = False,
        widget_data: Optional[WidgetData] = None,
        language: str = "es",
    ) -> bytes:
        """JPEG for one key's tile, cached across presses."""
        fld = folder_id or ""
        key = (language, profile.id, page_index, fld, index, pressed, active, widget_data)
        cached = self._tiles.get(key)
        if cached is None:
            binding = profile.binding_for_key(index, page_index, folder_id=folder_id)
            page_count = profile.page_count
            in_folder = bool(folder_id and folder_id in profile.folders)
            dots = (
                (page_index % page_count, page_count)
                if (not in_folder and page_count > 1 and index == 7)
                else None
            )
            cached = render_tile(
                binding,
                self.theme,
                pressed=pressed,
                active=active,
                page_dots=dots,
                widget_data=widget_data,
                language=language,
            )
            if len(self._tiles) >= 128:
                self._tiles.clear()
            self._tiles[key] = cached
        return cached
