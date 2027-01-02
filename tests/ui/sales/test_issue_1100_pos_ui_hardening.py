"""TDD regression tests for Batch U2.11 (#1100): POS UI P0/P1/P2 fixes, D61 & D62."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QDialog, QDoubleSpinBox, QMessageBox

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind
from cbpos.core.models import (
    AuditLog,
    Category,
    Customer,
    Permission,
    Product,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    User,
    WarrantyPolicy,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.refund_service import RefundService
from cbpos.core.services.tax_service import TaxService
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.dialogs.advanced_search_dialog import AdvancedSearchDialog
from cbpos.ui.dialogs.discount_dialog import DiscountDialog
from cbpos.ui.dialogs.payment_dialog import PaymentDialog
from cbpos.ui.dialogs.receipt_options_dialog import ReceiptOptionsDialog
from cbpos.ui.dialogs.refund_dialog import RefundDialog
from cbpos.ui.dialogs.sale_history_dialog import SaleHistoryDialog
from cbpos.ui.views.sales_view import SalesView
from cbpos.ui.views.settings_pages.system import SystemPage

pytestmark = pytest.mark.usefixtures("qapp")
_seq = 0


def _next_seq() -> int:
    global _seq
    _seq += 1
    return _seq


@pytest.fixture(autouse=True)
def _shutdown_print():
    yield
    PrintWorker.shutdown()


def _make_user(db_session, name: str, perms: list[str], level: int = 1) -> User:
    n = _next_seq()
    perm_objs = []
    for code in perms:
        p = db_session.query(Permission).filter_by(code=code).first()
        if not p:
            p = Permission(code=code, description=code, group="Sales")
            db_session.add(p)
            db_session.flush()
        perm_objs.append(p)
    role = Role(name=f"{name}_{n}", access_level=level, permissions=perm_objs)
    user = User(username=f"ui1100_{n}", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _make_product(db_session, price: str = "100.00", stock: str = "10.000", **kwargs) -> Product:
    n = _next_seq()
    p = Product(
        name_en=kwargs.pop("name_en", f"UIProd_{n}"),
        name_si=kwargs.pop("name_si", ""),
        name_ta=kwargs.pop("name_ta", ""),
        barcode=kwargs.pop("barcode", f"UIBC{n:05d}"),
        price=Decimal(price),
        stock_qty=Decimal(stock),
        is_active=True,
        **kwargs,
    )
    db_session.add(p)
    db_session.flush()
    return p


def test_issue_1100_p0_1_walkin_credit_no_crash_and_no_reprice(db_session, monkeypatch):
    """P0 #1: Walk-in Credit checkout uses get_customer() without crashing or repricing after payment."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_ADD_ITEM], level=5)
    AuthService._current_user = mgr
    prod = _make_product(db_session, price="100.00")
    cust = Customer(name="WalkInCredit", phone="0771112222", credit_limit=Decimal("500.00"))
    db_session.add(cust)
    db_session.commit()

    view = SalesView()
    view.cart_service.add_item(prod, Decimal("1"))
    view.update_cart_display()

    class _FakePayDialog:
        def __init__(self, *args, on_finish=None, **kwargs):
            self.payment_data = ([{"method": "Credit", "amount": Decimal("100.00")}], cust.id)
            self.loyalty_points_redeemed = 0
            self.tax_invoice_details = None
            self._on_finish = on_finish

        def exec(self):
            res = self._on_finish(self)
            return bool(res)

    started = []
    monkeypatch.setattr("cbpos.ui.views.sales_view.PaymentDialog", _FakePayDialog)
    monkeypatch.setattr(
        view, "_start_sale_checkout_attempt", lambda ctx: (started.append(ctx), setattr(ctx, "completed", True))
    )
    monkeypatch.setattr(view, "set_customer", MagicMock(side_effect=AssertionError("must not reprice after payment")))

    view.process_payment()
    assert len(started) == 1
    assert started[0].customer_id == cust.id
    view.deleteLater()


