"""UI regression tests for #1122 (AU08: active baskets, autosave, hold, recall, undo)."""

from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import ADMIN_ROLE_NAME
from cbpos.core.database import Database
from cbpos.core.models import (
    Customer,
    PriceList,
    PriceListItem,
    Product,
    Role,
    SuspendedTransaction,
    User,
    WarrantyPolicy,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.cart_autosave_service import CartAutosaveService
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.pricing_service import PricingService
from cbpos.core.services.suspended_transaction_service import SuspendedTransactionService
from cbpos.ui.dialogs.autosave_recovery_dialog import AutosaveAction, AutosaveRecoveryDialog
from cbpos.ui.views.sales_view import SalesView
from cbpos.ui.views.settings_pages.features import FeaturesPage


@pytest.fixture
def admin_user(db_session):
    """Create and authenticate an admin user."""
    role = db_session.query(Role).filter_by(name=ADMIN_ROLE_NAME).first()
    if not role:
        role = Role(name=ADMIN_ROLE_NAME)
        db_session.add(role)
        db_session.commit()

    user = db_session.query(User).filter_by(username="admin_1122_ui").first()
    if not user:
        user = User(username="admin_1122_ui", pin_hash="hash", role_id=role.id, is_active=True)
        db_session.add(user)
        db_session.commit()

    AuthService._current_user = user
    FeatureFlags.set(Features.POWER_CUT_AUTOSAVE, True, acting_user_id=user.id)
    yield user
    AuthService._current_user = None


@pytest.fixture
def clean_suspended(db_session, admin_user):
    """Clean suspended_transactions and reset autosave registry."""
    from sqlalchemy import text

    db = Database()
    with db.get_session() as session:
        session.execute(text("DELETE FROM suspended_transactions"))
        session.commit()
    CartAutosaveService.reset_registry()
    yield db
    with db.get_session() as session:
        session.execute(text("DELETE FROM suspended_transactions"))
        session.commit()
    CartAutosaveService.reset_registry()


@pytest.fixture
def products(clean_suspended):
    """Create two active products."""
    db = clean_suspended
    with db.get_session() as session:
        p1 = Product(
            name_en="UI Item Alpha 1122",
            barcode="1122-UI-A",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("50.000"),
            is_active=True,
        )
        p2 = Product(
            name_en="UI Item Beta 1122",
            barcode="1122-UI-B",
            price=Decimal("200.00"),
            cost=Decimal("100.00"),
            stock_qty=Decimal("50.000"),
            is_active=True,
        )
        session.add_all([p1, p2])
        session.commit()
        session.refresh(p1)
        session.refresh(p2)
        return p1, p2


@pytest.mark.ui
def test_issue_1122_w01_finalize_sale_does_not_clobber_newer_draft(qtbot, clean_suspended, products, monkeypatch):
    """W01: _finalize_sale must not queue an unbound delete worker that can wipe a newer draft B."""
    _p1, p2 = products
    term_id = "TERM-1122-W01"
    ConfigService.set("terminal_id", term_id)

    spawned_workers = []

    def _capture_worker(worker):
        spawned_workers.append(worker)

    monkeypatch.setattr("cbpos.ui.workers.start_background_job", _capture_worker)
    monkeypatch.setattr("cbpos.core.services.sound_service.SoundService.play", lambda *a, **k: None)
    ConfigService.set("show_receipt_dialog", False)

    view = SalesView()
    qtbot.addWidget(view)

    # Simulate sale A completing atomically (row already tombstoned by _execute_sale)
    with clean_suspended.get_session() as session:
        CartAutosaveService.delete_autosave_in_session(session, term_id)
        session.commit()

    fake_sale = MagicMock()
    fake_sale.warranties = []
    view._finalize_sale(fake_sale)

    # Save draft B right after sale A finishes
    view.cart_service.add_item(p2, Decimal("2.000"))
    snap_b = CartAutosaveService.snapshot_cart(view.cart_service)
    gen_b = CartAutosaveService.issue_generation(term_id)
    assert CartAutosaveService.save(snap_b, term_id, gen_b) is True

    # Release any queued cleanup jobs from A
    for worker in spawned_workers:
        worker.run()

    # Simulate restart and recover B
    CartAutosaveService.reset_registry()
    summary = CartAutosaveService.get_autosave_summary(term_id)
    assert summary is not None, "Draft B was clobbered by A's redundant cleanup job!"
    assert summary["total"] == Decimal("400.00")
    recalled = CartService()
    assert CartAutosaveService.restore_and_consume(term_id, recalled).ok is True
    assert recalled.items[0]["product"].id == p2.id


@pytest.mark.ui
def test_issue_1122_w02_recovery_dialog_hold_action_and_deferred_save(qtbot, clean_suspended, products):
    """W02: Recovery dialog offers explicit Hold action, and Esc-deferred bill is preserved on new draft save."""
    p1, p2 = products
    term_id = "TERM-1122-W02-UI"
    ConfigService.set("terminal_id", term_id)

    # Case 1: explicit Hold button in AutosaveRecoveryDialog
    cart_a = CartService()
    cart_a.add_item(p1, Decimal("2.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True
    summary_a = CartAutosaveService.get_autosave_summary(term_id)

    dlg = AutosaveRecoveryDialog(summary_a)
    qtbot.addWidget(dlg)
    assert hasattr(dlg, "btn_hold")

    with qtbot.waitSignal(dlg.accepted, timeout=2000):
        dlg.btn_hold.click()

    assert dlg.action == AutosaveAction.HOLD
    assert CartAutosaveService.has_autosave(term_id) is False
    assert SuspendedTransactionService.get_held_bill_count() == 1

    # Case 2: Esc defers recovery; saving new cart B preserves A as a held bill
    with clean_suspended.get_session() as session:
        session.query(SuspendedTransaction).delete()
        session.commit()
    CartAutosaveService.reset_registry()

    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True

    view = SalesView()
    qtbot.addWidget(view)

    def _defer_exec(dlg_self):
        dlg_self.action = AutosaveAction.IGNORE
        return False

    with patch.object(AutosaveRecoveryDialog, "exec", _defer_exec):
        view.check_autosave_recovery()

    assert view._deferred_autosave_id is not None

    view.cart_service.add_item(p2, Decimal("3.000"))
    view.update_cart_display()
    with qtbot.waitSignal(view._autosave_timer.timeout, timeout=2500):
        pass
    if view._autosave_worker is not None and view._autosave_worker.isRunning():
        view._autosave_worker.wait(3000)

    # Draft B in autosave, draft A in held bills
    summary_b = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_b is not None
    assert summary_b["total"] == Decimal("600.00")
    held_bills = SuspendedTransactionService.get_held_bills()
    assert len(held_bills) == 1
    recalled_a = CartService()
    assert SuspendedTransactionService.recall_bill(held_bills[0].id, recalled_a).ok is True
    assert recalled_a.items[0]["product"].id == p1.id


@pytest.mark.ui
@pytest.mark.parametrize("named_customer", [False, True])
def test_issue_1122_w03_recovery_preserves_expired_promo_price(
    qtbot, clean_suspended, products, db_session, named_customer
):
    """W03: Recovering an autosave after a promotion expires preserves held price without silent repricing."""
    p1, _ = products
    term_id = f"TERM-1122-W03-{'CUST' if named_customer else 'WALKIN'}"
    ConfigService.set("terminal_id", term_id)

    customer = None
    if named_customer:
        customer = Customer(name="Promo Customer", phone="0771122003", loyalty_points=10)
        db_session.add(customer)
        db_session.commit()

    # Save cart with promo unit_price 80.00 while original_price is 100.00
    saved_cart = CartService()
    if customer is not None:
        saved_cart.set_customer(customer)
    saved_cart.add_item(p1, Decimal("2.000"))
    saved_cart.items[0]["unit_price"] = Decimal("80.00")
    saved_cart.items[0]["original_price"] = Decimal("100.00")
    saved_cart.items[0]["applied_rule"] = "EXPIRED_PROMO"
    saved_cart._recalculate_line(saved_cart.items[0])
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(saved_cart), term_id, 1) is True

    # Simulate promotion expired: PricingService returns full 100.00
    view = SalesView()
    qtbot.addWidget(view)

    def _continue_exec(dlg_self):
        dlg_self.action = AutosaveAction.CONTINUE
        return True

    with (
        patch.object(
            PricingService,
            "calculate_price",
            return_value={
                "final_price": Decimal("100.00"),
                "original_price": Decimal("100.00"),
                "applied_rule": None,
            },
        ),
        patch.object(AutosaveRecoveryDialog, "exec", _continue_exec),
        patch.object(QMessageBox, "information"),
    ):
        view.check_autosave_recovery()

    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["unit_price"] == Decimal("80.00")
    assert view.cart_service.get_totals()["final_total"] == Decimal("160.00")
    if named_customer:
        assert view.customer is not None and view.customer.id == customer.id
    else:
        assert view.customer is None


@pytest.mark.ui
def test_issue_1122_x13_features_page_disable_confirmation_and_cancel(qtbot, clean_suspended, admin_user, products):
    """X13: Disabling autosave in FeaturesPage shows scope & count; Cancel keeps drafts, Disable Only preserves them."""
    p1, p2 = products
    c1 = CartService()
    c1.add_item(p1, Decimal("1.000"))
    c2 = CartService()
    c2.add_item(p2, Decimal("1.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(c1), "TERM-X13-UI-1", 1) is True
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(c2), "TERM-X13-UI-2", 1) is True

    page = FeaturesPage()
    page.set_user(admin_user)
    qtbot.addWidget(page)
    chk = page._switches[Features.POWER_CUT_AUTOSAVE]
    assert chk.isChecked() is True

    captured_texts = []

    def _mock_cancel(self_box):
        captured_texts.append(self_box.text())
        for btn in self_box.buttons():
            if self_box.buttonRole(btn) == QMessageBox.ButtonRole.RejectRole:
                self_box.clickedButton = lambda b=btn: b
                return 0
        return 0

    with patch.object(QMessageBox, "exec", _mock_cancel):
        chk.setChecked(False)

    assert captured_texts, "Expected confirmation dialog showing scope and count"
    assert "2" in captured_texts[0]
    assert chk.isChecked() is True
    assert FeatureFlags.is_on(Features.POWER_CUT_AUTOSAVE) is True
    assert CartAutosaveService.has_autosave("TERM-X13-UI-1") is True
    assert CartAutosaveService.has_autosave("TERM-X13-UI-2") is True

    # Disable only (keep drafts)
    def _mock_disable_only(self_box):
        for btn in self_box.buttons():
            if btn.objectName() == "BtnDisableAutosaveOnly":
                self_box.clickedButton = lambda b=btn: b
                return 1
        return 0

    with patch.object(QMessageBox, "exec", _mock_disable_only):
        chk.setChecked(False)

    assert chk.isChecked() is False
    assert FeatureFlags.is_on(Features.POWER_CUT_AUTOSAVE) is False
    assert CartAutosaveService.has_autosave("TERM-X13-UI-1") is True
    assert CartAutosaveService.has_autosave("TERM-X13-UI-2") is True

    # Re-enable then Disable & Clear
    chk.setChecked(True)
    assert FeatureFlags.is_on(Features.POWER_CUT_AUTOSAVE) is True

    def _mock_disable_and_clear(self_box):
        for btn in self_box.buttons():
            if btn.objectName() == "BtnDisableAutosaveClear":
                self_box.clickedButton = lambda b=btn: b
                return 1
        return 0

    with patch.object(QMessageBox, "exec", _mock_disable_and_clear):
        chk.setChecked(False)

    assert FeatureFlags.is_on(Features.POWER_CUT_AUTOSAVE) is False
    assert CartAutosaveService.has_autosave("TERM-X13-UI-1") is False
    assert CartAutosaveService.has_autosave("TERM-X13-UI-2") is False


@pytest.mark.ui
@pytest.mark.parametrize(
    ("disc_type", "disc_val"),
    [("FIXED", Decimal("10.00")), ("PERCENTAGE", Decimal("10.00"))],
)
def test_issue_1122_y01_create_new_order_resets_discounts_after_removing_last_line(
    qtbot, clean_suspended, admin_user, products, monkeypatch, disc_type, disc_val
):
    """Y01: Removing last line then calling create_new_order clears fixed and percentage bill discounts."""
    p1, p2 = products
    view = SalesView()
    qtbot.addWidget(view)

    view.cart_service.add_item(p1, Decimal("1.000"))
    view.cart_service.apply_cart_discount(disc_type, disc_val)
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a: admin_user)
    view.remove_line_item()
    assert view.cart_service.items == []

    view.create_new_order()
    assert view.cart_service.cart_discount_type == "NONE"
    assert view.cart_service.cart_discount_value == Decimal("0.00")

    view.cart_service.add_item(p2, Decimal("1.000"))
    assert view.cart_service.get_totals()["final_total"] == Decimal("200.00")


@pytest.mark.ui
def test_issue_1122_y02_undo_invalidated_on_pricing_context_change(
    qtbot, clean_suspended, admin_user, products, db_session, monkeypatch
):
    """Y02: Changing customer/price list invalidates undo so stale prices never restore."""
    p1, _ = products
    pl = PriceList(name="Wholesale 1122")
    db_session.add(pl)
    db_session.flush()
    db_session.add(PriceListItem(price_list_id=pl.id, product_id=p1.id, price=Decimal("75.00")))
    cust_pl = Customer(name="Wholesale Cust", phone="0771122004", price_list_id=pl.id)
    db_session.add(cust_pl)
    db_session.commit()

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a: admin_user)

    view = SalesView()
    qtbot.addWidget(view)

    # Walk-in -> second price list
    view.cart_service.add_item(p1, Decimal("1.000"))
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()
    assert view._undo_data is not None

    view.set_customer(cust_pl)
    assert view._undo_data is None
    view._undo_remove()
    assert view.cart_service.items == []

    # Second price list -> Walk-in
    view.cart_service.add_item(p1, Decimal("1.000"))
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()
    assert view._undo_data is not None

    view.clear_customer()
    assert view._undo_data is None
    view._undo_remove()
    assert view.cart_service.items == []


@pytest.mark.ui
def test_issue_1122_y03_end_session_clears_undo_history(qtbot, clean_suspended, admin_user, products, monkeypatch):
    """Y03: Ending a cashier session clears undo history on empty, held, and autosave-fallback branches."""
    p1, p2 = products
    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a: admin_user)
    view = SalesView()
    qtbot.addWidget(view)

    # Branch 1: empty cart after removing last item
    view.cart_service.add_item(p1, Decimal("1.000"))
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()
    assert view._undo_data is not None
    view.end_session(reason="LOGOUT")
    assert view._undo_data is None
    assert view.undo_toast.isVisible() is False

    # Branch 2: held cart on logout
    view.cart_service.add_item(p1, Decimal("1.000"))
    view.cart_service.add_item(p2, Decimal("1.000"))
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()
    assert view._undo_data is not None
    assert isinstance(view.end_session(reason="LOGOUT"), int)
    assert view._undo_data is None

    # Branch 3: autosave fallback on logout
    view.cart_service.add_item(p1, Decimal("1.000"))
    view.cart_service.add_item(p2, Decimal("1.000"))
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()
    assert view._undo_data is not None
    with (
        patch.object(SuspendedTransactionService, "hold_bill_and_consume_autosave", return_value=None),
        patch.object(CartAutosaveService, "save", return_value=True),
    ):
        assert view.end_session(reason="LOGOUT") is None
    assert view._undo_data is None


