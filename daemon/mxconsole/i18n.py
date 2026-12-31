"""Bilingual (English / Spanish) localization for the mxconsole daemon & LCD.

The Omarchy shell plugin (``BarWidget.qml`` / ``ActionsRing.qml``) uses
Omarchy's own ``Commons.Translations`` catalog (``i18n/en.json`` and
``i18n/es.json``). This module brings the same live language switching to the
daemon, the physical Keypad LCD tiles, the live LCD widgets, OSD toasts, and
the 19 bundled profiles.

Language resolution order when ``mode == "auto"``:
1. ``$OMARCHY_LANGUAGE_FILE`` or ``~/.config/omarchy/language`` (Omarchy's own
   single source of truth under *Setup -> Region -> Language*).
2. ``LC_ALL`` / ``LC_MESSAGES`` / ``LANG`` environment variables.
3. Defaults to ``"en"`` when neither specifies Spanish (``es*``).
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "SUPPORTED_LANGUAGES",
    "LANGUAGE_MODES",
    "omarchy_language_path",
    "detect_language",
    "translate_label",
    "translate_catalog",
    "month_name",
    "ui_text",
]

SUPPORTED_LANGUAGES = ("en", "es")
LANGUAGE_MODES = ("auto", "en", "es")

_MONTHS_ES = ("Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic")
_MONTHS_EN = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# UI / live-widget / OSD strings keyed by logical id.
_UI_STRINGS: Dict[str, Tuple[str, str]] = {
    # key: (en, es)
    "widget.dial_mode": ("Dial Mode", "Modo Dial"),
    "widget.muted": ("Muted", "Silencio"),
    "widget.pomo_done": ("Done", "Completado"),
    "widget.pomo_focus": ("Focus", "Enfoque"),
    "widget.pomo_idle": ("Pomodoro", "Pomodoro"),
    "widget.pomo_osd_done": ("Pomodoro finished (25:00)", "Pomodoro completado (25:00)"),
    "widget.pomo_osd_start": ("Pomodoro started", "Pomodoro iniciado"),
    "widget.pomo_osd_pause": ("Pomodoro paused", "Pomodoro en pausa"),
    "widget.pomo_osd_reset": ("Pomodoro reset", "Pomodoro reiniciado"),
    "widget.sw_recording": ("Dictating", "Dictando"),
    "widget.sw_transcribing": ("Transcrib.", "Transcrib."),
    "widget.sw_idle": ("Dictate", "Dictar"),
    "osd.folder": ("Folder: {name}", "Carpeta: {name}"),
    "osd.brightness": ("LCD Brightness: {level}%", "Brillo LCD: {level}%"),
    "osd.language": ("Language: {code}", "Idioma: {code}"),
}

# Canonical Spanish bundled profile / catalog labels -> crisp English LCD labels.
# Every bundled profile label is kept short (<= 13 chars where possible) so it
# fits cleanly on 118x118 Keypad LCD tiles without clipping.
_ES_TO_EN: Dict[str, str] = {
    "+10 seg": "+10 sec",
    "-10 seg": "-10 sec",
    "1 Estrella": "1 Star",
    "100%": "100%",
    "2 Estrellas": "2 Stars",
    "3 Estrellas": "3 Stars",
    "4 Estrellas": "4 Stars",
    "5 Estrellas": "5 Stars",
    "Abrir": "Open",
    "Abrir Media": "Open Media",
    "Abrir Ráp.": "Quick Open",
    "Aceptar": "Pick",
    "Actions": "Actions",
    "Adelante": "Forward",
    "Agrupar": "Group",
    "Ajust. Lienzo": "Fit Canvas",
    "Ajust. Selec.": "Fit Select.",
    "Ajustar": "Zoom Fit",
    "Ajustar 100%": "Zoom 100%",
    "Ajuste": "Slider",
    "Ajuste +": "Adjust +",
    "Ajuste -": "Adjust -",
    "Ajustes": "Settings",
    "Aleatorio": "Shuffle",
    "Anillo": "Ring",
    "Ant. Correo": "Prev Mail",
    "Ant. Esc.": "Prev Desk",
    "Ant. Foto": "Prev Photo",
    "Ant. Post": "Prev Post",
    "Ant. Vídeo": "Prev Video",
    "Anterior": "Previous",
    "Antes/Desp": "Before/After",
    "App Ant.": "Prev App",
    "App Sig.": "Next App",
    "Archivar": "Archive",
    "Archivos": "Files",
    "Asistente IA": "AI Assistant",
    "Atrás": "Back",
    "Audio Out": "Audio Out",
    "Avanzar": "Seek +",
    "Bajar": "Scroll Down",
    "Bal. Blanco": "White Bal.",
    "Bandeja": "Inbox",
    "Blame": "Blame",
    "Bloquear": "Lock",
    "Borrador": "Eraser",
    "Borrar": "Delete",
    "Borrar Bl.": "Del Block",
    "Brillo %": "LCD %",
    "Brillo +": "Bright +",
    "Brillo -": "Bright -",
    "Brillo LCD": "LCD Bright",
    "Buscar": "Search",
    "Cambiar Salida": "Audio Output",
    "Cap. OCR": "OCR Text",
    "Cap. Pantalla": "Full Screen",
    "Cap. Total": "Full Cap.",
    "Captura": "Capture",
    "Captura Región": "Region Shot",
    "Capturas": "Captures",
    "Capturas y Voz": "Capture & Voice",
    "Cerrar": "Close",
    "Cerrar Media": "Close Media",
    "Cerrar Pest.": "Close Tab",
    "Ciclo Zoom": "Zoom Cycle",
    "Clonar": "Clone",
    "Cola": "Queue",
    "Color": "Color",
    "Comandos": "Commands",
    "Comparar": "Compare",
    "Consola": "Console",
    "Copiar Aj.": "Copy Edits",
    "Copiar Hist": "Copy Hist.",
    "Correos": "Threads",
    "Cortar": "Cut",
    "Cuarto Osc": "Darkroom",
    "Cuchilla": "Razor",
    "Código": "Code",
    "Código y PRs": "Code & PRs",
    "Código/Vis.": "Code/Visual",
    "Descargar": "Download",
    "Deselec.": "Deselect",
    "Deshacer": "Undo",
    "Deslizadores": "Sliders",
    "Destacar": "Star",
    "Detalle": "Detail",
    "Dial: Desl.": "Dial: Slid.",
    "Dial: Pinc.": "Dial: Brush",
    "Dial: Zoom": "Dial: Zoom",
    "Dictar": "Dictate",
    "Dictar Voz": "Voice Dict.",
    "Diseño": "Design",
    "Diseño Web": "Web Design",
    "Dividir": "Split",
    "Duplicar": "Duplicate",
    "Duplicar Bl.": "Dup. Block",
    "Edición": "Editing",
    "Edición y Pincel": "Edit & Brush",
    "Editar": "Edit",
    "Editor Bloques": "Block Editor",
    "Efectos": "Effects",
    "Enderezar": "Straighten",
    "Entrada I": "In Point",
    "Enviar": "Send",
    "Escritorio": "Desktop",
    "Escritorios": "Workspaces",
    "Espaciador": "Spacer",
    "Estudio": "Studio",
    "Estudio Creativo": "Creative Apps",
    "Exportar": "Export",
    "Exposición": "Exposure",
    "Favorito": "Favorite",
    "Feed y Hilos": "Feed & Threads",
    "Fijar": "Pin",
    "Final": "End",
    "Flotante": "Float",
    "Fotos": "Photos",
    "Frame +": "Frame +",
    "Frame -": "Frame -",
    "Fuentes": "Sources",
    "Galería Web": "Web Gallery",
    "Gemini e IA": "Gemini & AI",
    "Girar Der": "Rotate R",
    "Girar Izq": "Rotate L",
    "Google Fotos": "Google Photos",
    "Grabando": "Recording",
    "Grabar": "Record",
    "Grabar Vídeo": "Screen Rec",
    "Grafo": "Graph",
    "Guardar": "Save",
    "Herramientas": "Tools",
    "Histograma": "Histogram",
    "Historial": "History",
    "Info": "Info",
    "Info EXIF": "EXIF Info",
    "Inicio": "Home",
    "Ir Archivo": "Go to File",
    "Lazo": "Lasso",
    "Lectura": "Reading",
    "Leído": "Mark Read",
    "Lienzo": "Canvas",
    "Luces": "Highlights",
    "Luz Noche": "Night Light",
    "Mano": "Hand",
    "Marcador": "Marker",
    "Me gusta": "Like",
    "Media y Apps": "Media & Apps",
    "Media y Audio": "Media & Audio",
    "Mejorar": "Improve",
    "Menú": "Menu",
    "Mesa Luz": "Lighttable",
    "Mic OFF": "Mic OFF",
    "Micrófono": "Microphone",
    "Minimizar": "Minimize",
    "Modo Cine": "Theater",
    "Modo Dial": "Dial Mode",
    "Modo Vista": "View Mode",
    "Mosaico": "Tile",
    "Mover": "Move",
    "Márgenes": "Gaps",
    "Más ancho": "Wider",
    "Más estrecho": "Narrower",
    "Más grande": "Larger",
    "Más peq.": "Smaller",
    "Másc. Radial": "Radial Mask",
    "Máscaras": "Masks",
    "Música": "Music",
    "Música Web": "Web Music",
    "Navegación": "Navigation",
    "Navegador": "Browser",
    "Negrita": "Bold",
    "Niveles": "Levels",
    "No leído": "Unread",
    "Noche ON": "Night ON",
    "Notas": "Notes",
    "Notific.": "Notific.",
    "Nueva Nota": "New Note",
    "Nueva Pest.": "New Tab",
    "Nuevo Chat": "New Chat",
    "Nuevo Post": "New Post",
    "Nuevos": "New Posts",
    "Paneles": "Panels",
    "Paneles y Vista": "Panels & View",
    "Pantalla": "Fullscreen",
    "Pantalla Comp.": "Fullscreen",
    "Paso +": "Step +",
    "Paso -": "Step -",
    "Pausar": "Pause",
    "Pegar Aj.": "Paste Edits",
    "Pegar Hist": "Paste Hist.",
    "Pegar+Env.": "Paste+Send",
    "Película": "Film",
    "Pest. Ant.": "Prev Tab",
    "Pest. Sig.": "Next Tab",
    "Pestañas": "Tabs",
    "Pestañas y Zoom": "Tabs & Zoom",
    "Pincel": "Brush",
    "Pincel +": "Brush +",
    "Pincel -": "Brush -",
    "Play/Pausa": "Play/Pause",
    "Portapap.": "Clipboard",
    "Portapapeles": "Clipboard",
    "Pág. Sig.": "Next Page",
    "Reabrir": "Reopen Tab",
    "Rebobinar": "Rewind",
    "Recargar": "Reload",
    "Rechazar": "Reject",
    "Recortar": "Crop",
    "Recorte Luz": "Clip Warn",
    "Rectáng.": "Rect Sel.",
    "Redactar": "Compose",
    "Región": "Region",
    "Rehacer": "Redo",
    "Rejilla": "Grid",
    "Reloj": "Clock",
    "Render": "Render",
    "Repetir": "Repeat",
    "Repostear": "Repost",
    "Reproducción": "Playback",
    "Reproductor": "Player",
    "Resp. Todos": "Reply All",
    "Responder": "Reply",
    "Restaurar": "Reset",
    "Resumir": "Summarize",
    "Retroceder": "Seek -",
    "Revelado": "Develop",
    "Salida": "Output",
    "Salida O": "Out Point",
    "Sanear": "Heal",
    "Selec.": "Select",
    "Selección": "Selection",
    "Selección y Color": "Cull & Color",
    "Sesión Foto": "Photo Session",
    "Sig. Ajuste": "Next Slider",
    "Sig. Correo": "Next Mail",
    "Sig. Esc.": "Next Desk",
    "Sig. Foto": "Next Photo",
    "Sig. Post": "Next Post",
    "Sig. Vídeo": "Next Video",
    "Siguiente": "Next",
    "Silenc. Pest.": "Mute Tab",
    "Silenciado": "Muted",
    "Silenciar": "Mute",
    "Silencio": "Mute",
    "Sin Estrel.": "Clear Star",
    "Sin Marca": "Unflag",
    "Sistema": "System",
    "Slider Ant": "Prev Slider",
    "Slider Sig": "Next Slider",
    "Sombras": "Shadows",
    "Subir": "Scroll Up",
    "Subtítulos": "Captions",
    "Tamaño": "Size",
    "Texto OCR": "OCR Text",
    "Transporte": "Transport",
    "Varita": "Wand",
    "Veloc. +": "Speed +",
    "Veloc. -": "Speed -",
    "Ventanas": "Windows",
    "Ver Másc.": "Mask Over.",
    "Ver Tuit": "Open Post",
    "Visor Fotos": "Photo Viewer",
    "Vista y Dial": "View & Dial",
    "Vista y Edición": "View & Edit",
    "Vista/Edic.": "View/Edit",
    "Volumen": "Volume",
    "Volumen %": "Volume %",
    "Volver": "Back",
    "Vídeo": "Video",
    "Vídeo y Nav.": "Video & Nav",
    "Widgets LCD": "LCD Widgets",
    "Widgets y Voz": "Widgets & Voice",
    "YouTube / Vídeo Web": "YouTube / Web Video",
    "Zoom y Lienzo": "Zoom & Canvas",
}


def omarchy_language_path() -> str:
    """Return the path to Omarchy's active display-language file."""
    override = os.environ.get("OMARCHY_LANGUAGE_FILE")
    if override:
        return override
    cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(cfg, "omarchy", "language")