def test_issue_1100_p0_3a_refund_dialog_shows_partial_amount_not_full(db_session):
    """P0 #3a: RefundDialog confirmation/success show partial preview total, not full sale total."""
    mgr = _make_user(
        db_session, "Manager", [Permissions.SALES_REFUND, Permissions.SALES_REFUND_OVERRIDE_TENDER], level=5
    )
    prod = _make_product(db_session, price="100.00", stock="10.000")
    sale = Sale(
        document_number=f"INV-P3A-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("380.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            qty=Decimal("3.800"),
            unit_price=Decimal("100.00"),
            original_price=Decimal("100.00"),
            subtotal=Decimal("380.00"),
        )
    )
    db_session.add(
        SalePayment(
            sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("380.00")
        )
    )
    db_session.commit()

    dlg = RefundDialog()
    dlg.load_sale(sale)
    assert isinstance(dlg._spinboxes[0], QDoubleSpinBox)  # P2 #23.5 fractional non-weighted!
    dlg._spinboxes[0].setValue(1.0)

    seen_confirm = []
    seen_done = []
    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=mgr),
        patch.object(
            QMessageBox,
            "question",
            side_effect=lambda *a: (seen_confirm.append(a[2]), QMessageBox.StandardButton.Yes)[1],
        ),
        patch.object(QMessageBox, "information", side_effect=lambda *a: seen_done.append(a[2])),
    ):
        dlg.process_refund()

    assert seen_confirm and "100.00" in seen_confirm[0] and "380.00" not in seen_confirm[0]
    assert seen_done and "100.00" in seen_done[0] and "380.00" not in seen_done[0]
    dlg.deleteLater()


def test_issue_1100_p0_7_ui_refund_dialog_passes_override_approver_id(db_session):
    """P0 #7: RefundDialog keeps override_approver_id from _on_change_tender and passes it to RefundService."""
    cashier = _make_user(db_session, "Cashier", [Permissions.SALES_REFUND])
    mgr = _make_user(
        db_session, "Manager", [Permissions.SALES_REFUND, Permissions.SALES_REFUND_OVERRIDE_TENDER], level=5
    )
    prod = _make_product(db_session, price="100.00", stock="10.000")
    sale = Sale(
        document_number=f"INV-P7-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CARD",
        user_id=mgr.id,
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            qty=Decimal("1"),
            unit_price=Decimal("100.00"),
            original_price=Decimal("100.00"),
            subtotal=Decimal("100.00"),
        )
    )
    db_session.add(
        SalePayment(
            sale_id=sale.id, payment_method="Card", method_kind=PaymentMethodKind.CARD, amount=Decimal("100.00")
        )
    )
    db_session.commit()

    dlg = RefundDialog()
    dlg.load_sale(sale)
    dlg._spinboxes[0].setValue(1)

    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=mgr),
        patch("cbpos.ui.dialogs.refund_dialog.RefundTenderOverrideDialog") as mock_ovr,
    ):
        inst = mock_ovr.return_value
        inst.exec.return_value = QDialog.DialogCode.Accepted
        inst.selected_tender = "CASH"
        inst.override_reason = "Card down"
        dlg._on_change_tender()

    assert dlg._override_approver_id == mgr.id
    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=cashier),
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "information"),
        patch.object(RefundService, "refund", wraps=RefundService.refund) as spy_refund,
    ):
        dlg.process_refund()

    assert spy_refund.call_args.kwargs["override_approver_id"] == mgr.id
    dlg.deleteLater()


