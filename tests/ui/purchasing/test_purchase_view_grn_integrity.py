from datetime import datetime
from decimal import Decimal

import pytest
from PyQt6.QtCore import QDate, Qt

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, Purchase, Role, StockMovement, Supplier, User
from cbpos.ui.views.purchase_view import PurchaseView

pytestmark = pytest.mark.usefixtures("qapp")

_counter = 0


@pytest.fixture
def test_user(db_session):
    global _counter
    _counter += 1
    p_grn = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_CREATE_GRN).first()
    if not p_grn:
        p_grn = Permission(code=Permissions.PURCHASE_CREATE_GRN, description="Create GRN", group="Purchase")
        db_session.add(p_grn)
    role = Role(name=f"GRNIntegRole_{_counter}", permissions=[p_grn])
    user = User(username=f"grn_integ_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


@pytest.fixture
def test_supplier(db_session):
    global _counter
    _counter += 1
    supplier = Supplier(company_name=f"GRN Integ Supplier {_counter}")
    db_session.add(supplier)
    db_session.flush()
    return supplier


@pytest.fixture
def test_product(db_session):
    global _counter
    _counter += 1
    product = Product(
        name_en=f"GRNIntegProduct_{_counter}",
        barcode=f"GRNINT{_counter:04d}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        stock_qty=Decimal("10"),
    )
    db_session.add(product)
    db_session.flush()
    return product


def test_issue_919_invalid_vat_leaves_no_purchase(db_session, test_user, test_supplier, test_product, monkeypatch):
    view = PurchaseView()
    view.set_user(test_user)
    view.supplier_combo.addItem(test_supplier.company_name, test_supplier.id)
    view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(test_supplier.id))
    view.invoice_input.setText("INV-919-TEST")
    view._add_grn_row(test_product, Decimal("5"), Decimal("50.00"))
    view.input_vat_field.setText("invalid_vat")

    monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.warning", lambda *a, **k: None)

    view.commit_grn()

    db_session.expire_all()
    purchases = db_session.query(Purchase).all()
    assert len(purchases) == 0, (
        f"Expected 0 purchases, but found {len(purchases)} orphan(s): {[p.document_number for p in purchases]}"
    )


def test_issue_902_id_column_not_editable(test_user, test_product):
    view = PurchaseView()
    view.set_user(test_user)
    view._add_grn_row(test_product, Decimal("5"), Decimal("50.00"))

    # Column 0 (ID), Column 1 (Name), Column 4 (Total) must NOT be editable
    assert not bool(view.grn_model.item(0, 0).flags() & Qt.ItemFlag.ItemIsEditable)
    assert not bool(view.grn_model.item(0, 1).flags() & Qt.ItemFlag.ItemIsEditable)
    assert not bool(view.grn_model.item(0, 4).flags() & Qt.ItemFlag.ItemIsEditable)

    # Column 2 (Qty) and Column 3 (Cost) must be editable
    assert bool(view.grn_model.item(0, 2).flags() & Qt.ItemFlag.ItemIsEditable)
    assert bool(view.grn_model.item(0, 3).flags() & Qt.ItemFlag.ItemIsEditable)


def test_issue_902_editing_cell_updates_total(test_user, test_product):
    view = PurchaseView()
    view.set_user(test_user)
    view._add_grn_row(test_product, Decimal("2"), Decimal("50.00"))
    view.update_total()
    assert "100.00" in view.total_label.text()

    # Edit Qty cell in model from 2 to 4
    view.grn_model.item(0, 2).setText("4.000")
    # Total label must now reflect 4 * 50 = 200.00
    assert "200.00" in view.total_label.text()
    assert "200.00" in view.grn_model.item(0, 4).text()


def test_issue_902_remove_line_action(test_user, test_product):
    view = PurchaseView()
    view.set_user(test_user)
    view._add_grn_row(test_product, Decimal("2"), Decimal("50.00"))
    assert view.grn_model.rowCount() == 1
    assert "100.00" in view.total_label.text()

    view.grn_table.selectRow(0)
    view.remove_selected_grn_row()
    assert view.grn_model.rowCount() == 0
    assert "0.00" in view.total_label.text()


def test_issue_895_back_dated_grn_stores_date(db_session, test_user, test_supplier, test_product, monkeypatch):
    view = PurchaseView()
    view.set_user(test_user)
    view.supplier_combo.addItem(test_supplier.company_name, test_supplier.id)
    view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(test_supplier.id))
    view.invoice_input.setText("INV-895-PAST")
    view._add_grn_row(test_product, Decimal("5"), Decimal("50.00"))

    # Set date to 5 days ago
    past_date = QDate.currentDate().addDays(-5)
    view.date_input.setDate(past_date)

    monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.information", lambda *a, **k: None)

    view.commit_grn()

    db_session.expire_all()
    purchase = db_session.query(Purchase).filter_by(reference_external="INV-895-PAST").first()
    assert purchase is not None
    assert purchase.date.date() == past_date.toPyDate()

    # StockMovement timestamp remains today/now
    movement = db_session.query(StockMovement).filter_by(document_id=purchase.id).first()
    assert movement is not None
    assert movement.timestamp.date() == datetime.now().date()


