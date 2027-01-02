import gc
import os
import sys
import threading
import traceback

import pytest

# Ensure project root is in sys.path
sys.path.append(os.getcwd())

from sqlalchemy import event
from sqlalchemy.orm import Session

from cbpos.config import Config
from cbpos.core.database import Base, Database

# Force in-memory DB for tests
# We import Config from cbpos.core.database to ensure we patch the exact object
# used there
from cbpos.core.database import Config as DBConfig

DBConfig.DB_URI = "sqlite:///:memory:"
Config.DB_URI = "sqlite:///:memory:"  # Patch global config too just in case


_LAYERS = ("domain", "guardrails", "ui", "integration")


def pytest_collection_modifyitems(config, items):
    """Mark each test with its layer, taken from its folder (tests/<layer>/...).

    A test outside a layer folder fails collection, so every new test has to
    pick a layer (domain, guardrails, ui, or integration).
    """
    for item in items:
        parts = item.path.relative_to(config.rootpath).parts
        layer = parts[1] if len(parts) > 2 and parts[0] == "tests" else None
        if layer not in _LAYERS:
            raise pytest.UsageError(f"{item.nodeid}: put tests under tests/<{'|'.join(_LAYERS)}>/")
        item.add_marker(getattr(pytest.mark, layer))


@pytest.fixture(scope="session")
def app_fixture(qapp):
    """
    Fixture to manage QApplication instance.
    pytest-qt provides 'qapp' fixture.
    """
    from PyQt6.QtGui import QFont

    from cbpos.core.services.theme_service import ThemeService
    from cbpos.infrastructure.resource_loader import ResourceLoader

    primary = ResourceLoader.load_fonts()
    font = QFont(primary, 10)
    font.setFamilies(ResourceLoader.get_font_families())
    qapp.setFont(font)
    ThemeService.set_stylesheet_handler(lambda css: qapp.setStyleSheet(css))
    return qapp


@pytest.fixture(autouse=True)
def _restore_app_wide_qt_state(request):
    """Undo app-wide font, stylesheet and theme changes a UI test makes.

    The QApplication is shared by every test on a worker. A test that applied a
    theme or set the app font left that behind, so later widgets were measured
    with another test's QSS and font (e.g. sidebar buttons no longer 50 px).
    """
    if not (request.node.get_closest_marker("ui") or request.node.get_closest_marker("integration")):
        yield
        return
    from PyQt6.QtWidgets import QApplication

    from cbpos.core.services.theme_service import ThemeService

    app = QApplication.instance()
    saved = (
        (app.font(), app.styleSheet()) if app else None,
        ThemeService._set_stylesheet,
        ThemeService.current_theme,
    )
    yield
    (app_state, handler, theme) = saved
    app = QApplication.instance()
    if app is not None and app_state is not None:
        app.setFont(app_state[0])
        if app.styleSheet() != app_state[1]:
            app.setStyleSheet(app_state[1])
    ThemeService._set_stylesheet = handler
    ThemeService.current_theme = theme


@pytest.fixture(autouse=True)
def _restore_config_service_settings():
    """Ensure ConfigService memory and disk state never leak across tests (#821, #825, #826)."""
    from cbpos.core.services.config_service import ConfigService

    if not ConfigService._settings:
        ConfigService.load()

    saved_settings = ConfigService._settings.copy()
    saved_frozen = ConfigService._frozen
    saved_undecryptable = set(ConfigService._undecryptable_keys)
    saved_recovery = ConfigService._recovery_reason
    saved_corrupt = ConfigService._corrupt_filename
    saved_rename_failed = ConfigService._rename_failed
    saved_defaults_failure = ConfigService._loaded_from_defaults_after_failure
    saved_file = ConfigService.SETTINGS_FILE

    yield

    mutated = (
        ConfigService._settings != saved_settings
        or ConfigService._frozen != saved_frozen
        or ConfigService._undecryptable_keys != saved_undecryptable
        or saved_file != ConfigService.SETTINGS_FILE
    )

    ConfigService._settings = saved_settings
    ConfigService._frozen = saved_frozen
    ConfigService._undecryptable_keys = saved_undecryptable
    ConfigService._recovery_reason = saved_recovery
    ConfigService._corrupt_filename = saved_corrupt
    ConfigService._rename_failed = saved_rename_failed
    ConfigService._loaded_from_defaults_after_failure = saved_defaults_failure
    ConfigService.SETTINGS_FILE = saved_file

    if mutated and not saved_frozen:
        try:
            ConfigService.save()
        except Exception:
            pass


