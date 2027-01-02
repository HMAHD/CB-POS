"""Regression tests for off-UI-thread Sales normal checkout & Quick Pay workers (#1058 / U0-SALES-001)."""

import threading
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication
from sqlalchemy.exc import OperationalError

from cbpos.core.models import Customer, PaymentMethod, Product
from cbpos.core.services.batch_service import ExpiredBatchError, InsufficientStockError
from cbpos.core.services.cart_autosave_service import CartAutosaveService
from cbpos.core.services.config_service import ConfigService
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.views import sales_view as sales_view_module
from cbpos.ui.views.sales_view import SalesView
from cbpos.ui.workers import SaleCheckoutWorker, running_background_jobs, wait_for_background_jobs

pytestmark = [pytest.mark.usefixtures("qapp"), pytest.mark.ui]


@pytest.fixture(autouse=True)
def _real_checkout_worker_and_cleanup(monkeypatch):
    """Ensure SaleCheckoutWorker runs on a genuine QThread in this module."""
    if "start" in SaleCheckoutWorker.__dict__:
        monkeypatch.delattr(SaleCheckoutWorker, "start")
    yield
    wait_for_background_jobs(3000)
    PrintWorker.shutdown()


@pytest.fixture
def view(qapp, db_session, monkeypatch):
    monkeypatch.setattr(sales_view_module, "receipt_printer_configured", lambda: True)
    monkeypatch.setattr("cbpos.core.services.cart_autosave_service.feature_visible", lambda _flag: True)
    terminal_id = f"TERM-1058-{threading.get_ident()}"
    ConfigService.set("terminal_id", terminal_id)
    CartAutosaveService.discard_autosave(terminal_id)
    v = SalesView()
    yield v
    wait_for_background_jobs(3000)
    v.deleteLater()
    QApplication.processEvents()


def _sample_product(product_id: int = 101, price: str = "250.00") -> Product:
    return Product(
        id=product_id,
        name_en="Async Checkout Item",
        barcode=f"CHK{product_id}",
        price=Decimal(price),
        stock_qty=Decimal("10.000"),
    )


def _fake_sale(doc_no: str = "INV-1058"):
    return SimpleNamespace(id=501, document_number=doc_no, warranties=[])


def _make_heartbeat(parent):
    ticks = [0]
    timer = QTimer(parent)
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
    timer.start()
    return timer, ticks


def test_issue_1058_normal_payment_runs_off_ui_thread_with_live_timer(view, qtbot, monkeypatch):
    product = _sample_product(price="250.00")
    view.cart_service.add_item(product, qty=Decimal("1.000"))
    term_id = view._get_terminal_id()
    gen = CartAutosaveService.issue_generation(term_id)
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(view.cart_service), term_id, gen) is True
    assert CartAutosaveService.has_autosave(term_id) is True

    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else False,
    )
    entered = threading.Event()
    release = threading.Event()
    observed_threads = []
    call_count = [0]

    def delayed_process_sale(cart_snap, payments, customer_id, **kwargs):
        call_count[0] += 1
        observed_threads.append(threading.current_thread())
        entered.set()
        assert release.wait(timeout=5)
        return _fake_sale()

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", delayed_process_sale)

    orig_payment_dialog = sales_view_module.PaymentDialog
    timer, ticks = _make_heartbeat(view)
    captured_dlg = {}

    def auto_drive_dialog(*args, **kwargs):
        dlg = orig_payment_dialog(*args, **kwargs)
        captured_dlg["dlg"] = dlg

        def _drive():
            try:
                cash_method = dlg.payment_methods[0]
                dlg.select_method(cash_method, dlg._method_buttons[0][0])
                dlg.txt_amount.setText("250.00")
                dlg.add_payment()
                dlg._finish_sale()

                assert entered.wait(timeout=5)
                assert view._processing is True
                assert not view.action_panel.isEnabled()
                assert not view.barcode_input.isEnabled()
                assert dlg._committing is True
                assert not dlg.btn_finish.isEnabled()
                assert not dlg.btn_cancel.isEnabled()
                # Reject/dismiss must be ignored while commit is in flight.
                dlg.reject()
                assert dlg.result() == 0

                # Duplicate payment attempts while busy are ignored.
                dlg._finish_sale()
                view.process_payment()

                qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
            except Exception:
                dlg._committing = False
                dlg.reject()
                raise
            finally:
                release.set()

        QTimer.singleShot(0, _drive)
        return dlg

    monkeypatch.setattr(sales_view_module, "PaymentDialog", auto_drive_dialog)

    try:
        view.process_payment()
    finally:
        timer.stop()

    assert call_count[0] == 1
    assert len(observed_threads) == 1
    assert observed_threads[0] is not threading.main_thread()
    assert view._processing is False
    assert view.action_panel.isEnabled() is True
    assert view.barcode_input.isEnabled() is True
    assert len(view.cart_service.items) == 0
    # TransactionService._execute_sale() tombstones the autosave atomically (stubbed here; W01).
    assert view._autosave_generation > gen
    assert view._deferred_autosave_id is None


