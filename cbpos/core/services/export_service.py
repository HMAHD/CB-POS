"""Export service for Excel (.xlsx), UTF-8 BOM CSV (.csv), and PDF files (D64)."""

from __future__ import annotations

import logging
import os
import re
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd
import xlsxwriter
from xlsxwriter.utility import xl_col_to_name

from cbpos.core.reports.base_report import DATE, INT, MONEY, PERCENT, QTY, TEXT
from cbpos.core.reports.export_context import ReportExportContext, is_numeric_scalar
from cbpos.core.services.report_pdf_builder import ReportPDFBuilder
from cbpos.core.utils.paths import ensure_writable_target
from cbpos.core.utils.spreadsheet_safety import XLSX_WRITER_OPTIONS, csv_safe
from cbpos.i18n import _t
from cbpos.infrastructure.pdf_chrome import PDFPalette

logger = logging.getLogger(__name__)

_RE_SHEET_INVALID = re.compile(r"[\\/?*\[\]:]+")


def _is_money_or_decimal_series(series: pd.Series) -> bool:
    """Return True if *series* contains floats or Decimal values."""
    if pd.api.types.is_float_dtype(series):
        return True
    if series.dtype == object:
        non_null = series.dropna()
        if not non_null.empty and all(isinstance(v, Decimal) for v in non_null.head(20)):
            return True
    return False


def _sanitize_sheet_name(title: str) -> str:
    cleaned = _RE_SHEET_INVALID.sub(" ", (title or "Report")).strip()
    return (cleaned[:31].strip()) or "Report"


def _indic_weighted_len(text: str) -> float:
    """Weight Sinhala/Tamil glyphs 1.3x wider than ASCII for Excel auto-fit."""
    width = 0.0
    for ch in text:
        cp = ord(ch)
        if 0x0B80 <= cp <= 0x0DFF:
            width += 1.3
        else:
            width += 1.0
    return width


def _parse_percent_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val / Decimal("100") if abs(val) > Decimal("1") else val
    s = str(val).strip()
    if s.endswith("%"):
        try:
            return Decimal(s[:-1].strip()) / Decimal("100")
        except InvalidOperation:
            return None
    return None


def _atomic_write(target: Path, write_fn: Any) -> None:
    fd, tmp = tempfile.mkstemp(prefix="cbpos_exp_", suffix=target.suffix or ".tmp", dir=str(target.parent))
    os.close(fd)
    try:
        write_fn(tmp)
        os.replace(tmp, str(target))
    except Exception:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


_QTY_COLUMNS = {"stock", "opening stock", "reorder point", "preferred qty", "purchase factor", "qty", "quantity"}
_MONEY_COLUMNS = {"price", "cost", "total", "vat", "sscl", "credit limit", "current debt", "amount", "discount"}