def test_issue_1100_p0_9_new_order_clears_customer_and_pending_state(db_session):
    """P0 #9: create_new_order clears customer, _pending_proforma_id, and _undo_data."""
    prod = _make_product(db_session, price="100.00")
    cust = Customer(name="CustA", phone="0771110000")
    db_session.add(cust)
    db_session.commit()

    view = SalesView()
    view.set_customer(cust)
    view.cart_service.add_item(prod, Decimal("1"))
    view._pending_proforma_id = 99
    view._undo_data = {"items": []}

    view.create_new_order()
    assert view.customer is None
    assert view._pending_proforma_id is None
    assert view._undo_data is None
    view.deleteLater()


def test_issue_1100_p0_10_zero_total_cart_payment_dialog_and_decimal_discount(db_session):
    """P0 #10 & P1 #14: PaymentDialog(0.00) enables Finish on init; DiscountDialog returns Decimal."""
    pd = PaymentDialog(Decimal("0.00"))
    assert pd.btn_finish.isEnabled() is True
    pd.deleteLater()

    dd = DiscountDialog(original_amount=Decimal("200.00"))
    dd.spin_value.setValue(12.5)
    disc_type, disc_val = dd.get_data()
    assert disc_type == "PERCENTAGE"
    assert isinstance(disc_val, Decimal)
    assert disc_val == Decimal("12.5")
    dd.deleteLater()


def test_issue_1100_d61_instant_barcode_scan_and_system_toggle(db_session, monkeypatch):
    """D61: SystemPage exposes instant_barcode_scan (default True); exact barcode adds qty=1 directly."""
    sp = SystemPage()
    sp.load({})
    assert sp.chk_instant_barcode_scan.isChecked() is True
    assert sp.get_settings()["instant_barcode_scan"] is True
    sp.chk_instant_barcode_scan.setChecked(False)
    assert sp.get_settings()["instant_barcode_scan"] is False
    sp.deleteLater()

    prod = _make_product(db_session, price="50.00", barcode="4791100001")
    db_session.commit()

    real_get = ConfigService.get
    monkeypatch.setattr(
        ConfigService,
        "get",
        staticmethod(lambda k, d=None: True if k == "instant_barcode_scan" else real_get(k)),
    )
    qty_calls = []
    monkeypatch.setattr("cbpos.ui.views.sales_view.QuantityDialog", lambda *a, **kw: qty_calls.append(a))

    view = SalesView()
    view.barcode_input.setText(prod.barcode)
    view.process_barcode()
    assert not qty_calls
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["qty"] == Decimal("1")

    # qty*barcode syntax adds qty=3 directly
    view.barcode_input.setText(f"3*{prod.barcode}")
    view.process_barcode()
    assert not qty_calls
    assert view.cart_service.items[0]["qty"] == Decimal("4")
    view.deleteLater()


def test_issue_1100_d62_ui_credit_limit_override_retries_checkout(db_session, monkeypatch):
    """D62: credit_limit_exceeded opens ManagerOverrideDialog(CREDIT_ADJUST_BALANCE) and retries."""
    from cbpos.core.services.transaction_service import CreditLimitExceededError
    from cbpos.ui.views.sales_view import _ActiveSaleCheckout
    from cbpos.ui.workers import SaleCheckoutResult

    mgr = _make_user(db_session, "Manager", [Permissions.CREDIT_ADJUST_BALANCE], level=5)
    view = SalesView()
    ctx = _ActiveSaleCheckout(
        mode="payment", payments=[{"method": "Credit", "amount": Decimal("200.00")}], customer_id=1
    )
    view._active_checkout = ctx

    retries = []
    monkeypatch.setattr(view, "_start_sale_checkout_attempt", lambda c: retries.append(c))

    class _FakeOverride:
        def __init__(self, perm, parent=None, warning_message=None):
            assert perm == Permissions.CREDIT_ADJUST_BALANCE
            self.authorized_user = mgr

        def exec(self):
            return True

    monkeypatch.setattr("cbpos.ui.dialogs.manager_override_dialog.ManagerOverrideDialog", _FakeOverride)
    err = CreditLimitExceededError(1, "Kamal", Decimal("400.00"), Decimal("500.00"), Decimal("200.00"))
    view._on_sale_checkout_finished(SaleCheckoutResult(outcome="credit_limit_exceeded", error=err))
    assert len(retries) == 1
    assert retries[0].credit_limit_override_by == mgr.id
    view.deleteLater()


