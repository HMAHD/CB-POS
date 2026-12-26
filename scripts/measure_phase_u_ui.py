"""Measure Phase U UI construction, activation, blocking, and worker seams."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from typing import Any
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PyQt6.QtCore import PYQT_VERSION_STR, QEvent, QEventLoop, QObject, QTimer, qVersion  # noqa: E402
from PyQt6.QtGui import QFont  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402


@dataclass(frozen=True)
class DurationSummary:
    """Summary of one deterministic duration sample set."""

    sample_count: int
    median_ms: float
    p95_ms: float
    minimum_ms: float
    maximum_ms: float
    samples_ms: tuple[float, ...]


@dataclass(frozen=True)
class EventLoopMeasurement:
    """Observed action duration and Qt heartbeat gap."""

    action_ms: float
    maximum_gap_ms: float
    heartbeat_count: int


@dataclass(frozen=True)
class WorkerMeasurement:
    """Observed terminal state and lifetime for one Qt worker."""

    completed: bool
    timed_out: bool
    lifetime_ms: float


@dataclass
class QueryCounter:
    """Mutable statement counter yielded by :func:`count_queries`."""

    count: int = 0


def summarize_durations(samples_ms: Sequence[float]) -> DurationSummary:
    """Return median and nearest-rank p95 for a non-empty sample set."""
    if not samples_ms:
        raise ValueError("at least one duration sample is required")
    ordered = tuple(sorted(round(float(sample), 6) for sample in samples_ms))
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return DurationSummary(
        sample_count=len(ordered),
        median_ms=round(float(median(ordered)), 6),
        p95_ms=ordered[p95_index],
        minimum_ms=ordered[0],
        maximum_ms=ordered[-1],
        samples_ms=tuple(round(float(sample), 6) for sample in samples_ms),
    )


def _measure_repetitions(action: Callable[[], Any], repetitions: int, clock: Callable[[], float]) -> DurationSummary:
    if repetitions < 1:
        raise ValueError("repetitions must be at least 1")
    samples: list[float] = []
    for _ in range(repetitions):
        started = clock()
        action()
        samples.append((clock() - started) * 1000)
    return summarize_durations(samples)


def measure_construction(
    factory: Callable[[], Any],
    repetitions: int,
    *,
    clock: Callable[[], float] = perf_counter,
) -> DurationSummary:
    """Measure repeated calls to a widget factory."""
    return _measure_repetitions(factory, repetitions, clock)


def measure_activation(
    widget: Any,
    repetitions: int,
    *,
    clock: Callable[[], float] = perf_counter,
) -> DurationSummary:
    """Measure repeated calls to a widget's public ``on_activated`` seam."""
    activation = getattr(widget, "on_activated", None)
    if not callable(activation):
        raise TypeError("widget does not expose callable on_activated()")
    return _measure_repetitions(activation, repetitions, clock)


@contextmanager
def count_queries(engine: Engine) -> Iterator[QueryCounter]:
    """Count SQL statements emitted by one SQLAlchemy engine inside a context."""
    counter = QueryCounter()

    def before_cursor_execute(*_args: Any, **_kwargs: Any) -> None:
        counter.count += 1

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def measure_event_loop(
    action: Callable[[], Any],
    heartbeat_ms: int,
    *,
    clock: Callable[[], float] = perf_counter,
) -> EventLoopMeasurement:
    """Measure one synchronous action and the largest surrounding Qt heartbeat gap."""
    if heartbeat_ms < 1:
        raise ValueError("heartbeat_ms must be at least 1")
    app = QApplication.instance()
    if app is None:
        raise RuntimeError("QApplication must exist before measuring the event loop")

    timestamps = [clock()]
    timer = QTimer()
    timer.setInterval(heartbeat_ms)
    timer.timeout.connect(lambda: timestamps.append(clock()))
    max_wait_ms = max(heartbeat_ms * 100, 5000)

    def _wait_for_timestamps(target_count: int) -> None:
        if len(timestamps) >= target_count:
            return
        loop = QEventLoop()
        deadline = QTimer()
        deadline.setSingleShot(True)

        def _check() -> None:
            if len(timestamps) >= target_count and loop.isRunning():
                loop.quit()

        timer.timeout.connect(_check)
        deadline.timeout.connect(loop.quit)
        deadline.start(max_wait_ms)
        try:
            if len(timestamps) < target_count:
                loop.exec()
        finally:
            deadline.stop()
            try:
                timer.timeout.disconnect(_check)
            except TypeError:
                pass

    timer.start()
    try:
        # Ensure at least one heartbeat tick fires before running action()
        _wait_for_timestamps(2)
        started = clock()
        try:
            action()
        finally:
            finished = clock()
        # Ensure at least one additional heartbeat tick fires after action()
        _wait_for_timestamps(len(timestamps) + 1)
    finally:
        timer.stop()
        app.processEvents()

    gaps_ms = [(later - earlier) * 1000 for earlier, later in pairwise(timestamps)]
    return EventLoopMeasurement(
        action_ms=round((finished - started) * 1000, 6),
        maximum_gap_ms=round(max(gaps_ms, default=0.0), 6),
        heartbeat_count=max(0, len(timestamps) - 1),
    )


