"""UI tests for #971 (UM-5 Stock Control section, Reorder grouping/multi-PO, Adjustments tab)."""

from __future__ import annotations

import threading
from decimal import Decimal

import pytest
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import AuditLog, InventoryLog, Permission, Product, PurchaseOrder, Role, Supplier, User
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.management_view import ManagementView
from cbpos.ui.views.reorder_view import ReorderView
from cbpos.ui.views.stock_control_view import StockControlView
from cbpos.ui.views.stock_take_view import StockTakeView
from cbpos.ui.workers import ReorderBatchPoWorker

pytestmark = pytest.mark.usefixtures("qapp")

_seq = 0


@pytest.fixture(autouse=True)
def _restore_lang():
    prev = get_language()
    yield
    set_language(prev)


def _make_user(db_session, prefix: str, perm_codes: list[str]) -> User:
    global _seq
    _seq += 1
    perms = []
    for code in perm_codes:
        perm = db_session.query(Permission).filter_by(code=code).first() or Permission(code=code)
        perms.append(perm)
    role = Role(name=f"{prefix}_Role_{_seq}", permissions=perms)
    user = User(username=f"{prefix}_user_{_seq}", pin_hash="hash", role=role)
    db_session.add_all([*perms, role, user])
    db_session.flush()
    return user


def _make_supplier_and_product(
    db_session,
    *,
    sup_name: str | None,
    prod_name: str,
    barcode: str,
    stock_qty: str = "2.000",
    reorder_point: str = "5.000",
    preferred_qty: str = "20.000",
) -> tuple[Supplier | None, Product]:
    supplier = None
    if sup_name is not None:
        supplier = Supplier(company_name=sup_name)
        db_session.add(supplier)
        db_session.flush()
    product = Product(
        name_en=prod_name,
        barcode=barcode,
        price=Decimal("100.00"),
        cost=Decimal("60.00"),
        stock_qty=Decimal(stock_qty),
        reorder_point=Decimal(reorder_point),
        preferred_qty=Decimal(preferred_qty),
        default_supplier_id=supplier.id if supplier is not None else None,
    )
    db_session.add(product)
    db_session.flush()
    return supplier, product


def test_issue_971_sidebar_combines_stock_take_and_reorder_into_stock_control(db_session):
    mgmt = ManagementView()
    try:
        assert hasattr(mgmt, "btn_stock_control")
        assert not hasattr(mgmt, "btn_stock_take")
        assert not hasattr(mgmt, "btn_reorder")
        assert mgmt.btn_warranty.objectName() == "SidebarButton"
        assert "&&" in mgmt.btn_warranty.text()
        assert mgmt._view_attr_names[9] == "stock_control_view"
        assert mgmt._view_attr_names[10] == "warranty_view"

        mgmt.switch_tab(9)
        sc_view = mgmt.stack.currentWidget()
        assert isinstance(sc_view, StockControlView)
        assert sc_view.tabs.count() == 3
        assert sc_view.tabs.widget(0) is sc_view.reorder_view
        assert isinstance(sc_view.tabs.widget(1), StockTakeView)
        assert sc_view.tabs.widget(2) is sc_view.adjustments_view
        assert _t("management.sidebar_stock_control") in mgmt.lbl_header_title.text()
    finally:
        mgmt.deleteLater()