@pytest.fixture(autouse=True)
def _reset_sync_restore_gate():
    """Ensure SyncServer's process-wide restore gate never leaks across tests (#1115)."""
    yield
    sync_server = sys.modules.get("cbpos.infrastructure.sync_server")
    if sync_server is not None:
        sync_server.reset_restore_gate()


@pytest.fixture(scope="session")
def test_engine():
    """
    Create a single engine for the test session.
    """
    # Reset Database singleton to ensure it uses our config
    Database._instance = None
    db = Database()

    # Ensure all models are loaded before creating tables
    import cbpos.core.models  # noqa: F401

    # Create tables
    Base.metadata.create_all(bind=db.engine)

    return db.engine


@pytest.fixture(autouse=True)
def _autocomplete_preload_runs_inline():
    """Run SalesView's AutocompleteLoadWorker synchronously instead of on a QThread.

    ``SalesView.setup_autocomplete()`` starts the worker mid-``__init__``;
    its ``run()`` queries products via ``Database().get_session()`` on a
    background thread while the main thread keeps building the view --
    ``OrderBar``'s ``refresh_tabs()`` -> ``get_held_bills()`` right after.
    In production each call gets its own Session, but under ``db_session``
    both threads get the *same* Session, so every SalesView build raced
    two threads on one Session: #501's random "session is provisioning a
    new connection; concurrent operations are not permitted" /
    "commit() already in progress" errors in whichever cart/sales test
    lost the race. Running ``run()`` inline keeps the completer populated
    (``result`` fires as a direct call) with no second thread.

    Patched by hand rather than via ``monkeypatch``: requesting
    ``monkeypatch`` from an autouse fixture sets it up ahead of
    ``_collect_garbage_after_each_test``, so every test's own monkeypatches
    would be undone only *after* that fixture's gc/thread-drain pass instead
    of before it -- which reorders teardown enough to segfault later tests.

    The dashboard's ``_YearlyWorker`` / ``_PeriodicWorker`` get the same
    treatment: ``refresh_periodic()`` starts one and returns while it is
    still querying, so the test body's own queries (and its teardown)
    raced it on the shared Session -- the thread guard below caught it in
    test_dashboard_periodic_date_bounds.py.
    """
    from cbpos.core.services.scheduler_service import AutoReportWorker
    from cbpos.ui.dialogs.advanced_search_dialog import _FilteredSearchWorker
    from cbpos.ui.dialogs.price_board_dialog import PriceBoardLoaderWorker, PriceBoardSaveWorker
    from cbpos.ui.views.dashboard_view import _PeriodicWorker, _WarrantyTileWorker, _YearlyWorker
    from cbpos.ui.views.reports.report_viewer import ReportWorker
    from cbpos.ui.workers import (
        AdjustmentProductsLoadWorker,
        AdvancedSearchWorker,
        AutocompleteLoadWorker,
        CartAutosaveDeleteWorker,
        CartAutosaveWorker,
        LabelProductLoaderWorker,
        OrderBarLoadWorker,
        PayableAdjustmentWorker,
        PayableDetailLoadWorker,
        PurchaseGrnCommitWorker,
        PurchaseGrnDiscrepancyWorker,
        PurchaseHistoryLoadWorker,
        PurchaseOpenOrdersLoadWorker,
        PurchaseOrderDetailLoadWorker,
        PurchaseOrderPdfWorker,
        PurchaseOrderSaveWorker,
        PurchaseOrdersLoadWorker,
        PurchaseOrderStatusWorker,
        PurchaseProductsLoadWorker,
        PurchaseSuppliersLoadWorker,
        ReceiptPdfSaveWorker,
        RefundExecuteWorker,
        ReorderBatchPoWorker,
        ReorderLoadWorker,
        ReorderPoFormDataWorker,
        SaleCheckoutWorker,
        SaleHistoryLoadWorker,
        StockAdjustmentsLoadWorker,
        SyncTestWorker,
    )

    inline_workers = (
        AutocompleteLoadWorker,
        _YearlyWorker,
        _PeriodicWorker,
        _WarrantyTileWorker,
        SyncTestWorker,
        AutoReportWorker,
        LabelProductLoaderWorker,
        CartAutosaveWorker,
        CartAutosaveDeleteWorker,
        SaleCheckoutWorker,
        SaleHistoryLoadWorker,
        RefundExecuteWorker,
        ReceiptPdfSaveWorker,
        OrderBarLoadWorker,
        AdvancedSearchWorker,
        _FilteredSearchWorker,
        PurchaseSuppliersLoadWorker,
        PurchaseProductsLoadWorker,
        PurchaseOpenOrdersLoadWorker,
        PurchaseHistoryLoadWorker,
        PurchaseOrdersLoadWorker,
        PurchaseOrderSaveWorker,
        PurchaseOrderStatusWorker,
        PurchaseOrderDetailLoadWorker,
        PurchaseOrderPdfWorker,
        PurchaseGrnDiscrepancyWorker,
        PurchaseGrnCommitWorker,
        PayableDetailLoadWorker,
        PayableAdjustmentWorker,
        PriceBoardLoaderWorker,
        PriceBoardSaveWorker,
        ReorderLoadWorker,
        ReorderPoFormDataWorker,
        ReorderBatchPoWorker,
        StockAdjustmentsLoadWorker,
        AdjustmentProductsLoadWorker,
        ReportWorker,
    )
    for worker_cls in inline_workers:
        if worker_cls in (
            OrderBarLoadWorker,
            SaleHistoryLoadWorker,
            RefundExecuteWorker,
            ReceiptPdfSaveWorker,
            CartAutosaveDeleteWorker,
            AdvancedSearchWorker,
            _FilteredSearchWorker,
            ReportWorker,
        ):

            def _make_inline_start(cls_run):
                def _inline_start(self, *args, **kwargs):
                    try:
                        return cls_run(self)
                    finally:
                        self.finished.emit()

                return _inline_start

            worker_cls.start = _make_inline_start(worker_cls.run)
        else:
            worker_cls.start = worker_cls.run
    try:
        yield
    finally:
        for worker_cls in inline_workers:
            if "start" in worker_cls.__dict__:
                del worker_cls.start


