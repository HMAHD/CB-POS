"""Unified Corporate Navy PDF chrome kit for CB POS ReportLab documents (D64).

Provides canonical design tokens, atomic PDF writing, RGBA-flattened logo
loading, two-pass ``NumberedCanvas`` (``Page X of Y`` + branding + continuation
header), shared shop letterhead flowables, and KPI summary band flowables.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import Image, Table, TableStyle

from cbpos.infrastructure.pdf_fonts import make_shaped_paragraph, register_pdf_fonts

logger = logging.getLogger(__name__)


class PDFPalette:
    """Canonical Corporate Navy house-style palette (Style 2, D64)."""

    NAVY_DARK = "#001F3F"
    NAVY = "#0F2942"
    SLATE_DARK = "#0F172A"
    BODY_TEXT = "#1F2937"
    MUTED = "#4B5563"
    LIGHT_MUTED = "#64748B"
    BORDER = "#CBD5E1"
    ROW_RULE = "#E2E8F0"
    ZEBRA = "#F8FAFC"
    KPI_BG = "#F1F5F9"
    TOTALS_BG = "#E2E8F0"
    DANGER = "#B02A37"
    WHITE = "#FFFFFF"
    BRANDING = "Powered by CB POS — ceybyte.com"


def atomic_pdf_build(filepath: str | Path, build_fn: Callable[[str], None]) -> str:
    """Run ``build_fn(temp_path)`` and atomically move the finished PDF onto ``filepath``."""
    target_path = Path(filepath).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="cbpos_", suffix=".tmp.pdf", dir=str(target_path.parent))
    os.close(fd)
    try:
        build_fn(temp_path)
        os.replace(temp_path, str(target_path))
        return str(target_path)
    except Exception:
        if os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        raise


def load_flattened_logo(
    logo_path: str | None,
    max_w_pt: float = 36 * mm,
    max_h_pt: float = 14 * mm,
) -> Image | None:
    """Load shop logo flattened onto white RGB so RGBA transparency never turns black."""
    if not logo_path:
        return None
    p = Path(logo_path)
    if not p.is_file():
        return None
    try:
        with PILImage.open(p) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                rgba = raw.convert("RGBA")
                bg = PILImage.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            else:
                img = raw.convert("RGB")
            w_px, h_px = img.size
            if w_px <= 0 or h_px <= 0:
                return None
            scale = min(max_w_pt / w_px, max_h_pt / h_px)
            buf = BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            return Image(buf, width=w_px * scale, height=h_px * scale)
    except Exception as exc:
        logger.debug("Skipping unreadable PDF logo %s: %s", logo_path, exc)
        return None


class NumberedCanvas(pdf_canvas.Canvas):
    """Two-pass canvas adding Corporate Navy top bar, continuation header, branding, and Page X of Y."""

    def __init__(
        self,
        *args: Any,
        shop_name: str = "",
        report_title: str = "",
        filter_summary: str = "",
        margin_pt: float = 12 * mm,
        branding_text: str = PDFPalette.BRANDING,
        extra_footer_text: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, Any]] = []
        self._shop_name = shop_name
        self._report_title = report_title
        self._filter_summary = filter_summary
        self._margin_pt = margin_pt
        self._branding_text = branding_text
        self._extra_footer_text = extra_footer_text

    def showPage(self) -> None:
        """Buffer current page state until total page count is known."""
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        """Replay buffered pages with exact ``Page X of Y`` and house-style chrome."""
        register_pdf_fonts()
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_chrome(total_pages)
            super().showPage()
        super().save()

    def _draw_chrome(self, total_pages: int) -> None:
        self.saveState()
        pw, ph = getattr(self, "_pagesize", A4)
        margin = self._margin_pt
        page_num = self.getPageNumber()

        # Page 1: Corporate Navy 5pt top accent bar
        if page_num == 1:
            self.setFillColor(colors.HexColor(PDFPalette.NAVY_DARK))
            self.rect(0, ph - 5, pw, 5, stroke=0, fill=1)
        elif self._report_title:
            # Continuation pages: subtle compact running header
            self.setFillColor(colors.HexColor(PDFPalette.NAVY_DARK))
            self.rect(0, ph - 3, pw, 3, stroke=0, fill=1)
            hdr_style = ParagraphStyle(
                name="ContHdr",
                fontName="NotoSans-Bold",
                fontSize=7.5,
                leading=9,
                textColor=colors.HexColor(PDFPalette.MUTED),
                alignment=TA_LEFT,
            )
            label = f"{self._report_title}"
            if self._filter_summary:
                label = f"{label}  —  {self._filter_summary}"
            p = make_shaped_paragraph(label, hdr_style, width=pw - 2 * margin)
            _, _p_h = p.wrap(pw - 2 * margin, 14)
            p.drawOn(self, margin, ph - margin + 2)
            self.setStrokeColor(colors.HexColor(PDFPalette.ROW_RULE))
            self.setLineWidth(0.5)
            self.line(margin, ph - margin + 0.5, pw - margin, ph - margin + 0.5)

        # Footer hairline
        footer_y = 8 * mm
        self.setStrokeColor(colors.HexColor(PDFPalette.ROW_RULE))
        self.setLineWidth(0.5)
        self.line(margin, footer_y + 4 * mm, pw - margin, footer_y + 4 * mm)

        if self._extra_footer_text:
            self.setFont("NotoSans", 7)
            self.setFillColor(colors.HexColor(PDFPalette.MUTED))
            self.drawCentredString(pw / 2, footer_y + 5.5 * mm, self._extra_footer_text)

        self.setFont("NotoSans", 7.5)
        self.setFillColor(colors.HexColor(PDFPalette.LIGHT_MUTED))
        if self._shop_name:
            # Use shaped paragraph so Sinhala/Tamil shop names never garble on canvas
            shop_style = ParagraphStyle(
                name="FooterShop",
                fontName="NotoSans",
                fontSize=7.5,
                leading=9,
                textColor=colors.HexColor(PDFPalette.LIGHT_MUTED),
                alignment=TA_LEFT,
            )
            max_left = max((pw - 2 * margin) * 0.32, 40)
            sp = make_shaped_paragraph(self._shop_name, shop_style, width=max_left)
            sp.wrap(max_left, 12)
            sp.drawOn(self, margin, footer_y - 1.5)

        # Always draw CB POS branding in NotoSans so pypdf extracts exact ASCII strings
        self.setFont("NotoSans", 7.5)
        self.setFillColor(colors.HexColor(PDFPalette.LIGHT_MUTED))
        self.drawCentredString(pw / 2, footer_y, self._branding_text)

        self.setFont("NotoSans-Bold", 7.5)
        self.setFillColor(colors.HexColor(PDFPalette.MUTED))
        self.drawRightString(pw - margin, footer_y, f"Page {page_num} of {total_pages}")
        self.restoreState()


def build_letterhead_flowable(
    shop: Any,
    *,
    title: str,
    category_label: str = "",
    filter_summary: str = "",
    meta_line: str = "",
    width: float,
) -> Table:
    """Build the unified Corporate Navy letterhead: logo + shop identity | badge + title + filters."""
    register_pdf_fonts()
    navy = colors.HexColor(PDFPalette.NAVY)
    slate_dark = colors.HexColor(PDFPalette.SLATE_DARK)
    muted = colors.HexColor(PDFPalette.MUTED)
    light_muted = colors.HexColor(PDFPalette.LIGHT_MUTED)

    shop_name_st = ParagraphStyle(
        name="LHShop", fontName="NotoSans-Bold", fontSize=12.5, leading=15, textColor=slate_dark
    )
    shop_sub_st = ParagraphStyle(name="LHSub", fontName="NotoSans", fontSize=7.5, leading=10, textColor=muted)
    badge_st = ParagraphStyle(
        name="LHBadge",
        fontName="NotoSans-Bold",
        fontSize=7,
        leading=9,
        alignment=TA_RIGHT,
        textColor=navy,
    )
    title_st = ParagraphStyle(
        name="LHTitle",
        fontName="NotoSans-Bold",
        fontSize=14,
        leading=17,
        alignment=TA_RIGHT,
        textColor=slate_dark,
    )
    meta_st = ParagraphStyle(
        name="LHMeta",
        fontName="NotoSans",
        fontSize=7.5,
        leading=10,
        alignment=TA_RIGHT,
        textColor=light_muted,
    )

    left_w = width * 0.52
    right_w = width - left_w

    shop_lines = [make_shaped_paragraph(getattr(shop, "name", "") or "CB POS", shop_name_st, width=left_w)]
    contact_parts = [p for p in (getattr(shop, "address", ""), getattr(shop, "phone", "")) if p]
    if contact_parts:
        shop_lines.append(make_shaped_paragraph(" · ".join(contact_parts), shop_sub_st, width=left_w))
    tax_parts = []
    if getattr(shop, "tin", ""):
        tax_parts.append(f"TIN: {shop.tin}")
    if getattr(shop, "vat_no", ""):
        tax_parts.append(f"VAT Reg: {shop.vat_no}")
    if tax_parts:
        shop_lines.append(make_shaped_paragraph(" · ".join(tax_parts), shop_sub_st, width=left_w))

    logo_img = load_flattened_logo(getattr(shop, "logo_path", None), max_w_pt=30 * mm, max_h_pt=12 * mm)
    if logo_img is not None:
        logo_col_w = logo_img.drawWidth + 3 * mm
        text_tbl = Table([[line] for line in shop_lines], colWidths=[left_w - logo_col_w])
        text_tbl.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]
            )
        )
        left_cell: Any = Table([[logo_img, text_tbl]], colWidths=[logo_col_w, left_w - logo_col_w])
        left_cell.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
    else:
        left_cell = Table([[line] for line in shop_lines], colWidths=[left_w])
        left_cell.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]
            )
        )

    right_lines: list[Any] = []
    if category_label:
        right_lines.append(make_shaped_paragraph(category_label.upper(), badge_st, width=right_w))
    right_lines.append(make_shaped_paragraph(title, title_st, width=right_w))
    if filter_summary:
        right_lines.append(make_shaped_paragraph(filter_summary, meta_st, width=right_w))
    if meta_line:
        right_lines.append(make_shaped_paragraph(meta_line, meta_st, width=right_w))

    right_cell = Table([[line] for line in right_lines], colWidths=[right_w])
    right_cell.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ]
        )
    )

    outer = Table([[left_cell, right_cell]], colWidths=[left_w, right_w])
    outer.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LINEBELOW", (0, 0), (-1, 0), 1.5, navy),
            ]
        )
    )
    return outer


def build_kpi_band_flowable(summary_cards: Sequence[dict[str, Any]], width: float) -> Table | None:
    """Build the Corporate Navy unified KPI band (``#F1F5F9`` with ``#CBD5E1`` dividers)."""
    if not summary_cards:
        return None
    register_pdf_fonts()
    cards = list(summary_cards)[:6]
    col_w = width / len(cards)
    lbl_st = ParagraphStyle(
        name="KPILbl",
        fontName="NotoSans-Bold",
        fontSize=6.8,
        leading=9,
        textColor=colors.HexColor(PDFPalette.MUTED),
    )
    val_st = ParagraphStyle(
        name="KPIVal",
        fontName="NotoSans-Bold",
        fontSize=11,
        leading=14,
        textColor=colors.HexColor(PDFPalette.SLATE_DARK),
    )

    cells = []
    for card in cards:
        title_txt = str(card.get("title") or "").upper()
        value_txt = str(card.get("value") or "")
        inner = Table(
            [
                [make_shaped_paragraph(title_txt, lbl_st, width=col_w - 12)],
                [make_shaped_paragraph(value_txt, val_st, width=col_w - 12)],
            ],
            colWidths=[col_w - 12],
        )
        inner.setStyle(
            TableStyle(
                [
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]
            )
        )
        cells.append(inner)

    band = Table([cells], colWidths=[col_w] * len(cells))
    band.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(PDFPalette.KPI_BG)),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor(PDFPalette.BORDER)),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor(PDFPalette.BORDER)),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return band
