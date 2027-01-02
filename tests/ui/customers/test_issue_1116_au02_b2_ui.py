"""Regression tests for AU02 Batch 2 (#1116): inactive collections, adjustments, and statements."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QLabel, QMessageBox

from cbpos.core.models import Customer, CustomerLedgerEntry, LoyaltyLedgerEntry, PaymentMethod, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.statement_receipt_builder import StatementReceiptBuilder
from cbpos.core.services.statement_service import StatementService
from cbpos.i18n import _t
from cbpos.ui.dialogs.adjust_balance_dialog import AdjustBalanceDialog
from cbpos.ui.dialogs.adjust_points_dialog import AdjustPointsDialog
from cbpos.ui.dialogs.customer_statement_dialog import CustomerStatementDialog
from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog
from cbpos.ui.views.credit_book_view import CreditBookView

pytestmark = pytest.mark.usefixtures("qapp")


def _make_user(db_session, username="au02_b2_user"):
    user = User(username=username, pin_hash="x", is_active=True)
    db_session.add(user)
    db_session.flush()
    return user


def _ensure_cash_method(db_session):
    method = db_session.query(PaymentMethod).filter_by(name="Cash").first()
    if not method:
        method = PaymentMethod(name="Cash", kind="CASH", is_active=True)
        db_session.add(method)
        db_session.flush()
    return method


def test_issue_1116_d03_receive_payment_lists_and_settles_inactive_debtor_without_reactivation(db_session, qtbot):
    """D03: ReceivePaymentDialog lists inactive debtors, marks them inactive, and settles without reactivation."""
    user = _make_user(db_session, "d03_rpd_user")
    _ensure_cash_method(db_session)
    debtor = Customer(
        name="Inactive Debtor RPD",
        phone="0771116301",
        current_debt=Decimal("100.00"),
        credit_limit=Decimal("500.00"),
        is_active=False,
    )
    clear = Customer(
        name="Inactive Clear RPD",
        phone="0771116302",
        current_debt=Decimal("0.00"),
        credit_limit=Decimal("500.00"),
        is_active=False,
    )
    db_session.add_all([debtor, clear])
    db_session.commit()

    dlg = ReceivePaymentDialog(customer_id=debtor.id, authorized_user=user)
    qtbot.addWidget(dlg)

    ids = [dlg.cmb_customer.itemData(i) for i in range(dlg.cmb_customer.count())]
    assert debtor.id in ids
    assert clear.id not in ids
    assert dlg.selected_customer_id == debtor.id
    assert _t("common.inactive_suffix") in dlg.cmb_customer.currentText()
    assert dlg.btn_record.isEnabled()

    dlg.fill_full_amount()
    with patch.object(QMessageBox, "information"):
        dlg.validate_and_record()

    db_session.expire_all()
    refreshed = db_session.get(Customer, debtor.id)
    assert refreshed.current_debt == Decimal("0.00")
    assert refreshed.is_active is False
    entries = db_session.query(CustomerLedgerEntry).filter_by(customer_id=debtor.id).all()
    assert len(entries) == 1
    assert entries[0].entry_type == "PAYMENT"
    assert entries[0].amount == Decimal("-100.00")


def test_issue_1116_d03_credit_book_header_shows_inactive_suffix(db_session, qtbot):
    """D03: Credit Book detail header clearly indicates an inactive debtor."""
    debtor = Customer(
        name="Inactive Header Cust",
        phone="0771116303",
        current_debt=Decimal("50.00"),
        is_active=False,
    )
    db_session.add(debtor)
    db_session.commit()

    view = CreditBookView()
    qtbot.addWidget(view)
    view.update_header(debtor)
    assert _t("common.inactive_suffix") in view.detail_header._title_label.text()


def test_issue_1116_y05_adjust_balance_dialog_reconfirms_on_balance_change(db_session, qtbot, monkeypatch):
    """Y05: AdjustBalanceDialog detects intervening balance change, refreshes preview, and requires reconfirm."""
    user = _make_user(db_session, "y05_dlg_user")
    monkeypatch.setattr(AuthService, "get_current_user", lambda: user)

    customer = Customer(name="Y05 Dialog Cust", current_debt=Decimal("100.00"), credit_limit=Decimal("500.00"))
    db_session.add(customer)
    db_session.commit()

    dlg = AdjustBalanceDialog(customer)
    qtbot.addWidget(dlg)
    dlg.set_mode(AdjustBalanceDialog.MODE_SET)
    dlg.amount_spin.setValue(50.00)
    dlg.reason_edit.setText("Audit fix to 50")

    # Intervening charge changes DB balance from 100 -> 120
    db_session.query(Customer).filter_by(id=customer.id).update({"current_debt": Decimal("120.00")})
    db_session.commit()

    with patch.object(QMessageBox, "warning") as warn:
        dlg.save()

    assert warn.called
    assert dlg.result() != dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).current_debt == Decimal("120.00")
    assert db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).count() == 0

    # Dialog refreshed to the latest DB balance and asks for review before posting
    assert dlg._original_balance == Decimal("120.00")
    debt_label = dlg.findChild(QLabel, "AdjustCustDebt")
    assert "120.00" in debt_label.text()
    assert dlg.calculate_delta() == Decimal("-70.00")
    assert "50.00" in dlg.lbl_preview.text()

    # Second save after reviewing the refreshed preview succeeds and agrees with ledger
    dlg.save()
    assert dlg.result() == dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).current_debt == Decimal("50.00")
    entry = db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.amount == Decimal("-70.00")
    assert entry.balance_after == Decimal("50.00")


def test_issue_1116_y05_adjust_balance_dialog_reconfirms_in_add_mode(db_session, qtbot, monkeypatch):
    """Y05: AdjustBalanceDialog in Add mode also rejects stale original balance and refreshes."""
    user = _make_user(db_session, "y05_add_user")
    monkeypatch.setattr(AuthService, "get_current_user", lambda: user)

    customer = Customer(name="Y05 Add Cust", current_debt=Decimal("100.00"), credit_limit=Decimal("500.00"))
    db_session.add(customer)
    db_session.commit()

    dlg = AdjustBalanceDialog(customer)
    qtbot.addWidget(dlg)
    dlg.set_mode(AdjustBalanceDialog.MODE_ADD)
    dlg.amount_spin.setValue(25.00)
    dlg.reason_edit.setText("Late fee")

    db_session.query(Customer).filter_by(id=customer.id).update({"current_debt": Decimal("120.00")})
    db_session.commit()

    with patch.object(QMessageBox, "warning") as warn:
        dlg.save()
    assert warn.called
    assert dlg.result() != dlg.DialogCode.Accepted
    assert dlg._original_balance == Decimal("120.00")
    assert dlg.calculate_new_balance() == Decimal("145.00")

    dlg.save()
    assert dlg.result() == dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).current_debt == Decimal("145.00")
    entry = db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.amount == Decimal("25.00")
    assert entry.balance_after == Decimal("145.00")


def test_issue_1116_y06_adjust_points_dialog_reconfirms_on_intervening_earn(db_session, qtbot, monkeypatch):
    """Y06: AdjustPointsDialog sends expected prior points & target, reconfirming intervening earn/redemption."""
    user = _make_user(db_session, "y06_dlg_user")
    monkeypatch.setattr(AuthService, "get_current_user", lambda: user)

    customer = Customer(name="Y06 Dialog Cust", phone="0771116601", loyalty_points=100)
    db_session.add(customer)
    db_session.commit()

    dlg = AdjustPointsDialog(customer)
    qtbot.addWidget(dlg)
    dlg.set_mode(AdjustPointsDialog.MODE_SET)
    dlg.points_spin.setValue(50)
    dlg.reason_edit.setText("Data entry fix")

    # Intervening points earned: 100 -> 120
    db_session.query(Customer).filter_by(id=customer.id).update({"loyalty_points": 120})
    db_session.commit()

    with patch.object(QMessageBox, "warning") as warn:
        dlg.save()

    assert warn.called
    assert dlg.result() != dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).loyalty_points == 120
    assert db_session.query(LoyaltyLedgerEntry).filter_by(customer_id=customer.id).count() == 0

    assert dlg._original_points == 120
    pts_label = dlg.findChild(QLabel, "AdjustCustPoints")
    assert "120" in pts_label.text()
    assert dlg.calculate_delta() == -70
    assert "50" in dlg.lbl_preview.text()

    dlg.save()
    assert dlg.result() == dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).loyalty_points == 50
    entry = db_session.query(LoyaltyLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.points == -70
    assert entry.balance_after == 50


def test_issue_1116_y07_adjust_balance_dialog_allows_zero_in_set_only(db_session, qtbot, monkeypatch):
    """Y07: Balance dialog permits 0.00 only in Set mode and clears balance with zero residue."""
    user = _make_user(db_session, "y07_bal_user")
    monkeypatch.setattr(AuthService, "get_current_user", lambda: user)

    customer = Customer(name="Y07 Bal Cust", current_debt=Decimal("87.50"), credit_limit=Decimal("500.00"))
    db_session.add(customer)
    db_session.commit()

    dlg = AdjustBalanceDialog(customer)
    qtbot.addWidget(dlg)
    dlg.reason_edit.setText("Full write-off")

    # Add & Reduce must enforce nonzero change
    dlg.set_mode(AdjustBalanceDialog.MODE_ADD)
    assert dlg.amount_spin.minimum() == pytest.approx(0.01)
    dlg.set_mode(AdjustBalanceDialog.MODE_REDUCE)
    assert dlg.amount_spin.minimum() == pytest.approx(0.01)

    # Set mode allows exact 0.00
    dlg.set_mode(AdjustBalanceDialog.MODE_SET)
    assert dlg.amount_spin.minimum() == pytest.approx(0.00)
    dlg.amount_spin.setValue(0.00)
    assert dlg.amount_spin.value() == pytest.approx(0.00)
    assert dlg.validate() is True

    dlg.save()
    assert dlg.result() == dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).current_debt == Decimal("0.00")
    entry = db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.amount == Decimal("-87.50")
    assert entry.balance_after == Decimal("0.00")

    # No-op Set 0.00 on a 0.00 balance must be rejected
    zero_cust = db_session.get(Customer, customer.id)
    dlg_noop = AdjustBalanceDialog(zero_cust)
    qtbot.addWidget(dlg_noop)
    dlg_noop.set_mode(AdjustBalanceDialog.MODE_SET)
    dlg_noop.amount_spin.setValue(0.00)
    dlg_noop.reason_edit.setText("No-op")
    assert dlg_noop.validate() is False


def test_issue_1116_y07_adjust_points_dialog_allows_zero_in_set_only(db_session, qtbot, monkeypatch):
    """Y07: Points dialog permits 0 only in Set mode and clears points with zero residue."""
    user = _make_user(db_session, "y07_pts_user")
    monkeypatch.setattr(AuthService, "get_current_user", lambda: user)

    customer = Customer(name="Y07 Pts Cust", phone="0771116701", loyalty_points=45)
    db_session.add(customer)
    db_session.commit()

    dlg = AdjustPointsDialog(customer)
    qtbot.addWidget(dlg)
    dlg.reason_edit.setText("Reset expired points")

    dlg.set_mode(AdjustPointsDialog.MODE_ADD)
    assert dlg.points_spin.minimum() == 1
    dlg.set_mode(AdjustPointsDialog.MODE_DEDUCT)
    assert dlg.points_spin.minimum() == 1

    dlg.set_mode(AdjustPointsDialog.MODE_SET)
    assert dlg.points_spin.minimum() == 0
    dlg.points_spin.setValue(0)
    assert dlg.points_spin.value() == 0
    assert dlg.validate() is True

    dlg.save()
    assert dlg.result() == dlg.DialogCode.Accepted
    db_session.expire_all()
    assert db_session.get(Customer, customer.id).loyalty_points == 0
    entry = db_session.query(LoyaltyLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.points == -45
    assert entry.balance_after == 0

    zero_cust = db_session.get(Customer, customer.id)
    dlg_noop = AdjustPointsDialog(zero_cust)
    qtbot.addWidget(dlg_noop)
    dlg_noop.set_mode(AdjustPointsDialog.MODE_SET)
    dlg_noop.points_spin.setValue(0)
    dlg_noop.reason_edit.setText("No-op")
    assert dlg_noop.validate() is False


def test_issue_1116_w13_statement_dialog_and_receipt_builder_agree(db_session, qtbot):
    """W13: Visible CustomerStatementDialog and StatementReceiptBuilder agree on all components and balances."""
    user = _make_user(db_session, "w13_ui_user")
    customer = Customer(name="W13 UI Cust", phone="0771116130", current_debt=Decimal("370.00"))
    db_session.add(customer)
    db_session.flush()
    now = datetime.now()

    entries = [
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("500.00"),
            balance_after=Decimal("500.00"),
            user_id=user.id,
            timestamp=now - timedelta(days=4),
            reference_doc="INV-UI-1",
        ),
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="PAYMENT",
            amount=Decimal("-100.00"),
            balance_after=Decimal("400.00"),
            user_id=user.id,
            timestamp=now - timedelta(days=3),
            reference_doc="PMT-UI-1",
        ),
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="ADJUSTMENT",
            amount=Decimal("20.00"),
            balance_after=Decimal("420.00"),
            user_id=user.id,
            timestamp=now - timedelta(days=2),
            reference_doc="ADJ-UI-1",
        ),
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="REFUND",
            amount=Decimal("-30.00"),
            balance_after=Decimal("390.00"),
            user_id=user.id,
            timestamp=now - timedelta(days=1),
            reference_doc="REF-UI-1",
        ),
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="VOID",
            amount=Decimal("-20.00"),
            balance_after=Decimal("370.00"),
            user_id=user.id,
            timestamp=now,
            reference_doc="VOID-UI-1",
        ),
    ]
    db_session.add_all(entries)
    db_session.commit()

    dlg = CustomerStatementDialog(customer)
    qtbot.addWidget(dlg)

    assert "0.00" in dlg.lbl_opening.text()
    assert "500.00" in dlg.lbl_total_debit.text()
    assert "100.00" in dlg.lbl_total_credit.text()
    assert "-30.00" in dlg.lbl_adjustments.text()
    assert "370.00" in dlg.lbl_closing.text()
    assert dlg.table.rowCount() == 5

    cmds_from_service = StatementService.build_thermal_commands(dlg.statement_data)
    cmds_from_builder = StatementReceiptBuilder.build_customer_statement(
        customer,
        entries,
        dlg.statement_data["period_from"],
        dlg.statement_data["period_to"],
    )
    txt_service = "\n".join(c["val"] for c in cmds_from_service if c.get("type") == "text")
    txt_builder = "\n".join(c["val"] for c in cmds_from_builder if c.get("type") == "text")
    assert txt_builder == txt_service
    for expected in ("0.00", "500.00", "100.00", "-30.00", "370.00"):
        assert expected in txt_builder
    assert "520.00" not in txt_builder
    assert "150.00" not in txt_builder