def test_issue_971_role_gating_inside_stock_control_tabs(db_session):
    mgmt = ManagementView()
    try:
        sc = mgmt._get_or_create_view(9)
        assert isinstance(sc, StockControlView)

        # User with STOCK_TAKE_VIEW only sees Stock Count tab + Stock Control sidebar
        count_only = _make_user(db_session, "CountOnly", [Permissions.STOCK_TAKE_VIEW])
        mgmt.set_user(count_only)
        assert not mgmt.btn_stock_control.isHidden()
        assert not sc.tabs.isTabVisible(0)
        assert sc.tabs.isTabVisible(1)
        assert not sc.tabs.isTabVisible(2)
        assert sc.tabs.currentIndex() == 1

        # User with STOCK_ADJUST only sees Adjustments tab
        adjust_only = _make_user(db_session, "AdjustOnly", [Permissions.INVENTORY_STOCK_ADJUST])
        mgmt.set_user(adjust_only)
        assert not mgmt.btn_stock_control.isHidden()
        assert not sc.tabs.isTabVisible(0)
        assert not sc.tabs.isTabVisible(1)
        assert sc.tabs.isTabVisible(2)
        assert sc.tabs.currentIndex() == 2

        # Manager with MANAGEMENT_VIEW + STOCK_TAKE_VIEW + INVENTORY_STOCK_ADJUST sees all 3 tabs
        manager = _make_user(
            db_session,
            "StockMgr",
            [Permissions.MANAGEMENT_VIEW, Permissions.STOCK_TAKE_VIEW, Permissions.INVENTORY_STOCK_ADJUST],
        )
        mgmt.set_user(manager)
        assert all(sc.tabs.isTabVisible(i) for i in range(3))

        # Cashier with only SALES_VIEW sees neither sidebar nor Stock Control
        cashier = _make_user(db_session, "Cashier971", [Permissions.SALES_VIEW])
        mgmt.set_user(cashier)
        assert mgmt.btn_stock_control.isHidden()
    finally:
        mgmt.deleteLater()


def test_issue_971_reorder_groups_by_supplier_and_header_click_selects_group(db_session):
    sup_a, prod_a1 = _make_supplier_and_product(
        db_session, sup_name="Beta Foods", prod_name="Beta Biscuit", barcode="GRP-UI-1"
    )
    prod_a2 = Product(
        name_en="Beta Milk",
        barcode="GRP-UI-2",
        price=Decimal("200.00"),
        cost=Decimal("130.00"),
        stock_qty=Decimal("1.000"),
        reorder_point=Decimal("6.000"),
        preferred_qty=Decimal("24.000"),
        default_supplier_id=sup_a.id,
    )
    db_session.add(prod_a2)
    _, prod_orphan = _make_supplier_and_product(db_session, sup_name=None, prod_name="No Sup Item", barcode="GRP-UI-3")
    db_session.commit()

    view = ReorderView()
    try:
        view.load_reorder_items()
        header_rows = [r for r in range(view.table.rowCount()) if view._is_group_header(r)]
        assert len(header_rows) >= 2

        beta_header_row = next(
            r for r in header_rows if view.table.item(r, 0).data(ReorderView.GROUP_SUPPLIER_ROLE) == sup_a.id
        )
        assert "Beta Foods (2)" in view.table.item(beta_header_row, 0).text()

        # Clicking the Beta Foods header selects both Beta products
        view.table.clicked.emit(view.table.model().index(beta_header_row, 0))
        selected_ids = {view._row_product_id(r) for r in view._selected_product_rows()}
        assert selected_ids == {prod_a1.id, prod_a2.id}
        assert prod_orphan.id not in selected_ids
        assert view.btn_create_supplier_po.isEnabled()
    finally:
        view.deleteLater()


