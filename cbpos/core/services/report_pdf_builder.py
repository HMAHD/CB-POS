"""Trilingual Corporate Navy report PDF builder using ReportLab Platypus and shaped Noto fonts (#806, D64).

Generates executive, accountant-ready, paginated report PDFs with:
- Unified Corporate Navy house style via ``cbpos.infrastructure.pdf_chrome``.
- Shop letterhead (logo flattened for RGBA safety, name, address, phone, TIN/VAT).
- Optional KPI summary band and pinned/built-in totals rows.
- Sinhala, Tamil, English and mixed-script shaping via ``uharfbuzz``.
- Repeated `#0F2942` header rows with crisp white text across page breaks.
- Exact ``Page X of Y`` pagination and CB POS branding footer.
- Atomic file writing (leaves no partial or corrupted files on error).
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Spacer, Table, TableStyle

from cbpos.core.reports.base_report import DATE, INT, MONEY, PERCENT, QTY
from cbpos.core.reports.export_context import (
    ColumnSpec,
    ReportExportContext,
    ShopProfile,
    format_export_cell,
    resolve_column_specs,
)
from cbpos.i18n import _t
from cbpos.infrastructure.pdf_chrome import (
    NumberedCanvas,
    PDFPalette,
    atomic_pdf_build,
    build_kpi_band_flowable,
    build_letterhead_flowable,
)
from cbpos.infrastructure.pdf_fonts import create_cell_paragraph, register_pdf_fonts

logger = logging.getLogger(__name__)


def _is_negative_numeric(val: Any, col_type: str) -> bool:
    if col_type not in (MONEY, QTY, INT) or isinstance(val, bool) or val is None:
        return False
    try:
        if pd.isna(val):
            return False
        return Decimal(str(val)) < 0
    except (InvalidOperation, ValueError, TypeError):
        return False


def _table_font_size(num_cols: int) -> float:
    if num_cols <= 6:
        return 8.0
    if num_cols <= 8:
        return 7.5
    if num_cols <= 11:
        return 7.0
    return 6.5


def _calculate_column_widths(
    df: pd.DataFrame,
    columns: tuple[ColumnSpec, ...],
    printable_width: float,
    font_size: float,
) -> list[float]:
    """Allocate column widths with hard floors for non-wrappable numeric/date types."""
    num_cols = len(columns)
    if num_cols == 0:
        return []

    sample_df = df.head(200) if len(df) > 200 else df
    char_pt = font_size * 0.56
    floors: list[float] = []
    weights: list[float] = []

    for spec in columns:
        hdr_w = max(len(spec.header_label) * char_pt + 10, 34.0)
        if spec.raw_name in sample_df.columns and not sample_df.empty:
            max_val_len = int(
                sample_df[spec.raw_name].map(lambda v, t=spec.col_type: len(format_export_cell(v, t))).quantile(0.95)
            )
        else:
            max_val_len = 4
        est_val_w = max_val_len * char_pt + 10

        if spec.col_type == DATE:
            floors.append(max(min(max(hdr_w, est_val_w), 92.0), 54.0))
            weights.append(0.3)
        elif spec.col_type in (MONEY, QTY):
            floors.append(max(min(max(hdr_w, est_val_w), 96.0), 52.0))
            weights.append(0.5)
        elif spec.col_type in (INT, PERCENT):
            floors.append(max(min(max(hdr_w, est_val_w), 68.0), 38.0))
            weights.append(0.3)
        else:
            floors.append(max(min(hdr_w, 80.0), 44.0))
            weights.append(max(float(max_val_len), float(len(spec.header_label)), 10.0))

    floor_sum = sum(floors)
    if floor_sum >= printable_width:
        scale = printable_width / floor_sum if floor_sum > 0 else 1.0
        return [w * scale for w in floors]

    slack = printable_width - floor_sum
    total_w = sum(weights) or float(num_cols)
    widths = [floor + slack * (wt / total_w) for floor, wt in zip(floors, weights, strict=True)]
    drift = printable_width - sum(widths)
    if widths:
        best_idx = max(range(num_cols), key=lambda i: weights[i])
        widths[best_idx] += drift
    return widths


class ReportPDFBuilder:
    """Builds trilingual Corporate Navy report PDFs from pandas DataFrames."""

    @classmethod
    def build(
        cls,
        df: pd.DataFrame,
        filepath: str,
        title: str = "Report",
        filter_summary: str | None = None,
        *,
        context: ReportExportContext | None = None,
    ) -> str:
        """Export DataFrame to a Corporate Navy, shaped PDF file atomically.

        Keeps the legacy 4-arg signature backward-compatible while honoring rich
        ``ReportExportContext`` (letterhead, logo, KPI band, translated headers,
        render hints, and pinned/built-in totals) when supplied.
        """
        register_pdf_fonts()
        active_df = context.df if context is not None else df
        active_title = context.title if context is not None else title
        active_filter = context.filter_summary if context is not None else (filter_summary or "")
        render_hints = context.render_hints if context is not None else {}
        shop = context.shop if context is not None else ShopProfile.from_config()
        cat_label = context.category_label if context is not None else ""
        gen_dt = context.generated_at if context is not None else datetime.now()
        gen_by = context.generated_by if context is not None else ""
        summary_cards = context.summary_cards if context is not None else ()
        totals_df = context.totals_df if context is not None else None
        columns = context.columns if context is not None else resolve_column_specs(active_df, render_hints)

        num_cols = len(columns)
        is_landscape = num_cols > 5
        pagesize = landscape(A4) if is_landscape else A4
        margin = 12 * mm
        top_margin = 14 * mm
        bottom_margin = 16 * mm
        printable_width = pagesize[0] - (2 * margin)

        navy_color = colors.HexColor(PDFPalette.NAVY)
        border_color = colors.HexColor(PDFPalette.BORDER)
        row_rule = colors.HexColor(PDFPalette.ROW_RULE)
        zebra_color = colors.HexColor(PDFPalette.ZEBRA)
        totals_bg = colors.HexColor(PDFPalette.TOTALS_BG)
        body_color = colors.HexColor(PDFPalette.BODY_TEXT)
        danger_color = colors.HexColor(PDFPalette.DANGER)
        slate_dark = colors.HexColor(PDFPalette.SLATE_DARK)

        def _build(temp_path: str) -> None:
            doc = SimpleDocTemplate(
                temp_path,
                pagesize=pagesize,
                leftMargin=margin,
                rightMargin=margin,
                topMargin=top_margin,
                bottomMargin=bottom_margin,
                title=active_title,
                author=shop.name or "CB POS",
                creator="CB POS",
            )

            story: list[Any] = []
            now_str = gen_dt.strftime("%Y-%m-%d %H:%M")
            gen_label = _t("reports.generated_on", date=now_str)
            meta_line = f"{gen_label} · {gen_by}" if gen_by else gen_label

            story.append(
                build_letterhead_flowable(
                    shop,
                    title=active_title,
                    category_label=cat_label,
                    filter_summary=active_filter,
                    meta_line=meta_line,
                    width=printable_width,
                )
            )
            story.append(Spacer(1, 4 * mm))

            kpi_band = build_kpi_band_flowable(summary_cards, printable_width)
            if kpi_band is not None:
                story.append(kpi_band)
                story.append(Spacer(1, 4 * mm))

            if num_cols == 0:
                empty_msg = _t("common.no_records_found")
                empty_tbl = Table(
                    [[create_cell_paragraph(empty_msg, align="center", font_size=8.5)]], colWidths=[printable_width]
                )
                empty_tbl.setStyle(
                    TableStyle([("BOX", (0, 0), (-1, -1), 0.5, border_color), ("PADDING", (0, 0), (-1, -1), 10)])
                )
                story.append(empty_tbl)
            else:
                font_size = _table_font_size(num_cols)
                col_widths = _calculate_column_widths(active_df, columns, printable_width, font_size)

                header_row = [
                    create_cell_paragraph(
                        spec.header_label,
                        bold=True,
                        align=spec.align,
                        font_size=font_size,
                        text_color=colors.white,
                    )
                    for spec in columns
                ]
                table_data: list[list[Any]] = [header_row]
                table_styles: list[tuple[Any, ...]] = [
                    ("BACKGROUND", (0, 0), (-1, 0), navy_color),
                    ("LINEABOVE", (0, 0), (-1, 0), 1.0, colors.HexColor(PDFPalette.NAVY_DARK)),
                    ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor(PDFPalette.NAVY_DARK)),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, 0), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
                    ("TOPPADDING", (0, 1), (-1, -1), 3.5),
                    ("BOTTOMPADDING", (0, 1), (-1, -1), 3.5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ]

                total_col = render_hints.get("total_row_column")
                total_vals = set(render_hints.get("total_row_values") or [])
                color_col = render_hints.get("color_column")
                color_map = render_hints.get("color_map") or {}

                if active_df.empty:
                    empty_msg = _t("common.no_records_found")
                    empty_row: list[Any] = [
                        create_cell_paragraph(empty_msg, align="center", font_size=font_size, text_color=body_color)
                    ] + [""] * (num_cols - 1)
                    table_data.append(empty_row)
                    table_styles.append(("SPAN", (0, 1), (-1, 1)))
                    table_styles.append(("LINEBELOW", (0, 1), (-1, 1), 0.5, border_color))
                else:
                    raw_col_list = [spec.raw_name for spec in columns]
                    for r_idx, row_dict in enumerate(active_df.to_dict(orient="records"), start=1):
                        is_builtin_total = bool(total_col and total_vals and row_dict.get(total_col) in total_vals)
                        row_cells: list[Any] = []
                        tag_val = row_dict.get(color_col) if color_col else None
                        mapped_tone = color_map.get(tag_val) if tag_val is not None else None
                        for spec in columns:
                            raw_val = row_dict.get(spec.raw_name)
                            formatted = format_export_cell(raw_val, spec.col_type)
                            cell_color = slate_dark if is_builtin_total else body_color
                            if _is_negative_numeric(raw_val, spec.col_type) or (
                                spec.raw_name == color_col and mapped_tone == "danger"
                            ):
                                cell_color = danger_color
                            row_cells.append(
                                create_cell_paragraph(
                                    formatted,
                                    bold=is_builtin_total,
                                    align=spec.align,
                                    font_size=font_size,
                                    text_color=cell_color,
                                )
                            )
                        table_data.append(row_cells)

                        if is_builtin_total:
                            table_styles.append(("BACKGROUND", (0, r_idx), (-1, r_idx), totals_bg))
                            table_styles.append(("LINEABOVE", (0, r_idx), (-1, r_idx), 1.25, navy_color))
                            table_styles.append(("LINEBELOW", (0, r_idx), (-1, r_idx), 1.75, navy_color))
                        else:
                            # White-first zebra striping
                            if r_idx % 2 == 0:
                                table_styles.append(("BACKGROUND", (0, r_idx), (-1, r_idx), zebra_color))
                            table_styles.append(("LINEBELOW", (0, r_idx), (-1, r_idx), 0.5, row_rule))

                    # Append pinned totals row if report doesn't have built-in totals
                    if totals_df is not None and not totals_df.empty and raw_col_list:
                        tot_dict = totals_df.iloc[0].to_dict()
                        tot_idx = len(table_data)
                        tot_cells = [
                            create_cell_paragraph(
                                format_export_cell(tot_dict.get(spec.raw_name), spec.col_type)
                                if tot_dict.get(spec.raw_name) != ""
                                else "",
                                bold=True,
                                align=spec.align,
                                font_size=font_size,
                                text_color=danger_color
                                if _is_negative_numeric(tot_dict.get(spec.raw_name), spec.col_type)
                                else slate_dark,
                            )
                            for spec in columns
                        ]
                        table_data.append(tot_cells)
                        table_styles.append(("BACKGROUND", (0, tot_idx), (-1, tot_idx), totals_bg))
                        table_styles.append(("LINEABOVE", (0, tot_idx), (-1, tot_idx), 1.5, navy_color))
                        table_styles.append(("LINEBELOW", (0, tot_idx), (-1, tot_idx), 2.0, navy_color))

                table_styles.append(("BOX", (0, 0), (-1, -1), 0.5, border_color))
                report_table = Table(table_data, colWidths=col_widths, repeatRows=1)
                report_table.setStyle(TableStyle(table_styles))
                story.append(report_table)

            def _canvas_maker(*args: Any, **kwargs: Any) -> NumberedCanvas:
                return NumberedCanvas(
                    *args,
                    shop_name=shop.name,
                    report_title=active_title,
                    filter_summary=active_filter,
                    margin_pt=margin,
                    branding_text=PDFPalette.BRANDING,
                    **kwargs,
                )

            doc.build(story, canvasmaker=_canvas_maker)

        return atomic_pdf_build(filepath, _build)