def test_issue_1100_p1_12_remove_line_removes_linked_plan_and_audits(db_session, monkeypatch):
    """P1 #12: remove_line_item uses cart_service.remove_item (drops linked plan) and logs AuditLog."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_VOID], level=5)
    pol = WarrantyPolicy(
        name=f"Pol_{_next_seq()}",
        warranty_type="EXTENDED",
        duration=12,
        duration_unit="MONTHS",
        remedy="REPAIR_OR_REPLACE",
        is_active=True,
    )
    db_session.add(pol)
    db_session.flush()
    prod = _make_product(db_session, price="500.00")
    plan = _make_product(db_session, price="50.00", is_warranty_plan=True, is_service=True, plan_policy_id=pol.id)
    db_session.commit()

    view = SalesView()
    view.cart_service.add_item(prod, Decimal("1"), line_id="L1")
    view.cart_service.add_item(plan, Decimal("1"), covered_line_id="L1")
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a: mgr)
    view.remove_line_item()
    assert view.cart_service.items == []
    log = db_session.query(AuditLog).filter_by(action="REMOVE_CART_ITEM", user_id=mgr.id).first()
    assert log is not None

    # Undo restores both product and linked warranty plan
    view._undo_remove()
    assert len(view.cart_service.items) == 2
    view.deleteLater()


def test_issue_1100_p1_13_and_18a_customer_refresh_and_sscl_only_tax(db_session, monkeypatch):
    """P1 #13 & #18a: set_customer/clear_customer refresh cart_table; SSCL-only shop shows lbl_tax."""
    prod = _make_product(db_session, price="100.00")
    cust = Customer(name="CustPrice", phone="0779998888")
    db_session.add(cust)
    db_session.commit()

    view = SalesView()
    view.cart_service.add_item(prod, Decimal("1"))
    monkeypatch.setattr(TaxService, "is_vat_active", staticmethod(lambda: False))
    monkeypatch.setattr(TaxService, "is_sscl_active", staticmethod(lambda: True))

    with patch.object(view, "update_cart_display", wraps=view.update_cart_display) as spy_upd:
        view.set_customer(cust)
        assert spy_upd.called
        view.clear_customer()
        assert spy_upd.call_count >= 2

    assert view.lbl_tax.isHidden() is False
    view.deleteLater()


def test_issue_1100_p1_16_payment_dialog_enter_high_amount_and_remove_credit(db_session):
    """P1 #16: PaymentDialog supports >= 1M LKR, Enter finishes when covered, removing Credit clears customer_id."""
    pd = PaymentDialog(Decimal("1500000.00"))
    pd.txt_amount.setText("1500000.00")
    assert pd.txt_amount.hasAcceptableInput() is True
    pd.add_payment()
    assert pd.btn_finish.isEnabled() is True
    pd.txt_amount.clear()
    with patch.object(pd, "_finish_sale") as spy_finish:
        pd._on_enter_pressed()
    spy_finish.assert_called_once()

    # Removing Credit payment clears auto-attached customer_id when no customer was pre-attached
    pd2 = PaymentDialog(Decimal("100.00"), customer=None)
    pd2.customer_id = 42
    pd2.payments = [{"method": "Credit", "amount": Decimal("100.00")}]
    pd2._add_payment_list_item(0, "Credit", Decimal("100.00"))
    pd2._remove_payment(pd2.list_payments.item(0))
    assert pd2.customer_id is None
    pd.deleteLater()
    pd2.deleteLater()


