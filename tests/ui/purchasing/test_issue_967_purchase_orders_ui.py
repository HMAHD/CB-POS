"""UI, dialog, permission, and off-thread worker tests for Purchase Orders screen (#967)."""

from __future__ import annotations

import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMenu

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import AuditLog, Permission, Product, PurchaseOrder, Role, Supplier, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.i18n import _t
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.dialogs.purchase_order_dialog import (
    CancelPurchaseOrderDialog,
    PurchaseOrderDetailDialog,
    PurchaseOrderDialog,
)
from cbpos.ui.views.purchase_view import PurchaseView
from cbpos.ui.workers import (
    PurchaseOpenOrdersLoadWorker,
    PurchaseOrdersLoadWorker,
    PurchaseProductsLoadWorker,
    PurchaseSuppliersLoadWorker,
    running_background_jobs,
    wait_for_background_jobs,
)

pytestmark = [pytest.mark.usefixtures("qapp"), pytest.mark.ui]


def _seed_user(db_session, username: str, perm_codes: list[str]) -> User:
    perms = []
    for code in perm_codes:
        perm = db_session.query(Permission).filter_by(code=code).first()
        if perm is None:
            perm = Permission(code=code)
            db_session.add(perm)
            db_session.flush()
        perms.append(perm)
    role = Role(name=f"Role_{username}", permissions=perms)
    user = User(username=username, pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _seed_catalog(db_session, suffix: str):
    sup = Supplier(company_name=f"PO UI Supplier {suffix}", phone="0770001122")
    prod = Product(
        name_en=f"PO UI Tea {suffix}",
        barcode=f"POUI{suffix}",
        price=Decimal("400.00"),
        cost=Decimal("250.00"),
        stock_qty=Decimal("10.000"),
    )
    db_session.add_all([sup, prod])
    db_session.flush()
    return sup, prod


def test_issue_967_d17_tab_order_and_goods_received_stack(db_session):
    """PurchaseView matches D17 tabs and stacks History -> New GRN inside Goods Received."""
    view = PurchaseView()
    assert view.tabs.count() == 4
    assert view.tabs.tabText(0) == _t("purchase.tab_suppliers")
    assert view.tabs.tabText(1) == _t("purchase.tab_purchase_orders")
    assert view.tabs.tabText(2) == _t("purchase.tab_goods_received")
    assert view.tabs.tabText(3) == _t("purchase.tab_payables")

    assert view.tabs.widget(view.TAB_GOODS_RECEIVED) is view.goods_received_tab
    assert view.goods_received_stack.currentWidget() is view.history_tab

    view.btn_new_grn.click()
    assert view.tabs.currentWidget() is view.goods_received_tab
    assert view.goods_received_stack.currentWidget() is view.grn_tab

    view.btn_grn_back.click()
    assert view.goods_received_stack.currentWidget() is view.history_tab


def test_issue_967_form_dialog_validation_keyboard_and_payload(db_session):
    """PurchaseOrderDialog validates inline, handles Enter/Escape cleanly, and returns Decimal payload."""
    sup, prod = _seed_catalog(db_session, "dlg")
    dlg = PurchaseOrderDialog(suppliers=[sup], products=[prod])
    assert isinstance(dlg, FormDialog)

    # Submitting blank fails validation and focuses first errored field (supplier)
    assert dlg.submit() is False
    assert dlg.field_error("supplier") == _t("purchase.no_supplier_msg")
    assert dlg.field_error("items") == _t("purchase.po_error_no_items")

    # Select supplier, type product + qty + cost, press Enter on cost_input -> adds line without closing dialog
    dlg.supplier_combo.setCurrentIndex(dlg.supplier_combo.findData(sup.id))
    dlg.product_search.setText(prod.barcode)
    dlg.qty_input.setValue(Decimal("3"))
    dlg.cost_input.setValue(Decimal("245.50"))
    dlg.cost_input.setFocus()
    QTest.keyClick(dlg.cost_input, Qt.Key.Key_Return)

    assert dlg.result() == 0
    assert dlg.items_table.rowCount() == 1
    assert "736.50" in dlg.total_label.text()

    # Save as Draft submits with mark_ordered = False
    dlg.notes_input.setText("Keep cool")
    dlg.btn_save_draft.click()
    assert dlg.result() == QDialog.DialogCode.Accepted
    payload = dlg.get_payload()
    assert payload["supplier_id"] == sup.id
    assert payload["notes"] == "Keep cool"
    assert payload["mark_ordered"] is False
    assert payload["items"] == [
        {"product_id": prod.id, "qty_ordered": Decimal("3.000"), "expected_cost": Decimal("245.50")}
    ]

    # Escape cancels without accepting
    dlg2 = PurchaseOrderDialog(suppliers=[sup], products=[prod])
    QTest.keyClick(dlg2, Qt.Key.Key_Escape)
    assert dlg2.result() == QDialog.DialogCode.Rejected


def test_issue_967_po_tab_actions_edit_mark_ordered_cancel_receive_and_pdf(db_session, tmp_path: Path, monkeypatch):
    """PO tab buttons obey status rules, execute Draft->Ordered->Receive/Cancel, and export PDF."""
    user = _seed_user(
        db_session,
        "po_ui_mgr",
        [Permissions.PURCHASE_VIEW, Permissions.PURCHASE_CREATE_PO, Permissions.PURCHASE_CREATE_GRN],
    )
    AuthService._current_user = user
    sup, prod = _seed_catalog(db_session, "act")

    draft_po = PurchaseOrderService.create_purchase_order(
        sup.id,
        user.id,
        [{"product_id": prod.id, "qty_ordered": Decimal("4"), "expected_cost": Decimal("240.00")}],
        notes="Draft PO",
        status="DRAFT",
    )

    view = PurchaseView()
    view.set_user(user)
    view.tabs.setCurrentIndex(view.TAB_PURCHASE_ORDERS)

    assert view.po_model.rowCount() == 1
    assert view.empty_po_label.isVisibleTo(view.po_table) is False

    view.po_table.selectRow(0)
    assert view.btn_po_view.isEnabled()
    assert view.btn_po_edit.isEnabled()
    assert view.btn_po_mark_ordered.isEnabled()
    assert view.btn_po_print_pdf.isEnabled()
    assert view.btn_po_cancel.isEnabled()
    assert not view.btn_po_receive.isEnabled()

    # Mark Ordered transitions status & updates toolbar gating
    view.mark_selected_po_ordered()
    db_session.expire_all()
    assert db_session.get(PurchaseOrder, draft_po.id).status == "ORDERED"

    view.po_table.selectRow(0)
    assert not view.btn_po_edit.isEnabled()
    assert not view.btn_po_mark_ordered.isEnabled()
    assert view.btn_po_receive.isEnabled()
    assert view.btn_po_cancel.isEnabled()

    # Receive Goods switches to Goods Received -> New GRN prefilled with expected_cost (240.00)
    view.receive_selected_po()
    assert view.tabs.currentWidget() is view.goods_received_tab
    assert view.goods_received_stack.currentWidget() is view.grn_tab
    assert view.current_purchase_order_id == draft_po.id
    assert len(view.grn_items) == 1
    assert view.grn_items[0]["cost"] == Decimal("240.00")

    # Export PDF via mocked file picker
    pdf_out = tmp_path / "exported_po.pdf"
    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.QFileDialog.getSaveFileName",
        lambda *a, **k: (str(pdf_out), "PDF Files (*.pdf)"),
    )
    info_calls = []
    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.QMessageBox.information",
        lambda *a, **k: info_calls.append(a),
    )
    view.tabs.setCurrentIndex(view.TAB_PURCHASE_ORDERS)
    view.po_table.selectRow(0)
    view.print_selected_po_pdf()
    assert pdf_out.exists() and pdf_out.read_bytes().startswith(b"%PDF-")
    assert len(info_calls) == 1

    # Cancel PO via CancelPurchaseOrderDialog
    class FakeCancelDialog:
        def __init__(self, doc_num, parent=None):
            pass

        def exec(self):
            return True

        def get_reason(self):
            return "Duplicate order"

    monkeypatch.setattr("cbpos.ui.views.purchase_view.CancelPurchaseOrderDialog", FakeCancelDialog)
    view.cancel_selected_po()
    db_session.expire_all()
    cancelled = db_session.get(PurchaseOrder, draft_po.id)
    assert cancelled.status == "CANCELLED"
    assert cancelled.cancel_reason == "Duplicate order"
    assert (
        db_session.query(AuditLog).filter_by(event_type="PURCHASE_ORDER", action="CANCEL_PURCHASE_ORDER").first()
        is not None
    )

    view.po_table.selectRow(0)
    assert not view.btn_po_edit.isEnabled()
    assert not view.btn_po_mark_ordered.isEnabled()
    assert not view.btn_po_receive.isEnabled()
    assert not view.btn_po_cancel.isEnabled()