def test_issue_1058_quick_pay_runs_off_ui_thread_with_live_timer(view, qtbot, monkeypatch):
    product = _sample_product(price="150.00")
    view.cart_service.add_item(product, qty=Decimal("1.000"))
    term_id = view._get_terminal_id()
    gen = CartAutosaveService.issue_generation(term_id)
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(view.cart_service), term_id, gen) is True

    custom_cash = PaymentMethod(name="Cash LKR", kind="CASH", is_cash=True, is_active=True)
    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else k == "quick_pay_enabled",
    )
    monkeypatch.setattr(sales_view_module.PaymentService, "get_default_cash_method", lambda: custom_cash)

    entered = threading.Event()
    release = threading.Event()
    observed = []

    def delayed_process_sale(cart_snap, payments, customer_id, **kwargs):
        observed.append((threading.current_thread(), payments))
        entered.set()
        assert release.wait(timeout=5)
        return _fake_sale()

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", delayed_process_sale)

    timer, ticks = _make_heartbeat(view)
    try:
        view.quick_pay()
        assert entered.wait(timeout=5)

        assert view._processing is True
        assert not view.action_panel.isEnabled()
        assert not view.barcode_input.isEnabled()
        # Re-entrant Quick Pay while commit is in flight is ignored.
        view.quick_pay()
        qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)

        release.set()
        qtbot.waitUntil(lambda: not view._processing, timeout=3000)
    finally:
        timer.stop()

    assert len(observed) == 1
    assert observed[0][0] is not threading.main_thread()
    assert observed[0][1] == [{"method": "Cash LKR", "amount": Decimal("150.00")}]
    assert view.action_panel.isEnabled() is True
    assert view.barcode_input.isEnabled() is True
    assert len(view.cart_service.items) == 0
    # TransactionService._execute_sale() tombstones the autosave atomically (stubbed here; W01).
    assert view._autosave_generation > gen
    assert view._deferred_autosave_id is None


def test_issue_1058_quick_pay_failure_preserves_cart_and_autosave(view, qtbot, monkeypatch):
    product = _sample_product(price="300.00")
    view.cart_service.add_item(product, qty=Decimal("1.000"))
    term_id = view._get_terminal_id()
    gen = CartAutosaveService.issue_generation(term_id)
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(view.cart_service), term_id, gen) is True

    custom_cash = PaymentMethod(name="Cash LKR", kind="CASH", is_cash=True, is_active=True)
    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else k == "quick_pay_enabled",
    )
    monkeypatch.setattr(sales_view_module.PaymentService, "get_default_cash_method", lambda: custom_cash)

    critical_mock = MagicMock()
    monkeypatch.setattr(sales_view_module.QMessageBox, "critical", critical_mock)

    def fail_process_sale(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("database locked"))

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", fail_process_sale)

    view.quick_pay()
    qtbot.waitUntil(lambda: not view._processing, timeout=3000)

    critical_mock.assert_called_once()
    assert len(view.cart_service.items) == 1
    assert CartAutosaveService.has_autosave(term_id) is True
    assert view.action_panel.isEnabled() is True