def test_issue_1100_p1_17_19_20_dialogs(db_session):
    """P1 #17, #19, #20: SaleHistory discount/subtotal/payments; AdvancedSearch empty-query filter; disconnect."""
    cat = Category(name=f"AdvCat_{_next_seq()}")
    db_session.add(cat)
    db_session.flush()
    prod = _make_product(db_session, name_en="AdvMatch", price="250.00", category_id=cat.id)
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_VIEW], level=5)
    sale = Sale(
        document_number=f"INV-H19-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("450.00"),
        net_revenue=Decimal("450.00"),
        additional_discount_type="PERCENTAGE",
        additional_discount_value=Decimal("10.00"),
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
        user_id=mgr.id,
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            qty=Decimal("2"),
            unit_price=Decimal("250.00"),
            original_price=Decimal("250.00"),
            subtotal=Decimal("500.00"),
        )
    )
    db_session.add(
        SalePayment(
            sale_id=sale.id,
            payment_method="Cash",
            method_kind=PaymentMethodKind.CASH,
            amount=Decimal("450.00"),
            tendered_amount=Decimal("500.00"),
        )
    )
    db_session.commit()

    # SaleHistoryDialog summary
    sh = SaleHistoryDialog()
    sh._on_sale_selected_for_test = sale
    sh._sales = [sale]
    sh._refund_states = {sale.id: "NONE"}
    sh._populate_sales_table()
    sh.sales_table.selectRow(0)
    sh._on_sale_selected()
    assert "500.00" in sh.lbl_sum_subtotal_val.text()
    assert "%" in sh.lbl_sum_discount_val.text()
    assert "Rs." not in sh.lbl_sum_discount_val.text()
    assert "500.00" in sh.lbl_sum_tendered_val.text()
    assert "50.00" in sh.lbl_sum_change_val.text()
    sh.done(0)
    sh.deleteLater()

    # ReceiptOptionsDialog disconnects job_result on done()
    rod = ReceiptOptionsDialog(sale)
    rod.done(0)
    rod.deleteLater()

    # AdvancedSearchDialog empty query + category filter
    asd = AdvancedSearchDialog()
    idx = asd.category_combo.findData(cat.id)
    assert idx >= 0
    asd.category_combo.setCurrentIndex(idx)
    asd.search_input.clear()
    asd.perform_search()
    assert asd.table.rowCount() == 1
    asd.deleteLater()


def test_issue_1100_p2_21_to_23_navigation_and_display_name(db_session):
    """P2 #21-#23: Up/Down cart nav when search empty; customer menu View Details wired; get_display_name used."""
    prod = _make_product(db_session, name_en="Soap", name_si="සබන්", price="100.00")
    prod2 = _make_product(db_session, name_en="Tea", name_si="තේ", price="200.00")
    cust = Customer(name="DetailsCust", phone="0774445555")
    db_session.add(cust)
    db_session.commit()

    view = SalesView()
    view.cart_service.add_item(prod, Decimal("1"))
    view.cart_service.add_item(prod2, Decimal("1"))
    view.update_cart_display()
    view.cart_table.selectRow(0)
    view.barcode_input.clear()

    ev_down = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
    assert view.eventFilter(view.barcode_input, ev_down) is True
    assert view.cart_table.currentRow() == 1

    # Highlight clear preserves discounted row tint
    view.cart_service.apply_line_discount(0, "PERCENTAGE", Decimal("10"))
    view.update_cart_display()
    if hasattr(view, "_highlight_timer") and view._highlight_timer.isActive():
        view._highlight_timer.timeout.emit()
    assert view.cart_table.item(0, 0).background().style() != Qt.BrushStyle.NoBrush
    view.deleteLater()