@pytest.fixture(autouse=True)
def peripherals():
    """Install a ``RecordingPeripherals`` fake as the transaction hardware for every test (#733).

    No test reaches a real printer or cash drawer through a sale or refund;
    a test asserts on ``peripherals.events`` instead. The adapter that was
    installed before is put back afterwards. Swapped by hand, not via
    ``monkeypatch``, for the teardown-order reason given in
    ``_autocomplete_preload_runs_inline``.
    """
    from cbpos.core.services.transaction_service import TransactionService
    from tests.fakes import RecordingPeripherals

    fake = RecordingPeripherals()
    previous = TransactionService.use_peripherals(fake)
    try:
        yield fake
    finally:
        TransactionService.use_peripherals(previous)


@pytest.fixture(autouse=True)
def _prevent_real_process_spawn():
    """Never allow tests to spawn a real detached child process (#873).

    Calling restart_application in production launches `python main.py` as a detached
    background process via QProcess.startDetached. In automated test runs (especially in
    CI), an unmocked restart call would launch a detached GUI application that runs
    forever, keeping standard streams open and hanging the CI runner.
    """
    from PyQt6.QtCore import QProcess

    original_start_detached = QProcess.startDetached

    def _safe_start_detached(*args, **kwargs):
        raise RuntimeError(
            f"Tests must not call QProcess.startDetached({args}, {kwargs}) directly. "
            "Mock cbpos.ui.app_restart.restart_application or QProcess.startDetached."
        )

    QProcess.startDetached = staticmethod(_safe_start_detached)
    try:
        yield
    finally:
        QProcess.startDetached = original_start_detached


@pytest.fixture(autouse=True)
def _signed_out_after_each_test():
    """Sign out after every test so the logged-in user never leaks into the next one.

    ``AuthService._current_user`` is process-global. Services that audit a
    change (#642) stamp it on the AuditLog row; a user left behind by an
    earlier test -- whose row that test's rollback already removed -- made
    later audited writes fail with "FOREIGN KEY constraint failed".
    """
    yield
    from cbpos.core.services.auth_service import AuthService

    AuthService._current_user = None


