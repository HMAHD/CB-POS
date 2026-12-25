"""Regression tests for Phase U / #975 report hardening (superseding #950 and U0-REPORTS-001)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pandas as pd
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from cbpos.core.constants.features import Features
from cbpos.core.constants.status import ShiftStatus
from cbpos.core.models import Category, Customer, FeatureFlag, Product, Role, Shift, StockMovement, User
from cbpos.core.reports import register_all_reports
from cbpos.core.reports.definitions.audit_reports import StockMovementReport
from cbpos.core.reports.definitions.credit_report import CustomerCreditReport
from cbpos.core.reports.definitions.financial_reports import TaxFilingSummaryReport
from cbpos.core.reports.definitions.inventory_reports import InventoryValuationReport, LowStockReport
from cbpos.core.reports.definitions.shift_variance_report import ShiftVarianceReport
from cbpos.core.reports.registry import ReportRegistry
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.reports.report_viewer import ReportViewer, ReportWorker, compute_pinned_totals

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _restore_language():
    orig = get_language()
    yield
    set_language(orig)


def _build_viewer(monkeypatch, theme: str, lang: str, width: int = 1366, height: int = 768):
    set_language(lang)
    ConfigService.get("font_size")
    monkeypatch.setitem(ConfigService._settings, "font_size", 12)
    captured: list[str] = []
    monkeypatch.setattr(ThemeService, "current_theme", ThemeService.current_theme)
    monkeypatch.setattr(ThemeService, "_set_stylesheet", captured.append)
    ThemeService.apply_theme(theme)
    register_all_reports()

    win = QWidget()
    win.setStyleSheet(captured[-1])
    layout = QHBoxLayout(win)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    ms = QWidget()
    ms.setFixedWidth(250)
    layout.addWidget(ms)
    viewer = ReportViewer()
    layout.addWidget(viewer, 1)
    win.resize(width, height)
    win.show()
    QApplication.processEvents()
    return win, viewer


@pytest.mark.parametrize("theme", ["Dark", "Light"])
@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_issue_975_sidebar_nav_wraps_without_clipping_and_exposes_tooltips(
    app_fixture,
    db_session,
    monkeypatch,
    theme: str,
    lang: str,
):
    """U0-REPORTS-001: every Catalog Hub report card wraps cleanly without clipping and sets full tooltip."""
    for feat in (Features.WARRANTY, Features.CREDIT_BOOK):
        row = db_session.query(FeatureFlag).filter_by(name=feat).first()
        if row is None:
            db_session.add(FeatureFlag(name=feat, enabled=True))
        else:
            row.enabled = True
    db_session.commit()
    FeatureFlags.invalidate_cache()
    ConfigService.get("vat_registered")
    monkeypatch.setitem(ConfigService._settings, "vat_registered", True)

    win, viewer = _build_viewer(monkeypatch, theme, lang, width=1366, height=768)
    try:
        assert viewer.main_stack.currentWidget() is viewer.hub_page

        nav_buttons = viewer.findChildren(QPushButton, "ReportNavItem")
        assert len(nav_buttons) >= 23
        for btn in nav_buttons:
            assert btn.hasHeightForWidth() is True
            assert btn.toolTip() == btn.text().replace("&&", "&")
            assert btn.height() >= btn.heightForWidth(btn.width())
    finally:
        win.close()
        win.deleteLater()
        FeatureFlags.invalidate_cache()


def test_issue_975_legacy_reports_emit_decimal_not_float(db_session):
    """CustomerCredit, InventoryValuation, LowStock, StockMovement, ShiftVariance return Decimals."""
    cat = Category(name="Groceries")
    db_session.add(cat)
    db_session.flush()

    role = Role(name="CashierTest")
    db_session.add(role)
    db_session.flush()

    user = User(username="cashier_dec", pin_hash="x", role_id=role.id)
    db_session.add(user)
    db_session.flush()

    product = Product(
        barcode="DEC001",
        name_en="Test Rice",
        category_id=cat.id,
        price=Decimal("100.10"),
        cost=Decimal("80.20"),
        stock_qty=Decimal("2.500"),
        reorder_point=Decimal("5.000"),
        preferred_qty=Decimal("10.000"),
        is_active=True,
    )
    customer = Customer(
        name="Nimal",
        phone="0771234567",
        credit_limit=Decimal("1000.50"),
        current_debt=Decimal("250.25"),
    )
    db_session.add_all([product, customer])
    db_session.flush()

    db_session.add(
        StockMovement(
            product_id=product.id,
            user_id=user.id,
            type="ADJUST",
            qty_change=Decimal("1.500"),
            balance_after=Decimal("2.500"),
            timestamp=datetime(2026, 10, 1, 9, 0, tzinfo=UTC),
        )
    )
    db_session.add(
        Shift(
            user_id=user.id,
            terminal_id="POS-1",
            status=ShiftStatus.CLOSED,
            start_time=datetime(2026, 10, 1, 8, 0, tzinfo=UTC),
            end_time=datetime(2026, 10, 1, 17, 0, tzinfo=UTC),
            starting_cash=Decimal("100.00"),
            expected_cash=Decimal("1000.10"),
            actual_cash=Decimal("990.05"),
        )
    )
    db_session.commit()

    credit_df = CustomerCreditReport().generate({})
    assert len(credit_df) == 1
    assert isinstance(credit_df.iloc[0]["Credit Limit"], Decimal)
    assert isinstance(credit_df.iloc[0]["Outstanding"], Decimal)
    assert credit_df.iloc[0]["Available"] == Decimal("750.25")
    assert type(credit_df.iloc[0]["Available"]) is Decimal

    inv_report = InventoryValuationReport()
    inv_df = inv_report.generate({})
    assert len(inv_df) == 1
    for col in ("Qty", "Cost", "Retail Price", "Total Cost Value", "Total Retail Value"):
        assert isinstance(inv_df.iloc[0][col], Decimal), col
    summary = inv_report.get_summary(
        pd.DataFrame(
            {
                "Total Cost Value": [Decimal("0.10"), Decimal("0.20")],
                "Total Retail Value": [Decimal("1.10"), Decimal("2.20")],
            }
        )
    )
    assert "0.30" in summary[1]["value"]
    assert "3.30" in summary[2]["value"]

    low_df = LowStockReport().generate({})
    assert len(low_df) == 1
    for col in ("Current Stock", "Reorder Point", "Preferred Qty"):
        assert isinstance(low_df.iloc[0][col], Decimal), col

    stock_df = StockMovementReport().generate({})
    assert len(stock_df) == 1
    for col in ("Qty Change", "Balance"):
        assert isinstance(stock_df.iloc[0][col], Decimal), col

    shift_df = ShiftVarianceReport().generate({})
    assert len(shift_df) == 1
    for col in ("Expected", "Actual", "Variance"):
        assert isinstance(shift_df.iloc[0][col], Decimal), col
    assert shift_df.iloc[0]["Variance"] == Decimal("-10.05")


@pytest.mark.parametrize("lang", ["si", "ta"])
def test_issue_975_filter_labels_and_period_options_are_localized(db_session, monkeypatch, lang: str):
    """Static report filter definitions and TaxFilingSummary month/quarter dropdowns translate in SI/TA."""
    win, viewer = _build_viewer(monkeypatch, "Dark", lang, width=1366, height=768)
    try:
        register_all_reports()
        forbidden_english = {
            "Date Range",
            "Category",
            "All Categories",
            "Cashier",
            "All Cashiers",
            "Period",
            "Monthly",
            "Quarterly",
            "Custom Date Range",
            "7 Days",
        }
        for report in ReportRegistry()._all_reports.values():
            for fdef in report.get_filter_definitions():
                assert fdef["label"] not in forbidden_english, (lang, report.id, fdef)
                for opt in fdef.get("options", []):
                    if isinstance(opt, dict):
                        assert opt["label"] not in forbidden_english, (lang, report.id, opt)

        viewer.current_report = TaxFilingSummaryReport()
        viewer.filter_widget.build_filters(viewer.current_report.get_filter_definitions())
        period = viewer.filter_widget.inputs["period"]
        assert period["month_combo"].itemText(0) == _t("reports.month_1")
        assert period["month_combo"].itemText(11) == _t("reports.month_12")
        assert period["quarter_combo"].itemText(0) == _t("reports.quarter_1")
        assert period["quarter_combo"].itemText(3) == _t("reports.quarter_4")
        assert period["month_combo"].itemText(0) != "January"
    finally:
        win.close()
        win.deleteLater()


def test_issue_975_pinned_totals_match_all_filtered_rows_and_exclude_non_additive(app_fixture, db_session, monkeypatch):
    """Pinned totals reflect all filtered rows without mutating _full_df and skip unit/embedded-total cases."""
    win, viewer = _build_viewer(monkeypatch, "Dark", "en", width=1366, height=768)
    try:
        nav_btn = next(
            b
            for b in viewer.findChildren(QPushButton, "ReportNavItem")
            if b.property("report_id") == "daily_sales_summary"
        )
        nav_btn.click()

        # 60 rows span multiple pages (page_size=25); Decimal totals must cover all 60 rows.
        rows = pd.DataFrame(
            {
                "Date": [f"2026-10-{(i % 28) + 1:02d}" for i in range(60)],
                "Transactions": [2] * 60,
                "Total Sales": [Decimal("10.05")] * 60,
            }
        )
        viewer._on_report_finished(rows)
        QApplication.processEvents()

        assert len(viewer._full_df) == 60
        assert not viewer.totals_view.isHidden()
        assert viewer.totals_model.rowCount() == 1
        assert viewer.totals_model.data(viewer.totals_model.index(0, 0), Qt.ItemDataRole.DisplayRole) == _t(
            "report_viewer.totals_label"
        )
        assert viewer.totals_model.data(viewer.totals_model.index(0, 1), Qt.ItemDataRole.DisplayRole) == "120"
        assert viewer.totals_model.data(viewer.totals_model.index(0, 2), Qt.ItemDataRole.DisplayRole) == "603.00"

        # Inventory Valuation skips unit Cost / Retail Price in totals row.
        inv_btn = next(
            b
            for b in viewer.findChildren(QPushButton, "ReportNavItem")
            if b.property("report_id") == "inventory_valuation"
        )
        inv_btn.click()
        assert viewer.totals_view.isHidden()

        inv_rows = pd.DataFrame(
            {
                "Barcode": ["A1", "A2"],
                "Name": ["Item 1", "Item 2"],
                "Category": ["Cat", "Cat"],
                "Qty": [Decimal("2.000"), Decimal("3.000")],
                "Cost": [Decimal("50.00"), Decimal("75.00")],
                "Retail Price": [Decimal("70.00"), Decimal("95.00")],
                "Total Cost Value": [Decimal("100.00"), Decimal("225.00")],
                "Total Retail Value": [Decimal("140.00"), Decimal("285.00")],
            }
        )
        viewer._on_report_finished(inv_rows)
        QApplication.processEvents()
        assert not viewer.totals_view.isHidden()
        # Col 4 = Cost (unit), Col 5 = Retail Price (unit) -> blank; Col 3 = Qty, Col 6 = Total Cost, Col 7 = Total Retail
        assert viewer.totals_model.data(viewer.totals_model.index(0, 3), Qt.ItemDataRole.DisplayRole) == "5.000"
        assert viewer.totals_model.data(viewer.totals_model.index(0, 4), Qt.ItemDataRole.DisplayRole) == ""
        assert viewer.totals_model.data(viewer.totals_model.index(0, 5), Qt.ItemDataRole.DisplayRole) == ""
        assert viewer.totals_model.data(viewer.totals_model.index(0, 6), Qt.ItemDataRole.DisplayRole) == "325.00"
        assert viewer.totals_model.data(viewer.totals_model.index(0, 7), Qt.ItemDataRole.DisplayRole) == "425.00"

        # Embedded total_row_column report (cash_flow) returns None and keeps totals_view hidden.
        cash_btn = next(
            b for b in viewer.findChildren(QPushButton, "ReportNavItem") if b.property("report_id") == "cash_flow"
        )
        cash_btn.click()
        cash_rows = pd.DataFrame(
            {
                "Category": ["Cash Sales", "Net Cash Flow"],
                "Amount": [Decimal("100.00"), Decimal("100.00")],
                "Type": ["Inflow", "Net"],
            }
        )
        assert compute_pinned_totals(cash_rows, viewer.current_report.get_render_hints(), "Total") is None
        viewer._on_report_finished(cash_rows)
        QApplication.processEvents()
        assert viewer.totals_view.isHidden()
    finally:
        win.close()
        win.deleteLater()


def test_issue_975_stale_report_worker_result_is_ignored(app_fixture, db_session, monkeypatch):
    """Switching reports mid-run increments generation so an older worker completion is discarded."""
    win, viewer = _build_viewer(monkeypatch, "Dark", "en", width=1366, height=768)
    try:
        sales_btn = next(
            b
            for b in viewer.findChildren(QPushButton, "ReportNavItem")
            if b.property("report_id") == "daily_sales_summary"
        )
        sales_btn.click()
        stale_gen = viewer._report_generation
        stale_worker = ReportWorker(viewer.current_report, {}, generation=stale_gen)
        stale_worker.result.connect(viewer._on_report_finished)

        # User switches to another report before stale_worker finishes
        inv_btn = next(
            b
            for b in viewer.findChildren(QPushButton, "ReportNavItem")
            if b.property("report_id") == "inventory_valuation"
        )
        inv_btn.click()
        assert viewer._report_generation > stale_gen

        stale_worker.result.emit(
            pd.DataFrame({"Date": ["2026-10-01"], "Transactions": [1], "Total Sales": [Decimal("99.00")]})
        )
        QApplication.processEvents()

        assert viewer.current_report.id == "inventory_valuation"
        assert viewer._full_df.empty
        assert viewer.totals_view.isHidden()
    finally:
        win.close()
        win.deleteLater()