def measure_worker(
    worker: QObject,
    timeout_ms: int,
    *,
    clock: Callable[[], float] = perf_counter,
) -> WorkerMeasurement:
    """Start a Qt worker and observe its ``finished`` signal or timeout."""
    if timeout_ms < 1:
        raise ValueError("timeout_ms must be at least 1")
    finished_signal = getattr(worker, "finished", None)
    start = getattr(worker, "start", None)
    if finished_signal is None or not callable(start):
        raise TypeError("worker must expose start() and a finished signal")

    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    state = {"completed": False, "timed_out": False}

    def on_finished() -> None:
        state["completed"] = True
        loop.quit()

    def on_timeout() -> None:
        state["timed_out"] = True
        loop.quit()

    finished_signal.connect(on_finished)
    timeout.timeout.connect(on_timeout)
    started = clock()
    try:
        timeout.start(timeout_ms)
        start()
        if not state["completed"]:
            loop.exec()
    finally:
        timeout.stop()
        try:
            finished_signal.disconnect(on_finished)
        except (RuntimeError, TypeError):
            pass
    lifetime_ms = (clock() - started) * 1000
    return WorkerMeasurement(
        completed=state["completed"],
        timed_out=state["timed_out"],
        lifetime_ms=round(lifetime_ms, 6),
    )