@pytest.mark.ui
def test_issue_1122_y04_undo_rejects_conflicting_serial_and_preserves_distinct_with_plan(
    qtbot, clean_suspended, admin_user, db_session, monkeypatch
):
    """Y04: Conflicting serial restore is rejected naming the duplicate; distinct serial + plan restore intact."""
    pol = WarrantyPolicy(
        name="Pol_1122_Y04",
        warranty_type="EXTENDED",
        duration=12,
        duration_unit="MONTHS",
        remedy="REPAIR_OR_REPLACE",
        is_active=True,
    )
    db_session.add(pol)
    db_session.flush()
    ser_prod = Product(
        name_en="Serialized Phone 1122",
        barcode="1122-SER-01",
        price=Decimal("500.00"),
        cost=Decimal("300.00"),
        stock_qty=Decimal("10.000"),
        serial_mode="REQUIRED",
        is_active=True,
    )
    plan_prod = Product(
        name_en="Extended Plan 1122",
        barcode="1122-PLAN-01",
        price=Decimal("50.00"),
        cost=Decimal("10.00"),
        is_service=True,
        is_warranty_plan=True,
        plan_policy_id=pol.id,
        is_active=True,
    )
    db_session.add_all([ser_prod, plan_prod])
    db_session.commit()

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a: admin_user)
    view = SalesView()
    qtbot.addWidget(view)

    # Case 1: conflicting serial SN-100
    view.cart_service.add_item(ser_prod, Decimal("1"), serials=["SN-100"], line_id="LINE-1")
    view.cart_service.add_item(plan_prod, Decimal("1"), covered_line_id="LINE-1")
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()
    assert view.cart_service.items == []

    # Re-add same serial SN-100
    view.cart_service.add_item(ser_prod, Decimal("1"), serials=["SN-100"])
    with patch.object(QMessageBox, "warning") as mock_warn:
        view._undo_remove()

    mock_warn.assert_called_once()
    assert "SN-100" in mock_warn.call_args[0][2]
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["serials"] == ["SN-100"]

    # Case 2: distinct serial SN-200 + linked plan restored intact alongside SN-100
    view.cart_service.clear()
    view.cart_service.add_item(ser_prod, Decimal("1"), serials=["SN-200"], line_id="LINE-2")
    view.cart_service.add_item(plan_prod, Decimal("1"), covered_line_id="LINE-2")
    view.update_cart_display()
    view.cart_table.setCurrentCell(0, 0)
    view.remove_line_item()

    view.cart_service.add_item(ser_prod, Decimal("1"), serials=["SN-100"])
    with patch.object(QMessageBox, "warning") as mock_warn:
        view._undo_remove()

    mock_warn.assert_not_called()
    assert len(view.cart_service.items) == 3
    all_serials = view.cart_service.get_all_cart_serials()
    assert all_serials == {"SN-100", "SN-200"}
    assert any(it.get("covered_line_id") == "LINE-2" for it in view.cart_service.items)


