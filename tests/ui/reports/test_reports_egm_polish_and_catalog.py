"""TDD regression tests for Reports EGM polish, full-width KPI/table, feature gating, and Sales reports."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QHeaderView, QPushButton, QWidget

from cbpos.core.constants.features import Features
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.models import (
    Category,
    FeatureFlag,
    Product,
    Role,
    Sale,
    SaleItem,
    User,
)
from cbpos.core.reports import register_all_reports
from cbpos.core.reports.base_report import CATEGORY_SALES
from cbpos.core.reports.registry import ReportRegistry
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.report_service import ReportService
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.reports.report_viewer import ReportViewer
from cbpos.ui.widgets.info_card import InfoCard

pytestmark = [pytest.mark.usefixtures("qapp", "db_session")]


@pytest.fixture(autouse=True)
def _restore_state():
    orig_lang = get_language()
    yield
    set_language(orig_lang)
    FeatureFlags.invalidate_cache()


def _set_feature(db_session, name: str, enabled: bool) -> None:
    row = db_session.query(FeatureFlag).filter_by(name=name).first()
    if row is None:
        db_session.add(FeatureFlag(name=name, enabled=enabled))
    else:
        row.enabled = enabled
    db_session.commit()
    FeatureFlags.invalidate_cache()


def _build_window(monkeypatch, width: int = 1366, height: int = 768) -> tuple[QWidget, ReportViewer]:
    captured: list[str] = []
    monkeypatch.setattr(ThemeService, "current_theme", ThemeService.current_theme)
    monkeypatch.setattr(ThemeService, "_set_stylesheet", captured.append)
    ThemeService.apply_theme("Dark")
    register_all_reports()

    win = QWidget()
    win.setStyleSheet(captured[-1])
    lay = QHBoxLayout(win)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    ms = QWidget()
    ms.setFixedWidth(250)
    lay.addWidget(ms)
    viewer = ReportViewer()
    lay.addWidget(viewer, 1)
    win.resize(width, height)
    win.show()
    QApplication.processEvents()
    return win, viewer


def test_header_left_and_qss_transparency_rules(monkeypatch):
    win, viewer = _build_window(monkeypatch)
    try:
        assert viewer.btn_back.parentWidget().objectName() == "ReportHeaderLeft"
    finally:
        win.close()
        win.deleteLater()

    root = Path(__file__).resolve().parents[3]
    for qss_name in ("dark.qss", "light.qss"):
        qss = (root / "cbpos" / "ui" / "styles" / qss_name).read_text(encoding="utf-8")
        assert "#ReportHeader QWidget#ReportHeaderLeft" in qss
        assert "#ReportSummaryContainer" in qss
        assert "#ReportDataView::item:hover" in qss
        assert "#ReportMonthCombo" in qss
        assert "#ReportQuarterCombo" in qss
        assert "#ReportYearCombo" in qss
        assert "QWidget#InfoCard {" not in qss
        info_title_block = qss.split("QLabel#InfoCardTitle {", 1)[1].split("}", 1)[0]
        assert "letter-spacing:" not in info_title_block


def test_kpi_cards_expand_full_width_and_accept_semantic_tokens(db_session, monkeypatch):
    win, viewer = _build_window(monkeypatch)
    try:
        btn = next(
            b
            for b in viewer.findChildren(QPushButton, "ReportNavItem")
            if b.property("report_id") == "daily_sales_summary"
        )
        btn.click()
        QApplication.processEvents()

        rows = pd.DataFrame(
            {
                "Date": ["2026-12-24", "2026-12-25"],
                "Transactions": [4, 6],
                "Total Sales": [Decimal("1000.00"), Decimal("2000.00")],
            }
        )
        viewer._on_report_finished(rows)
        QApplication.processEvents()

        cards = viewer.summary_container.findChildren(InfoCard)
        assert len(cards) == 3
        total_w = sum(c.width() for c in cards)
        assert total_w >= viewer.summary_container.width() * 0.90
        widths = [c.width() for c in cards]
        assert max(widths) - min(widths) <= 2, f"Expected equal KPI card widths, got {widths}"

        # Semantic token resolution
        tok_card = InfoCard(title="Test", value="10", icon_name="fa5s.chart-line", color="SUCCESS")
        try:
            tok_card.refresh_theme()
            assert not tok_card.icon_lbl.pixmap().isNull()
        finally:
            tok_card.deleteLater()
    finally:
        win.close()
        win.deleteLater()


def test_narrow_table_fills_viewport_and_suppresses_single_row_totals(db_session, monkeypatch):
    win, viewer = _build_window(monkeypatch)
    try:
        btn = next(
            b
            for b in viewer.findChildren(QPushButton, "ReportNavItem")
            if b.property("report_id") == "daily_sales_summary"
        )
        btn.click()
        QApplication.processEvents()

        # Single row -> suppress redundant Totals bar
        one_row = pd.DataFrame({"Date": ["2026-12-25"], "Transactions": [2], "Total Sales": [Decimal("4930.00")]})
        viewer._on_report_finished(one_row)
        QApplication.processEvents()
        assert viewer.totals_view.isHidden()

        # Multiple rows -> table fills viewport width & totals columns match 1:1
        rows = pd.DataFrame(
            {
                "Date": ["2026-12-23", "2026-12-24", "2026-12-25"],
                "Transactions": [5, 7, 2],
                "Total Sales": [Decimal("1200.00"), Decimal("3500.00"), Decimal("4930.00")],
            }
        )
        viewer._on_report_finished(rows)
        QApplication.processEvents()

        header = viewer.table_view.horizontalHeader()
        assert header.stretchLastSection() is False
        assert not viewer.totals_view.isHidden()
        col_sum = sum(viewer.table_view.columnWidth(c) for c in range(3))
        assert abs(col_sum - viewer.table_view.viewport().width()) <= 6
        for c in range(3):
            assert header.sectionResizeMode(c) == QHeaderView.ResizeMode.ResizeToContents
            assert viewer.totals_view.columnWidth(c) == viewer.table_view.columnWidth(c)
    finally:
        win.close()
        win.deleteLater()


def test_feature_flag_gating_for_warranty_and_credit_reports(db_session, monkeypatch):
    register_all_reports()
    _set_feature(db_session, Features.WARRANTY, False)
    _set_feature(db_session, Features.CREDIT_BOOK, False)

    avail_off = {r.id for r in ReportService.available_reports()}
    for rid in (
        "warranty_active",
        "warranty_expiring",
        "warranty_claims_register",
        "warranty_claims_by_product_supplier",
        "warranty_claim_cost",
        "customer_credit",
        "overdue_customers",
    ):
        assert rid not in avail_off, f"{rid} must be hidden when feature is OFF"
        with pytest.raises(PermissionError):
            ReportService.run(rid, {})

    _set_feature(db_session, Features.WARRANTY, True)
    _set_feature(db_session, Features.CREDIT_BOOK, True)
    avail_on = {r.id for r in ReportService.available_reports()}
    assert "warranty_active" in avail_on
    assert "customer_credit" in avail_on

    # Turning off Warranty while open closes it on showEvent
    win, viewer = _build_window(monkeypatch)
    try:
        w_btn = next(
            b for b in viewer.findChildren(QPushButton, "ReportNavItem") if b.property("report_id") == "warranty_active"
        )
        w_btn.click()
        QApplication.processEvents()
        assert viewer.current_report.id == "warranty_active"

        _set_feature(db_session, Features.WARRANTY, False)
        viewer.hide()
        viewer.show()
        QApplication.processEvents()
        assert viewer.current_report is None
        assert viewer.main_stack.currentWidget() is viewer.hub_page
    finally:
        win.close()
        win.deleteLater()


def test_smart_kpi_summary_coverage_and_void_refund_no_mixed_totals(db_session):
    register_all_reports()
    registry = ReportRegistry()

    sample_dfs: dict[str, pd.DataFrame] = {
        "daily_sales_summary": pd.DataFrame(
            {"Date": ["2026-12-25"], "Transactions": [2], "Total Sales": [Decimal("1000.00")]}
        ),
        "sales_by_category": pd.DataFrame(
            {"Category": ["Groceries"], "Qty Sold": [Decimal("5.000")], "Gross Revenue": [Decimal("1500.00")]}
        ),
        "cashier_performance": pd.DataFrame(
            {"Cashier Name": ["admin"], "Transaction Count": [3], "Total Sales": [Decimal("900.00")]}
        ),
        "payment_method_summary": pd.DataFrame(
            {
                "Payment Method": ["Cash", "Card"],
                "Transactions": [2, 1],
                "Total Amount": [Decimal("600"), Decimal("400")],
            }
        ),
        "sales_by_product": pd.DataFrame(
            {
                "Barcode": ["123"],
                "Product": ["Rice"],
                "Category": ["Groceries"],
                "Qty Sold": [Decimal("4.000")],
                "Gross Revenue": [Decimal("1200.00")],
                "Share %": ["100.00%"],
            }
        ),
        "discounts_overrides": pd.DataFrame(
            {
                "Date": ["2026-12-25"],
                "Invoice #": ["INV-1"],
                "Cashier": ["admin"],
                "Line Discounts": [Decimal("50.00")],
                "Bill Discount": [Decimal("20.00")],
                "Loyalty Discount": [Decimal("10.00")],
                "Total Discount": [Decimal("80.00")],
                "Manual Overrides": [1],
            }
        ),
        "inventory_valuation": pd.DataFrame(
            {
                "Barcode": ["1"],
                "Name": ["Item"],
                "Category": ["Cat"],
                "Qty": [Decimal("2.000")],
                "Cost": [Decimal("50.00")],
                "Retail Price": [Decimal("80.00")],
                "Total Cost Value": [Decimal("100.00")],
                "Total Retail Value": [Decimal("160.00")],
            }
        ),
        "low_stock": pd.DataFrame(
            {
                "Name": ["Soap"],
                "Supplier": ["ABC"],
                "Current Stock": [Decimal("0.000")],
                "Reorder Point": [Decimal("5.000")],
                "Preferred Qty": [Decimal("10.000")],
            }
        ),
        "profit_loss": pd.DataFrame(
            {
                "Date": ["2026-12-25", ""],
                "Invoice #": ["INV-1", "TOTAL"],
                "Revenue": [Decimal("1000.00"), Decimal("1000.00")],
                "Cost (COGS)": [Decimal("600.00"), Decimal("600.00")],
                "SSCL Expense": [Decimal("25.00"), Decimal("25.00")],
                "Gross Profit": [Decimal("375.00"), Decimal("375.00")],
                "Margin %": ["37.50%", "37.50%"],
            }
        ),
        "tax_liability": pd.DataFrame(
            {
                "Date": ["2026-12-25", ""],
                "Invoice #": ["INV-1", "NET VAT LIABILITY"],
                "Total Sale": [Decimal("1180.00"), Decimal("1180.00")],
                "Net Revenue": [Decimal("1000.00"), Decimal("1000.00")],
                "VAT": [Decimal("180.00"), Decimal("180.00")],
                "SSCL": [Decimal("25.00"), Decimal("25.00")],
                "Total Tax": [Decimal("205.00"), Decimal("205.00")],
                "Input VAT": [Decimal("80.00"), Decimal("80.00")],
                "Net VAT Liability": [Decimal("100.00"), Decimal("100.00")],
            }
        ),
        "cash_flow": pd.DataFrame(
            {
                "Category": ["Cash Sales", "Drawer Out", "Net Cash Flow"],
                "Amount": [Decimal("1000.00"), Decimal("-200.00"), Decimal("800.00")],
                "Type": ["Inflow", "Outflow", "Net"],
            }
        ),
        "customer_credit": pd.DataFrame(
            {
                "Customer": ["Nimal"],
                "Phone": ["077"],
                "Credit Limit": [Decimal("1000.00")],
                "Outstanding": [Decimal("400.00")],
                "Available": [Decimal("600.00")],
            }
        ),
        "overdue_customers": pd.DataFrame(
            {
                "Customer": ["Kamal"],
                "Phone": ["071"],
                "Outstanding": [Decimal("500.00")],
                "Credit Limit": [Decimal("1000.00")],
                "Days Overdue": [14],
                "Last Payment": ["Never"],
            }
        ),
        "stock_movement": pd.DataFrame(
            {
                "Date": ["2026-12-25", "2026-12-25"],
                "User": ["admin", "admin"],
                "Product": ["Rice", "Rice"],
                "Type": ["GRN", "SALE"],
                "Qty Change": [Decimal("10.000"), Decimal("-3.000")],
                "Balance": [Decimal("10.000"), Decimal("7.000")],
                "Reference": ["Doc #1", "Doc #2"],
            }
        ),
        "cash_movement_audit": pd.DataFrame(
            {
                "Date": ["2026-12-25", "2026-12-25"],
                "User": ["admin", "admin"],
                "Type": ["CASH_IN", "CASH_OUT"],
                "Amount": [Decimal("500.00"), Decimal("150.00")],
                "Reason": ["Float", "Tea"],
            }
        ),
        "shift_variance": pd.DataFrame(
            {
                "Date": ["2026-12-25"],
                "Cashier": ["admin"],
                "Terminal": ["POS-1"],
                "Expected": [Decimal("1000.00")],
                "Actual": [Decimal("950.00")],
                "Variance": [Decimal("-50.00")],
                "Status": ["Short"],
                "Reason": ["Missing"],
                "Notes": [""],
            }
        ),
        "void_refund": pd.DataFrame(
            {
                "Date": ["2026-12-25", "2026-12-25"],
                "Document #": ["V-1", "R-1"],
                "Type": ["Void", "Refund"],
                "Scope": ["Full", "Full"],
                "Original Receipt": ["", "INV-1"],
                "Amount": [Decimal("200.00"), Decimal("-150.00")],
                "User": ["admin", "admin"],
                "Approver": ["admin", "admin"],
                "Reason": ["Dup", "Bad"],
            }
        ),
        "warranty_active": pd.DataFrame({"Status": ["ACTIVE"], "Plan Revenue": [Decimal("500.00")]}),
        "warranty_expiring": pd.DataFrame({"Days Remaining": [5]}),
        "warranty_claims_register": pd.DataFrame({"Status": ["INTAKE"]}),
        "warranty_claims_by_product_supplier": pd.DataFrame(
            {"Total Claims": [1], "Net Units Sold": [Decimal("10.000")], "Avg Turnaround Days": [2]}
        ),
        "warranty_claim_cost": pd.DataFrame(
            {
                "Repair Cost": [Decimal("300.00")],
                "Replacement Cost": ["0.00"],
                "Supplier Credit": [Decimal("100.00")],
            }
        ),
    }

    for r_id, report in registry._all_reports.items():
        if r_id == "tax_filing_summary":
            assert report.get_summary(pd.DataFrame({"Line": ["A"], "Amount": [Decimal("1")]})) == []
            continue
        cards = report.get_summary(sample_dfs[r_id])
        assert 2 <= len(cards) <= 4, f"{r_id} expected 2-4 KPI cards, got {len(cards)}"
        for c in cards:
            assert {"key", "title", "value", "icon", "color"} <= c.keys()
            assert c["title"] and c["value"]

    void_rep = registry.get_report_by_id("void_refund")
    assert void_rep.get_render_hints().get("total_columns") == []


def test_new_sales_by_product_and_discounts_overrides_reports(db_session):
    register_all_reports()
    registry = ReportRegistry()

    prod_rep = registry.get_report_by_id("sales_by_product")
    disc_rep = registry.get_report_by_id("discounts_overrides")
    assert prod_rep is not None and prod_rep.category == CATEGORY_SALES
    assert disc_rep is not None and disc_rep.category == CATEGORY_SALES

    role = Role(name="CashierRepTest")
    db_session.add(role)
    db_session.flush()
    user = User(username="rep_cashier", pin_hash="x", role_id=role.id, is_active=True)
    cat = Category(name="Snacks")
    db_session.add_all([user, cat])
    db_session.flush()

    p1 = Product(barcode="P100", name_en="Biscuit", category_id=cat.id, price=Decimal("100.00"), cost=Decimal("60.00"))
    p2 = Product(barcode="P200", name_en="UncatItem", category_id=None, price=Decimal("50.00"), cost=Decimal("25.00"))
    db_session.add_all([p1, p2])
    db_session.flush()

    today_dt = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    sale = Sale(
        document_number="INV-R1",
        user_id=user.id,
        date=today_dt,
        status=DocumentStatus.COMPLETED,
        total_amount=Decimal("215.00"),
        payment_method="Cash",
        additional_discount_type="FIXED",
        additional_discount_value=Decimal("15.00"),
        loyalty_points_value=Decimal("10.00"),
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add_all(
        [
            SaleItem(
                sale_id=sale.id,
                product_id=p1.id,
                qty=Decimal("2.000"),
                original_price=Decimal("100.00"),
                unit_price=Decimal("90.00"),
                unit_cost=Decimal("60.00"),
                subtotal=Decimal("180.00"),
                is_manual_price=True,
            ),
            SaleItem(
                sale_id=sale.id,
                product_id=p2.id,
                qty=Decimal("1.000"),
                original_price=Decimal("50.00"),
                unit_price=Decimal("50.00"),
                unit_cost=Decimal("25.00"),
                subtotal=Decimal("50.00"),
                is_manual_price=False,
            ),
        ]
    )
    # Voided sale must be excluded
    void_sale = Sale(
        document_number="INV-V1",
        user_id=user.id,
        date=today_dt,
        status=DocumentStatus.VOID,
        total_amount=Decimal("999.00"),
        payment_method="Cash",
    )
    db_session.add(void_sale)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=void_sale.id,
            product_id=p1.id,
            qty=Decimal("5.000"),
            original_price=Decimal("100.00"),
            unit_price=Decimal("100.00"),
            unit_cost=Decimal("60.00"),
            subtotal=Decimal("500.00"),
        )
    )
    db_session.commit()

    filters = {"date_range": {"start": date(2026, 12, 25), "end": date(2026, 12, 25)}}

    prod_df = prod_rep.generate(filters)
    assert len(prod_df) == 2
    assert prod_df.iloc[0]["Product"] == "Biscuit"
    assert prod_df.iloc[0]["Qty Sold"] == Decimal("2.000")
    assert prod_df.iloc[0]["Gross Revenue"] == Decimal("168.26")
    assert prod_df.iloc[1]["Category"] == _t("reports.uncategorized")
    assert prod_df.iloc[1]["Gross Revenue"] == Decimal("46.74")
    assert sum(prod_df["Gross Revenue"], Decimal("0.00")) == Decimal("215.00")

    disc_df = disc_rep.generate(filters)
    assert len(disc_df) == 1
    row = disc_df.iloc[0]
    assert row["Line Discounts"] == Decimal("20.00")
    assert row["Bill Discount"] == Decimal("15.00")
    assert row["Loyalty Discount"] == Decimal("10.00")
    assert row["Total Discount"] == Decimal("45.00")
    assert int(row["Manual Overrides"]) == 1

    # Verify EN/SI/TA translations exist for both reports' titles & columns
    for lang in ("en", "si", "ta"):
        set_language(lang)
        for rep in (prod_rep, disc_rep):
            assert not rep.name.startswith("reports.")
            for col_def in rep.get_render_hints()["columns"].values():
                assert _t(col_def["label_key"]) != col_def["label_key"]