@pytest.fixture(autouse=True)
def _collect_garbage_after_each_test(request):
    """Force a GC pass after every test, then wait out any background thread left running.

    Views/dialogs following the register_language_callback pattern used to
    leak forever via a reference cycle (self -> destroyed-connection ->
    lambda -> self) that only a full gc.collect() could break -- fixed
    across 26 files in #392. Any surviving cycle of that shape (or a
    similar one not yet found) keeps a widget, and anything it owns (a
    debounce QTimer, etc.), alive past its test. A leaked timer can then
    fire during a *later*, unrelated test and touch the shared db_session
    fixture concurrently with that test's own DB activity -- the exact
    mechanism behind #389's and #501's intermittent, always-a-different-
    test failures (observed error:
    ``IllegalStateChangeError: rollback() can't be called here; commit()
    already in progress``).

    That covers leaked *widgets*, but #501 kept recurring after #392/#389
    because a second, distinct source produces the identical symptom: a
    genuine background ``QThread`` (dashboard's ``_PeriodicWorker`` /
    ``_YearlyWorker``, which call ``DashboardService`` -- real DB queries
    -- straight from ``run()``) started by a test via ``.start()`` and
    never waited on. That thread keeps executing on a real OS thread after
    its own test returns, and whichever *later* test happens to be running
    when it eventually calls ``Database().get_session()`` gets raced --
    hence a different unrelated test failing every run (observed directly
    as ``SAWarning: nested transaction already deassociated from
    connection`` in test_dashboard_periodic_date_bounds.py, which calls
    ``DashboardView.refresh_periodic()`` and never joins the worker it
    starts). ``PrintWorker`` is the other realistic offender, but it's a
    documented infinite loop until ``.stop()`` -- waiting on it here
    without stopping it first would hang the suite, so it gets its own
    explicit, idempotent shutdown (safe even when no instance exists).
    Any other QThread (CSV import, backup, etc.) is bounded and self-
    deletes on ``finished``, so a plain ``.wait()`` is enough to drain it
    before the next test's db_session takes over Database.SessionLocal.
    EmailService is the same hazard via a plain ``threading.Thread``
    instead of QThread (its own docstring: "no PyQt dependency"), so
    ``threading.enumerate()`` -- the one registry covering every live
    thread regardless of kind -- gets the same treatment.

    Placed textually before ``db_session`` so it tears down *after*
    db_session's own cleanup (autouse fixtures set up before, and tear
    down after, other fixtures of the same scope) -- any stray callback
    this collection pass triggers hits a fresh, non-test session via the
    already-restored original SessionLocal factory, not a session
    mid-rollback.
    """
    yield
    # Domain and guardrail tests build no widgets, so the widget-cycle sweep
    # and the heap scan for QThreads are skipped there; plain threads are
    # still drained below.
    is_qt_layer = request.node.get_closest_marker("ui") or request.node.get_closest_marker("integration")
    if is_qt_layer:
        _drain_qt_after_test()
    _join_stray_threads()


def _drain_qt_after_test() -> None:
    """Break widget reference cycles, stop active timers, stop PrintWorker, and wait out running QThreads."""
    gc.collect()

    from PyQt6.QtCore import QThread, QTimer

    from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

    PrintWorker.shutdown()

    for obj in gc.get_objects():
        try:
            if isinstance(obj, QTimer) and obj.isActive():
                obj.stop()
            elif isinstance(obj, QThread) and obj.isRunning():
                obj.wait(2000)
        except RuntimeError:
            # The Python wrapper is still gc-tracked but its underlying
            # C++ QObject was already destroyed (deleteLater() fired) --
            # nothing to wait on.
            continue


def _join_stray_threads() -> None:
    """Wait for plain threads (EmailService uses threading.Thread, not QThread).

    threading.enumerate() is the one registry covering every live thread,
    so a send still running can't touch the next test's db_session.
    """
    for thread in threading.enumerate():
        if thread is threading.main_thread() or not thread.is_alive():
            continue
        try:
            thread.join(timeout=2)
        except AssertionError:
            # A "dummy thread" -- Python's placeholder for a foreign
            # (non-Python-created) OS thread calling back into the
            # interpreter, e.g. Qt's own thread pool. Not ours to join.
            continue