@pytest.mark.ui
def test_issue_1122_t09_recall_bill_uses_guarded_switch_when_hold_fails(qtbot, clean_suspended, products):
    """T09: Pressing F7 (recall_bill) with open cart A when holding A fails keeps A intact and B recoverable."""
    p1, p2 = products
    view = SalesView()
    qtbot.addWidget(view)

    # Held bill B in DB
    cart_b = CartService()
    cart_b.add_item(p2, Decimal("3.000"))
    held_b_id = SuspendedTransactionService.hold_bill(cart_b, note="Bill B")
    assert held_b_id is not None

    # Open active cart A
    view.cart_service.add_item(p1, Decimal("2.000"))
    view.update_cart_display()

    with (
        patch.object(SuspendedTransactionService, "hold_bill_and_consume_autosave", return_value=None),
        patch.object(QMessageBox, "critical") as mock_critical,
        patch.object(QMessageBox, "information"),
    ):
        view.recall_bill()

    mock_critical.assert_called_once()
    # Cart A remains completely intact
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].id == p1.id
    assert view.cart_service.items[0]["qty"] == Decimal("2.000")
    # Held bill B remains intact and recoverable
    assert SuspendedTransactionService.get_held_bill_count() == 1
    recalled_b = CartService()
    assert SuspendedTransactionService.recall_bill(held_b_id, recalled_b).ok is True
    assert recalled_b.items[0]["product"].id == p2.id