class ExportService:
    """Service to handle data export to various formats."""

    @staticmethod
    def _validate_export_path(filepath: str) -> Path:
        """Validate export path to ensure parent folder exists and is writable (#881)."""
        return ensure_writable_target(filepath)

    def export_to_excel(
        self,
        df: pd.DataFrame,
        filepath: str,
        title: str = "Report",
        *,
        context: ReportExportContext | None = None,
    ) -> None:
        """Export DataFrame to Excel atomically with formula safety (#898, #1095, D64).

        When ``context`` is ``None``, writes the flat ``Sheet1`` layout preserved
        for ``DataExportDialog`` and round-trip CSV/Excel imports. When ``context``
        is supplied, writes the styled Corporate Navy accountant workbook with
        shop letterhead, KPI band, frozen AutoFilter headers, true numeric types,
        ``=SUBTOTAL(9,...)`` totals, and A4 fit-to-1-page-wide print setup.
        """
        validated = self._validate_export_path(filepath)
        if context is not None:
            _atomic_write(validated, lambda tmp: self._write_styled_report_excel(context, tmp))
            return

        def _write_plain(tmp_path: str) -> None:
            writer = pd.ExcelWriter(tmp_path, engine="xlsxwriter", engine_kwargs={"options": XLSX_WRITER_OPTIONS})
            try:
                df.to_excel(writer, sheet_name="Sheet1", index=False)

                workbook = writer.book
                worksheet = writer.sheets["Sheet1"]

                header_format = workbook.add_format(
                    {
                        "bold": True,
                        "text_wrap": True,
                        "valign": "top",
                        "fg_color": PDFPalette.NAVY,
                        "font_color": PDFPalette.WHITE,
                        "border": 1,
                    }
                )
                currency_format = workbook.add_format({"num_format": "#,##0.00"})
                qty_format = workbook.add_format({"num_format": "#,##0.000"})
                text_format = workbook.add_format({"num_format": "@"})

                for col_num, value in enumerate(df.columns.values):
                    worksheet.write(0, col_num, value, header_format)

                for i, col in enumerate(df.columns):
                    data_max = int(df[col].astype(str).map(len).max()) if len(df) > 0 else 0
                    max_len = max(data_max, len(str(col))) + 2
                    col_lower = str(col).strip().lower()
                    if col_lower in ("barcode", "sku", "code"):
                        worksheet.set_column(i, i, max(max_len, 18), text_format)
                    elif col_lower in _QTY_COLUMNS:
                        worksheet.set_column(i, i, max_len, qty_format)
                    elif col_lower in _MONEY_COLUMNS or _is_money_or_decimal_series(df[col]):
                        worksheet.set_column(i, i, max_len, currency_format)
                    else:
                        worksheet.set_column(i, i, max_len)

                footer_row = len(df) + 2
                branding_format = workbook.add_format({"italic": True, "font_color": "#999999", "font_size": 8})
                worksheet.write(footer_row, 0, PDFPalette.BRANDING, branding_format)
            finally:
                writer.close()

        _atomic_write(validated, _write_plain)

    def _write_styled_report_excel(self, ctx: ReportExportContext, tmp_path: str) -> None:
        wb = xlsxwriter.Workbook(tmp_path, dict(XLSX_WRITER_OPTIONS))
        try:
            sheet_name = _sanitize_sheet_name(ctx.title)
            ws = wb.add_worksheet(sheet_name)
            num_cols = max(len(ctx.columns), 1)
            last_col = num_cols - 1

            # Corporate Navy formats
            fmt_shop = wb.add_format({"bold": True, "font_size": 13, "font_color": PDFPalette.NAVY_DARK})
            fmt_title = wb.add_format({"bold": True, "font_size": 11, "font_color": PDFPalette.SLATE_DARK})
            fmt_meta = wb.add_format({"font_size": 9, "font_color": PDFPalette.MUTED})
            fmt_kpi_lbl = wb.add_format(
                {
                    "bold": True,
                    "font_size": 8,
                    "font_color": PDFPalette.MUTED,
                    "bg_color": PDFPalette.KPI_BG,
                    "top": 1,
                    "left": 1,
                    "right": 1,
                    "border_color": PDFPalette.BORDER,
                }
            )
            fmt_kpi_val = wb.add_format(
                {
                    "bold": True,
                    "font_size": 11,
                    "font_color": PDFPalette.SLATE_DARK,
                    "bg_color": PDFPalette.KPI_BG,
                    "bottom": 1,
                    "left": 1,
                    "right": 1,
                    "border_color": PDFPalette.BORDER,
                }
            )
            fmt_hdr_left = wb.add_format(
                {
                    "bold": True,
                    "text_wrap": True,
                    "valign": "vcenter",
                    "align": "left",
                    "fg_color": PDFPalette.NAVY,
                    "font_color": PDFPalette.WHITE,
                    "top": 2,
                    "bottom": 2,
                    "top_color": PDFPalette.NAVY_DARK,
                    "bottom_color": PDFPalette.NAVY_DARK,
                }
            )
            fmt_hdr_right = wb.add_format(
                {
                    "bold": True,
                    "text_wrap": True,
                    "valign": "vcenter",
                    "align": "right",
                    "fg_color": PDFPalette.NAVY,
                    "font_color": PDFPalette.WHITE,
                    "top": 2,
                    "bottom": 2,
                    "top_color": PDFPalette.NAVY_DARK,
                    "bottom_color": PDFPalette.NAVY_DARK,
                }
            )

            def _row_formats(bg: str | None, *, bold: bool = False, total_rule: bool = False) -> dict[str, Any]:
                base: dict[str, Any] = {"valign": "vcenter", "font_size": 10}
                if bg:
                    base["bg_color"] = bg
                if bold:
                    base["bold"] = True
                if total_rule:
                    base["top"] = 2
                    base["bottom"] = 6  # double accounting underline
                    base["top_color"] = PDFPalette.NAVY
                    base["bottom_color"] = PDFPalette.NAVY
                else:
                    base["bottom"] = 1
                    base["bottom_color"] = PDFPalette.ROW_RULE
                return {
                    MONEY: wb.add_format({**base, "num_format": "#,##0.00", "align": "right"}),
                    QTY: wb.add_format({**base, "num_format": "#,##0.000", "align": "right"}),
                    INT: wb.add_format({**base, "num_format": "#,##0", "align": "right"}),
                    PERCENT: wb.add_format({**base, "num_format": "0.00%", "align": "right"}),
                    DATE: wb.add_format({**base, "align": "left"}),
                    TEXT: wb.add_format({**base, "num_format": "@", "align": "left", "text_wrap": True}),
                }

            fmts_even = _row_formats(None)
            fmts_odd = _row_formats(PDFPalette.ZEBRA)
            fmts_total = _row_formats(PDFPalette.TOTALS_BG, bold=True, total_rule=True)
            fmt_branding = wb.add_format({"italic": True, "font_size": 8, "font_color": PDFPalette.LIGHT_MUTED})

            # Rows 0-2: Letterhead & Metadata
            shop_parts = [ctx.shop.name]
            if ctx.shop.address:
                shop_parts.append(ctx.shop.address)
            if ctx.shop.tin:
                shop_parts.append(f"TIN: {ctx.shop.tin}")
            if ctx.shop.vat_no:
                shop_parts.append(f"VAT: {ctx.shop.vat_no}")
            shop_line = " — ".join(shop_parts)
            if last_col > 0:
                ws.merge_range(0, 0, 0, last_col, shop_line, fmt_shop)
                ws.merge_range(1, 0, 1, last_col, ctx.title, fmt_title)
            else:
                ws.write_string(0, 0, shop_line, fmt_shop)
                ws.write_string(1, 0, ctx.title, fmt_title)

            meta_parts = []
            if ctx.filter_summary:
                meta_parts.append(ctx.filter_summary)
            meta_parts.append(_t("reports.generated_on", date=ctx.generated_at.strftime("%Y-%m-%d %H:%M")))
            if ctx.generated_by:
                meta_parts.append(ctx.generated_by)
            meta_line = " · ".join(meta_parts)
            if last_col > 0:
                ws.merge_range(2, 0, 2, last_col, meta_line, fmt_meta)
            else:
                ws.write_string(2, 0, meta_line, fmt_meta)

            cur_row = 3
            # Optional KPI band
            if ctx.summary_cards:
                cards = list(ctx.summary_cards)[:num_cols]
                for c_idx, card in enumerate(cards):
                    ws.write_string(cur_row, c_idx, str(card.get("title") or "").upper(), fmt_kpi_lbl)
                    ws.write_string(cur_row + 1, c_idx, str(card.get("value") or ""), fmt_kpi_val)
                cur_row += 3  # blank spacer row after KPI band
            else:
                cur_row += 1

            header_row = cur_row
            ws.set_row(header_row, 24)
            col_widths: list[float] = [max(_indic_weighted_len(spec.header_label) + 4, 10.0) for spec in ctx.columns]
            for c_idx, spec in enumerate(ctx.columns):
                hdr_fmt = fmt_hdr_right if spec.align == "right" else fmt_hdr_left
                ws.write_string(header_row, c_idx, spec.header_label, hdr_fmt)

            first_data_row = header_row + 1
            total_col = ctx.render_hints.get("total_row_column")
            total_vals = set(ctx.render_hints.get("total_row_values") or [])
            records = ctx.df.to_dict(orient="records")

            for offset, row_dict in enumerate(records):
                r_idx = first_data_row + offset
                is_builtin = bool(total_col and total_vals and row_dict.get(total_col) in total_vals)
                row_fmts = fmts_total if is_builtin else (fmts_odd if offset % 2 == 1 else fmts_even)
                for c_idx, spec in enumerate(ctx.columns):
                    raw = row_dict.get(spec.raw_name)
                    cell_fmt = row_fmts.get(spec.col_type, row_fmts[TEXT])
                    if raw is None or (not isinstance(raw, (list, dict)) and pd.isna(raw)):
                        ws.write_blank(r_idx, c_idx, None, cell_fmt)
                    elif spec.col_type == PERCENT:
                        pct = _parse_percent_decimal(raw)
                        if pct is not None:
                            ws.write_number(r_idx, c_idx, pct, cell_fmt)
                        else:
                            ws.write_string(r_idx, c_idx, str(raw), cell_fmt)
                    elif spec.col_type in (MONEY, QTY, INT) and is_numeric_scalar(raw):
                        ws.write_number(r_idx, c_idx, raw, cell_fmt)
                    else:
                        txt = str(raw)
                        ws.write_string(r_idx, c_idx, txt, cell_fmt)
                        col_widths[c_idx] = max(col_widths[c_idx], _indic_weighted_len(txt) + 2)
                    if is_numeric_scalar(raw):
                        col_widths[c_idx] = max(col_widths[c_idx], len(f"{raw:,.2f}") + 3)

            last_data_row = first_data_row + max(len(records) - 1, 0)
            footer_row = last_data_row + 2

            # Dynamic =SUBTOTAL(9,...) Totals Row (respects AutoFilter & avoids double counting)
            if not ctx.has_builtin_totals and len(records) > 1 and ctx.additive_columns:
                tot_row = last_data_row + 1
                additive_set = set(ctx.additive_columns)
                label_col_idx = next((i for i, s in enumerate(ctx.columns) if s.raw_name not in additive_set), None)
                tot_label = _t("report_viewer.totals_label")
                for c_idx, spec in enumerate(ctx.columns):
                    cell_fmt = fmts_total.get(spec.col_type, fmts_total[TEXT])
                    if spec.raw_name in additive_set:
                        col_letter = xl_col_to_name(c_idx)
                        formula = f"=SUBTOTAL(9,{col_letter}{first_data_row + 1}:{col_letter}{last_data_row + 1})"
                        ws.write_formula(tot_row, c_idx, formula, cell_fmt)
                    elif label_col_idx is not None and c_idx == label_col_idx:
                        ws.write_string(tot_row, c_idx, tot_label, cell_fmt)
                    else:
                        ws.write_blank(tot_row, c_idx, None, cell_fmt)
                footer_row = tot_row + 2

            for c_idx, w in enumerate(col_widths):
                ws.set_column(c_idx, c_idx, min(max(w, 10.0), 48.0))

            # Freeze header row + AutoFilter on data rows only (excludes Totals row)
            ws.freeze_panes(first_data_row, 0)
            if records:
                ws.autofilter(header_row, 0, last_data_row, last_col)

            ws.write_string(footer_row, 0, PDFPalette.BRANDING, fmt_branding)

            # Print setup (A4, auto-landscape > 5 cols, fit 1 page wide, repeat headers)
            ws.set_paper(9)  # A4
            if len(ctx.columns) > 5:
                ws.set_landscape()
            else:
                ws.set_portrait()
            ws.fit_to_pages(1, 0)
            ws.repeat_rows(header_row)
            ws.set_footer(f"&C{PDFPalette.BRANDING}&RPage &P of &N")
        finally:
            wb.close()

    def export_to_csv(self, df: pd.DataFrame, filepath: str) -> None:
        """Export DataFrame to UTF-8 BOM CSV atomically with formula injection safety (#898, #1095)."""
        validated = self._validate_export_path(filepath)
        safe_df = df.map(csv_safe)
        safe_df.columns = [csv_safe(col) for col in df.columns]
        _atomic_write(validated, lambda tmp: safe_df.to_csv(tmp, index=False, encoding="utf-8-sig"))

    def export_to_pdf(
        self,
        df: pd.DataFrame,
        filepath: str,
        title: str = "Report",
        *,
        context: ReportExportContext | None = None,
    ) -> None:
        """Export DataFrame to a shaped Corporate Navy PDF report using ReportPDFBuilder (#806, D64)."""
        validated = self._validate_export_path(filepath)
        ReportPDFBuilder.build(df, str(validated), title=title, context=context)
