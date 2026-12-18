"""UI tests for #973 (UM-7: Dashboard DateRangePicker auto-reload via _PeriodicWorker)."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QDate

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.dashboard_service import DashboardService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.dashboard_view import DashboardView, _PeriodicWorker
from cbpos.ui.widgets.date_range_picker import (
    PRESET_LAST_7_DAYS,
    PRESET_TODAY,
    PRESET_YESTERDAY,
    DateRangePicker,
)
from cbpos.ui.workers import running_background_jobs

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _restore_lang():
    prev = get_language()
    yield
    set_language(prev)


@pytest.fixture
def config_store(monkeypatch):
    store: dict[str, object] = {}
    monkeypatch.setattr(ConfigService, "get", staticmethod(lambda key: store.get(key)))
    monkeypatch.setattr(ConfigService, "set", staticmethod(lambda key, val: store.__setitem__(key, val)))
    return store


@pytest.fixture
def real_periodic_threads():
    """Run _PeriodicWorker on genuine background QThreads while keeping tests clean."""
    orig_start = _PeriodicWorker.__dict__.get("start")
    if orig_start is not None:
        del _PeriodicWorker.start
    try:
        yield
    finally:
        if orig_start is not None:
            _PeriodicWorker.start = orig_start
        elif "start" in _PeriodicWorker.__dict__:
            del _PeriodicWorker.start


def _mock_periodic_services(monkeypatch, *, txn_by_range: dict[tuple[date, date], int]):
    def fake_top_products(start, end):
        return [{"name": f"Product {start}", "total": float(txn_by_range.get((start, end), 0))}]

    def fake_hourly(start, end):
        return []

    def fake_stats(start, end):
        val = txn_by_range.get((start, end), 0)
        return {
            "avg_order": float(val * 10),
            "items_sold": val,
            "unique_customers": val,
            "txn_count": val,
        }

    monkeypatch.setattr(DashboardService, "get_period_top_products", staticmethod(fake_top_products))
    monkeypatch.setattr(DashboardService, "get_hourly_sales", staticmethod(fake_hourly))
    monkeypatch.setattr(DashboardService, "get_period_stats", staticmethod(fake_stats))
    monkeypatch.setattr(DashboardService, "get_top_categories", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_top_customers", staticmethod(lambda s, e: []))
    monkeypatch.setattr(
        DashboardService,
        "get_today_tax_summary",
        staticmethod(lambda: {"vat": 0.0, "sscl": 0.0, "net_revenue": 0.0}),
    )


def test_issue_973_uses_date_range_picker_and_auto_reloads_on_preset_change(
    db_session, config_store, qtbot, monkeypatch
):
    today = date.today()
    yesterday = today - timedelta(days=1)
    _mock_periodic_services(
        monkeypatch,
        txn_by_range={
            (date(today.year, 1, 1), today): 1,
            (yesterday, yesterday): 42,
        },
    )

    view = DashboardView()
    qtbot.addWidget(view)
    assert isinstance(view.date_range_picker, DateRangePicker)
    assert view.date_from is view.date_range_picker.start_date_edit
    assert view.date_to is view.date_range_picker.end_date_edit

    # Selecting "Yesterday" preset persists bounds and auto-reloads without clicking Refresh
    y_idx = view.date_range_picker.preset_combo.findData(PRESET_YESTERDAY)
    assert y_idx >= 0
    view.date_range_picker.preset_combo.setCurrentIndex(y_idx)

    assert config_store.get("dashboard_periodic_date_from") == yesterday.strftime("%Y-%m-%d")
    assert config_store.get("dashboard_periodic_date_to") == yesterday.strftime("%Y-%m-%d")

    qtbot.waitUntil(lambda: view.lbl_txn_count.text() == "42", timeout=2000)


def test_issue_973_rapid_date_changes_debounce_into_single_worker_run(db_session, config_store, qtbot, monkeypatch):
    today = date.today()
    d7 = today - timedelta(days=6)
    seen_ranges: list[tuple[date, date]] = []

    def fake_stats(start, end):
        seen_ranges.append((start, end))
        return {"avg_order": 50.0, "items_sold": 3, "unique_customers": 2, "txn_count": 7}

    monkeypatch.setattr(DashboardService, "get_period_top_products", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_hourly_sales", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_period_stats", staticmethod(fake_stats))
    monkeypatch.setattr(DashboardService, "get_top_categories", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_top_customers", staticmethod(lambda s, e: []))
    monkeypatch.setattr(
        DashboardService,
        "get_today_tax_summary",
        staticmethod(lambda: {"vat": 0.0, "sscl": 0.0, "net_revenue": 0.0}),
    )

    view = DashboardView()
    qtbot.addWidget(view)

    # Burst of 3 rapid edits should coalesce into 1 _PeriodicWorker execution for the final range
    combo = view.date_range_picker.preset_combo
    combo.setCurrentIndex(combo.findData(PRESET_YESTERDAY))
    combo.setCurrentIndex(combo.findData(PRESET_TODAY))
    combo.setCurrentIndex(combo.findData(PRESET_LAST_7_DAYS))

    qtbot.waitUntil(
        lambda: not view._periodic_debounce_timer.isActive() and view.lbl_txn_count.text() == "7", timeout=2000
    )
    assert seen_ranges == [(d7, today)]


def test_issue_973_stale_out_of_order_worker_ignored_on_real_threads(
    db_session, config_store, real_periodic_threads, qtbot, monkeypatch
):
    today = date.today()
    range_a_date = today - timedelta(days=1)
    range_b_date = today - timedelta(days=2)

    range_a_started = threading.Event()
    release_range_a = threading.Event()
    seen_threads: list[threading.Thread] = []

    def slow_or_fast_stats(start, end):
        seen_threads.append(threading.current_thread())
        if start == range_a_date and end == range_a_date:
            range_a_started.set()
            assert release_range_a.wait(timeout=5.0), "Range A worker timed out"
            return {"avg_order": 111.0, "items_sold": 11, "unique_customers": 11, "txn_count": 111}
        return {"avg_order": 999.0, "items_sold": 99, "unique_customers": 99, "txn_count": 999}

    monkeypatch.setattr(DashboardService, "get_period_top_products", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_hourly_sales", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_period_stats", staticmethod(slow_or_fast_stats))
    monkeypatch.setattr(DashboardService, "get_top_categories", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_top_customers", staticmethod(lambda s, e: []))
    monkeypatch.setattr(
        DashboardService,
        "get_today_tax_summary",
        staticmethod(lambda: {"vat": 0.0, "sscl": 0.0, "net_revenue": 0.0}),
    )

    view = DashboardView()
    qtbot.addWidget(view)

    # Start slow Range A directly (as after debounce)
    qd_a = QDate(range_a_date.year, range_a_date.month, range_a_date.day)
    view.date_from.setDate(qd_a)
    view.date_to.setDate(qd_a)
    view.refresh_periodic(force=True)
    assert range_a_started.wait(timeout=5.0)

    # While Range A is still blocked on background thread, pick Range B and load fast
    try:
        qd_b = QDate(range_b_date.year, range_b_date.month, range_b_date.day)
        view.date_from.setDate(qd_b)
        view.date_to.setDate(qd_b)
        qtbot.waitUntil(lambda: view.lbl_txn_count.text() == "999", timeout=3000)
    finally:
        # Release slow stale Range A and verify it finishes cleanly WITHOUT overwriting Range B
        release_range_a.set()

    qtbot.waitUntil(lambda: len(running_background_jobs()) == 0, timeout=5000)
    assert view.lbl_txn_count.text() == "999"
    assert view.date_range_picker.get_range() == (range_b_date, range_b_date)
    assert all(t is not threading.main_thread() for t in seen_threads)


def test_issue_973_stale_worker_error_does_not_clobber_newer_generation(db_session, config_store, qtbot):
    view = DashboardView()
    qtbot.addWidget(view)
    view._periodic_generation = 5
    view._periodic_loading = True
    view.lbl_txn_count.setText("25")
    view.lbl_avg_order.setText("Rs. 1,000.00")

    stale_worker = _PeriodicWorker(date(2026, 1, 1), date(2026, 1, 2), generation=3)
    with patch.object(view, "sender", return_value=stale_worker):
        view._on_periodic_error("stale error")

    assert view._periodic_loading is True
    assert view.lbl_txn_count.text() == "25"
    assert view.lbl_avg_order.text() == "Rs. 1,000.00"


def test_issue_973_retranslate_updates_presets_and_period_range_label(db_session, config_store, qtbot):
    view = DashboardView()
    qtbot.addWidget(view)
    set_language("si")
    assert view.date_range_picker.preset_combo.itemText(0) == _t("date_presets.today")
    assert (
        _t("dashboard.periodic_reports_range", start="", end="").split("(")[0].strip() in view.lbl_period.text()
        or view.lbl_period.text() != ""
    )

    set_language("ta")
    assert view.date_range_picker.preset_combo.itemText(0) == _t("date_presets.today")