@pytest.mark.ui
def test_issue_1122_w02_void_bill_preserves_deferred_autosave_draft(
    qtbot, clean_suspended, admin_user, products, monkeypatch
):
    """W02/W01: Esc-defer A -> scan B -> void B must leave deferred draft A intact and recoverable."""
    p1, p2 = products
    term_id = "TERM-1122-W02-VOID"
    ConfigService.set("terminal_id", term_id)

    cart_a = CartService()
    cart_a.add_item(p1, Decimal("2.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True

    view = SalesView()
    qtbot.addWidget(view)

    def _defer_exec(dlg_self):
        dlg_self.action = AutosaveAction.IGNORE
        return False

    with patch.object(AutosaveRecoveryDialog, "exec", _defer_exec):
        view.check_autosave_recovery()

    assert view._deferred_autosave_id is not None
    assert view._deferred_autosave_revision is not None

    view.cart_service.add_item(p2, Decimal("1.000"))
    view.update_cart_display()

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a: admin_user)
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        view.void_bill()

    assert view.cart_service.items == []
    assert view._had_items is False
    assert view._pending_autosave is False
    assert view._deferred_autosave_id is not None

    summary = CartAutosaveService.get_autosave_summary(term_id)
    assert summary is not None, "Deferred draft A must NOT be deleted when voiding new cart B!"
    assert summary["total"] == Decimal("200.00")


@pytest.mark.ui
def test_issue_1122_x13_features_page_scope_db_error_reverts_toggle(qtbot, clean_suspended, admin_user):
    """X13: If get_all_autosave_scope fails on toggle off, checkbox reverts and error dialog shows."""
    page = FeaturesPage()
    page.set_user(admin_user)
    qtbot.addWidget(page)
    chk = page._switches[Features.POWER_CUT_AUTOSAVE]
    assert chk.isChecked() is True

    with (
        patch.object(CartAutosaveService, "get_all_autosave_scope", side_effect=RuntimeError("DB down")),
        patch.object(QMessageBox, "critical") as mock_crit,
    ):
        chk.setChecked(False)

    mock_crit.assert_called_once()
    assert chk.isChecked() is True
    assert FeatureFlags.is_on(Features.POWER_CUT_AUTOSAVE) is True
