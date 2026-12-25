"""PDF font management and shaping infrastructure (#806).

Registers bundled Noto Sans fonts (Latin, Sinhala, Tamil) into ReportLab,
configures font families for bold/italic resolution, and provides helpers
for script detection, XML escaping, and shaped Paragraph generation.
"""

import logging
import sys
import xml.sax.saxutils
from io import BytesIO
from pathlib import Path
from typing import Any

from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics, ttfonts
from reportlab.platypus import Flowable, Image, Paragraph

logger = logging.getLogger(__name__)

_FONTS_REGISTERED = False


def is_shaping_available() -> bool:
    """Return True if uharfbuzz is importable and ReportLab can shape."""
    try:
        import uharfbuzz  # noqa: F401

        return True
    except ImportError:
        return False


def _get_font_dir() -> Path:
    """Resolve font directory in local development or PyInstaller bundle."""
    if hasattr(sys, "_MEIPASS"):
        bundle_dir = Path(sys._MEIPASS) / "cbpos" / "assets" / "fonts"
        if bundle_dir.exists():
            return bundle_dir
    # Local development
    here = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    return here


def register_pdf_fonts() -> None:
    """Register Noto Sans (Latin, Sinhala, Tamil) and their font families in ReportLab.

    Idempotent: runs once per process.
    """
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return

    font_dir = _get_font_dir()
    if not font_dir.exists():
        logger.warning("Font directory %s does not exist; skipping font registration", font_dir)
        return

    font_defs = [
        # (Font name, relative path)
        ("NotoSans", "Noto_Sans/static/NotoSans-Regular.ttf"),
        ("NotoSans-Bold", "Noto_Sans/static/NotoSans-Bold.ttf"),
        ("NotoSansSinhala", "Noto_Sans_Sinhala/static/NotoSansSinhala-Regular.ttf"),
        ("NotoSansSinhala-Bold", "Noto_Sans_Sinhala/static/NotoSansSinhala-Bold.ttf"),
        ("NotoSansTamil", "Noto_Sans_Tamil/static/NotoSansTamil-Regular.ttf"),
        ("NotoSansTamil-Bold", "Noto_Sans_Tamil/static/NotoSansTamil-Bold.ttf"),
        ("Yaldevi", "Yaldevi/Yaldevi[wght].ttf"),
        ("Yaldevi-Bold", "Yaldevi/Yaldevi[wght].ttf"),
    ]

    for name, rel_path in font_defs:
        path = font_dir / rel_path
        if path.exists():
            try:
                # TTFont accepts shapable=True when ReportLab >= 4.0
                tt = ttfonts.TTFont(name, str(path))
                pdfmetrics.registerFont(tt)
            except Exception as e:
                logger.error("Failed to register font %s from %s: %s", name, path, e)
        else:
            logger.warning("Font file not found: %s", path)

    # Register font families so <b> tags and paragraph parsers map correctly
    families = [
        ("NotoSans", "NotoSans", "NotoSans-Bold"),
        ("NotoSansSinhala", "NotoSansSinhala", "NotoSansSinhala-Bold"),
        ("NotoSansTamil", "NotoSansTamil", "NotoSansTamil-Bold"),
        ("Yaldevi", "Yaldevi", "Yaldevi-Bold"),
    ]
    registered_names = set(pdfmetrics.getRegisteredFontNames())
    for family, normal, bold in families:
        if normal in registered_names:
            bold_name = bold if bold in registered_names else normal
            try:
                pdfmetrics.registerFontFamily(family, normal=normal, bold=bold_name)
            except Exception as e:
                logger.debug("Font family %s registration note: %s", family, e)

    _FONTS_REGISTERED = True