def test_issue_1058_payment_dialog_failure_preserves_payments_cart_and_autosave(view, qtbot, monkeypatch):
    product = _sample_product(price="400.00")
    view.cart_service.add_item(product, qty=Decimal("1.000"))
    term_id = view._get_terminal_id()
    gen = CartAutosaveService.issue_generation(term_id)
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(view.cart_service), term_id, gen) is True

    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else False,
    )
    warn_mock = MagicMock()
    monkeypatch.setattr(sales_view_module.QMessageBox, "warning", warn_mock)

    def fail_stock(*args, **kwargs):
        raise InsufficientStockError("Insufficient stock")

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", fail_stock)

    orig_payment_dialog = sales_view_module.PaymentDialog
    dlg_holder = {}

    def drive_then_cancel(*args, **kwargs):
        dlg = orig_payment_dialog(*args, **kwargs)
        dlg_holder["dlg"] = dlg

        def _drive():
            try:
                cash_method = dlg.payment_methods[0]
                dlg.select_method(cash_method, dlg._method_buttons[0][0])
                dlg.txt_amount.setText("400.00")
                dlg.add_payment()
                dlg._finish_sale()
                qtbot.waitUntil(lambda: not dlg._committing, timeout=3000)
                assert dlg.btn_finish.isEnabled() is True
                assert len(dlg.payments) == 1
            finally:
                dlg._committing = False
                dlg.close()

        QTimer.singleShot(0, _drive)
        return dlg

    monkeypatch.setattr(sales_view_module, "PaymentDialog", drive_then_cancel)

    view.process_payment()

    warn_mock.assert_called_once()
    assert view._processing is False
    assert view._active_checkout is None
    assert len(view.cart_service.items) == 1
    assert CartAutosaveService.has_autosave(term_id) is True


def test_issue_1058_snapshot_isolates_worker_from_post_submit_cart_mutations(view, qtbot, monkeypatch):
    product = _sample_product(price="100.00")
    customer = Customer(id=9, name="Walk-in VIP")
    view.set_customer(customer)
    view.cart_service.add_item(product, qty=Decimal("2.000"))

    custom_cash = PaymentMethod(name="Cash LKR", kind="CASH", is_cash=True, is_active=True)
    term_id = view._get_terminal_id()
    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else k == "quick_pay_enabled",
    )
    monkeypatch.setattr(sales_view_module.PaymentService, "get_default_cash_method", lambda: custom_cash)

    entered = threading.Event()
    release = threading.Event()
    seen_snapshot = {}

    def capture_process_sale(cart_snap, payments, customer_id, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        seen_snapshot["count"] = len(cart_snap.items)
        seen_snapshot["qty"] = cart_snap.items[0]["qty"]
        seen_snapshot["customer_id"] = customer_id
        seen_snapshot["cart_customer_name"] = cart_snap.get_customer().name
        return _fake_sale()

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", capture_process_sale)

    view.quick_pay()
    assert entered.wait(timeout=5)

    # Mutate live UI cart state after worker submission.
    view.cart_service.items[0]["qty"] = Decimal("99.000")
    view.cart_service.items.clear()
    view.cart_service.set_customer(None)

    release.set()
    qtbot.waitUntil(lambda: not view._processing, timeout=3000)

    assert seen_snapshot == {
        "count": 1,
        "qty": Decimal("2.000"),
        "customer_id": 9,
        "cart_customer_name": "Walk-in VIP",
    }


def test_issue_1058_expired_batch_override_retries_off_ui_thread(view, qtbot, monkeypatch):
    product = _sample_product(price="120.00")
    view.cart_service.add_item(product, qty=Decimal("1.000"), batch_id=42)

    custom_cash = PaymentMethod(name="Cash LKR", kind="CASH", is_cash=True, is_active=True)
    term_id = view._get_terminal_id()
    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else k == "quick_pay_enabled",
    )
    monkeypatch.setattr(sales_view_module.PaymentService, "get_default_cash_method", lambda: custom_cash)

    attempts = []

    def process_sale_expired_then_ok(cart_snap, payments, customer_id, **kwargs):
        attempts.append((threading.current_thread(), cart_snap.items[0].get("allow_expired", False)))
        if len(attempts) == 1:
            batch = SimpleNamespace(
                id=42,
                product_id=product.id,
                batch_no="B-EXP",
                expiry_date=date(2025, 1, 1),
            )
            raise ExpiredBatchError(batch)
        return _fake_sale()

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", process_sale_expired_then_ok)
    monkeypatch.setattr(
        view,
        "_handle_expired_batch_override",
        lambda err, parent: view.cart_service.items[0].__setitem__("allow_expired", True) or True,
    )

    view.quick_pay()
    qtbot.waitUntil(lambda: not view._processing, timeout=3000)

    assert len(attempts) == 2
    assert all(th is not threading.main_thread() for th, _ in attempts)
    assert attempts[0][1] is False
    assert attempts[1][1] is True
    assert len(view.cart_service.items) == 0


