"""ReportLab A4 PDF builder for Purchase Orders (#967)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, SimpleDocTemplate, Spacer, Table, TableStyle

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.core.utils.formatters import format_currency, format_quantity, quantity_decimals
from cbpos.core.utils.money import round_money
from cbpos.i18n import get_language, translate_in
from cbpos.infrastructure.pdf_fonts import make_shaped_paragraph

_NAVY = colors.HexColor("#003366")
_NAVY_DARK = colors.HexColor("#001F3F")
_GREY = colors.HexColor("#666666")
_SHADE = colors.HexColor("#F0F0F0")
_MARGIN = 15 * mm
_WIDTH = A4[0] - 2 * _MARGIN
_BRANDING = "Powered by CB POS — ceybyte.com"


def _styles() -> dict[str, ParagraphStyle]:
    base = ParagraphStyle("POBase", fontName="NotoSans", fontSize=9, leading=12)
    bold = ParagraphStyle("POBold", parent=base, fontName="NotoSans-Bold")
    return {
        "base": base,
        "bold": bold,
        "right": ParagraphStyle("PORight", parent=base, alignment=TA_RIGHT),
        "right_bold": ParagraphStyle("PORightBold", parent=bold, alignment=TA_RIGHT, fontSize=10.5, leading=14),
        "shop": ParagraphStyle("POShop", parent=bold, fontSize=15, leading=19),
        "title": ParagraphStyle(
            "POTitle",
            parent=bold,
            fontSize=18,
            leading=22,
            alignment=TA_RIGHT,
            textColor=_NAVY_DARK,
        ),
        "th": ParagraphStyle("POTh", parent=bold, textColor=colors.whitesmoke),
        "muted": ParagraphStyle("POMuted", parent=base, textColor=_GREY),
    }


def _text(text: Any, style: ParagraphStyle, width: float | None = None) -> Flowable:
    return make_shaped_paragraph(str(text or ""), style, width=width)


def _draw_branding(canvas: Any, _doc: Any) -> None:
    canvas.saveState()
    canvas.setFont("NotoSans", 8)
    canvas.setFillColor(_GREY)
    canvas.drawCentredString(A4[0] / 2, 10 * mm, _BRANDING)
    canvas.restoreState()


def _pairs(rows: list[tuple[str, str]], st: dict[str, ParagraphStyle], widths: tuple[float, float]) -> Table:
    table = Table(
        [[_text(label, st["muted"], widths[0] - 3 * mm), _text(value, st["bold"], widths[1])] for label, value in rows],
        colWidths=list(widths),
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    return table


def _status_label(status: str | None, lang: str) -> str:
    code = (status or "ORDERED").lower()
    return translate_in(lang, f"purchase.po_status_{code}", default=(status or "ORDERED"))


def build_purchase_order_pdf(order_id: int, output_path: str | Path, *, language: str | None = None) -> Path:
    """Render an A4 Purchase Order PDF to ``output_path``."""
    order = PurchaseOrderService.get_order(order_id)
    if order is None:
        raise ValueError(f"Purchase order {order_id} not found")

    lang = language or ConfigService.get("receipt_language") or get_language() or "en"
    t = lambda key, **kw: translate_in(lang, key, **kw)  # noqa: E731
    st = _styles()

    shop_lines: list[Flowable] = [_text(ConfigService.get("shop_name") or "CB POS", st["shop"], 100 * mm)]
    for line in (ConfigService.get("shop_address"), ConfigService.get("shop_phone")):
        if line:
            shop_lines.append(_text(line, st["base"], 100 * mm))

    doc_title = t("purchase.po_pdf_title", default="PURCHASE ORDER")
    meta_rows = [
        (t("purchase.po_header_number", default="PO #"), order.document_number or ""),
        (t("purchase.po_header_date", default="Date"), order.date.strftime("%Y-%m-%d %H:%M") if order.date else ""),
        (t("purchase.po_header_status", default="Status"), _status_label(order.status, lang)),
    ]
    meta_table = _pairs(meta_rows, st, (36 * mm, 44 * mm))
    meta_table.hAlign = "RIGHT"
    right_col: list[Flowable] = [_text(doc_title, st["title"], 80 * mm), Spacer(1, 3 * mm), meta_table]

    header = Table([[shop_lines, right_col]], colWidths=[100 * mm, 80 * mm])
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("LINEBELOW", (0, 0), (-1, 0), 1, _NAVY),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 4 * mm),
            ]
        )
    )

    sup_block: list[Flowable] = [_text(t("purchase.po_header_supplier", default="Supplier"), st["muted"], 110 * mm)]
    supplier = order.supplier
    if supplier is not None:
        sup_block.append(_text(supplier.company_name, st["bold"], 110 * mm))
        for detail in (supplier.contact_person, supplier.phone, supplier.contact_details):
            if detail:
                sup_block.append(_text(detail, st["base"], 110 * mm))
    supplier_table = Table([[sup_block]], colWidths=[110 * mm], hAlign="LEFT")
    supplier_table.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0)]))

    widths = [10 * mm, 86 * mm, 24 * mm, 30 * mm, 30 * mm]
    headers = [
        "#",
        t("purchase.detail_product", default="Product"),
        t("purchase.po_col_qty_ordered", default="Qty"),
        t("purchase.po_col_expected_cost", default="Expected Cost"),
        t("purchase.detail_line_total", default="Line Total"),
    ]
    rows: list[list[Any]] = [[_text(h, st["th"], w - 4 * mm) for h, w in zip(headers, widths, strict=True)]]

    grand_total = Decimal("0.00")
    for idx, item in enumerate(order.items or [], start=1):
        product = item.product
        desc = ProductService.display_name(product, lang) if product else f"#{item.product_id}"
        unit = getattr(product, "unit", None) if product else None
        places = quantity_decimals(unit) if unit is not None else 0
        qty_str = format_quantity(item.qty_ordered, places)
        exp_cost = Decimal(str(item.expected_cost if item.expected_cost is not None else "0.00"))
        line_total = round_money(Decimal(str(item.qty_ordered or 0)) * exp_cost)
        grand_total = round_money(grand_total + line_total)
        rows.append(
            [
                str(idx),
                _text(desc, st["base"], widths[1] - 4 * mm),
                qty_str,
                format_currency(exp_cost),
                format_currency(line_total),
            ]
        )

    items_table = Table(rows, colWidths=widths, repeatRows=1)
    items_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _NAVY),
                ("FONTNAME", (0, 1), (-1, -1), "NotoSans"),
                ("FONTSIZE", (0, 1), (-1, -1), 9),
                ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                ("ALIGN", (0, 1), (0, -1), "CENTER"),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FC")]),
            ]
        )
    )

    totals_table = Table(
        [
            [
                _text(t("purchase.po_header_total", default="Total"), st["right_bold"], 124 * mm),
                _text(format_currency(grand_total), st["right_bold"]),
            ]
        ],
        colWidths=[130 * mm, 50 * mm],
    )
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                ("LINEABOVE", (1, 0), (1, 0), 1, colors.black),
                ("BACKGROUND", (1, 0), (1, 0), _SHADE),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )

    elements: list[Flowable] = [
        header,
        Spacer(1, 6 * mm),
        supplier_table,
        Spacer(1, 6 * mm),
        items_table,
        Spacer(1, 4 * mm),
        totals_table,
    ]
    if order.notes:
        elements.extend(
            [
                Spacer(1, 5 * mm),
                _text(t("purchase.po_notes_label", default="Notes:"), st["bold"], _WIDTH),
                _text(order.notes, st["base"], _WIDTH),
            ]
        )
    if order.cancel_reason:
        elements.extend(
            [
                Spacer(1, 4 * mm),
                _text(t("purchase.po_cancel_reason_label", default="Cancel Reason:"), st["bold"], _WIDTH),
                _text(order.cancel_reason, st["base"], _WIDTH),
            ]
        )

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(dest),
        pagesize=A4,
        leftMargin=_MARGIN,
        rightMargin=_MARGIN,
        topMargin=_MARGIN,
        bottomMargin=20 * mm,
        title=f"{doc_title} {order.document_number or ''}".strip(),
        author=ConfigService.get("shop_name") or "",
        creator="CB POS (ceybyte.com)",
    )
    doc.build(elements, onFirstPage=_draw_branding, onLaterPages=_draw_branding)
    return dest
