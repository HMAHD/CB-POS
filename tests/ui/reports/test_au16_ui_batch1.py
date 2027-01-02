"""UI regression tests for AU16 Batch 1 (R25, OPT-01, OPT-04, T05, OPT-20, OPT-21)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest
from PyQt6.QtCore import QDate, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication
from sqlalchemy import event

from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import Role, Sale, User
from cbpos.core.reports.base_report import MONEY, TEXT, report_columns
from cbpos.core.services.dashboard_service import DashboardService
from cbpos.core.services.tax_service import TaxService
from cbpos.ui.views.dashboard_view import DashboardView, _YearlyWorker
from cbpos.ui.views.reports import report_viewer as rv
from cbpos.ui.views.reports.pandas_model import PandasModel

pytestmark = pytest.mark.usefixtures("qapp")


def _count_selects(fn):
    engine = Database().engine
    selects: list[str] = []

    def _listener(_conn, _cursor, statement, _params, _ctx, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        return fn(), selects
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


def test_r25_dashboard_hourly_chart_keeps_negative_hours_with_positive(db_session, qtbot):
    view = DashboardView()
    qtbot.addWidget(view)

    hourly = [{"hour": h, "label": f"{h}h", "total": Decimal("0")} for h in range(24)]
    hourly[10]["total"] = Decimal("50.00")
    hourly[14]["total"] = Decimal("-20.00")
    hourly[23]["total"] = Decimal("20.00")

    view._on_periodic_ready(
        products=[],
        hourly=hourly,
        stats={"avg_order": Decimal("25.00"), "items_sold": Decimal("2"), "unique_customers": 1, "txn_count": 2},
        categories=[],
        customers=[],
        tax_summary={"vat": Decimal("0"), "sscl": Decimal("0"), "net_revenue": Decimal("50.00")},
    )

    chart_labels = [d["label"] for d in view.hourly_chart._data]
    chart_values = [d["value"] for d in view.hourly_chart._data]
    assert chart_labels == ["10h", "14h", "23h"]
    assert chart_values == [50.0, -20.0, 20.0]
    assert sum(chart_values) == 50.0


def test_opt01_yearly_worker_runs_single_monthly_select(db_session):
    role = Role(name="OPT01UIRole")
    db_session.add(role)
    db_session.flush()
    user = User(username="opt01_ui_user", pin_hash="h", role=role, is_active=True)
    db_session.add(user)
    db_session.flush()
    db_session.add(
        Sale(
            document_number="OPT01-UI-1",
            date=datetime(2026, 4, 15, 11, 0, 0),
            total_amount=Decimal("400.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
        )
    )
    db_session.commit()

    worker = _YearlyWorker(2026)
    results = []
    worker.loaded.connect(lambda m, s: results.append((m, s)))

    _, selects = _count_selects(worker.run)
    assert len(selects) == 1, f"Expected 1 SELECT in _YearlyWorker, got {len(selects)}"
    assert len(results) == 1
    monthly, summary = results[0]
    assert len(monthly) == 12
    assert summary["total"] == Decimal("400.00")
    assert summary["top_month_name"] == "April"


def test_opt04_dashboard_skips_tax_query_when_hidden_and_refreshes_on_reenable(db_session, qtbot, monkeypatch):
    view = DashboardView()
    qtbot.addWidget(view)

    tax_calls = 0

    def _fake_tax():
        nonlocal tax_calls
        tax_calls += 1
        return {"vat": Decimal("18.00"), "sscl": Decimal("2.50"), "net_revenue": Decimal("100.00")}

    monkeypatch.setattr(DashboardService, "get_today_tax_summary", staticmethod(_fake_tax))
    monkeypatch.setattr(DashboardService, "get_period_top_products", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_hourly_sales", staticmethod(lambda s, e: []))
    monkeypatch.setattr(
        DashboardService,
        "get_period_stats",
        staticmethod(
            lambda s, e: {"avg_order": Decimal("0"), "items_sold": Decimal("0"), "unique_customers": 0, "txn_count": 0}
        ),
    )
    monkeypatch.setattr(DashboardService, "get_top_categories", staticmethod(lambda s, e: []))
    monkeypatch.setattr(DashboardService, "get_top_customers", staticmethod(lambda s, e: []))
    monkeypatch.setattr(
        DashboardService,
        "get_monthly_sales",
        staticmethod(lambda y: [{"month": m, "label": str(m), "total": Decimal("0")} for m in range(1, 13)]),
    )

    # Hidden / VAT inactive -> tax query skipped
    monkeypatch.setattr(TaxService, "is_vat_active", staticmethod(lambda: False))
    view.refresh_all()
    assert view.tax_today_panel.isHidden() is True
    assert tax_calls == 0

    # Re-enabled / VAT active -> tax query runs and labels update
    monkeypatch.setattr(TaxService, "is_vat_active", staticmethod(lambda: True))
    view.refresh_all()
    assert view.tax_today_panel.isHidden() is False
    assert tax_calls == 1
    assert "18" in view.lbl_tax_vat.text()
    assert "100" in view.lbl_net_revenue.text()


class _ManualReportWorker(QObject):
    result = pyqtSignal(object)
    error = pyqtSignal(str)
    instances: list[_ManualReportWorker] = []

    def __init__(self, report, filters, user=None, generation: int = 0, filter_summary: str = ""):
        super().__init__()
        self.report = report
        self.filters = filters
        self.user = user
        self.generation = generation
        self.filter_summary = filter_summary
        self.started = False
        _ManualReportWorker.instances.append(self)

    def start(self):
        self.started = True


def test_t05_filter_change_marks_stale_and_locks_export_to_result_snapshot(db_session, qtbot, monkeypatch):
    _ManualReportWorker.instances = []
    monkeypatch.setattr(rv, "ReportWorker", _ManualReportWorker)
    monkeypatch.setattr(rv, "start_background_job", lambda w: w.start())
    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a, **k: True)

    fake_report = SimpleNamespace(
        id="fake_t05",
        name="Fake T05",
        category="sales",
        get_filter_definitions=lambda: [
            {
                "name": "date_range",
                "type": "date_range",
                "label": "Date Range",
                "default_start": date(2026, 1, 1),
                "default_end": date(2026, 1, 10),
            }
        ],
        get_render_hints=lambda: {"columns": report_columns({"Label": TEXT, "Amount": MONEY})},
        get_summary=lambda _df: [],
    )

    view = rv.ReportViewer()
    qtbot.addWidget(view)
    monkeypatch.setattr(view.registry, "get_report_by_id", lambda rid: fake_report if rid == "fake_t05" else None)

    view._on_nav_clicked("fake_t05")
    assert len(_ManualReportWorker.instances) == 1
    w1 = _ManualReportWorker.instances[0]
    df1 = pd.DataFrame([{"Label": "Range A", "Amount": Decimal("100.00")}])
    w1.result.connect(view._on_report_finished)
    w1.error.connect(view._on_report_error)
    w1.result.emit(df1)

    assert view._result_stale is False
    assert view.btn_export_excel.isEnabled() is True
    assert view.btn_export_pdf.isEnabled() is True
    assert view.btn_print.isEnabled() is True
    assert view.btn_email.isEnabled() is True
    assert view._build_export_context().filter_summary == "2026-01-01 - 2026-01-10"

    # Now user changes filter to Range B (triggers range_changed -> _schedule_auto_run)
    picker = view.filter_widget.inputs["date_range"]["picker"]
    picker.start_date_edit.setDate(QDate(2026, 2, 1))
    picker.end_date_edit.setDate(QDate(2026, 2, 10))

    # Immediately stale: exports/print/email disabled and export snapshot stays Range A
    assert view._result_stale is True
    assert view.btn_export_excel.isEnabled() is False
    assert view.btn_export_pdf.isEnabled() is False
    assert view.btn_print.isEnabled() is False
    assert view.btn_email.isEnabled() is False
    assert view._build_export_context().filter_summary == "2026-01-01 - 2026-01-10"

    # Attempting to export/print/email while stale does nothing
    with patch.object(rv.QFileDialog, "getSaveFileName") as mock_dlg:
        view.export_excel()
        view.export_pdf()
        mock_dlg.assert_not_called()

    # Wait for debounce to kick off worker 2 for Range B
    qtbot.waitUntil(lambda: len(_ManualReportWorker.instances) == 2, timeout=2000)
    w2 = _ManualReportWorker.instances[1]

    # Even while w2 is running, still stale and old snapshot intact
    assert view._result_stale is True
    assert view.btn_export_excel.isEnabled() is False
    assert view._build_export_context().filter_summary == "2026-01-01 - 2026-01-10"

    # Late emission from w1 must be ignored
    w1.result.emit(pd.DataFrame([{"Label": "Stale A", "Amount": Decimal("999.00")}]))
    assert view._result_stale is True
    assert view._full_df.iloc[0]["Label"] == "Range A"

    # When w2 completes, output becomes fresh and snapshot updates to Range B
    df2 = pd.DataFrame([{"Label": "Range B", "Amount": Decimal("250.00")}])
    w2.result.emit(df2)
    assert view._result_stale is False
    assert view.btn_export_excel.isEnabled() is True
    assert view._full_df.iloc[0]["Label"] == "Range B"
    assert view._build_export_context().filter_summary == "2026-02-01 - 2026-02-10"


def test_opt20_opt21_pandas_model_caches_totals_fonts_and_skips_unused_roles(qtbot):
    df = pd.DataFrame(
        [
            {"Invoice #": "INV-1", "Amount": Decimal("100.00")},
            {"Invoice #": "INV-2", "Amount": Decimal("200.00")},
            {"Invoice #": "TOTAL", "Amount": Decimal("300.00")},
        ]
    )
    hints = {
        "columns": report_columns({"Invoice #": TEXT, "Amount": MONEY}),
        "total_row_column": "Invoice #",
        "total_row_values": ["TOTAL"],
    }
    model = PandasModel(df, render_hints=hints)

    # OPT-20: precomputed total rows
    assert model._total_rows == frozenset({2})
    assert model._is_total_row(2) is True
    assert model._is_total_row(0) is False
    assert model.data(model.index(2, 0), Qt.ItemDataRole.BackgroundRole) is not None
    assert model.data(model.index(0, 0), Qt.ItemDataRole.BackgroundRole) is None

    # OPT-21: unused role returns None early without touching underlying DataFrame values
    class _ExplodingFrame:
        shape = model._data.shape

        @property
        def iloc(self):
            raise AssertionError("iloc should not be touched for unused role")

        @property
        def iat(self):
            raise AssertionError("iat should not be touched for unused role")

    real_df = model._data
    idx = model.index(0, 0)
    model._data = _ExplodingFrame()
    try:
        assert model.data(idx, Qt.ItemDataRole.ToolTipRole) is None
        assert model.data(idx, Qt.ItemDataRole.StatusTipRole) is None
    finally:
        model._data = real_df

    # OPT-21: numeric font reused across calls, invalidated when app font changes
    f1 = model.data(model.index(0, 1), Qt.ItemDataRole.FontRole)
    f2 = model.data(model.index(1, 1), Qt.ItemDataRole.FontRole)
    assert f1 is f2
    ft = model.data(model.index(2, 1), Qt.ItemDataRole.FontRole)
    assert ft.bold() is True

    app = QApplication.instance()
    orig_font = app.font()
    try:
        new_font = QFont(orig_font)
        new_font.setPointSize(orig_font.pointSize() + 2)
        app.setFont(new_font)
        f3 = model.data(model.index(0, 1), Qt.ItemDataRole.FontRole)
        assert f3 is not f1
        assert f3.pointSize() == new_font.pointSize()
    finally:
        app.setFont(orig_font)