@pytest.fixture
def db_session(test_engine):
    """
    Transactional fixture that rolls back after each test.
    Patches Database.SessionLocal to return this session.

    Uses SQLAlchemy 2.0's documented "join a Session into an external
    transaction" recipe: the SAVEPOINT is tracked as a Core-level
    ``connection.begin_nested()`` handle, not a ``session.begin_nested()``
    one. The previous version tracked it at the ORM/session level, which
    let a service's ``session.commit()`` (e.g. any read-only
    ``get_session()`` call) collapse the SAVEPOINT into the connection's
    real outer transaction -- so anything written earlier in the same
    test via a bare ``db_session.add(...); db_session.flush()`` (no
    commit) silently survived this fixture's rollback and leaked into
    every later test sharing the same in-memory database.
    """
    connection = test_engine.connect()
    transaction = connection.begin()

    # Bind session to the connection
    session = Session(bind=connection)

    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import PaymentMethod

    existing_pms = {row[0] for row in session.query(PaymentMethod.name).all()}
    if not existing_pms:
        session.add_all(
            [
                PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, open_drawer=True, is_active=True),
                PaymentMethod(name="Card", kind=PaymentMethodKind.CARD, is_active=True, shortcut="F11"),
                PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_active=True),
                PaymentMethod(name="QR/Mobile", kind=PaymentMethodKind.QR, is_active=True),
                PaymentMethod(name="Cheque", kind=PaymentMethodKind.CHEQUE, is_active=True),
                PaymentMethod(name="Bank Transfer", kind=PaymentMethodKind.TRANSFER, is_active=True),
            ]
        )
        session.flush()

    # Patch Database.SessionLocal to return our test session
    # Services call db.SessionLocal(), so we mock it to return our session
    db = Database()
    original_factory = db.SessionLocal

    # We mock the factory to return our existing session
    # We also need to prevent session.close() from actually closing the connection
    # inside the service, as we want to control the transaction here.
    # We can mock close() on the session object itself.
    original_close = session.close
    session.close = lambda: None

    # A Session is not thread-safe, and this one is shared by every
    # get_session() call in the test. A background thread reaching it
    # races the test thread and surfaces as a random SQLAlchemy state
    # error in some unrelated test (#501), so refuse it outright and fail
    # the test at teardown, naming the offending thread and call site.
    owner_thread = threading.get_ident()
    cross_thread_uses: list[str] = []

    def _session_for_owner_thread_only():
        if threading.get_ident() != owner_thread:
            name = threading.current_thread().name
            cross_thread_uses.append(f"thread {name!r}:\n" + "".join(traceback.format_stack(limit=10)))
            raise RuntimeError(
                f"db_session's shared Session requested from background thread {name!r}. "
                "Sessions are not thread-safe; run that work inline in tests (see "
                "_autocomplete_preload_runs_inline in tests/conftest.py)."
            )
        return session

    db.SessionLocal = _session_for_owner_thread_only

    # Core-level SAVEPOINT, restarted whenever it ends (e.g. a service's
    # own session.commit()/rollback() releases it) so writes always stay
    # nested inside `transaction`, the one this fixture actually rolls
    # back at teardown.
    nested = connection.begin_nested()

    @event.listens_for(session, "after_transaction_end")
    def restart_savepoint(session, _transaction):
        nonlocal nested
        if not nested.is_active:
            session.expire_all()
            nested = connection.begin_nested()

    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    yield session

    # Cleanup
    # Restore close so we can actually close it
    session.close = original_close
    session.close()
    transaction.rollback()
    connection.close()

    # Restore original factory
    db.SessionLocal = original_factory
    FeatureFlags.invalidate_cache()

    if cross_thread_uses:
        pytest.fail(
            "db_session's shared Session was requested from a background thread (#501):\n\n"
            + "\n".join(cross_thread_uses),
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _fresh_background_job_registry():
    """Give every test an empty ``start_background_job`` registry.

    The registry is process-global (it must outlive views, #643). Without a
    reset, a stand-in worker one test handed to it (a MagicMock) was still
    held when a later test's real job finished, and the cleanup pass then
    crashed on it in ``sip.isdeleted``. Real threads still running are waited
    on first, so dropping the registry never destroys a running QThread.
    """
    yield
    from PyQt6 import sip
    from PyQt6.QtCore import QThread

    from cbpos.ui import workers

    jobs = workers._jobs
    if jobs is None:
        return
    for worker in list(jobs._running):
        if isinstance(worker, QThread) and not sip.isdeleted(worker):
            worker.wait(5000)
    workers._jobs = None


@pytest.fixture
def pg_engine():
    """Fixture providing a connected PostgreSQL engine from CBPOS_TEST_PG_URL.

    Skips the test if CBPOS_TEST_PG_URL is not set.
    """
    url = os.environ.get("CBPOS_TEST_PG_URL")
    if not url:
        pytest.skip("CBPOS_TEST_PG_URL not set; skipping PostgreSQL test")
    from sqlalchemy import create_engine, text

    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        yield engine
    finally:
        engine.dispose()