def font_for(text: str) -> str:
    """Return the registered font name appropriate for the scripts found in text.

    Checks Unicode blocks:
    - Sinhala: U+0D80 to U+0DFF
    - Tamil:   U+0B80 to U+0BFF
    - Default: NotoSans (bundled with standard Latin / numbers)
    """
    if not text:
        return "NotoSans"

    has_sinhala = False
    has_tamil = False

    for ch in text:
        cp = ord(ch)
        if 0x0D80 <= cp <= 0x0DFF:
            has_sinhala = True
            break
        if 0x0B80 <= cp <= 0x0BFF:
            has_tamil = True
            break

    if has_sinhala:
        try:
            from cbpos.core.services.receipt_font_service import ReceiptFontService

            if ReceiptFontService.current() == ReceiptFontService.PRESET_COMPACT:
                return "Yaldevi"
        except Exception:
            pass
        return "NotoSansSinhala"
    if has_tamil:
        return "NotoSansTamil"
    return "NotoSans"


def escape_text(val: Any) -> str:
    """Sanitize and XML-escape cell content for safe ReportLab Paragraph parsing."""
    if val is None:
        return "—"

    # Handle pandas / numpy NaN
    try:
        import pandas as pd

        if pd.isna(val):
            return "—"
    except Exception:
        pass

    text = str(val).strip()
    if not text:
        return ""

    return xml.sax.saxutils.escape(text)


def _char_font_name(ch: str, prev_font: str | None = None) -> str:
    cp = ord(ch)
    # Keep ZWJ (U+200D) and ZWNJ (U+200C) attached to the preceding script so
    # Sinhala conjuncts like ශ්‍රී stay unbroken in NotoSansSinhala.
    if cp in (0x200C, 0x200D) and prev_font is not None:
        return prev_font
    if 0x0D80 <= cp <= 0x0DFF:
        return "NotoSansSinhala"
    if 0x0B80 <= cp <= 0x0BFF:
        return "NotoSansTamil"
    return "NotoSans"


def split_script_runs(text: str) -> list[tuple[str, str]]:
    """Split text into contiguous ``(segment, font_name)`` runs for mixed SI/TA/Latin strings."""
    if not text:
        return [("", "NotoSans")]
    runs: list[tuple[str, str]] = []
    cur_font = _char_font_name(text[0])
    cur_buf: list[str] = [text[0]]
    # Merge single spaces between identical Indic script words so plain phrases stay unbroken.
    n = len(text)
    for idx in range(1, n):
        ch = text[idx]
        if ch == " " and cur_font in ("NotoSansSinhala", "NotoSansTamil") and idx + 1 < n:
            if _char_font_name(text[idx + 1], cur_font) == cur_font:
                cur_buf.append(ch)
                continue
        nxt_font = _char_font_name(ch, cur_font)
        if nxt_font == cur_font:
            cur_buf.append(ch)
        else:
            runs.append(("".join(cur_buf), cur_font))
            cur_font = nxt_font
            cur_buf = [ch]
    runs.append(("".join(cur_buf), cur_font))
    return runs


def _build_mixed_markup(text: str, *, base_font: str, bold: bool) -> str:
    """Return XML-escaped markup wrapping non-base script spans with inline ``<font>`` tags."""
    runs = split_script_runs(text)
    parts: list[str] = []
    for seg, f_name in runs:
        esc = xml.sax.saxutils.escape(seg).replace("\n", "<br/>")
        if f_name == base_font:
            parts.append(esc)
        else:
            target = f"{f_name}-Bold" if bold else f_name
            parts.append(f'<font name="{target}">{esc}</font>')
    return "".join(parts)


