"""Regression tests for AU16 Batch 2 customer findings (#1130).

Covers: Y08, Y09, Y11, Y13, Y20, Y21, OPT-34, OPT-35.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.models import Customer, CustomerContact, PriceList, Role, Sale, User
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.loyalty_service import LoyaltyService
from cbpos.ui.dialogs.customer_editor import CustomerEditor
from cbpos.ui.dialogs.customer_quick_add import CustomerQuickAddDialog
from cbpos.ui.dialogs.customer_selection_dialog import CustomerSelectionDialog

pytestmark = pytest.mark.usefixtures("qapp")


def test_issue_1130_y08_customer_editor_loads_assigns_and_removes_price_list(db_session, qtbot):
    """Y08: Editor displays stored price list ID, supports assignment & removal, and survives reopen."""
    suffix = uuid.uuid4().hex[:6]
    pl = PriceList(name=f"Wholesale_{suffix}", is_active=True)
    cust = Customer(name=f"Y08Cust_{suffix}", is_active=True)
    db_session.add_all([pl, cust])
    db_session.flush()
    cust.price_list_id = pl.id
    db_session.commit()

    editor = CustomerEditor(customer=cust)
    qtbot.addWidget(editor)
    assert editor.price_list_combo.currentData() == pl.id

    # Remove assignment -> Default (None)
    editor.price_list_combo.setCurrentIndex(editor.price_list_combo.findData(None))
    editor.save()
    db_session.expire_all()
    assert db_session.get(Customer, cust.id).price_list_id is None

    # Reopen and re-assign
    editor2 = CustomerEditor(customer=db_session.get(Customer, cust.id))
    qtbot.addWidget(editor2)
    assert editor2.price_list_combo.currentData() is None
    editor2.price_list_combo.setCurrentIndex(editor2.price_list_combo.findData(pl.id))
    editor2.save()
    db_session.expire_all()
    assert db_session.get(Customer, cust.id).price_list_id == pl.id


def test_issue_1130_y08_price_list_load_failure_preserves_existing_id(db_session, qtbot):
    """Y08/Rule 9: If get_all_lists() fails, combo is disabled and saving phone preserves price_list_id."""
    suffix = uuid.uuid4().hex[:6]
    pl = PriceList(name=f"Preserve_{suffix}", is_active=True)
    cust = Customer(name=f"Y08Fail_{suffix}", is_active=True)
    db_session.add_all([pl, cust])
    db_session.flush()
    cust.price_list_id = pl.id
    db_session.commit()

    with patch(
        "cbpos.core.services.price_list_service.PriceListService.get_all_lists",
        side_effect=RuntimeError("db error"),
    ):
        editor = CustomerEditor(customer=cust)
        qtbot.addWidget(editor)
        assert not editor.price_list_combo.isEnabled()
        assert editor._price_lists_loaded is False

        editor.phone_input.setText("0771234567")
        editor.save()

    db_session.expire_all()
    reloaded = db_session.get(Customer, cust.id)
    assert reloaded.phone == "0771234567"
    assert reloaded.price_list_id == pl.id


def test_issue_1130_y11_concurrent_contact_error_translates_all_locales():
    """Y11/Rule 7: Concurrent contact error maps to errors.concurrent_modification in en, si, and ta."""
    from cbpos.core.utils.error_messages import translate_error
    from cbpos.i18n import _t, set_language

    raw = "Contacts were modified by another user."
    try:
        for lang in ("en", "si", "ta"):
            set_language(lang)
            expected = _t("errors.concurrent_modification")
            assert expected != "errors.concurrent_modification"
            assert translate_error(raw) == expected
    finally:
        set_language("en")


def test_issue_1130_y11_normalize_contacts_is_order_independent():
    """Y11: Reordered identical contact lists do not trigger spurious conflict errors."""
    a = [
        {"name": "B", "role": "", "phone": "0771111111", "email": ""},
        {"name": "A", "role": "", "phone": "0772222222", "email": ""},
    ]
    b = list(reversed(a))
    assert CustomerService._normalize_contacts(a) == CustomerService._normalize_contacts(b)


def test_issue_1130_y13_punctuation_only_phone_is_rejected():
    """Y13: Formatting-only phone strings like '-' or '()' are rejected, while blank/None pass."""
    from cbpos.core.utils.validators import is_valid_phone_lk

    assert is_valid_phone_lk(None) is True
    assert is_valid_phone_lk("") is True
    assert is_valid_phone_lk("   ") is True
    assert is_valid_phone_lk("-") is False
    assert is_valid_phone_lk("()") is False
    assert is_valid_phone_lk("077-123 4567") is True


def test_issue_1130_y09_credit_limit_handles_grouped_ungrouped_blank_and_invalid(db_session, qtbot):
    """Y09: Grouped '1,250' parses to 1250.00; invalid input warns and preserves prior limit."""
    cust = Customer(name="Y09Cust", credit_limit=Decimal("500.00"), is_active=True)
    db_session.add(cust)
    db_session.commit()

    # 1. Grouped input
    editor = CustomerEditor(customer=cust)
    qtbot.addWidget(editor)
    editor.limit_input.setText("1,250")
    editor.save()
    db_session.expire_all()
    assert db_session.get(Customer, cust.id).credit_limit == Decimal("1250.00")

    # 2. Invalid input keeps prior limit (does NOT silently reset to 0.00)
    editor2 = CustomerEditor(customer=db_session.get(Customer, cust.id))
    qtbot.addWidget(editor2)
    editor2.limit_input.setText("12abc")
    with patch.object(QMessageBox, "warning") as warn:
        editor2.save()
    assert warn.called
    db_session.expire_all()
    assert db_session.get(Customer, cust.id).credit_limit == Decimal("1250.00")

    # 3. Blank input -> 0.00
    editor3 = CustomerEditor(customer=db_session.get(Customer, cust.id))
    qtbot.addWidget(editor3)
    editor3.limit_input.setText("   ")
    editor3.save()
    db_session.expire_all()
    assert db_session.get(Customer, cust.id).credit_limit == Decimal("0.00")


def test_issue_1130_y11_unrelated_edit_omits_contacts_and_detects_stale_contacts(db_session, qtbot):
    """Y11: Editing email alone leaves newer concurrent contact intact; editing stale contacts rejects overwrite."""
    cust = Customer(name="Y11Cust", is_company=True, email="old@example.com", is_active=True)
    db_session.add(cust)
    db_session.flush()
    db_session.add(CustomerContact(customer_id=cust.id, name="Old Contact", phone="0771111111"))
    db_session.commit()

    editor = CustomerEditor(customer=cust)
    qtbot.addWidget(editor)

    # Another window replaces contact while editor is open
    svc = CustomerService()
    svc.update_customer(cust.id, {"contacts": [{"name": "New Contact", "phone": "0772222222"}]})

    # Window 1 only edits email -> must NOT revert contact
    editor.email_input.setText("new@example.com")
    editor.save()
    db_session.expire_all()
    refreshed = svc.get_customer(cust.id)
    assert refreshed.email == "new@example.com"
    assert [c.name for c in refreshed.contacts] == ["New Contact"]

    # Now open Window 2, mutate contacts concurrently, and edit contacts in Window 2 -> stale conflict
    editor2 = CustomerEditor(customer=refreshed)
    qtbot.addWidget(editor2)
    svc.update_customer(cust.id, {"contacts": [{"name": "Concurrent Contact", "phone": "0773333333"}]})
    editor2.contact_table.item(0, 0).setText("Stale Edit")
    with patch.object(QMessageBox, "critical") as crit:
        editor2.save()
    assert crit.called
    db_session.expire_all()
    assert [c.name for c in svc.get_customer(cust.id).contacts] == ["Concurrent Contact"]


def test_issue_1130_y13_quick_add_validates_optional_phone_with_shared_validator(db_session, qtbot):
    """Y13: Quick Add rejects invalid phone 'abc' inline while allowing blank phone."""
    dlg = CustomerQuickAddDialog()
    qtbot.addWidget(dlg)
    dlg.name_input.setText("Y13 Invalid Phone")
    dlg.phone_input.setText("abc")
    with patch.object(QMessageBox, "warning") as warn:
        dlg.save()
    assert warn.called
    assert dlg.created_customer is None

    # Valid formatted LK phone works
    dlg.phone_input.setText("077 123 4567")
    dlg.save()
    assert dlg.created_customer is not None


def test_issue_1130_y20_y21_history_shows_doc_number_and_pages_tied_timestamps(db_session, qtbot):
    """Y20/Y21: History shows document_number (fallback to id) and pages deterministically by (date, id)."""
    suffix = uuid.uuid4().hex[:6]
    role = Role(name=f"Y21Role_{suffix}")
    user = User(username=f"y21_user_{suffix}", pin_hash="hash", role=role)
    cust = Customer(name=f"Y21Cust_{suffix}", is_active=True)
    db_session.add_all([role, user, cust])
    db_session.flush()

    same_ts = datetime(2026, 5, 15, 12, 0, 0)
    created_ids = []
    for i in range(21):
        doc_no = "" if i == 0 else f"INV-Y21-{i:02d}"
        s = Sale(
            document_number=doc_no,
            date=same_ts,
            total_amount=Decimal("10.00"),
            user_id=user.id,
            customer_id=cust.id,
            payment_method="CASH",
            status="COMPLETED",
        )
        db_session.add(s)
        db_session.flush()
        created_ids.append((s.id, doc_no or str(s.id)))
    db_session.commit()

    editor = CustomerEditor(customer=cust)
    qtbot.addWidget(editor)
    editor.load_history()

    # Page 1 has 20 rows, newest ID first
    page1_docs = [editor.history_table.item(r, 1).text() for r in range(editor.history_table.rowCount())]
    assert len(page1_docs) == 20
    assert "INV-Y21-20" in page1_docs  # Y20: document number shown, not row ID

    # Page 2 has the remaining 1 oldest record (fallback to str(sale.id))
    editor.btn_history_next.click()
    page2_docs = [editor.history_table.item(r, 1).text() for r in range(editor.history_table.rowCount())]
    assert len(page2_docs) == 1
    assert page2_docs[0] == created_ids[0][1]
    assert set(page1_docs).isdisjoint(set(page2_docs))


def test_issue_1130_opt34_customer_selection_debounces_and_blocks_stale_return(db_session, qtbot):
    """OPT-34: Four-key burst issues one debounced search; Return before debounce cannot select stale row."""
    c1 = Customer(name="Alpha", phone="0710000001", is_active=True)
    c2 = Customer(name="DemoUser", phone="0710000002", is_active=True)
    db_session.add_all([c1, c2])
    db_session.commit()

    svc = CustomerService()
    with patch.object(svc, "search_customers_lightweight", wraps=svc.search_customers_lightweight) as spy:
        dlg = CustomerSelectionDialog()
        dlg.customer_service = svc
        qtbot.addWidget(dlg)
        dlg.show()

        # Type 4 chars rapidly
        for ch in "Demo":
            dlg.search_input.setText(dlg.search_input.text() + ch)

        # Before debounce fires, Return must NOT accept stale "Alpha" row!
        QTest.keyClick(dlg.search_input, Qt.Key.Key_Return)
        assert dlg.selected_customer is None
        assert dlg.result() != dlg.DialogCode.Accepted

        # Wait for debounce/pending flush
        assert spy.call_count == 1
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 1).text() == "DemoUser"


def test_issue_1130_opt35_points_history_loads_lazily_only_when_loyalty_visible(db_session, qtbot, monkeypatch):
    """OPT-35: Zero points history calls when Loyalty hidden; one call on first visible visit."""
    cust = Customer(name="OPT35Cust", is_active=True)
    db_session.add(cust)
    db_session.commit()

    # Hidden Loyalty tab -> 0 calls
    monkeypatch.setattr(ConfigService, "get", lambda k: False if k == "enable_loyalty" else None)
    with patch.object(LoyaltyService, "get_points_history", return_value=[]) as spy_hidden:
        editor = CustomerEditor(customer=cust)
        qtbot.addWidget(editor)
        assert spy_hidden.call_count == 0

    # Visible Loyalty tab -> 0 calls until user visits the tab, then exactly 1 call
    monkeypatch.setattr(ConfigService, "get", lambda k: k == "enable_loyalty")
    with patch.object(LoyaltyService, "get_points_history", return_value=[]) as spy_vis:
        editor2 = CustomerEditor(customer=cust)
        qtbot.addWidget(editor2)
        assert spy_vis.call_count == 0
        editor2.tabs.setCurrentWidget(editor2.tab_loyalty)
        assert spy_vis.call_count == 1
        # Returning to tab does not re-fetch until invalidated
        editor2.tabs.setCurrentWidget(editor2.tab_general)
        editor2.tabs.setCurrentWidget(editor2.tab_loyalty)
        assert spy_vis.call_count == 1