def test_issue_895_max_date_is_today():
    view = PurchaseView()
    assert view.date_input.maximumDate() == QDate.currentDate()


# --- #1108 Duplicate GRN UI + R11 supplier lock ---


def test_r11_supplier_combo_locked_when_receiving_po(db_session, test_user, test_supplier, test_product):
    from types import SimpleNamespace

    view = PurchaseView()
    view.set_user(test_user)
    view.supplier_combo.addItem(test_supplier.company_name, test_supplier.id)
    fake_po = SimpleNamespace(
        id=42,
        document_number="PO-2027-0042",
        supplier_id=test_supplier.id,
        items=[
            SimpleNamespace(
                product=test_product,
                qty_ordered=Decimal("5.000"),
                qty_received=Decimal("0.000"),
                expected_cost=Decimal("50.00"),
            )
        ],
    )
    view._populate_grn_from_order(fake_po)
    assert view.supplier_combo.currentData() == test_supplier.id
    assert not view.supplier_combo.isEnabled()

    # Busy toggle must keep supplier locked while PO is linked
    view._set_grn_busy(True)
    view._set_grn_busy(False)
    assert not view.supplier_combo.isEnabled()

    # Unlinking restores supplier selection
    view._unlink_purchase_order()
    assert view.supplier_combo.isEnabled()


def test_duplicate_commit_preserves_draft_and_submission_id_across_retry(
    db_session, test_user, test_supplier, test_product, monkeypatch
):
    from cbpos.core.services.purchase_service import PurchaseService

    view = PurchaseView()
    view.set_user(test_user)
    view.supplier_combo.addItem(test_supplier.company_name, test_supplier.id)
    view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(test_supplier.id))
    view.invoice_input.setText("INV-SUB-UI-1")
    view._add_grn_row(test_product, Decimal("4"), Decimal("50.00"))

    captured_ids = []
    real_receive = PurchaseService.receive_goods
    fail_once = [True]

    def flaky_receive(req):
        captured_ids.append(req.submission_id)
        if fail_once[0]:
            fail_once[0] = False
            raise RuntimeError("Simulated timeout after send")
        return real_receive(req)

    monkeypatch.setattr(PurchaseService, "receive_goods", staticmethod(flaky_receive))
    monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.critical", lambda *a, **k: None)
    monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.information", lambda *a, **k: None)

    view.commit_grn()
    assert len(captured_ids) == 1
    first_sub_id = captured_ids[0]
    assert first_sub_id
    # Draft & submission_id preserved after uncertain outcome
    assert view.grn_model.rowCount() == 1
    assert view.invoice_input.text() == "INV-SUB-UI-1"
    assert view._grn_submission_id == first_sub_id

    # Retry uses the exact same submission_id
    view.commit_grn()
    assert captured_ids[1] == first_sub_id
    # After success, form resets and clears submission_id so the next GRN mints a new one
    assert view.grn_model.rowCount() == 0
    assert view._grn_submission_id is None

    view.invoice_input.setText("INV-SUB-UI-2")
    view._add_grn_row(test_product, Decimal("2"), Decimal("50.00"))
    view.commit_grn()
    assert captured_ids[2] != first_sub_id