def test_issue_1058_expired_batch_override_cancel_preserves_cart_and_unlocks(view, qtbot, monkeypatch):
    product = _sample_product(price="120.00")
    view.cart_service.add_item(product, qty=Decimal("1.000"), batch_id=42)

    custom_cash = PaymentMethod(name="Cash LKR", kind="CASH", is_cash=True, is_active=True)
    term_id = view._get_terminal_id()
    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else k == "quick_pay_enabled",
    )
    monkeypatch.setattr(sales_view_module.PaymentService, "get_default_cash_method", lambda: custom_cash)

    def process_sale_expired(*args, **kwargs):
        batch = SimpleNamespace(
            id=42,
            product_id=product.id,
            batch_no="B-EXP",
            expiry_date=date(2025, 1, 1),
        )
        raise ExpiredBatchError(batch)

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", process_sale_expired)
    monkeypatch.setattr(view, "_handle_expired_batch_override", lambda err, parent: False)

    view.quick_pay()
    qtbot.waitUntil(lambda: not view._processing, timeout=3000)

    assert len(view.cart_service.items) == 1
    assert view._active_checkout is None
    assert view.action_panel.isEnabled() is True


def test_issue_1058_view_destroyed_mid_flight_does_not_crash(qapp, db_session, qtbot, monkeypatch):
    monkeypatch.setattr(sales_view_module, "receipt_printer_configured", lambda: True)
    v = SalesView()
    product = _sample_product(price="180.00")
    v.cart_service.add_item(product, qty=Decimal("1.000"))

    custom_cash = PaymentMethod(name="Cash LKR", kind="CASH", is_cash=True, is_active=True)
    term_id = v._get_terminal_id()
    monkeypatch.setattr(
        sales_view_module.ConfigService,
        "get",
        lambda k, *a, **kw: term_id if k == "terminal_id" else k == "quick_pay_enabled",
    )
    monkeypatch.setattr(sales_view_module.PaymentService, "get_default_cash_method", lambda: custom_cash)

    entered = threading.Event()
    release = threading.Event()

    def slow_sale(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return _fake_sale()

    monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", slow_sale)
    finalize_spy = MagicMock()
    monkeypatch.setattr(v, "_finalize_sale", finalize_spy)

    v.quick_pay()
    assert entered.wait(timeout=5)

    v.deleteLater()
    qtbot.waitUntil(lambda: v._is_destroyed, timeout=2000)

    release.set()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
    QApplication.processEvents()

    assert finalize_spy.call_count == 0
