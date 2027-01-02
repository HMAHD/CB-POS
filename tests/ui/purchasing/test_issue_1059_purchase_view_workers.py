"""Regression tests for off-UI-thread Purchasing workers (#1059 / U0-PURCHASE-001)."""

import threading
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.core.services.purchase_service import GrnRequest, PurchaseService
from cbpos.core.services.supplier_payable_service import SupplierPayableService
from cbpos.core.services.supplier_service import SupplierService
from cbpos.ui.views.purchase_view import PurchaseView
from cbpos.ui.workers import (
    PayableAdjustmentWorker,
    PayableDetailLoadWorker,
    PurchaseGrnCommitWorker,
    PurchaseGrnDiscrepancyWorker,
    PurchaseHistoryLoadWorker,
    PurchaseOpenOrdersLoadWorker,
    PurchaseOrdersLoadWorker,
    PurchaseProductsLoadWorker,
    PurchaseSuppliersLoadWorker,
    running_background_jobs,
    wait_for_background_jobs,
)

pytestmark = [pytest.mark.usefixtures("qapp"), pytest.mark.ui]

_PURCHASING_WORKERS = (
    PurchaseSuppliersLoadWorker,
    PurchaseProductsLoadWorker,
    PurchaseOpenOrdersLoadWorker,
    PurchaseOrdersLoadWorker,
    PurchaseHistoryLoadWorker,
    PurchaseGrnDiscrepancyWorker,
    PurchaseGrnCommitWorker,
    PayableDetailLoadWorker,
    PayableAdjustmentWorker,
)


@pytest.fixture(autouse=True)
def _real_purchasing_workers():
    """Restore genuine QThread execution for all Purchasing workers without breaking conftest teardown."""
    saved: dict[type, Any] = {}
    for worker_cls in _PURCHASING_WORKERS:
        if "start" in worker_cls.__dict__:
            saved[worker_cls] = worker_cls.__dict__["start"]
            del worker_cls.start
    try:
        yield
    finally:
        wait_for_background_jobs(3000)
        for worker_cls, prev in saved.items():
            worker_cls.start = prev


@pytest.fixture(autouse=True)
def _stub_default_open_orders(monkeypatch):
    """Avoid real SQLite access when tabs/commits refresh unrelated purchasing tables."""
    monkeypatch.setattr(PurchaseOrderService, "get_open_orders", staticmethod(list))
    monkeypatch.setattr(PurchaseOrderService, "list_orders", staticmethod(lambda **kw: []))
    monkeypatch.setattr(PurchaseService, "get_all_purchases", staticmethod(lambda **kw: []))


def _sample_supplier(sid: int = 1, name: str = "Acme Traders", payable: str = "1500.00"):
    return SimpleNamespace(
        id=sid,
        company_name=name,
        contact_person="Nimal",
        phone="0771234567",
        tax_number="VAT-01",
        payment_terms=30,
        current_payable=Decimal(payable),
    )


def _sample_product(pid: int = 11, name: str = "Rice 5kg", barcode: str = "RICE5"):
    return SimpleNamespace(
        id=pid,
        name_en=name,
        barcode=barcode,
        cost=Decimal("100.00"),
        price=Decimal("120.00"),
        unit_id=None,
        purchase_unit_id=None,
        purchase_factor=Decimal("1.000"),
        tracks_batches=False,
        unit=None,
        purchase_unit=None,
    )


def _sample_purchase(pid: int = 99, doc_no: str = "GRN-0099", company: str = "Acme Traders"):
    ts = datetime(2026, 12, 18, 10, 0)
    return SimpleNamespace(
        id=pid,
        document_number=doc_no,
        reference_external="INV-99",
        supplier_invoice_no="INV-99",
        date=ts,
        date_received=ts,
        supplier=SimpleNamespace(company_name=company),
        items=[],
        total_cost=Decimal("250.00"),
        total_amount=Decimal("250.00"),
        status="RECEIVED",
    )


def _make_heartbeat(parent):
    ticks = [0]
    timer = QTimer(parent)
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
    timer.start()
    return timer, ticks