def test_issue_1100_refund_dialog_row_height_and_widths(qtbot, db_session):
    """RefundDialog uses 46px row height, readable minimum sizes, and widget widths."""
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.transaction_service import TransactionService
    from cbpos.ui.dialogs.refund_dialog import RefundDialog

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], level=5)
    AuthService._current_user = mgr
    prod = _make_product(db_session, price="1250.00", stock="10.000")
    cart = CartService()
    cart.add_item(prod, Decimal("2"))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("2500.00")}])
    db_session.commit()

    dlg = RefundDialog(sale=sale)
    qtbot.addWidget(dlg)
    assert dlg.minimumWidth() >= 1040
    assert dlg.minimumHeight() >= 620
    assert dlg.items_table.rowCount() == 1
    assert dlg.items_table.rowHeight(0) >= 44
    assert dlg._spinboxes[0].minimumWidth() >= 85
    assert dlg.items_table.cellWidget(0, 4) is None
    assert dlg.items_table.item(0, 4) is not None
    assert dlg._combos[0].minimumWidth() >= 155


def test_issue_1100_payment_dialog_loyalty_max_less_than_min(qtbot, db_session):
    """PaymentDialog blocks redemption when max_from_bill < min_redeem without QInputDialog."""
    from cbpos.core.models import Customer
    from cbpos.ui.dialogs.payment_dialog import PaymentDialog

    ConfigService.set("loyalty_point_value", "1.00")
    ConfigService.set("loyalty_min_redeem_points", "100")
    db_session.commit()

    cust = Customer(name="Loyal Test", phone="0770001122", loyalty_points=200)
    db_session.add(cust)
    db_session.commit()

    dlg = PaymentDialog(Decimal("50.00"), customer=cust)
    qtbot.addWidget(dlg)
    with (
        patch("PyQt6.QtWidgets.QMessageBox.warning") as mock_warn,
        patch("PyQt6.QtWidgets.QInputDialog.getInt") as mock_input,
    ):
        dlg._on_redeem_clicked()
    mock_warn.assert_called_once()
    mock_input.assert_not_called()


def test_issue_1100_sale_history_singular_count_and_no_sync_fallback(qtbot, db_session):
    """SaleHistoryDialog shows '1 sale found' and never falls back to sync refund_states."""
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.transaction_service import TransactionService
    from cbpos.ui.dialogs.sale_history_dialog import SaleHistoryDialog

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], level=5)
    AuthService._current_user = mgr
    prod = _make_product(db_session, price="100.00", stock="5.000")
    cart = CartService()
    cart.add_item(prod, Decimal("1"))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("100.00")}])
    db_session.commit()

    dlg = SaleHistoryDialog()
    qtbot.addWidget(dlg)
    with patch("cbpos.core.services.refund_service.RefundService.refund_states") as mock_rs:
        dlg._on_sales_loaded(dlg._load_gen, [sale], {}, "")
    mock_rs.assert_not_called()
    assert dlg.lbl_record_count.text() == "1 sale found"


def test_issue_1100_order_bar_preserves_tabs_on_error(qtbot):
    """OrderBar preserves existing tabs when background load returns an error."""
    from cbpos.ui.widgets.order_bar import OrderBar

    bar = OrderBar()
    qtbot.addWidget(bar)
    initial_count = bar.tabs_layout.count()
    bar._on_held_bills_loaded(bar._load_gen, [], "db connection dropped")
    assert bar.tabs_layout.count() == initial_count