def test_issue_967_context_menu_detail_dialog_and_permission_denied(db_session, monkeypatch):
    """Context menu uses shared icons, detail dialog renders, and unauthorized user cannot mutate POs."""
    cashier = _seed_user(db_session, "po_ui_cashier", [Permissions.PURCHASE_VIEW])
    AuthService._current_user = cashier
    sup, prod = _seed_catalog(db_session, "deny")

    view = PurchaseView()
    view.set_user(cashier)
    view.tabs.setCurrentIndex(view.TAB_PURCHASE_ORDERS)
    assert view.empty_po_label.isVisibleTo(view.po_table) is True

    # Clicking New PO as user lacking purchase.create_po fails closed without opening dialog
    opened = []
    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.PurchaseOrderDialog",
        lambda *a, **k: opened.append(True),
    )
    view.new_purchase_order()
    assert opened == []

    # Cancel dialog rejects empty reason with inline error
    cancel_dlg = CancelPurchaseOrderDialog("PO-2026-00001")
    assert cancel_dlg.submit() is False
    assert cancel_dlg.field_error("reason") == _t("purchase.po_cancel_reason_required")

    # Detail dialog displays PO rows cleanly
    mgr = _seed_user(db_session, "po_ui_det_mgr", [Permissions.PURCHASE_CREATE_PO])
    order = PurchaseOrderService.create_purchase_order(
        sup.id,
        mgr.id,
        [{"product_id": prod.id, "qty_ordered": Decimal("2"), "expected_cost": Decimal("250.00")}],
        notes="Detail check",
        status="ORDERED",
    )
    detail_dlg = PurchaseOrderDetailDialog(order, on_receive=lambda _o: None)
    assert detail_dlg.table.rowCount() == 1
    assert detail_dlg.btn_receive.isEnabled()

    # Context menu for selected PO row has icon-backed actions
    view.refresh_purchase_orders()
    view.po_table.selectRow(0)
    captured_menus = []
    monkeypatch.setattr(QMenu, "exec", lambda self, pos: captured_menus.append(list(self.actions())))
    rect = view.po_table.visualRect(view.po_model.index(0, 0))
    view._show_po_context_menu(rect.center())
    assert len(captured_menus) == 1
    assert all(not a.icon().isNull() for a in captured_menus[0] if not a.isSeparator())