def test_issue_1059_tab_activation_loads_off_ui_thread_with_live_timer(qtbot, monkeypatch):
    suppliers = [_sample_supplier(1, "Acme Traders"), _sample_supplier(2, "Beta Foods")]
    products = [_sample_product()]
    orders = [SimpleNamespace(id=5, document_number="PO-005", supplier=suppliers[0])]
    history = [_sample_purchase()]

    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: suppliers))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: products)
    monkeypatch.setattr(PurchaseOrderService, "get_open_orders", staticmethod(lambda: orders))
    monkeypatch.setattr(PurchaseOrderService, "list_orders", staticmethod(lambda **kw: orders))
    monkeypatch.setattr(PurchaseService, "get_all_purchases", staticmethod(lambda **kw: history))

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        # Install controllable delays for each tab activation seam.
        sup_entered, sup_release = threading.Event(), threading.Event()
        po_list_entered, po_list_release = threading.Event(), threading.Event()
        hist_entered, hist_release = threading.Event(), threading.Event()
        po_entered, po_release = threading.Event(), threading.Event()
        prod_entered, prod_release = threading.Event(), threading.Event()
        observed_threads = []

        def slow_suppliers():
            observed_threads.append(("suppliers", threading.current_thread()))
            sup_entered.set()
            assert sup_release.wait(timeout=5)
            return suppliers

        def slow_po_list(**kwargs):
            observed_threads.append(("po_list", threading.current_thread()))
            po_list_entered.set()
            assert po_list_release.wait(timeout=5)
            return orders

        def slow_history(**kwargs):
            observed_threads.append(("history", threading.current_thread()))
            hist_entered.set()
            assert hist_release.wait(timeout=5)
            return history

        def slow_orders():
            observed_threads.append(("orders", threading.current_thread()))
            po_entered.set()
            assert po_release.wait(timeout=5)
            return orders

        def slow_products(self):
            observed_threads.append(("products", threading.current_thread()))
            prod_entered.set()
            assert prod_release.wait(timeout=5)
            return products

        monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(slow_suppliers))
        monkeypatch.setattr(PurchaseOrderService, "list_orders", staticmethod(slow_po_list))
        monkeypatch.setattr(PurchaseService, "get_all_purchases", staticmethod(slow_history))
        monkeypatch.setattr(PurchaseOrderService, "get_open_orders", staticmethod(slow_orders))
        monkeypatch.setattr(ProductService, "get_all_products", slow_products)

        timer, ticks = _make_heartbeat(view)
        try:
            # Tab 0: Suppliers
            view.tabs.setCurrentIndex(view.TAB_SUPPLIERS)
            view.on_activated()
            assert sup_entered.wait(timeout=5)
            ticks[0] = 0
            qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
            sup_release.set()
            qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

            # Tab 1: Purchase Orders
            view.tabs.setCurrentIndex(view.TAB_PURCHASE_ORDERS)
            assert po_list_entered.wait(timeout=5)
            ticks[0] = 0
            qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
            po_list_release.set()
            qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

            # Tab 2: Goods Received (history + open POs + products)
            view.tabs.setCurrentIndex(view.TAB_GOODS_RECEIVED)
            assert hist_entered.wait(timeout=5)
            assert po_entered.wait(timeout=5)
            assert prod_entered.wait(timeout=5)
            ticks[0] = 0
            qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
            hist_release.set()
            po_release.set()
            prod_release.set()
            qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

            # Tab 3: Payables (uses Suppliers worker)
            sup_entered.clear()
            sup_release.clear()
            view.tabs.setCurrentIndex(view.TAB_PAYABLES)
            assert sup_entered.wait(timeout=5)
            sup_release.set()
            qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
        finally:
            timer.stop()

        assert len(observed_threads) >= 5
        assert all(t is not threading.main_thread() for _, t in observed_threads)
        assert view.po_model.rowCount() == 1
        assert view.history_model.rowCount() == 1
        assert view.open_po_combo.count() == 2
        assert view.payable_supplier_table.rowCount() == 2
    finally:
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_issue_1059_stale_history_response_suppressed(qtbot, monkeypatch):
    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: [_sample_supplier()]))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [])

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        r1_entered, r1_release = threading.Event(), threading.Event()
        call_idx = [0]

        def ordered_history(**kwargs):
            call_idx[0] += 1
            idx = call_idx[0]
            if idx == 1:
                r1_entered.set()
                assert r1_release.wait(timeout=5)
                return [_sample_purchase(1, "GRN-STALE")]
            return [_sample_purchase(2, "GRN-FRESH")]

        monkeypatch.setattr(PurchaseService, "get_all_purchases", staticmethod(ordered_history))

        view.refresh_history()
        assert r1_entered.wait(timeout=5)

        # Second request finishes first with GRN-FRESH.
        view.refresh_history()
        qtbot.waitUntil(
            lambda: (
                view.history_model.rowCount() == 1 and view.history_model.get_purchase(0).document_number == "GRN-FRESH"
            ),
            timeout=3000,
        )

        # Now release stale request 1; it must NOT overwrite GRN-FRESH.
        r1_release.set()
        qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
        QApplication.processEvents()

        assert view.history_model.rowCount() == 1
        assert view.history_model.get_purchase(0).document_number == "GRN-FRESH"
    finally:
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_issue_1059_payable_search_does_not_requery_db_per_keystroke(qtbot, monkeypatch):
    suppliers = [_sample_supplier(1, "Alpha Traders"), _sample_supplier(2, "Beta Foods")]
    calls = [0]

    def counting_get_all():
        calls[0] += 1
        return suppliers

    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(counting_get_all))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [])

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        assert view.payable_supplier_table.rowCount() == 2
        calls[0] = 0

        for q in ("Alpha", "Beta", ""):
            view.payable_search.setText(q)

        assert calls[0] == 0
        assert view.payable_supplier_table.rowCount() == 2
        view.payable_search.setText("Beta")
        assert calls[0] == 0
        assert view.payable_supplier_table.rowCount() == 1
        assert view.payable_supplier_table.item(0, 1).text() == "Beta Foods"
    finally:
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_issue_1059_grn_commit_and_discrepancy_off_ui_thread_with_single_in_flight_lock(qtbot, monkeypatch):
    supplier = _sample_supplier(1, "Acme Traders")
    product = _sample_product(11, "Rice 5kg", "RICE5")
    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: [supplier]))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [product])
    monkeypatch.setattr(PurchaseOrderService, "get_open_orders", staticmethod(list))

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        view.set_user(SimpleNamespace(id=7))
        view.supplier_combo.setCurrentIndex(0)
        view.invoice_input.setText("INV-1059")
        view.current_purchase_order_id = 5
        view._add_grn_row(product, Decimal("4.000"), Decimal("100.00"))

        disc_entered, disc_release = threading.Event(), threading.Event()
        commit_entered, commit_release = threading.Event(), threading.Event()
        observed = []

        def fake_disc(order_id, items_data):
            observed.append(("discrepancy", threading.current_thread(), order_id))
            disc_entered.set()
            assert disc_release.wait(timeout=5)
            return []

        def fake_receive(req):
            observed.append(("receive", threading.current_thread(), req))
            commit_entered.set()
            assert commit_release.wait(timeout=5)
            return SimpleNamespace(document_number="GRN-1059")

        monkeypatch.setattr(PurchaseOrderService, "check_receipt_discrepancies", staticmethod(fake_disc))
        monkeypatch.setattr(PurchaseService, "receive_goods", staticmethod(fake_receive))
        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.check_permission_with_override",
            lambda perm, parent: SimpleNamespace(id=7),
        )
        info_mock = MagicMock()
        monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.information", info_mock)
        crit_mock = MagicMock()
        monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.critical", crit_mock)

        timer, ticks = _make_heartbeat(view)
        try:
            view.commit_grn()
            assert disc_entered.wait(timeout=5)
            assert view._grn_busy is True
            assert not view.btn_commit.isEnabled()
            # Re-entrant submit while busy is ignored.
            view.commit_grn()

            qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
            disc_release.set()

            qtbot.waitUntil(commit_entered.is_set, timeout=3000)
            assert view._grn_busy is True
            ticks[0] = 0
            qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
            commit_release.set()

            qtbot.waitUntil(lambda: not view._grn_busy, timeout=3000)
        finally:
            disc_release.set()
            commit_release.set()
            timer.stop()

        assert crit_mock.call_args_list == []

        assert [kind for kind, _, _ in observed] == ["discrepancy", "receive"]
        assert all(th is not threading.main_thread() for _, th, _ in observed)
        assert isinstance(observed[1][2], GrnRequest)
        assert view.btn_commit.isEnabled() is True
        assert view.grn_items == []
        info_mock.assert_called_once()
    finally:
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_issue_1059_grn_commit_failure_preserves_form_items(qtbot, monkeypatch):
    supplier = _sample_supplier(1, "Acme Traders")
    product = _sample_product(11, "Rice 5kg", "RICE5")
    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: [supplier]))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [product])

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        view.set_user(SimpleNamespace(id=7))
        view.supplier_combo.setCurrentIndex(0)
        view.invoice_input.setText("INV-FAIL")
        view._add_grn_row(product, Decimal("2.000"), Decimal("100.00"))

        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.check_permission_with_override",
            lambda perm, parent: SimpleNamespace(id=7),
        )
        monkeypatch.setattr(
            PurchaseService,
            "receive_goods",
            staticmethod(lambda req: (_ for _ in ()).throw(RuntimeError("DB locked"))),
        )
        crit_mock = MagicMock()
        monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.critical", crit_mock)

        view.commit_grn()
        qtbot.waitUntil(lambda: not view._grn_busy, timeout=3000)

        crit_mock.assert_called_once()
        assert len(view.grn_items) == 1
        assert view.invoice_input.text() == "INV-FAIL"
        assert view.btn_commit.isEnabled() is True
    finally:
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_issue_1059_payable_detail_and_adjustment_run_off_ui_thread(qtbot, monkeypatch):
    supplier = _sample_supplier(1, "Acme Traders", payable="1500.00")
    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: [supplier]))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [])

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        detail_threads = []
        adj_entered, adj_release = threading.Event(), threading.Event()
        adj_threads = []

        def fake_get_by_id(sid):
            detail_threads.append(threading.current_thread())
            return supplier

        monkeypatch.setattr(SupplierService, "get_supplier_by_id", staticmethod(fake_get_by_id))
        monkeypatch.setattr(
            SupplierPayableService,
            "get_supplier_summary",
            staticmethod(lambda sid: {"current_payable": Decimal("1500.00"), "last_payment_date": None}),
        )
        monkeypatch.setattr(SupplierPayableService, "get_ledger", staticmethod(lambda sid, **kw: []))

        view._open_payable_supplier_row(0)
        qtbot.waitUntil(lambda: view.payable_stack.currentIndex() == 1, timeout=3000)
        assert detail_threads and all(t is not threading.main_thread() for t in detail_threads)

        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.check_permission_with_override",
            lambda perm, parent: SimpleNamespace(id=7),
        )
        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.QInputDialog.getText",
            lambda *a, **k: ("-100.00", True),
        )
        monkeypatch.setattr(AuthService, "get_current_user", staticmethod(lambda: SimpleNamespace(id=7)))
        info_mock = MagicMock()
        monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.information", info_mock)

        def fake_adjust(**kwargs):
            adj_threads.append(threading.current_thread())
            adj_entered.set()
            assert adj_release.wait(timeout=5)

        monkeypatch.setattr(SupplierPayableService, "record_adjustment", staticmethod(fake_adjust))

        timer, ticks = _make_heartbeat(view)
        try:
            view.adjust_payable()
            assert adj_entered.wait(timeout=5)
            assert view._payable_adjust_busy is True
            assert not view.btn_adjust_payable.isEnabled()
            assert not view.btn_make_payment.isEnabled()
            qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)

            adj_release.set()
            qtbot.waitUntil(lambda: not view._payable_adjust_busy, timeout=3000)
            qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
        finally:
            timer.stop()

        assert len(adj_threads) == 1
        assert adj_threads[0] is not threading.main_thread()
        assert view.btn_adjust_payable.isEnabled() is True
        info_mock.assert_called_once()
    finally:
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_issue_1059_view_destroyed_mid_flight_does_not_crash(qtbot, monkeypatch):
    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: [_sample_supplier()]))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [])

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    entered, release = threading.Event(), threading.Event()

    def slow_history(**kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return [_sample_purchase()]

    monkeypatch.setattr(PurchaseService, "get_all_purchases", staticmethod(slow_history))

    view.refresh_history()
    assert entered.wait(timeout=5)

    view.deleteLater()
    qtbot.waitUntil(lambda: view._is_destroyed, timeout=2000)

    release.set()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
    QApplication.processEvents()


def test_duplicate_invoice_lookup_debounced_and_ignores_stale_supplier_response(qtbot, monkeypatch):
    from cbpos.ui.workers import PurchaseDuplicateInvoiceCheckWorker

    # Ensure real worker runs off UI thread
    saved = PurchaseDuplicateInvoiceCheckWorker.__dict__.get("start")
    if saved is not None:
        del PurchaseDuplicateInvoiceCheckWorker.start

    sup1 = _sample_supplier(1, "Supplier One")
    sup2 = _sample_supplier(2, "Supplier Two")
    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(lambda: [sup1, sup2]))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [])

    sup1_entered, sup1_release = threading.Event(), threading.Event()
    match_for_sup1 = [
        SimpleNamespace(
            id=501,
            document_number="GRN-501",
            reference_external="D-100",
            date=datetime(2027, 1, 1, 9, 0),
            total_cost=Decimal("400.00"),
            status="COMPLETED",
            delivery_ordinal=1,
            items=(),
            to_dict=lambda: {
                "id": 501,
                "document_number": "GRN-501",
                "reference_external": "D-100",
                "date": "2027-01-01T09:00:00",
                "total_cost": "400.00",
                "status": "COMPLETED",
                "delivery_ordinal": 1,
                "items": [],
            },
        )
    ]

    def fake_find(supplier_id: int, reference: str):
        if supplier_id == 1:
            sup1_entered.set()
            assert sup1_release.wait(timeout=5)
            return match_for_sup1
        return []

    monkeypatch.setattr(PurchaseService, "find_duplicate_invoices", staticmethod(fake_find))

    view = PurchaseView()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)

    try:
        view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(1))
        view.invoice_input.setText("D-100")
        qtbot.waitUntil(sup1_entered.is_set, timeout=5000)

        # Operator switches to supplier 2 before supplier 1's lookup returns
        view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(2))
        qtbot.waitUntil(lambda: view._dup_check_gen >= 2, timeout=3000)
        qtbot.waitUntil(lambda: view._dup_matches == [], timeout=3000)

        # Release stale supplier 1 result; banner must stay hidden for supplier 2
        sup1_release.set()
        qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
        QApplication.processEvents()

        assert view._dup_matches == []
        assert not view.grn_duplicate_banner.isVisible()
    finally:
        sup1_release.set()
        if saved is not None:
            PurchaseDuplicateInvoiceCheckWorker.start = saved
        wait_for_background_jobs(3000)
        view.deleteLater()
        QApplication.processEvents()