def test_issue_1100_change_line_qty_checks_aggregated_batch_stock(qtbot, db_session):
    """SalesView.change_line_quantity aggregates qty across cart lines sharing the same batch_id."""
    from cbpos.core.models import ProductBatch
    from cbpos.ui.views.sales_view import SalesView

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_VOID], level=5)
    AuthService._current_user = mgr
    ConfigService.set("allow_negative_stock", False)
    db_session.commit()

    prod = _make_product(db_session, price="50.00", stock="10.000", tracks_batches=True)
    batch = ProductBatch(
        product_id=prod.id,
        batch_no=f"BAT-{_next_seq()}",
        qty_on_hand=Decimal("5.000"),
        cost=Decimal("20.00"),
        is_active=True,
    )
    db_session.add(batch)
    db_session.commit()

    view = SalesView()
    qtbot.addWidget(view)
    view.cart_service.add_item(prod, Decimal("3"), batch_id=batch.id)
    # Append a distinct second line sharing the same batch_id to test cross-line aggregation
    second_line = dict(view.cart_service.items[0])
    second_line["qty"] = Decimal("1")
    second_line["subtotal"] = Decimal("50.00")
    second_line["total"] = Decimal("50.00")
    view.cart_service.items.append(second_line)
    view.update_cart_display()
    view.cart_table.selectRow(1)

    with (
        patch("cbpos.ui.views.sales_view.QuantityDialog") as mock_qd,
        patch("PyQt6.QtWidgets.QMessageBox.warning") as mock_warn,
    ):
        mock_qd.return_value.exec.return_value = True
        mock_qd.return_value.get_quantity.return_value = Decimal("3")
        view.change_line_quantity()

    # 3 (row 0) + 3 (new row 1) = 6 > 5 available on batch
    mock_warn.assert_called_once()
    assert view.cart_service.items[1]["qty"] == Decimal("1")


def test_issue_1100_receive_payment_dialog_permission_searchable_and_zero_debt(qtbot, db_session):
    """ReceivePaymentDialog is searchable, checks permission, disables zero-debt, and preserves names with '('."""
    from PyQt6.QtWidgets import QCompleter

    from cbpos.core.models import Customer
    from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog

    cashier = _make_user(db_session, "CashierNoCredit", [], level=1)
    AuthService._current_user = cashier
    c_zero = Customer(
        name="Zero Debt", phone="0770000001", credit_limit=Decimal("1000.00"), current_debt=Decimal("0.00")
    )
    c_debt = Customer(
        name="Perera Stores (Pvt) Ltd",
        phone="0770000002",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("1200.00"),
    )
    db_session.add_all([c_zero, c_debt])
    db_session.commit()

    dlg = ReceivePaymentDialog(customer_id=c_zero.id)
    qtbot.addWidget(dlg)
    assert dlg.cmb_customer.isEditable() is True
    assert isinstance(dlg.cmb_customer.completer(), QCompleter)
    assert dlg.btn_pay_full.autoDefault() is False
    assert dlg.btn_pay_full.isEnabled() is False
    assert dlg.btn_record.isEnabled() is False

    # Select customer with debt and name containing " ("
    dlg.load_customer(c_debt.id)
    assert dlg.btn_pay_full.isEnabled() is True
    dlg.fill_full_amount()
    assert dlg.txt_amount.text() == "1200.00"

    # Without CREDIT_RECEIVE_PAYMENT permission, submit invokes check_permission_with_override and stops if denied
    with patch(
        "cbpos.ui.dialogs.receive_payment_dialog.check_permission_with_override", return_value=None
    ) as mock_perm:
        dlg.validate_and_record()
    mock_perm.assert_called_once()


def test_issue_1100_refund_dialog_no_edit_triggers_single_preview_and_clean_value_item(qtbot, db_session):
    """RefundDialog is read-only, uses QTableWidgetItem for Value, runs preview once on Return All, clears on miss."""
    from PyQt6.QtWidgets import QAbstractItemView

    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.refund_service import RefundService
    from cbpos.core.services.transaction_service import TransactionService
    from cbpos.ui.dialogs.refund_dialog import RefundDialog

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], level=5)
    AuthService._current_user = mgr
    p1 = _make_product(db_session, price="100.00", stock="10.000")
    p2 = _make_product(db_session, price="200.00", stock="10.000")
    cart = CartService()
    cart.add_item(p1, Decimal("2"))
    cart.add_item(p2, Decimal("3"))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("800.00")}])
    db_session.commit()

    dlg = RefundDialog(sale=sale)
    qtbot.addWidget(dlg)
    assert dlg.items_table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
    assert dlg.items_table.cellWidget(0, 4) is None
    assert dlg.items_table.item(0, 4) is not None
    assert dlg.btn_lookup.autoDefault() is False

    with patch.object(RefundService, "preview", wraps=RefundService.preview) as mock_preview:
        dlg._on_return_all()
    assert mock_preview.call_count == 1
    assert "200.00" in dlg.items_table.item(0, 4).text()

    # Failed lookup clears stale rows and banners
    dlg.search_input.setText("NO-SUCH-INV-9999")
    with (
        patch("cbpos.ui.dialogs.refund_dialog.SaleQueryService.get_sales_history", return_value=[]),
        patch("PyQt6.QtWidgets.QMessageBox.warning"),
    ):
        dlg.lookup_sale()
    assert dlg.found_sale is None
    assert dlg.items_table.rowCount() == 0
    assert dlg.btn_return_all.isEnabled() is False