def test_issue_967_po_tab_loads_off_ui_thread(qtbot, monkeypatch):
    """PurchaseOrdersLoadWorker executes off the Qt UI thread without stalling timers."""
    from cbpos.core.services.product_service import ProductService
    from cbpos.core.services.purchase_service import PurchaseService
    from cbpos.core.services.supplier_service import SupplierService

    worker_classes = (
        PurchaseSuppliersLoadWorker,
        PurchaseProductsLoadWorker,
        PurchaseOpenOrdersLoadWorker,
        PurchaseOrdersLoadWorker,
    )
    saved_starts = {}
    for cls in worker_classes:
        if "start" in cls.__dict__:
            saved_starts[cls] = cls.__dict__["start"]
            del cls.start

    monkeypatch.setattr(SupplierService, "get_all_suppliers", staticmethod(list))
    monkeypatch.setattr(ProductService, "get_all_products", lambda self: [])
    monkeypatch.setattr(PurchaseOrderService, "get_open_orders", staticmethod(list))
    monkeypatch.setattr(PurchaseService, "get_all_purchases", staticmethod(list))
    monkeypatch.setattr(PurchaseOrderService, "list_orders", staticmethod(lambda **kw: []))

    try:
        view = PurchaseView()
        qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
        try:
            entered, release = threading.Event(), threading.Event()
            threads: list[threading.Thread] = []

            def slow_list(**kwargs):
                threads.append(threading.current_thread())
                entered.set()
                assert release.wait(timeout=5)
                return [
                    SimpleNamespace(
                        id=1,
                        document_number="PO-2026-00099",
                        supplier=SimpleNamespace(company_name="Thread Supplier"),
                        date=datetime.now(),
                        status="ORDERED",
                        items=[1],
                        total_amount=Decimal("500.00"),
                    )
                ]

            monkeypatch.setattr(PurchaseOrderService, "list_orders", staticmethod(slow_list))

            ticks = [0]
            timer = QTimer(view)
            timer.setInterval(15)
            timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
            timer.start()
            try:
                view.tabs.setCurrentIndex(view.TAB_PURCHASE_ORDERS)
                assert entered.wait(timeout=5)
                ticks[0] = 0
                qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)
                release.set()
                qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
            finally:
                timer.stop()

            assert threads and all(t is not threading.main_thread() for t in threads)
            assert view.po_model.rowCount() == 1
        finally:
            wait_for_background_jobs(3000)
            view.deleteLater()
            QApplication.processEvents()
    finally:
        wait_for_background_jobs(3000)
        for cls, prev in saved_starts.items():
            cls.start = prev