def test_grn_commit_worker_emits_structured_duplicate_conflict_payload(qtbot, monkeypatch):
    from PyQt6 import sip

    from cbpos.core.services.purchase_service import DuplicateReceiptMatch, DuplicateSupplierInvoice

    match = DuplicateReceiptMatch(
        id=77,
        document_number="GRN-0077",
        reference_external="D-100",
        date=datetime(2027, 1, 1, 12, 0),
        total_cost=Decimal("400.00"),
        status="COMPLETED",
        delivery_ordinal=1,
        items=({"product_name": "Mango", "qty": "10.000", "unit": "kg", "line_total": "400.00"},),
    )

    def raise_dup(_req):
        raise DuplicateSupplierInvoice(1, "D-100", "d-100", [match])

    monkeypatch.setattr(PurchaseService, "receive_goods", staticmethod(raise_dup))

    worker = PurchaseGrnCommitWorker(MagicMock())
    conflicts = []
    finished = []
    worker.conflict_detected.connect(conflicts.append)
    worker.finished_result.connect(lambda ok, p, err: finished.append((ok, p, err)))

    worker.start()
    qtbot.waitUntil(lambda: len(conflicts) == 1, timeout=3000)
    qtbot.waitUntil(lambda: sip.isdeleted(worker) or not worker.isRunning(), timeout=3000)

    assert len(finished) == 0
    assert conflicts[0]["match_ids"] == [77]
    assert conflicts[0]["matches"][0]["document_number"] == "GRN-0077"
    assert conflicts[0]["matches"][0]["items"][0]["unit"] == "kg"
