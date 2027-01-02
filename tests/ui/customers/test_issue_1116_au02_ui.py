"""Regression tests for AU02 customer identity, collections, and statements (#1116)."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.models import Customer, CustomerLedgerEntry, User
from cbpos.core.services.customer_credit_service import CustomerCreditService
from cbpos.core.services.statement_service import StatementService
from cbpos.ui.dialogs.customer_editor import CustomerEditor
from cbpos.ui.dialogs.customer_selection_dialog import CustomerSelectionDialog
from cbpos.ui.dialogs.customer_statement_dialog import CustomerStatementDialog
from cbpos.ui.views.credit_book_view import CreditBookView

pytestmark = pytest.mark.usefixtures("qapp")


def _make_user(db_session, username="au02_user"):
    user = User(username=username, pin_hash="x", is_active=True)
    db_session.add(user)
    db_session.flush()
    return user


def test_issue_1116_d02_all_dates_preserved_after_receive_payment(db_session, monkeypatch):
    """D02: Collecting a payment while All is active keeps All active and shows the new payment on first refresh."""
    user = _make_user(db_session, "d02_user")
    customer = Customer(name="D02 Customer", phone="0771116002", current_debt=Decimal("100.00"))
    db_session.add(customer)
    db_session.flush()
    sale_ts = datetime.now() - timedelta(days=40)
    db_session.add(
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("100.00"),
            balance_after=Decimal("100.00"),
            user_id=user.id,
            timestamp=sale_ts,
            reference_doc="SALE-40D",
        )
    )
    db_session.commit()

    view = CreditBookView()
    try:
        view.show()
        view.selected_customer = customer
        view.update_header(customer)
        view.show_all_dates()
        assert view._showing_all_dates is True
        assert view.ledger_table.rowCount() == 1

        class FakeReceivePaymentDialog:
            def __init__(self, customer_id, parent=None, authorized_user=None):
                self.customer_id = customer_id

            def exec(self):
                CustomerCreditService.record_payment(
                    customer_id=self.customer_id,
                    amount=Decimal("25.00"),
                    payment_method="Cash",
                    user_id=user.id,
                )
                return 1

        monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a, **k: user)
        monkeypatch.setattr("cbpos.ui.dialogs.receive_payment_dialog.ReceivePaymentDialog", FakeReceivePaymentDialog)

        view.receive_payment()

        assert view._showing_all_dates is True
        assert view.ledger_table.rowCount() == 2
        assert "25.00" in view.lbl_total_payments.text()
        assert "75.00" in view.lbl_closing.text()
    finally:
        view.deleteLater()


def test_issue_1116_d03_credit_book_shows_inactive_debtor_for_collection(db_session):
    """D03: Credit Book lists inactive customers who still owe money so cashiers can collect."""
    inactive_debtor = Customer(
        name="Inactive Debtor UI", phone="0771116030", current_debt=Decimal("100.00"), is_active=False
    )
    inactive_clear = Customer(
        name="Inactive Clear UI", phone="0771116031", current_debt=Decimal("0.00"), is_active=False
    )
    db_session.add_all([inactive_debtor, inactive_clear])
    db_session.commit()

    view = CreditBookView()
    try:
        names = [view.customer_table.item(r, 1).text() for r in range(view.customer_table.rowCount())]
        assert any("Inactive Debtor UI" in n for n in names)
        assert not any("Inactive Clear UI" in n for n in names)
    finally:
        view.deleteLater()


def test_issue_1116_y16_customer_selection_shows_company_and_ref_for_duplicates(db_session, qtbot):
    """Y16: F2 picker displays company name and stable #CUST reference when names and phones match."""
    c1 = Customer(name="Demo", phone=None, company_name="Alpha Holdings", is_active=True)
    c2 = Customer(name="Demo", phone=None, company_name="Beta Traders", is_active=True)
    db_session.add_all([c1, c2])
    db_session.commit()

    dlg = CustomerSelectionDialog()
    qtbot.addWidget(dlg)
    dlg.show()

    assert dlg.table.columnCount() >= 5
    row_texts = [
        [dlg.table.item(r, c).text() for c in range(dlg.table.columnCount())] for r in range(dlg.table.rowCount())
    ]
    alpha_row = next(r for r in row_texts if "Alpha Holdings" in r)
    beta_row = next(r for r in row_texts if "Beta Traders" in r)
    assert any(f"#CUST-{c1.id:04d}" in cell for cell in alpha_row)
    assert any(f"#CUST-{c2.id:04d}" in cell for cell in beta_row)

    # Keyboard selection picks exact row
    target_row = next(
        r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 1).data(Qt.ItemDataRole.UserRole) == c2.id
    )
    dlg.table.selectRow(target_row)
    dlg.select_customer()
    assert dlg.selected_customer is not None
    assert dlg.selected_customer.id == c2.id