def test_issue_971_row_actions_open_prefilled_po_dialog_and_adjust_level_and_open_product(db_session, monkeypatch):
    user = _make_user(
        db_session,
        "RowAct",
        [Permissions.MANAGEMENT_VIEW, Permissions.INVENTORY_EDIT, Permissions.PURCHASE_CREATE_PO],
    )
    sup, prod = _make_supplier_and_product(
        db_session, sup_name="Action Supplier", prod_name="Action Tea", barcode="ACT-971"
    )
    db_session.commit()

    view = ReorderView()
    view.set_user(user)
    view.load_reorder_items()
    try:
        target_row = next(r for r in range(view.table.rowCount()) if view._row_product_id(r) == prod.id)
        view.table.selectRow(target_row)

        # 1. Row action: Create PO for Supplier -> opens UM-1 PurchaseOrderDialog prefilled
        captured_po_dialogs = []

        class _FakePoDialog:
            def __init__(self, *, suppliers, products, prefill_supplier_id=None, prefill_items=None, parent=None):
                captured_po_dialogs.append((prefill_supplier_id, prefill_items))

            def exec(self):
                return True

            def get_payload(self):
                return {
                    "supplier_id": sup.id,
                    "notes": "From Reorder action",
                    "items": [
                        {
                            "product_id": prod.id,
                            "qty_ordered": Decimal("18.000"),
                            "expected_cost": Decimal("60.00"),
                        }
                    ],
                    "mark_ordered": True,
                }

        monkeypatch.setattr("cbpos.ui.views.reorder_view.PurchaseOrderDialog", _FakePoDialog)
        monkeypatch.setattr("cbpos.ui.views.reorder_view.QMessageBox.information", lambda *a, **k: None)

        view.create_po_for_selected_supplier()
        assert len(captured_po_dialogs) == 1
        prefill_sup_id, prefill_items = captured_po_dialogs[0]
        assert prefill_sup_id == sup.id
        assert len(prefill_items) == 1
        assert prefill_items[0]["product_id"] == prod.id

        db_session.expire_all()
        created_po = db_session.query(PurchaseOrder).filter_by(supplier_id=sup.id).first()
        assert created_po is not None
        assert created_po.notes == "From Reorder action"

        # 2. Row action: Adjust Reorder Level -> updates DB + AuditLog
        class _FakeAdjustDialog:
            def __init__(self, **kwargs):
                pass

            def exec(self):
                return True

            def get_values(self):
                return Decimal("12.000"), Decimal("45.000")

        monkeypatch.setattr("cbpos.ui.views.reorder_view.AdjustReorderLevelDialog", _FakeAdjustDialog)
        view.table.selectRow(target_row)
        view.adjust_selected_reorder_level()

        db_session.expire_all()
        refreshed = db_session.get(Product, prod.id)
        assert refreshed.reorder_point == Decimal("12.000")
        assert refreshed.preferred_qty == Decimal("45.000")
        assert db_session.query(AuditLog).filter_by(user_id=user.id, action="REORDER_LEVEL_UPDATE").first() is not None

        # 3. Row action: Open Product -> emits product_id signal
        opened = []
        view.open_product_requested.connect(opened.append)
        view.table.selectRow(target_row)
        view.open_selected_product()
        assert opened == [prod.id]
    finally:
        view.deleteLater()


def test_issue_971_mixed_supplier_confirmation_lists_suppliers_and_reports_partial_failure(db_session, monkeypatch):
    user = _make_user(db_session, "MultiPO", [Permissions.MANAGEMENT_VIEW, Permissions.PURCHASE_CREATE_PO])
    sup_a, prod_a = _make_supplier_and_product(
        db_session, sup_name="North Traders", prod_name="North Rice", barcode="MPO-1"
    )
    sup_b, prod_b = _make_supplier_and_product(
        db_session, sup_name="South Traders", prod_name="South Oil", barcode="MPO-2"
    )
    db_session.commit()

    view = ReorderView()
    view.set_user(user)
    view.load_reorder_items()
    try:
        rows_to_select = [r for r in range(view.table.rowCount()) if view._row_product_id(r) in (prod_a.id, prod_b.id)]
        view._select_rows(rows_to_select)

        questions = []
        warnings = []

        def fake_question(parent, title, text, buttons, default):
            questions.append(text)
            return QMessageBox.StandardButton.Yes

        orig_create = PurchaseOrderService.create_purchase_order

        def flaky_create(supplier_id, user_id, items, **kwargs):
            if supplier_id == sup_b.id:
                raise RuntimeError("Simulated supplier failure")
            return orig_create(supplier_id=supplier_id, user_id=user_id, items=items, **kwargs)

        monkeypatch.setattr("cbpos.ui.views.reorder_view.QMessageBox.question", fake_question)
        monkeypatch.setattr("cbpos.ui.views.reorder_view.QMessageBox.warning", lambda p, t, m: warnings.append(m))
        monkeypatch.setattr("cbpos.ui.views.reorder_view.QMessageBox.information", lambda *a, **k: None)
        monkeypatch.setattr(PurchaseOrderService, "create_purchase_order", staticmethod(flaky_create))

        view.create_purchase_order()

        assert len(questions) == 1
        assert "North Traders" in questions[0]
        assert "South Traders" in questions[0]
        assert len(warnings) == 1
        assert "South Traders" in warnings[0]
        assert db_session.query(PurchaseOrder).filter_by(supplier_id=sup_a.id).count() == 1
        assert db_session.query(PurchaseOrder).filter_by(supplier_id=sup_b.id).count() == 0
    finally:
        view.deleteLater()


