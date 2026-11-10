"""Drawing the keypad's LCD: what each of the nine keys does, written on it.

The device takes a JPEG, so the whole 434x434 face is composed with
ImageMagick and uploaded in one go — cheaper and steadier than nine separate
image streams per profile change. Labels are drawn from the active profile, so
switching from RapidRAW to digiKam repaints the keys with the right words.

ImageMagick is used through an argv array built here, never a shell string,
so a profile label cannot smuggle in extra arguments.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from typing import List, Optional, Sequence

from . import protocol
from .profiles import Profile

log = logging.getLogger("mxconsole.render")

__all__ = ["Theme", "render_screen", "Renderer", "load_theme"]

# The device is happiest with a modest JPEG; quality 82 keeps a full face well
# under the 16-bit length field with room to spare.
_JPEG_QUALITY = 82

_FALLBACK_THEME = {
    "background": "#191c23",
    "foreground": "#d8dee9",
    "accent": "#81a1c1",
    "muted": "#4c566a",
}

# Nerd Font glyphs, so a key reads at a glance without a word underneath.
# Absent from a profile, a key just shows its number.
_ICON_FOR_LABEL = {
    "undo": "\uf0e2",
    "redo": "\uf01e",
    "save": "\uf0c7",
    "export": "\uf56e",
    "zoom": "\uf00e",
    "crop": "\uf125",
    "color": "\uf53f",
    "rotate": "\uf2ea",
    "delete": "\uf2ed",
    "next": "\uf105",
    "previous": "\uf104",
    "panels": "\uf0db",
    "fullscreen": "\uf065",
    "home": "\uf015",
}


def load_theme(theme_dir: Optional[str] = None) -> dict[str, str]:
    """Read Omarchy's current theme colours, falling back to Nord-ish values.

    ``theme_dir`` defaults to Omarchy's live theme symlink, which is what the
    desktop itself is using right now.
    """
    theme = dict(_FALLBACK_THEME)
    directory = theme_dir or os.path.expanduser("~/.local/state/omarchy/current/theme")
    colors = os.path.join(directory, "colors.toml")
    try:
        with open(colors, "r", encoding="utf-8") as handle:
            for line in handle:
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"')
                if key in theme and value:
                    theme[key] = value
    except OSError:
        pass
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


def _escape_draw_text(text: str) -> str:
    """Escape a label for ImageMagick's ``-annotate`` argument.

    Only the characters that carry meaning inside a draw string need it; the
    text still arrives as a single argv element, so this is about the drawing
    language, not about shell quoting.
    """
    return text.replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"')


def _label_lines(binding_label: str, icon: Optional[str]) -> List[str]:
    """Split a label into at most two lines that fit a tile.

    A tile is 118px wide with an 8px inset either side, so a line has ~102px.
    Text is wrapped on spaces first; only a single over-long word is broken,
    because most labels are two words ("Zoom In", "Before/After") and wrap
    cleanly rather than needing a smaller font.
    """
    label = " ".join(binding_label.split())
    if not label:
        return [icon] if icon else []

    if icon:
        # The glyph takes the top line, the words the bottom, wrapped to two
        # short lines only if the label is genuinely long.
        return [icon, *wrap_words(label, max_lines=2, width=12)]

    return wrap_words(label, max_lines=2, width=12)


def wrap_words(text: str, *, max_lines: int, width: int) -> List[str]:
    """Greedy word wrap to ``max_lines`` lines of at most ``width`` chars.

    A word longer than ``width`` is kept whole on its own line rather than
    hyphenated, and the font sizer below shrinks that one line to fit.
    """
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

    # Anything still unplaced joins the last line; the sizer shrinks it.
    placed = " ".join(lines).split()
    remaining = words[len(placed):]
    if remaining and lines:
        lines[-1] = " ".join([lines[-1], *remaining])
    elif remaining:
        lines.append(" ".join(remaining))

    return lines


# JetBrains Mono's advance width measures ~0.61 of the pointsize per glyph, so
# 0.68 keeps a deliberate margin: a label that is a pixel too wide looks
# broken, and one that is a couple of points too small does not.
_CHAR_WIDTH_RATIO = 0.68


def _fit_pointsize(lines: List[str], inner_width: float, preferred: int, minimum: int) -> int:
    """Largest pointsize at or below ``preferred`` that fits the widest line."""
    if not lines:
        return preferred
    widest = max(len(line) for line in lines)
    if widest == 0:
        return preferred
    fits = int(inner_width / (_CHAR_WIDTH_RATIO * widest))
    return max(minimum, min(preferred, fits))


def _tile_args(binding, theme: Theme, *, pressed: bool) -> List[str]:
    """ImageMagick arguments that draw one 118x118 key tile."""
    icon = _ICON_FOR_LABEL.get(binding.label.strip().lower())
    lines = _label_lines(binding.label, icon)
    size = protocol.LCD_SIZE

    args = [
        "-size", f"{size}x{size}", "xc:none",
        "-fill", theme.accent if pressed else theme.muted,
        "-draw", f"roundrectangle 0,0 {size - 1},{size - 1} 12,12",
    ]
    if not lines:
        return args

    args += ["-fill", theme.background if pressed else theme.foreground,
             "-font", "JetBrainsMono-NF-Regular"]
    # 8px inset either side of the 118px tile.
    inner = size - 16
    if len(lines) == 1:
        pt = _fit_pointsize(lines, inner, 22, 10)
        args += [
            "-pointsize", str(pt), "-gravity", "center",
            "-annotate", "+0+0", _escape_draw_text(lines[0]),
        ]
    else:
        # The first line is either a glyph (one wide symbol) or a word; size
        # each on its own so a glyph stays large while a long word shrinks.
        top_pt = 30 if icon else _fit_pointsize([lines[0]], inner, 18, 9)
        bottom_pt = _fit_pointsize([lines[1]], inner, 15, 8)
        args += [
            "-pointsize", str(top_pt), "-gravity", "center",
            "-annotate", "+0-14", _escape_draw_text(lines[0]),
            "-pointsize", str(bottom_pt), "-gravity", "center",
            "-annotate", "+0+26", _escape_draw_text(lines[1]),
        ]
    return args


def render_tile(binding, theme: Theme, *, pressed: bool, magick: Optional[str] = None) -> bytes:
    """Render one key's tile as JPEG, for press feedback.

    Uploading a single 118x118 tile is what makes a press cheap: one small
    ImageMagick call and one short write, instead of redrawing the whole face.
    """
    tool = magick or shutil.which("magick") or shutil.which("convert")
    if not tool:
        raise RuntimeError("ImageMagick (magick) is required to draw the keypad LCD")

    workdir = tempfile.mkdtemp(prefix="mxconsole-tile-")
    try:
        path = os.path.join(workdir, "tile.jpg")
        _run(tool, _tile_args(binding, theme, pressed=pressed)
             + ["-quality", str(_JPEG_QUALITY), path])
        with open(path, "rb") as handle:
            return handle.read()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def render_screen(
    profile: Profile,
    theme: Theme,
    *,
    magick: Optional[str] = None,
    active_key: Optional[int] = None,
) -> bytes:
    """Render the whole keypad face for ``profile`` and return JPEG bytes.

    ``active_key`` draws one tile in the accent colour, used to show a press.

    Each key is drawn as its own 118x118 tile and composited at the exact
    coordinate the firmware expects, rather than trying to position text
    against the full 434x434 canvas — the tile approach keeps the text
    centring local and makes a misplaced key impossible.
    """
    tool = magick or shutil.which("magick") or shutil.which("convert")
    if not tool:
        raise RuntimeError("ImageMagick (magick) is required to draw the keypad LCD")

    width, height = protocol.SCREEN_SIZE
    workdir = tempfile.mkdtemp(prefix="mxconsole-lcd-")
    try:
        base = os.path.join(workdir, "base.png")
        _run(tool, ["-size", f"{width}x{height}", f"xc:{theme.background}", base])

        composites: List[str] = [base]
        for index in range(protocol.KEY_COUNT):
            # Image-local coordinates: the face is uploaded at the grid origin,
            # so its own top-left corner is (0, 0).
            x, y = protocol.key_origin_in_screen(index)
            binding = profile.binding_for_key(index)
            tile = os.path.join(workdir, f"tile{index}.png")
            _run(tool, _tile_args(binding, theme, pressed=active_key == index) + [tile])
            # Each pass composites the accumulated result with one tile; the
            # accumulator stays on the left because -composite consumes the top
            # two images and pushes the result back.
            composites += [tile, "-geometry", f"+{x}+{y}", "-composite"]

        out_path = os.path.join(workdir, "face.jpg")
        args: List[str] = composites + ["-quality", str(_JPEG_QUALITY), out_path]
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
    """Caches what is already on the LCD so a redraw only happens on change.

    Two caches, because the two cases have very different costs. The whole face
    is expensive (one ImageMagick process per tile plus a composite) and only
    changes when the profile does. A single tile is cheap, and is what a key
    press needs: repainting all nine keys to show one press would block the
    device loop for long enough to lose the presses that arrive meanwhile.
    """

    def __init__(self, theme: Optional[Theme] = None) -> None:
        self.theme = theme or Theme()
        self._last_face_key: Optional[str] = None
        self._faces: dict[str, bytes] = {}
        self._tiles: dict[tuple[str, int, bool], bytes] = {}

    def invalidate(self) -> None:
        self._last_face_key = None
        self._faces.clear()
        self._tiles.clear()

    def face_for(self, profile: Profile, *, active_key: Optional[int] = None) -> Optional[bytes]:
        """JPEG for this profile, or None when that face is already on screen."""
        cache_key = f"{profile.id}:{active_key}"
        if cache_key == self._last_face_key and cache_key in self._faces:
            return None
        data = render_screen(profile, self.theme, active_key=active_key)
        # Only the most recent face is worth keeping: profile switches are
        # rare, and holding every face would grow without bound.
        self._faces = {cache_key: data}
        self._last_face_key = cache_key
        return data

    def tile_for(self, profile: Profile, index: int, *, pressed: bool) -> bytes:
        """JPEG for one key's tile, cached across presses."""
        key = (profile.id, index, pressed)
        cached = self._tiles.get(key)
        if cached is None:
            binding = profile.binding_for_key(index)
            cached = render_tile(binding, self.theme, pressed=pressed)
            self._tiles[key] = cached
        return cached