def detect_language(mode: str = "auto") -> str:
    """Resolve ``"en"`` or ``"es"`` from an explicit override or Omarchy/locale."""
    clean = str(mode or "auto").strip().lower()
    if clean in SUPPORTED_LANGUAGES:
        return clean

    lang_file = omarchy_language_path()
    try:
        with open(lang_file, "r", encoding="utf-8") as handle:
            code = handle.read().strip().lower()
        if code:
            return "es" if code.startswith("es") else "en"
    except OSError:
        pass

    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = os.environ.get(var, "").strip().lower()
        if val and val not in ("c", "posix"):
            return "es" if val.startswith("es") else "en"
    return "en"


def translate_label(text: Optional[str], lang: str) -> str:
    """Translate a bundled Spanish label into ``lang`` (no-op for ``"es"``)."""
    if not text:
        return ""
    if lang != "en":
        return text
    return _ES_TO_EN.get(text, text)


def translate_catalog(catalog: Tuple[Dict[str, Any], ...], lang: str) -> List[Dict[str, Any]]:
    """Return a localized copy of ``ACTION_CATALOG`` for the given language."""
    if lang != "en":
        return [dict(item) for item in catalog]
    out: List[Dict[str, Any]] = []
    for item in catalog:
        entry = dict(item)
        entry["category"] = translate_label(str(entry.get("category", "")), lang)
        entry["label"] = translate_label(str(entry.get("label", "")), lang)
        out.append(entry)
    return out


def month_name(month_index_0: int, lang: str) -> str:
    """Short 3-letter month name (``0`` = Jan/Ene .. ``11`` = Dec/Dic)."""
    table = _MONTHS_EN if lang == "en" else _MONTHS_ES
    return table[month_index_0 % 12]


def ui_text(key: str, lang: str, **kwargs: Any) -> str:
    """Return a localized daemon/widget/OSD string."""
    pair = _UI_STRINGS.get(key)
    if pair is None:
        return key
    template = pair[0] if lang == "en" else pair[1]
    return template.format(**kwargs) if kwargs else template