def create_cell_paragraph(
    val: Any,
    bold: bool = False,
    align: str = "left",
    font_size: int = 8,
    leading: int | None = None,
    text_color: Any = None,
) -> Paragraph:
    """Build a styled, shaped ReportLab Paragraph for a table cell.

    Always sets ``textColor`` explicitly on ``ParagraphStyle`` because ReportLab
    ignores ``TableStyle("TEXTCOLOR")`` inside ``Paragraph`` flowables.
    """
    register_pdf_fonts()
    raw_str = "" if val is None else str(val)
    if raw_str.strip() == "" and val is None:
        raw_str = "—"

    font_base = font_for(raw_str)
    font_name = f"{font_base}-Bold" if bold else font_base
    if val is None:
        markup = "—"
    else:
        markup = _build_mixed_markup(escape_text_raw(val), base_font=font_base, bold=bold)

    # Alignments
    align_code = TA_LEFT
    if align.lower() == "right":
        align_code = TA_RIGHT
    elif align.lower() == "center":
        align_code = TA_CENTER

    lead = leading if leading is not None else font_size + 2
    shaping_val = 1 if is_shaping_available() else 0

    style_kwargs: dict[str, Any] = {
        "name": f"Cell_{font_name}_{align}_{font_size}_{id(text_color)}",
        "fontName": font_name,
        "fontSize": font_size,
        "leading": lead,
        "alignment": align_code,
        "shaping": shaping_val,
    }
    if text_color is not None:
        style_kwargs["textColor"] = text_color

    style = ParagraphStyle(**style_kwargs)
    return Paragraph(markup, style)


def escape_text_raw(val: Any) -> str:
    """Normalize a cell value to a trimmed raw string before XML escaping."""
    if val is None:
        return "—"
    try:
        import pandas as pd

        if pd.isna(val):
            return "—"
    except Exception:
        pass
    return str(val).strip()


def make_shaped_paragraph(
    text: Any,
    style: ParagraphStyle,
    width: float | None = None,
) -> Flowable:
    """Build a styled, shaped ReportLab Flowable (Paragraph or fail-closed raster Image fallback).

    Converts newlines to '<br/>' and XML-escapes text for ReportLab Paragraph.
    If Sinhala or Tamil script is detected:
      - If `is_shaping_available()`: uses shapable NotoSansSinhala or NotoSansTamil
        with ParagraphStyle(..., parent=style, shaping=1).
      - If `not is_shaping_available()`: falls back to `render_text_png` and wraps in an Image.
    If Latin or numeric script:
      - Uses NotoSans (or NotoSans-Bold) with ParagraphStyle(..., parent=style, shaping=0).
    """
    val = "" if text is None else str(text)
    font_base = font_for(val)
    is_complex = font_base in ("NotoSansSinhala", "NotoSansTamil", "Yaldevi")

    # Fail-closed raster fallback only when uharfbuzz is unavailable for Indic scripts
    if is_complex and not is_shaping_available():
        from cbpos.infrastructure.hardware.text_raster import render_text_png

        align = {TA_CENTER: "center", TA_RIGHT: "right"}.get(style.alignment, "left")
        is_bold = bool(style.fontName and ("Bold" in style.fontName or style.fontName.endswith("Bold")))
        color_hex = "#000000"
        if hasattr(style, "textColor") and style.textColor:
            tc = style.textColor
            if hasattr(tc, "hexval"):
                color_hex = "#" + tc.hexval()[2:]
            elif isinstance(tc, str):
                color_hex = tc if tc.startswith("#") else f"#{tc}"
        png, w, h = render_text_png(
            val,
            style.fontSize,
            bold=is_bold,
            color=color_hex,
            max_width_pt=width,
            align=align,
        )
        img = Image(BytesIO(png), width=w, height=h)
        img.hAlign = align.upper()
        return img

    register_pdf_fonts()
    val_clean = val.replace("\r\n", "\n").replace("\r", "\n")
    is_bold = bool(style.fontName and ("Bold" in style.fontName or style.fontName.endswith("Bold")))
    font_name = f"{font_base}-Bold" if is_bold else font_base
    markup = _build_mixed_markup(val_clean, base_font=font_base, bold=is_bold)
    shaping_val = 1 if (is_complex and is_shaping_available()) else 0

    shaped_style = ParagraphStyle(
        f"{style.name}_{font_name}",
        parent=style,
        fontName=font_name,
        shaping=shaping_val,
    )
    return Paragraph(markup, shaped_style)
