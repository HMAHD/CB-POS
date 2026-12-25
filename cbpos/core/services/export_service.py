"""Export service for Excel (.xlsx), UTF-8 BOM CSV (.csv), and PDF files."""

import logging
from decimal import Decimal
from pathlib import Path

import pandas as pd

from cbpos.core.services.report_pdf_builder import ReportPDFBuilder
from cbpos.core.utils.paths import ensure_writable_target
from cbpos.core.utils.spreadsheet_safety import XLSX_WRITER_OPTIONS, csv_safe

logger = logging.getLogger(__name__)


def _is_money_or_decimal_series(series: pd.Series) -> bool:
    """Return True if *series* contains floats or Decimal values."""
    if pd.api.types.is_float_dtype(series):
        return True
    if series.dtype == object:
        non_null = series.dropna()
        if not non_null.empty and all(isinstance(v, Decimal) for v in non_null.head(20)):
            return True
    return False


_QTY_COLUMNS = {"stock", "opening stock", "reorder point", "preferred qty", "purchase factor", "qty", "quantity"}
_MONEY_COLUMNS = {"price", "cost", "total", "vat", "sscl", "credit limit", "current debt", "amount", "discount"}


class ExportService:
    """Service to handle data export to various formats."""

    @staticmethod
    def _validate_export_path(filepath: str) -> Path:
        """Validate export path to ensure parent folder exists and is writable (#881)."""
        return ensure_writable_target(filepath)

    def export_to_excel(self, df: pd.DataFrame, filepath: str, title: str = "Report"):
        """Export DataFrame to Excel with styling, empty-safe widths, and formula safety (#898, #1095)."""
        validated = self._validate_export_path(filepath)
        writer = pd.ExcelWriter(validated, engine="xlsxwriter", engine_kwargs={"options": XLSX_WRITER_OPTIONS})
        try:
            df.to_excel(writer, sheet_name="Sheet1", index=False)

            workbook = writer.book
            worksheet = writer.sheets["Sheet1"]

            header_format = workbook.add_format(
                {
                    "bold": True,
                    "text_wrap": True,
                    "valign": "top",
                    "fg_color": "#00BCEB",
                    "font_color": "#FFFFFF",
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
            worksheet.write(footer_row, 0, "Powered by CB POS — ceybyte.com", branding_format)
        finally:
            writer.close()

    def export_to_csv(self, df: pd.DataFrame, filepath: str):
        """Export DataFrame to UTF-8 BOM CSV with formula injection safety (#898, #1095)."""
        validated = self._validate_export_path(filepath)
        safe_df = df.map(csv_safe)
        safe_df.columns = [csv_safe(col) for col in df.columns]
        safe_df.to_csv(validated, index=False, encoding="utf-8-sig")

    def export_to_pdf(self, df: pd.DataFrame, filepath: str, title: str = "Report"):
        """Export DataFrame to a shaped trilingual PDF report using ReportPDFBuilder (#806)."""
        validated = self._validate_export_path(filepath)
        ReportPDFBuilder.build(df, str(validated), title=title)