def test_issue_971_batch_po_worker_executes_off_ui_thread(qtbot, monkeypatch):
    seen_threads = []

    def fake_create(**kwargs):
        seen_threads.append(threading.current_thread())
        return type("FakeOrder", (), {"id": 99, "document_number": "PO-MOCK-1"})()

    monkeypatch.setattr(PurchaseOrderService, "create_purchase_order", staticmethod(fake_create))
    monkeypatch.delattr(ReorderBatchPoWorker, "start", raising=False)

    results = []
    worker = ReorderBatchPoWorker(
        supplier_groups=[
            {"supplier_id": 1, "supplier_name": "Mock Sup", "items": [{"product_id": 1, "order_qty": Decimal("5")}]}
        ],
        user_id=1,
        approved_by=1,
    )
    worker.finished_result.connect(lambda c, f: results.append((c, f)))
    with qtbot.waitSignal(worker.finished_result, timeout=3000):
        QThread.start(worker)

    assert len(results) == 1
    assert len(results[0][0]) == 1
    assert results[0][1] == []
    assert len(seen_threads) == 1
    assert seen_threads[0] is not threading.main_thread()


def test_issue_971_adjustments_tab_loads_history_filters_and_launches_794_dialog(db_session, monkeypatch):
    user = _make_user(
        db_session,
        "AdjTab",
        [Permissions.MANAGEMENT_VIEW, Permissions.INVENTORY_STOCK_ADJUST],
    )
    _, prod = _make_supplier_and_product(
        db_session, sup_name="Adj Sup", prod_name="Adjustment Biscuit", barcode="ADJ-UI-971"
    )
    log = InventoryLog(
        product_id=prod.id,
        qty_change=Decimal("-1.000"),
        new_qty=Decimal("1.000"),
        reason="DAMAGED: Wet box",
        user_id=user.id,
    )
    db_session.add(log)
    db_session.commit()

    sc = StockControlView()
    sc.set_user(user)
    try:
        adj_tab = sc.adjustments_view
        adj_tab.load_adjustments()
        assert adj_tab.table.rowCount() >= 1

        # Filter to EXPIRED hides the DAMAGED row
        expired_idx = adj_tab.reason_combo.findData("EXPIRED")
        adj_tab.reason_combo.setCurrentIndex(expired_idx)
        for r in range(adj_tab.table.rowCount()):
            assert adj_tab.table.item(r, 2).text() != "ADJ-UI-971"

        # Reset filter to All -> DAMAGED row reappears
        adj_tab.reason_combo.setCurrentIndex(0)
        barcodes = [adj_tab.table.item(r, 2).text() for r in range(adj_tab.table.rowCount())]
        assert "ADJ-UI-971" in barcodes

        # Launch + Adjust Stock -> picker -> StockAdjustmentDialog (#794)
        picked = []
        opened_794 = []

        class _FakePicker:
            def __init__(self, products, parent=None):
                picked.append(len(products))

            def exec(self):
                return True

            def selected_product(self):
                return prod

        class _FakeAdjust794:
            def __init__(self, product, inventory_service=None, parent=None):
                opened_794.append(product.id)

            def exec(self):
                return True

        monkeypatch.setattr("cbpos.ui.views.stock_control_view.SelectProductForAdjustmentDialog", _FakePicker)
        monkeypatch.setattr("cbpos.ui.views.stock_control_view.StockAdjustmentDialog", _FakeAdjust794)
        adj_tab.open_new_adjustment()
        assert picked and picked[0] >= 1
        assert opened_794 == [prod.id]
    finally:
        sc.deleteLater()