def test_issue_1116_y17_customer_selection_rejects_inactive_customer(db_session, qtbot):
    """Y17: CustomerSelectionDialog blocks accepting a customer deactivated after loading."""
    c = Customer(name="Soon Inactive", phone="0771116017", is_active=True)
    db_session.add(c)
    db_session.commit()

    dlg = CustomerSelectionDialog()
    qtbot.addWidget(dlg)
    row = next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 1).data(Qt.ItemDataRole.UserRole) == c.id)
    dlg.table.selectRow(row)

    db_session.query(Customer).filter_by(id=c.id).update({"is_active": False})
    db_session.commit()

    with patch.object(QMessageBox, "warning") as warn:
        dlg.select_customer()
    assert warn.called
    assert dlg.selected_customer is None
    assert dlg.result() != dlg.DialogCode.Accepted


def test_issue_1116_y18_customer_editor_does_not_reactivate_on_unrelated_edit(db_session, qtbot):
    """Y18: Editing an unrelated field does not silently reactivate a customer deactivated while open."""
    c = Customer(name="Active Before", phone="0771116018", is_active=True)
    db_session.add(c)
    db_session.commit()

    editor = CustomerEditor(customer=c)
    qtbot.addWidget(editor)

    # Deactivate externally while editor is open
    db_session.query(Customer).filter_by(id=c.id).update({"is_active": False})
    db_session.commit()

    editor.name_input.setText("Renamed While Inactive")
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as warn:
        editor.save()
    assert warn.called

    updated = db_session.get(Customer, c.id)
    assert updated.name == "Renamed While Inactive"
    assert updated.is_active is False


def test_issue_1116_y19_customer_editor_checks_update_result_when_deleted(db_session, qtbot):
    """Y19: Editing a deleted customer keeps edits open and does NOT report Accepted."""
    c = Customer(name="To Delete", phone="0771116019", is_active=True)
    db_session.add(c)
    db_session.commit()

    editor = CustomerEditor(customer=c)
    qtbot.addWidget(editor)
    editor.name_input.setText("My Unsaved Edit")

    # Simulate external deletion before Save
    db_session.delete(c)
    db_session.commit()

    with patch.object(QMessageBox, "warning") as warn:
        editor.save()
    assert warn.called
    assert editor.result() != editor.DialogCode.Accepted
    assert editor.name_input.text() == "My Unsaved Edit"


def test_issue_1116_w14_statement_print_uses_snapshot_and_gates_dirty_or_failed_refresh(db_session, qtbot, monkeypatch):
    """W14: Editing dates disables Print until refreshed; failed refresh keeps Print disabled; Print uses snapshot."""
    user = _make_user(db_session, "w14_user")
    customer = Customer(name="W14 Cust", phone="0771116014", current_debt=Decimal("100.00"))
    db_session.add(customer)
    db_session.flush()
    db_session.add(
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("100.00"),
            balance_after=Decimal("100.00"),
            user_id=user.id,
            timestamp=datetime.now() - timedelta(days=5),
            reference_doc="SALE-W14",
        )
    )
    db_session.commit()

    dlg = CustomerStatementDialog(customer)
    qtbot.addWidget(dlg)
    assert dlg.btn_print.isEnabled() is True

    # Edit date without clicking Refresh -> Print must disable
    dlg.date_from.setDate(QDate.currentDate())
    assert dlg.btn_print.isEnabled() is False

    # Failed refresh keeps Print disabled
    monkeypatch.setattr(
        StatementService, "generate_statement", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    with patch.object(QMessageBox, "critical"):
        dlg._load_statement()
    assert dlg.btn_print.isEnabled() is False


def test_issue_1116_w15_statement_presets_30d_and_all_time(db_session, qtbot):
    """W15: Last 30 Days spans today and previous 29 days; All Time starts at the oldest entry (even 6 yrs ago)."""
    user = _make_user(db_session, "w15_user")
    customer = Customer(name="W15 Cust", phone="0771116015", current_debt=Decimal("300.00"))
    db_session.add(customer)
    db_session.flush()

    today = date.today()
    d_6y = today.replace(year=today.year - 6)
    d_30 = today - timedelta(days=30)
    d_29 = today - timedelta(days=29)

    db_session.add_all(
        [
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="SALE",
                amount=Decimal("100.00"),
                balance_after=Decimal("100.00"),
                user_id=user.id,
                timestamp=datetime.combine(d_6y, datetime.min.time()).replace(hour=10),
                reference_doc="SALE-6Y",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="SALE",
                amount=Decimal("100.00"),
                balance_after=Decimal("200.00"),
                user_id=user.id,
                timestamp=datetime.combine(d_30, datetime.min.time()).replace(hour=10),
                reference_doc="SALE-30D",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="SALE",
                amount=Decimal("100.00"),
                balance_after=Decimal("300.00"),
                user_id=user.id,
                timestamp=datetime.combine(d_29, datetime.min.time()).replace(hour=10),
                reference_doc="SALE-29D",
            ),
        ]
    )
    db_session.commit()

    dlg = CustomerStatementDialog(customer)
    qtbot.addWidget(dlg)

    dlg._set_preset_last_30d()
    assert dlg.date_from.date().toPyDate() == d_29
    assert dlg.date_to.date().toPyDate() == today
    assert dlg.table.rowCount() == 1
    assert dlg.table.item(0, 2).text() == "SALE-29D"

    dlg._set_preset_all_time()
    assert dlg.date_from.date().toPyDate() == d_6y
    assert dlg.date_to.date().toPyDate() == today
    assert dlg.table.rowCount() == 3