def serialize_baseline(payload: dict[str, Any]) -> str:
    """Serialize baseline evidence deterministically."""
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_baseline(path: Path, payload: dict[str, Any]) -> None:
    """Write stable UTF-8 JSON evidence."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(serialize_baseline(payload), encoding="utf-8")


def _current_sha() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=PROJECT_ROOT,
        text=True,
    ).strip()


def _cleanup_widget(app: QApplication, widget: QWidget) -> None:
    """Drain registered jobs before deleting one measured widget tree."""
    from cbpos.ui.workers import wait_for_background_jobs

    app.processEvents()
    wait_for_background_jobs(3000)
    widget.hide()
    widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _query_metrics(samples: Sequence[int]) -> tuple[float, int]:
    ordered = sorted(samples)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(float(median(ordered)), 3), ordered[p95_index]


def _duration_row(
    name: str,
    category: str,
    source: str,
    stats: DurationSummary,
    query_samples: Sequence[int],
    *,
    evidence_kind: str = "measured-local",
    event_loop_gap_ms: float | None = None,
    event_loop_gap_p95_ms: float | None = None,
    worker_lifetime_ms: float | None = None,
    reload_count: int = 0,
    notes: str = "",
) -> dict[str, Any]:
    query_median, query_p95 = _query_metrics(query_samples or [0])
    return {
        "name": name,
        "category": category,
        "evidence_kind": evidence_kind,
        "source": source,
        "sample_count": stats.sample_count,
        "median_ms": stats.median_ms,
        "p95_ms": stats.p95_ms,
        "query_count": query_median,
        "query_count_p95": query_p95,
        "event_loop_gap_ms": event_loop_gap_ms,
        "event_loop_gap_p95_ms": event_loop_gap_p95_ms,
        "worker_lifetime_ms": worker_lifetime_ms,
        "reload_count": reload_count,
        "notes": notes,
    }


def _measure_action(
    action: Callable[[], Any],
    engine: Engine,
    repetitions: int,
    app: QApplication,
) -> tuple[DurationSummary, list[int]]:
    action()
    app.processEvents()
    durations: list[float] = []
    queries: list[int] = []
    for _ in range(repetitions):
        with count_queries(engine) as counter:
            started = perf_counter()
            action()
            durations.append((perf_counter() - started) * 1000)
        queries.append(counter.count)
        app.processEvents()
    return summarize_durations(durations), queries


def _measure_factory(
    factory: Callable[[], QWidget],
    engine: Engine,
    repetitions: int,
    app: QApplication,
) -> tuple[DurationSummary, list[int]]:
    warmup = factory()
    _cleanup_widget(app, warmup)
    durations: list[float] = []
    queries: list[int] = []
    for _ in range(repetitions):
        with count_queries(engine) as counter:
            started = perf_counter()
            widget = factory()
            durations.append((perf_counter() - started) * 1000)
        queries.append(counter.count)
        _cleanup_widget(app, widget)
    return summarize_durations(durations), queries


def _measure_management_first_entry(
    index: int,
    engine: Engine,
    repetitions: int,
    app: QApplication,
) -> tuple[DurationSummary, list[int]]:
    from cbpos.ui.views.management_view import ManagementView

    if index == 0:
        return _measure_factory(ManagementView, engine, repetitions, app)

    def sample() -> tuple[float, int]:
        view = ManagementView()
        app.processEvents()
        with count_queries(engine) as counter:
            started = perf_counter()
            view.switch_tab(index)
            elapsed_ms = (perf_counter() - started) * 1000
        _cleanup_widget(app, view)
        return elapsed_ms, counter.count

    sample()
    measured = [sample() for _ in range(repetitions)]
    return summarize_durations([duration for duration, _queries in measured]), [
        queries for _duration, queries in measured
    ]


def _measure_management_repeat_entry(
    index: int,
    engine: Engine,
    repetitions: int,
    app: QApplication,
) -> tuple[DurationSummary, list[int], int]:
    from cbpos.ui.components.activation import Activatable
    from cbpos.ui.views.management_view import ManagementView

    view = ManagementView()
    if index != 0:
        view.switch_tab(index)
    app.processEvents()
    widget = view._view_widgets[index]
    stats, queries = _measure_action(lambda: view.switch_tab(index), engine, repetitions, app)
    reload_count = repetitions if isinstance(widget, Activatable) else 0
    _cleanup_widget(app, view)
    return stats, queries, reload_count


def _safe_blocking_row(
    name: str,
    source: str,
    repetitions: int,
    heartbeat_ms: int,
    delay_ms: int = 50,
) -> dict[str, Any]:
    measure_event_loop(lambda: sleep(delay_ms / 1000), heartbeat_ms)
    measurements = [measure_event_loop(lambda: sleep(delay_ms / 1000), heartbeat_ms) for _ in range(repetitions)]
    action_stats = summarize_durations([result.action_ms for result in measurements])
    gap_stats = summarize_durations([result.maximum_gap_ms for result in measurements])
    return _duration_row(
        name,
        "synchronous-seam-model",
        source,
        action_stats,
        [0] * repetitions,
        evidence_kind="safe-double-model",
        event_loop_gap_ms=gap_stats.median_ms,
        event_loop_gap_p95_ms=gap_stats.p95_ms,
        notes=(
            f"A deliberate {delay_ms} ms safe double models the traced synchronous call. "
            "This proves event-loop blocking shape, not production database or network latency."
        ),
    )


def _measure_worker_factory(
    name: str,
    source: str,
    factory: Callable[[], QObject],
    engine: Engine,
    repetitions: int,
    app: QApplication,
    *,
    evidence_kind: str,
    notes: str,
) -> dict[str, Any]:
    warmup = factory()
    warmup_result = measure_worker(warmup, timeout_ms=5000)
    if not warmup_result.completed:
        raise RuntimeError(f"worker warmup did not complete: {name}")
    app.processEvents()

    lifetimes: list[float] = []
    queries: list[int] = []
    for _ in range(repetitions):
        worker = factory()
        with count_queries(engine) as counter:
            result = measure_worker(worker, timeout_ms=5000)
        if not result.completed:
            raise RuntimeError(f"worker did not complete: {name}")
        lifetimes.append(result.lifetime_ms)
        queries.append(counter.count)
        app.processEvents()
    stats = summarize_durations(lifetimes)
    return _duration_row(
        name,
        "worker-lifetime",
        source,
        stats,
        queries,
        evidence_kind=evidence_kind,
        worker_lifetime_ms=stats.median_ms,
        notes=notes,
    )


def collect_baseline(repetitions: int, heartbeat_ms: int, baseline_sha: str) -> dict[str, Any]:
    """Collect the provisional SQLite/offscreen Phase U performance baseline."""
    if repetitions < 10:
        raise ValueError("at least 10 measured repetitions are required")

    from cbpos.core.database import Database
    from cbpos.core.reports import register_all_reports
    from cbpos.core.reports.registry import ReportRegistry
    from cbpos.core.services.hardware_test_service import HardwareTestResult, HardwareTestService
    from cbpos.core.services.report_service import ReportService
    from cbpos.core.services.theme_service import ThemeService
    from cbpos.core.services.update_service import UpdateService
    from cbpos.infrastructure.resource_loader import ResourceLoader
    from cbpos.ui.dialogs.update_dialog import _CheckThread
    from cbpos.ui.main_window import MainWindow
    from cbpos.ui.views.login_view import LoginView
    from cbpos.ui.views.management_view import ManagementView
    from cbpos.ui.views.reports.report_viewer import ReportWorker
    from cbpos.ui.views.sales_view import SalesView
    from cbpos.ui.views.settings_view import SettingsView
    from cbpos.ui.workers import DrawerTestWorker, PrinterTestWorker

    database = Database()
    engine = database.engine
    register_all_reports()
    app = QApplication.instance() or QApplication(sys.argv)
    primary_font = ResourceLoader.load_fonts()
    font = QFont(primary_font, 10)
    font.setFamilies(ResourceLoader.get_font_families())
    app.setFont(font)
    ThemeService.set_stylesheet_handler(app.setStyleSheet)
    ThemeService.apply_theme("Dark")

    rows: list[dict[str, Any]] = []
    construction_targets: tuple[tuple[str, Callable[[], QWidget], str], ...] = (
        ("main_window", MainWindow, "cbpos/ui/main_window.py:36-144"),
        ("login", LoginView, "cbpos/ui/views/login_view.py"),
        ("sales", SalesView, "cbpos/ui/views/sales_view.py:91-761"),
        ("management_shell_dashboard", ManagementView, "cbpos/ui/views/management_view.py:49-74"),
        ("settings_eager_all_pages", SettingsView, "cbpos/ui/views/settings_view.py:67-259"),
    )
    for label, factory, source in construction_targets:
        stats, queries = _measure_factory(factory, engine, repetitions, app)
        rows.append(
            _duration_row(
                f"construction/{label}",
                "construction",
                source,
                stats,
                queries,
                notes="Constructor return boundary; deferred worker lifetime is measured separately.",
            )
        )

    management_targets = (
        "dashboard",
        "inventory",
        "purchasing",
        "credit_book",
        "reports",
        "documents",
        "users",
        "price_lists",
        "promotions",
        "stock_take",
        "reorder",
        "warranty",
    )
    for index, label in enumerate(management_targets):
        first_stats, first_queries = _measure_management_first_entry(index, engine, repetitions, app)
        rows.append(
            _duration_row(
                f"management/{label}/first_entry",
                "first-activation",
                "cbpos/ui/views/management_view.py:236-328",
                first_stats,
                first_queries,
                reload_count=1 if index in {1, 2, 3, 5, 6, 7, 8, 9, 10, 11} else 0,
                notes=(
                    "Dashboard first entry includes ManagementView shell construction; other rows time lazy tab creation plus activation."
                ),
            )
        )
        repeat_stats, repeat_queries, reload_count = _measure_management_repeat_entry(index, engine, repetitions, app)
        rows.append(
            _duration_row(
                f"management/{label}/same_tab_repeat",
                "repeat-activation",
                "cbpos/ui/views/management_view.py:236-243",
                repeat_stats,
                repeat_queries,
                reload_count=reload_count,
                notes=(
                    "Calls switch_tab() for the already-current destination; nonzero queries show same-tab reload work."
                ),
            )
        )

    report_stats, report_queries = _measure_action(
        lambda: ReportService.run("customer_credit", {}, user=None), engine, repetitions, app
    )
    rows.append(
        _duration_row(
            "report/customer_credit/service_generation",
            "report-generation",
            "cbpos/core/services/report_service.py:229-248",
            report_stats,
            report_queries,
            notes="Actual local SQLite report service generation with no authenticated-user permission lookup.",
        )
    )

    report = ReportRegistry().get_report_by_id("customer_credit")
    rows.append(
        _measure_worker_factory(
            "worker/report_customer_credit",
            "cbpos/ui/views/reports/report_viewer.py:39-61",
            lambda: ReportWorker(report, {}, user=None),
            engine,
            repetitions,
            app,
            evidence_kind="measured-local",
            notes="Actual ReportWorker and local SQLite query; no export, printer, or email adapter.",
        )
    )

    rows.extend(
        [
            _safe_blocking_row(
                "blocking/sales_checkout_commit",
                "SalesView.process_payment/quick_pay -> TransactionService.process_sale",
                repetitions,
                heartbeat_ms,
            ),
            _safe_blocking_row(
                "blocking/grn_receive_goods",
                "PurchaseView.commit_grn -> PurchaseService.receive_goods (purchase_view.py:1189-1346)",
                repetitions,
                heartbeat_ms,
            ),
            _safe_blocking_row(
                "blocking/network_test_connection",
                "NetworkPage._test_connection -> Database.test_connection",
                repetitions,
                heartbeat_ms,
            ),
            _safe_blocking_row(
                "blocking/network_schema_inspection",
                "NetworkPage connection success -> SchemaMigrationService inspection",
                repetitions,
                heartbeat_ms,
            ),
            _safe_blocking_row(
                "blocking/network_copy_data",
                "NetworkPage._on_copy_data_clicked -> MigrationService table copy",
                repetitions,
                heartbeat_ms,
            ),
            _safe_blocking_row(
                "blocking/network_start_empty",
                "NetworkPage._on_start_empty_clicked -> PIN/create_all/Alembic stamp",
                repetitions,
                heartbeat_ms,
            ),
            _safe_blocking_row(
                "blocking/network_make_main_update",
                "NetworkPage._on_make_main_update_clicked -> PIN/Alembic upgrade",
                repetitions,
                heartbeat_ms,
            ),
        ]
    )

    def delayed_hardware_result(*_args: Any, **_kwargs: Any) -> HardwareTestResult:
        sleep(0.01)
        return HardwareTestResult(True, "safe-double")

    with patch.object(HardwareTestService, "test_receipt_printer", side_effect=delayed_hardware_result):
        rows.append(
            _measure_worker_factory(
                "worker/printer_test_safe_double",
                "cbpos/ui/workers.py:296-323",
                PrinterTestWorker,
                engine,
                repetitions,
                app,
                evidence_kind="safe-double-worker",
                notes="Actual PrinterTestWorker lifecycle with a 10 ms service double; no printer was contacted.",
            )
        )
    with patch.object(HardwareTestService, "test_cash_drawer", side_effect=delayed_hardware_result):
        rows.append(
            _measure_worker_factory(
                "worker/drawer_test_safe_double",
                "cbpos/ui/workers.py:326-360",
                DrawerTestWorker,
                engine,
                repetitions,
                app,
                evidence_kind="safe-double-worker",
                notes="Actual DrawerTestWorker lifecycle with a 10 ms service double; no drawer was contacted.",
            )
        )

    def delayed_no_update() -> None:
        sleep(0.01)
        return None

    with patch.object(UpdateService, "check_for_update", side_effect=delayed_no_update):
        rows.append(
            _measure_worker_factory(
                "worker/update_check_safe_double",
                "cbpos/ui/dialogs/update_dialog.py:62-79",
                _CheckThread,
                engine,
                repetitions,
                app,
                evidence_kind="safe-double-worker",
                notes="Actual update-check QThread lifecycle with a 10 ms no-update double; no network request was made.",
            )
        )

    environment = {
        "captured_at_utc": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "pyqt": PYQT_VERSION_STR,
        "qt": qVersion(),
        "qt_platform": os.environ.get("QT_QPA_PLATFORM", ""),
        "database_mode": engine.url.get_backend_name(),
        "database_location": "local audit database (path redacted)",
        "repetitions": repetitions,
        "warmup_repetitions": 1,
        "heartbeat_ms": heartbeat_ms,
        "viewport": [1366, 768],
    }
    return {
        "baseline_sha": baseline_sha,
        "environment": environment,
        "rows": rows,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "docs/remediation/phase-u/evidence/performance_baseline.json",
    )
    parser.add_argument("--baseline-sha", default=None)
    parser.add_argument("--repetitions", type=int, default=10)
    parser.add_argument("--heartbeat-ms", type=int, default=5)
    args = parser.parse_args(argv)

    payload = collect_baseline(
        repetitions=args.repetitions,
        heartbeat_ms=args.heartbeat_ms,
        baseline_sha=args.baseline_sha or _current_sha(),
    )
    output = args.output.resolve()
    write_baseline(output, payload)
    print(f"rows: {len(payload['rows'])}")
    print(f"baseline: {payload['baseline_sha']}")
    print(f"output: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