def test_issue_971_stock_count_rename_and_trilingual_tabs(db_session):
    sc = StockControlView()
    try:
        set_language("en")
        assert sc.tabs.tabText(0) == "Reorder"
        assert sc.tabs.tabText(1) == "Stock Count"
        assert sc.tabs.tabText(2) == "Adjustments"
        assert "Stock Take" not in _t("management.sidebar_stock_take")
        assert _t("management.sidebar_stock_control") == "Stock Control"

        set_language("si")
        assert sc.tabs.tabText(1) == _t("stock_control.tab_stock_count")
        assert sc.tabs.tabText(2) == _t("stock_control.tab_adjustments")

        set_language("ta")
        assert sc.tabs.tabText(1) == _t("stock_control.tab_stock_count")
        assert sc.tabs.tabText(2) == _t("stock_control.tab_adjustments")
    finally:
        sc.deleteLater()


def test_issue_971_open_product_routes_to_inventory_tab(db_session, monkeypatch):
    user = _make_user(
        db_session,
        "NavProd",
        [Permissions.MANAGEMENT_VIEW, Permissions.INVENTORY_VIEW, Permissions.INVENTORY_EDIT],
    )
    _, prod = _make_supplier_and_product(db_session, sup_name="Nav Sup", prod_name="Nav Sugar", barcode="NAV-971")
    db_session.commit()

    mgmt = ManagementView()
    mgmt.set_user(user)
    try:
        opened_products = []

        class _FakeProdEditor:
            def __init__(self, product=None, parent=None):
                opened_products.append(product.id if product else None)

            def exec(self):
                return False

        monkeypatch.setattr("cbpos.ui.views.inventory_view.ProductEditor", _FakeProdEditor)
        monkeypatch.setattr("cbpos.core.services.auth_service.AuthService.get_current_user", lambda: user)

        mgmt.switch_tab(9)
        sc = mgmt.stock_control_view
        assert isinstance(sc, StockControlView)
        sc.reorder_view.open_product_requested.emit(prod.id)

        assert mgmt.stack.currentWidget() is mgmt.inventory_view
        assert mgmt.inventory_view.search_input.text() == "NAV-971"
        assert opened_products == [prod.id]
    finally:
        mgmt.deleteLater()


def test_issue_1078_stock_control_defers_adjustments_load_and_sanitizes_sql_errors(db_session, monkeypatch):
    """StockControlView must not query inventory_logs until Adjustments tab activates, and workers must never leak raw SQL (#1078)."""
    from sqlalchemy.exc import OperationalError

    from cbpos.ui.views.stock_control_view import StockAdjustmentsTab
    from cbpos.ui.workers import StockAdjustmentsLoadWorker

    calls: list[str] = []
    orig_load = StockAdjustmentsTab.load_adjustments

    def _spy_load(self):
        calls.append("load_adjustments")
        return orig_load(self)

    monkeypatch.setattr(StockAdjustmentsTab, "load_adjustments", _spy_load)

    sc = StockControlView()
    try:
        # On initial StockControlView open (Tab 0 = Reorder), hidden Adjustments tab must not fire DB load
        assert sc.tabs.currentIndex() == 0
        assert calls == []

        # Switching to Tab 2 (Adjustments) triggers on_activated -> load_adjustments
        sc.tabs.setCurrentIndex(2)
        assert calls == ["load_adjustments"]
    finally:
        sc.deleteLater()

    # Simulate SQLite OperationalError inside StockAdjustmentsLoadWorker
    def _boom(*_args, **_kwargs):
        raise OperationalError(
            "SELECT inventory_logs.id, inventory_logs.synced FROM inventory_logs",
            {},
            Exception("no such column: inventory_logs.synced"),
        )

    monkeypatch.setattr("cbpos.core.services.inventory_service.InventoryService.list_adjustments", _boom)

    emitted: list[tuple[int, object, str]] = []
    worker = StockAdjustmentsLoadWorker(1)
    worker.finished_result.connect(lambda gen, rows, err: emitted.append((gen, rows, err)))
    worker.run()

    assert len(emitted) == 1
    _gen, rows, err_msg = emitted[0]
    assert rows is None
    assert err_msg == _t("common.unknown_error")
    assert _t("errors.db_connection_lost") not in err_msg
    assert "SELECT " not in err_msg
    assert "inventory_logs.synced" not in err_msg
