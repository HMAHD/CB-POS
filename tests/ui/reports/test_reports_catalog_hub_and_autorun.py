"""Tests for Reports Catalog Hub -> Full-Width Report redesign, transparent DateRangePicker, and auto-run."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from PyQt6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QMessageBox, QPushButton, QWidget

from cbpos.core.reports import register_all_reports
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.report_service import ReportService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.reports.filter_widget import FilterWidget
from cbpos.ui.views.reports.report_viewer import ReportViewer

pytestmark = [pytest.mark.usefixtures("qapp", "db_session")]


@pytest.fixture(autouse=True)
def _restore_lang_and_favs():
    orig_lang = get_language()
    orig_favs = ConfigService.get("favorite_reports")
    yield
    set_language(orig_lang)
    ConfigService.set("favorite_reports", orig_favs if isinstance(orig_favs, list) else [])


def _make_sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Date": ["2026-12-24", "2026-12-25"],
            "Transactions": [10, 12],
            "Total Sales": [Decimal("1500.00"), Decimal("2000.00")],
        }
    )


def _open_card(viewer: ReportViewer, report_id: str) -> None:
    btn = next(b for b in viewer.findChildren(QPushButton, "ReportNavItem") if b.property("report_id") == report_id)
    btn.click()
    QApplication.processEvents()


def test_starts_on_catalog_hub_and_opens_full_width_detail(monkeypatch):
    register_all_reports()
    monkeypatch.setattr(ReportService, "run", lambda *_a, **_k: _make_sample_df())

    win = QWidget()
    layout = QHBoxLayout(win)
    layout.setContentsMargins(0, 0, 0, 0)
    viewer = ReportViewer()
    layout.addWidget(viewer, 1)
    win.resize(1366, 768)
    win.show()
    QApplication.processEvents()

    try:
        assert viewer.main_stack.currentWidget() is viewer.hub_page
        _open_card(viewer, "daily_sales_summary")

        assert viewer.main_stack.currentWidget() is viewer.detail_page
        assert viewer.detail_page.width() >= viewer.width() - 4

        viewer.btn_back.click()
        QApplication.processEvents()
        assert viewer.main_stack.currentWidget() is viewer.hub_page
        assert viewer.current_report is None
    finally:
        win.close()
        win.deleteLater()


def test_hub_search_and_category_pills_filter_cards():
    register_all_reports()
    ConfigService.set("favorite_reports", ["daily_sales_summary"])
    viewer = ReportViewer()
    viewer.resize(1120, 768)
    viewer.show()
    QApplication.processEvents()

    try:
        # Filter by search query
        viewer.hub_search.setText("inventory")
        QApplication.processEvents()
        matched_ids = {b.property("report_id") for b in viewer.findChildren(QPushButton, "ReportNavItem")}
        assert "inventory_valuation" in matched_ids
        assert "daily_sales_summary" not in matched_ids

        # Unmatched query shows empty search message
        viewer.hub_search.setText("zzz_nonexistent_report_zzz")
        QApplication.processEvents()
        assert viewer.findChildren(QPushButton, "ReportNavItem") == []
        assert viewer.hub_empty_search_label is not None
        assert not viewer.hub_empty_search_label.isHidden()

        # Clear search and test category pill filtering
        viewer.hub_search.clear()
        QApplication.processEvents()
        pills = viewer.findChildren(QPushButton, "ReportHubCatPill")
        inv_pill = next(p for p in pills if p.property("category_id") == "inventory")
        inv_pill.click()
        QApplication.processEvents()
        cat_ids = {b.property("report_id") for b in viewer.findChildren(QPushButton, "ReportNavItem")}
        assert cat_ids == {"inventory_valuation", "low_stock"}

        # Back to "all" restores Favorites + all categories
        pills = viewer.findChildren(QPushButton, "ReportHubCatPill")
        all_pill = next(p for p in pills if p.property("category_id") == "all")
        all_pill.click()
        QApplication.processEvents()
        all_ids = {b.property("report_id") for b in viewer.findChildren(QPushButton, "ReportNavItem")}
        assert "daily_sales_summary" in all_ids
        assert "inventory_valuation" in all_ids
        assert "profit_loss" in all_ids
    finally:
        viewer.close()
        viewer.deleteLater()


def test_header_quick_switcher_switches_report_and_autoruns(monkeypatch):
    register_all_reports()
    called_ids: list[str] = []

    def _fake_run(report_id, _filters, user=None):
        called_ids.append(report_id)
        return _make_sample_df()

    monkeypatch.setattr(ReportService, "run", _fake_run)
    viewer = ReportViewer()
    viewer.resize(1120, 768)
    viewer.show()
    QApplication.processEvents()

    try:
        _open_card(viewer, "daily_sales_summary")
        assert viewer.current_report.id == "daily_sales_summary"
        assert viewer.report_switcher.objectName() == "ReportQuickSwitcher"
        assert isinstance(viewer.report_switcher, QComboBox)
        assert viewer.report_switcher.currentData() == "daily_sales_summary"
        assert called_ids[-1] == "daily_sales_summary"

        target_idx = viewer.report_switcher.findData("low_stock")
        assert target_idx >= 0
        viewer.report_switcher.setCurrentIndex(target_idx)
        QApplication.processEvents()

        assert viewer.main_stack.currentWidget() is viewer.detail_page
        assert viewer.current_report.id == "low_stock"
        assert called_ids[-1] == "low_stock"
    finally:
        viewer.close()
        viewer.deleteLater()


def test_no_run_button_and_filter_change_debounces_autorun(qtbot, monkeypatch):
    register_all_reports()
    calls: list[dict] = []

    def _fake_run(report_id, filters, user=None):
        calls.append({"report_id": report_id, "filters": filters})
        return _make_sample_df()

    monkeypatch.setattr(ReportService, "run", _fake_run)
    viewer = ReportViewer()
    viewer.resize(1120, 768)
    viewer.show()
    QApplication.processEvents()

    try:
        assert not hasattr(viewer, "btn_run")
        assert viewer.findChild(QPushButton, "RunReportBtn") is None

        # Opening a report auto-runs immediately
        _open_card(viewer, "daily_sales_summary")
        assert len(calls) == 1
        assert viewer.content_stack.currentIndex() == 1

        # User-driven change on DateRangePicker triggers debounced reload
        from PyQt6.QtCore import QDate

        picker = viewer.filter_widget.inputs["date_range"]["picker"]
        picker.start_date_edit.setDate(QDate(2026, 12, 1))
        picker.end_date_edit.setDate(QDate(2026, 12, 10))
        assert viewer._filter_reload_timer.isActive()
        qtbot.waitUntil(lambda: len(calls) == 2, timeout=2000)
        assert calls[1]["filters"]["date_range"]["start"] == date(2026, 12, 1)
        assert calls[1]["filters"]["date_range"]["end"] == date(2026, 12, 10)

        # Switching language preserves filter values and does NOT trigger spurious reload
        count_before_lang = len(calls)
        set_language("si")
        QApplication.processEvents()
        assert not viewer._filter_reload_timer.isActive()
        assert len(calls) == count_before_lang
    finally:
        viewer.close()
        viewer.deleteLater()


def test_filter_group_and_transparent_qss_rules():
    fw = FilterWidget()
    fw.build_filters([{"type": "date_range", "name": "date_range", "label": "Date Range"}])
    picker = fw.inputs["date_range"]["picker"]
    assert picker.objectName() == "ReportDateRangePicker"
    assert picker.parentWidget().objectName() == "ReportFilterGroup"

    root = Path(__file__).resolve().parents[3]
    for qss_name in ("dark.qss", "light.qss"):
        qss = (root / "cbpos" / "ui" / "styles" / qss_name).read_text(encoding="utf-8")
        assert "#ReportFilterBar QWidget#ReportFilterGroup" in qss
        assert "#ReportFilterBar QWidget#ReportDateRangePicker" in qss
        assert "#ReportFilterBar QLabel#DateRangeSeparator" in qss
        assert "#RunReportBtn" not in qss


def test_empty_result_shows_inline_empty_state_without_modal(monkeypatch):
    register_all_reports()
    monkeypatch.setattr(ReportService, "run", lambda *_a, **_k: pd.DataFrame())
    info_mock = MagicMock()
    monkeypatch.setattr(QMessageBox, "information", info_mock)

    viewer = ReportViewer()
    viewer.resize(1120, 768)
    viewer.show()
    QApplication.processEvents()

    try:
        _open_card(viewer, "daily_sales_summary")
        info_mock.assert_not_called()
        assert viewer.content_stack.currentIndex() == 0
        assert viewer.empty_state_widget._title_label.text() == _t("report_viewer.no_data_title")
        assert viewer.empty_state_widget._subtitle_label.text() == _t("report_viewer.no_data")
    finally:
        viewer.close()
        viewer.deleteLater()


def test_report_viewer_has_no_gc_reference_cycles():
    """Closing/deleting ReportViewer must collect cleanly with no reference cycle."""
    import gc
    import weakref

    register_all_reports()
    gc.collect()
    gc.disable()
    try:
        viewer = ReportViewer()
        ref = weakref.ref(viewer)
        viewer.deleteLater()
        del viewer
        QApplication.processEvents()
        assert ref() is None, "ReportViewer retained a GC reference cycle (likely signal lambda capture)"
    finally:
        gc.enable()