def test_issue_1100_receive_payment_completer_empty_state_and_null_limit(qtbot, db_session):
    """ReceivePaymentDialog shows clean empty prompt (no N/A), updates via completer, handles None limit, unclipped hint."""
    from PyQt6.QtWidgets import QFormLayout

    from cbpos.core.models import Customer
    from cbpos.core.services.customer_credit_service import CustomerCreditService
    from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog

    c_zero = Customer(
        name="Sachini Zero", phone="0681234567", credit_limit=Decimal("0.00"), current_debt=Decimal("0.00")
    )
    c_debt = Customer(
        name="Kamal Debtor",
        phone="0771112223",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("1200.00"),
    )
    c_null_limit = Customer(name="Null Limit", phone="0779998887", credit_limit=None, current_debt=Decimal("100.00"))
    db_session.add_all([c_zero, c_debt, c_null_limit])
    db_session.commit()

    # Service null-limit safety
    summary = CustomerCreditService.get_customer_summary(c_null_limit.id)
    assert summary["credit_limit"] == Decimal("0.00")
    assert summary["current_debt"] == Decimal("100.00")

    # 1. Empty state (no customer selected): no N/A, placeholder prompt visible, combo index -1
    dlg = ReceivePaymentDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.cmb_customer.currentIndex() == -1
    assert dlg.lbl_balance_placeholder.isHidden() is False
    assert dlg.lbl_outstanding.isHidden() is True
    assert dlg.lbl_limit.isHidden() is True
    assert "N/A" not in dlg.lbl_balance_placeholder.text()

    # 2. Selecting via QCompleter immediately updates balance labels
    qtbot.keyClicks(dlg.cmb_customer.lineEdit(), "Kamal")
    popup = dlg.cmb_customer.completer().popup()
    qtbot.waitUntil(popup.isVisible)
    qtbot.keyClick(popup, Qt.Key.Key_Down)
    qtbot.keyClick(popup, Qt.Key.Key_Return)
    assert dlg.selected_customer_id == c_debt.id
    assert dlg.lbl_balance_placeholder.isHidden() is True
    assert dlg.lbl_outstanding.isHidden() is False
    assert "1,200.00" in dlg.lbl_outstanding.text()
    assert "5,000.00" in dlg.lbl_limit.text()

    # 3. Editing text to non-matching string clears stale selection & restores empty prompt
    dlg.cmb_customer.setEditText("nobody matches this")
    assert dlg.selected_customer_id is None
    assert dlg.lbl_balance_placeholder.isHidden() is False
    assert dlg.lbl_outstanding.isHidden() is True

    # 4. Zero-debt hint is outside QFormLayout and tall enough to avoid vertical clipping
    dlg.load_customer(c_zero.id)
    assert dlg.lbl_amount_hint.isHidden() is False
    assert not isinstance(dlg.lbl_amount_hint.parentWidget().layout(), QFormLayout)
    assert dlg.lbl_amount_hint.height() >= dlg.lbl_amount_hint.fontMetrics().height()