def test_duplicate_conflict_dialog_defaults_open_existing_and_supports_split(
    db_session, test_user, test_supplier, test_product, monkeypatch
):
    from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService
    from cbpos.ui.views.purchase_view import DuplicateReceiptConflictDialog

    first = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=test_supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-CONFLICT-UI",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(test_product.id, Decimal("3"), Decimal("50.00"))],
            user_id=test_user.id,
        )
    )
    matches = [m.to_dict() for m in PurchaseService.find_duplicate_invoices(test_supplier.id, "INV-CONFLICT-UI")]
    assert len(matches) == 1

    dlg = DuplicateReceiptConflictDialog(
        {
            "supplier_id": test_supplier.id,
            "reference": "INV-CONFLICT-UI",
            "match_ids": [first.id],
            "matches": matches,
        }
    )
    # Default action must be Open existing
    assert dlg.btn_open_existing.isDefault()
    # Record another delivery requires a nonblank split reason
    assert not dlg.btn_record_another.isEnabled()
    dlg.reason_input.setText("Second truck")
    assert dlg.btn_record_another.isEnabled()
    assert dlg.split_reason == "Second truck"
    assert dlg.reviewed_purchase_ids == [first.id]

    opened_ids = []
    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.GRNDetailDialog",
        lambda purchase_id, parent=None: type("FakeDlg", (), {"exec": lambda self: opened_ids.append(purchase_id)})(),
    )
    dlg.btn_open_existing.click()
    assert opened_ids == [first.id]

    # Cancel (Back to draft) keeps draft & submission_id intact on PurchaseView
    view = PurchaseView()
    view.set_user(test_user)
    view.supplier_combo.addItem(test_supplier.company_name, test_supplier.id)
    view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(test_supplier.id))
    view.invoice_input.setText("inv-conflict-ui")
    view._add_grn_row(test_product, Decimal("2"), Decimal("50.00"))

    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.DuplicateReceiptConflictDialog.exec",
        lambda self: DuplicateReceiptConflictDialog.ACTION_BACK_TO_DRAFT,
    )
    view.commit_grn()
    assert view.grn_model.rowCount() == 1
    assert view._grn_submission_id is not None
    saved_sub_id = view._grn_submission_id

    # Permission denied on Record another delivery keeps draft & submission_id
    def fake_split_exec(self):
        self.reason_input.setText("Second truck")
        self.chosen_action = DuplicateReceiptConflictDialog.ACTION_RECORD_ANOTHER
        return DuplicateReceiptConflictDialog.ACTION_RECORD_ANOTHER

    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.DuplicateReceiptConflictDialog.exec",
        fake_split_exec,
    )
    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.check_permission_with_override",
        lambda perm, parent=None: None,
    )
    view._on_grn_duplicate_conflict(
        {
            "supplier_id": test_supplier.id,
            "reference": "inv-conflict-ui",
            "match_ids": [first.id],
            "matches": matches,
        }
    )
    assert view.grn_model.rowCount() == 1
    assert view._grn_submission_id == saved_sub_id
    db_session.expire_all()
    assert db_session.query(Purchase).filter_by(supplier_id=test_supplier.id).count() == 1


def test_split_delivery_prompts_override_once_and_clears_review_context(
    db_session, test_user, test_supplier, test_product, monkeypatch
):
    from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService
    from cbpos.ui.views.purchase_view import DuplicateReceiptConflictDialog

    first = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=test_supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-SINGLE-PIN",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(test_product.id, Decimal("3"), Decimal("50.00"))],
            user_id=test_user.id,
        )
    )
    matches = [m.to_dict() for m in PurchaseService.find_duplicate_invoices(test_supplier.id, "INV-SINGLE-PIN")]

    view = PurchaseView()
    view.set_user(test_user)
    view.supplier_combo.addItem(test_supplier.company_name, test_supplier.id)
    view.supplier_combo.setCurrentIndex(view.supplier_combo.findData(test_supplier.id))
    view.invoice_input.setText("INV-SINGLE-PIN")
    view._add_grn_row(test_product, Decimal("2"), Decimal("50.00"))

    override_calls = []

    def fake_override(perm, parent=None):
        override_calls.append(perm)
        return test_user

    def fake_split_exec(self):
        self.reason_input.setText("Second truck")
        self.chosen_action = DuplicateReceiptConflictDialog.ACTION_RECORD_ANOTHER
        return DuplicateReceiptConflictDialog.ACTION_RECORD_ANOTHER

    monkeypatch.setattr("cbpos.ui.views.purchase_view.DuplicateReceiptConflictDialog.exec", fake_split_exec)
    monkeypatch.setattr("cbpos.ui.views.purchase_view.check_permission_with_override", fake_override)
    monkeypatch.setattr("cbpos.ui.views.purchase_view.QMessageBox.information", lambda *a, **k: None)

    view._on_grn_duplicate_conflict(
        {
            "supplier_id": test_supplier.id,
            "reference": "INV-SINGLE-PIN",
            "match_ids": [first.id],
            "matches": matches,
        }
    )

    # Split approval must prompt override exactly ONCE, not twice
    assert len(override_calls) == 1
    assert view._grn_review_context is None

    db_session.expire_all()
    assert db_session.query(Purchase).filter_by(supplier_id=test_supplier.id, invoice_key="inv-single-pin").count() == 2

    # Declining PO discrepancy clears any stale _grn_review_context
    view._grn_review_context = {
        "reviewed_purchase_ids": [first.id],
        "split_reason": "stale",
        "approved_by_user_id": test_user.id,
        "preauthorized": True,
    }
    view._pending_grn_commit = {"gen": 99}
    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.No,
    )
    from PyQt6.QtWidgets import QMessageBox

    view._on_grn_discrepancy_checked(
        99,
        [
            {
                "kind": "under",
                "product_name": "X",
                "outstanding": Decimal("5"),
                "received": Decimal("2"),
                "decimal_places": 0,
            }
        ],
        "",
    )
    assert view._grn_review_context is None
