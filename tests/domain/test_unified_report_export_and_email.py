"""TDD tests for unified Corporate Navy Report PDF, Excel, Print & hardened Email (D64)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import openpyxl
import pandas as pd
import pytest
from PIL import Image as PILImage
from reportlab.lib import colors

from cbpos.core.reports.base_report import DATE, INT, MONEY, PERCENT, QTY, TEXT, report_columns
from cbpos.core.reports.export_context import (
    ReportExportContext,
    ShopProfile,
    build_report_export_context,
    compute_pinned_totals,
    format_export_cell,
    suggested_filename,
)
from cbpos.core.services import email_service
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.export_service import ExportService
from cbpos.core.services.report_pdf_builder import ReportPDFBuilder
from cbpos.infrastructure.pdf_chrome import PDFPalette, atomic_pdf_build, load_flattened_logo
from cbpos.infrastructure.pdf_fonts import create_cell_paragraph, split_script_runs
from cbpos.ui.workers import ReportEmailWorker, report_print_html


def _sample_hints() -> dict:
    return {
        "columns": report_columns(
            {
                "Date": DATE,
                "Notes": TEXT,
                "Paid": TEXT,
                "Transactions": INT,
                "Qty Sold": QTY,
                "Total Sales": MONEY,
                "Margin %": PERCENT,
            }
        ),
        "total_columns": ["Transactions", "Qty Sold", "Total Sales"],
    }


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Date": "2026-12-24",
                "Notes": "බාස්මති සහල් (Basmati)",
                "Paid": "YES",
                "Transactions": 4,
                "Qty Sold": Decimal("2.500"),
                "Total Sales": Decimal("12500.50"),
                "Margin %": "22.50%",
            },
            {
                "Date": "2026-12-25",
                "Notes": "தேயிலை (Tea) =1+1",
                "Paid": "NO",
                "Transactions": 6,
                "Qty Sold": Decimal("1.250"),
                "Total Sales": Decimal("7500.00"),
                "Margin %": "18.00%",
            },
        ]
    )


def _sample_context(tmp_path: Path | None = None, *, with_logo: bool = False) -> ReportExportContext:
    logo_path = ""
    if with_logo and tmp_path is not None:
        logo_file = tmp_path / "logo_rgba.png"
        img = PILImage.new("RGBA", (120, 60), (15, 41, 66, 0))
        for x in range(20, 100):
            for y in range(15, 45):
                img.putpixel((x, y), (15, 41, 66, 255))
        img.save(logo_file)
        logo_path = str(logo_file)

    df = _sample_df()
    hints = _sample_hints()
    shop = ShopProfile(
        name="Ceylon Supermart (Pvt) Ltd",
        address="123 Galle Road, Colombo 03",
        phone="+94 11 234 5678",
        tin="114289012",
        vat_no="114289012-7000",
        logo_path=logo_path,
    )
    rep = MagicMock()
    rep.id = "daily_sales_summary"
    rep.name = "Daily Sales Summary"
    rep.category = "sales"
    rep.get_render_hints.return_value = hints
    rep.get_summary.return_value = [
        {
            "key": "total_sales",
            "title": "Total Sales",
            "value": "Rs. 20,000.50",
            "icon": "fa5s.coins",
            "color": "SUCCESS",
        },
        {"key": "invoices", "title": "Invoices", "value": "10", "icon": "fa5s.receipt", "color": "ACCENT"},
    ]
    ctx = build_report_export_context(
        rep,
        df,
        filter_summary="2026-12-24 to 2026-12-25",
        generated_by="admin",
        shop=shop,
    )
    return ctx


class TestReportExportContext:
    def test_compute_pinned_totals_and_excludes_builtin_totals(self):
        df = _sample_df()
        hints = _sample_hints()
        res = compute_pinned_totals(df, hints, "Total")
        assert res is not None
        totals_df, _ = res
        assert totals_df.iloc[0]["Transactions"] == 10
        assert totals_df.iloc[0]["Qty Sold"] == Decimal("3.750")
        assert totals_df.iloc[0]["Total Sales"] == Decimal("20000.50")

        # Built-in total_row_column skips double counting
        hints_builtin = dict(hints, total_row_column="Notes", total_row_values=["TOTAL"])
        assert compute_pinned_totals(df, hints_builtin, "Total") is None

        # Explicit empty total_columns (VoidRefundReport) skips summing
        hints_empty = dict(hints, total_columns=[])
        assert compute_pinned_totals(df, hints_empty, "Total") is None

    def test_format_export_cell_excludes_bool_and_formats_types(self):
        assert format_export_cell(True, INT) == "True"
        assert format_export_cell(Decimal("12500.5"), MONEY) == "12,500.50"
        assert format_export_cell(Decimal("2.5"), QTY) == "2.500"
        assert format_export_cell(1234, INT) == "1,234"
        assert format_export_cell(None, TEXT) == "—"

    def test_suggested_filename_sanitizes_and_dates(self):
        name = suggested_filename("Sales / Profit: A*B", "pdf", when=datetime(2026, 12, 25))
        assert name == "Sales_Profit_A_B_2026-12-25.pdf"

    def test_shop_profile_from_config(self, monkeypatch):
        monkeypatch.setattr(
            ConfigService,
            "get_all",
            lambda: {
                "shop_name": "Kandy Mart",
                "shop_address": "10 Peradeniya Rd",
                "shop_phone": "0812223334",
                "company_tax_id": "999888777",
                "vat_number": "999888777-7000",
                "receipt_logo_path": "",
            },
        )
        sp = ShopProfile.from_config()
        assert sp.name == "Kandy Mart"
        assert sp.tin == "999888777"
        assert sp.vat_no == "999888777-7000"


class TestPDFChromeAndFonts:
    def test_create_cell_paragraph_honors_explicit_text_color(self):
        p = create_cell_paragraph("Header", bold=True, align="right", text_color=colors.white)
        assert p.style.textColor == colors.white

    def test_split_script_runs_handles_mixed_scripts(self):
        runs = split_script_runs("Basmati · බාස්මති · தேயிலை")
        fonts = {font for _txt, font in runs}
        assert "NotoSans" in fonts
        assert "NotoSansSinhala" in fonts
        assert "NotoSansTamil" in fonts

    def test_load_flattened_logo_handles_rgba_and_missing(self, tmp_path):
        logo_file = tmp_path / "alpha.png"
        PILImage.new("RGBA", (200, 100), (0, 0, 0, 0)).save(logo_file)
        img = load_flattened_logo(str(logo_file), 100, 40)
        assert img is not None
        assert img.drawWidth <= 100.1 and img.drawHeight <= 40.1
        assert load_flattened_logo(str(tmp_path / "missing.png"), 100, 40) is None

    def test_atomic_pdf_build_cleans_up_on_error(self, tmp_path):
        target = tmp_path / "fail.pdf"
        with pytest.raises(RuntimeError, match="boom"):
            atomic_pdf_build(target, lambda _tmp: (_ for _ in ()).throw(RuntimeError("boom")))
        assert not target.exists()


class TestUnifiedReportPDFBuilder:
    def test_corporate_navy_pdf_with_letterhead_kpis_totals_and_page_x_of_y(self, tmp_path):
        import pypdf

        ctx = _sample_context(tmp_path, with_logo=True)
        out_path = tmp_path / "corporate_navy.pdf"
        ReportPDFBuilder.build(ctx.df, str(out_path), title=ctx.title, filter_summary=ctx.filter_summary, context=ctx)
        assert out_path.exists()
        raw = out_path.read_bytes()
        assert b"NotoSans" in raw
        assert b"NotoSansSinhala" in raw
        assert b"NotoSansTamil" in raw
        assert PDFPalette.NAVY == "#0F2942"

        reader = pypdf.PdfReader(str(out_path))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
        assert "Ceylon Supermart (Pvt) Ltd" in text
        assert "TIN: 114289012" in text
        assert "Daily Sales Summary" in text
        assert "Total Sales" in text
        assert "20,000.50" in text
        assert "Powered by CB POS" in text
        assert "ceybyte.com" in text
        assert "Page 1 of" in text


class TestUnifiedExcelExport:
    def test_styled_report_excel_has_header_kpis_freeze_autofilter_subtotal_and_safety(self, tmp_path):
        ctx = _sample_context()
        xlsx = tmp_path / "styled_report.xlsx"
        ExportService().export_to_excel(ctx.df, str(xlsx), title=ctx.title, context=ctx)
        assert xlsx.exists()

        wb = openpyxl.load_workbook(xlsx, data_only=False)
        ws = wb.active
        assert ws.title == "Daily Sales Summary"
        # Shop name in row 1, title in row 2
        assert "Ceylon Supermart" in str(ws["A1"].value)
        assert ws["A2"].value == "Daily Sales Summary"
        # Freeze panes below header row
        assert ws.freeze_panes is not None
        assert ws.auto_filter.ref is not None
        # Formula injection safety on text cell starting with "="
        found_formula_attack = False
        found_subtotal = False
        for row in ws.iter_rows():
            for cell in row:
                if cell.value and "=1+1" in str(cell.value):
                    assert cell.data_type == "s"
                    found_formula_attack = True
                if isinstance(cell.value, str) and cell.value.startswith("=SUBTOTAL(9,"):
                    found_subtotal = True
        assert found_formula_attack
        assert found_subtotal
        assert str(ws.page_setup.paperSize) == str(ws.PAPERSIZE_A4)
        assert ws.sheet_properties.pageSetUpPr.fitToPage is True
        assert ws.page_setup.fitToWidth in (1, None)
        assert ws.page_setup.fitToHeight == 0

    def test_plain_export_to_excel_stays_flat_for_data_export(self, tmp_path):
        df = pd.DataFrame([{"Barcode": "00123", "Name": "=1+1", "Price": Decimal("100.00")}])
        xlsx = tmp_path / "plain.xlsx"
        ExportService().export_to_excel(df, str(xlsx), title="Raw Export")
        wb = openpyxl.load_workbook(xlsx, data_only=False)
        assert "Sheet1" in wb.sheetnames
        ws = wb["Sheet1"]
        assert ws["A1"].value == "Barcode"
        assert ws["B2"].data_type == "s"


class TestReportPrintHTML:
    def test_corporate_navy_print_html_uses_noto_fonts_and_context(self):
        ctx = _sample_context()
        html_out = report_print_html(ctx.df, ctx.title, "Generated on:", context=ctx)
        assert "Noto Sans" in html_out
        assert "Noto Sans Sinhala" in html_out
        assert "Noto Sans Tamil" in html_out
        assert "#0F2942" in html_out
        assert "Ceylon Supermart (Pvt) Ltd" in html_out
        assert "20,000.50" in html_out
        assert "Powered by CB POS" in html_out
        assert "10" in html_out


class TestHardenedEmailDeliveryAndWorker:
    def test_deliver_email_rejects_header_injection(self, monkeypatch):
        monkeypatch.setattr(
            email_service.ConfigService,
            "get_all",
            lambda: {"smtp_host": "smtp.test", "smtp_port": "587", "smtp_user": "u@t.lk", "smtp_pass": "pw"},
        )
        with pytest.raises(ValueError, match="header newline"):
            email_service.deliver_email("a@b.lk\r\nBcc: evil@x.com", "Hi", "Body")

    def test_deliver_email_uses_smtp_ssl_for_port_465_and_multi_attach(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            email_service.ConfigService,
            "get_all",
            lambda: {"smtp_host": "smtp.test", "smtp_port": "465", "smtp_user": "u@t.lk", "smtp_pass": "pw"},
        )
        pdf = tmp_path / "වාර්තාව.pdf"
        xlsx = tmp_path / "report.xlsx"
        pdf.write_bytes(b"%PDF-1.4")
        xlsx.write_bytes(b"PK\x03\x04")

        mock_ssl = MagicMock()
        mock_srv = mock_ssl.return_value.__enter__.return_value
        monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", mock_ssl)

        email_service.deliver_email(
            "owner@shop.lk, acct@shop.lk",
            "Daily Report",
            "Attached.",
            attachment_paths=[str(pdf), str(xlsx)],
        )
        mock_ssl.assert_called_once()
        mock_srv.send_message.assert_called_once()
        sent_msg = mock_srv.send_message.call_args.args[0]
        assert "owner@shop.lk" in sent_msg["To"]
        assert "acct@shop.lk" in sent_msg["To"]
        assert len(sent_msg.get_payload()) == 3  # body + 2 attachments

    def test_deliver_email_rejects_oversized_attachments(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            email_service.ConfigService,
            "get_all",
            lambda: {"smtp_host": "smtp.test", "smtp_port": "587", "smtp_user": "u@t.lk", "smtp_pass": "pw"},
        )
        big = tmp_path / "big.pdf"
        with open(big, "wb") as f:
            f.seek(19 * 1024 * 1024)
            f.write(b"0")
        with pytest.raises(ValueError, match="18 MB size limit"):
            email_service.deliver_email("a@b.lk", "Big", "Body", str(big))

    def test_report_email_worker_both_format_sends_pdf_and_excel(self, monkeypatch, db_session):
        captured = {}

        def _fake_deliver(to, subject, body, attachment_path=None, *, attachment_paths=None):
            captured["to"] = to
            captured["paths"] = list(attachment_paths or ([attachment_path] if attachment_path else []))

        monkeypatch.setattr(email_service, "deliver_email", _fake_deliver)
        export_svc = MagicMock()
        export_svc.export_to_pdf.side_effect = lambda _df, p, _t, **_k: Path(p).write_bytes(b"%PDF")
        export_svc.export_to_excel.side_effect = lambda _df, p, _t, **_k: Path(p).write_bytes(b"PK")

        worker = ReportEmailWorker(
            export_svc,
            _sample_df(),
            "Daily Sales",
            "owner@shop.lk",
            "Subject",
            "Body",
            attachment_format="both",
        )
        results, errors = [], []
        worker.result.connect(results.append)
        worker.error.connect(lambda *a: errors.append(a))
        worker.run()
        assert errors == []
        assert results == ["owner@shop.lk"]
        assert len(captured["paths"]) == 2
        assert any(p.endswith(".pdf") for p in captured["paths"])
        assert any(p.endswith(".xlsx") for p in captured["paths"])
