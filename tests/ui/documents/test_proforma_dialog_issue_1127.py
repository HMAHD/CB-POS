"""Regression tests for AU13 (#1127) ProformaDialog behavior.

Covers: C01, C02, C03, C04, C05, C07, C08, OPT-45, OPT-46.
"""

from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QModelIndex, Qt
from sqlalchemy import event

from cbpos.core.database import Database
from cbpos.core.models import Customer, CustomerContact, Product, Unit
from cbpos.ui.dialogs import proforma_dialog
from cbpos.ui.dialogs.proforma_dialog import ProformaDialog

pytestmark = pytest.mark.usefixtures("qapp")

_SEQ = 0


def _seq() -> int:
    global _SEQ
    _SEQ += 1
    return _SEQ


def _unit(db_session, name: str, abbr: str, decimals: int) -> Unit:
    existing = db_session.query(Unit).filter_by(name=name).first()
    if existing:
        return existing
    u = Unit(name=name, abbreviation=abbr, decimal_places=decimals, is_active=True)
    db_session.add(u)
    db_session.commit()
    return u


def _prod(
    db_session,
    *,
    barcode: str | None = None,
    name_en: str = "Item",
    name_si: str | None = None,
    name_ta: str | None = None,
    price: str = "100.00",
    unit: Unit | None = None,
    is_weighted: bool = False,
) -> Product:
    s = _seq()
    p = Product(
        barcode=barcode or f"PD-{s}",
        name_en=name_en,
        name_si=name_si,
        name_ta=name_ta,
        price=Decimal(price),
        cost=Decimal("50.00"),
        stock_qty=Decimal("100.000"),
        unit_id=unit.id if unit else None,
        is_weighted=is_weighted,
        is_active=True,
    )
    db_session.add(p)
    db_session.commit()
    return p


# --- C01: customer selection invalidation & disambiguation ---


def test_issue_1127_c01_free_typing_and_clearing_invalidate_customer_id(db_session, monkeypatch):
    c_a = Customer(name="Alpha Traders", phone=f"071{_seq():07d}", is_active=True)
    db_session.add(c_a)
    db_session.commit()

    dialog = ProformaDialog()
    idx = dialog.customer_combo.findText(c_a.name)
    dialog.customer_combo.setCurrentIndex(idx)
    assert dialog.selected_customer_id == c_a.id

    # Free typing invalidates previously selected ID
    dialog.customer_combo.lineEdit().setText("Al")
    dialog.customer_combo.lineEdit().textEdited.emit("Al")
    assert dialog.selected_customer_id is None

    # Tabbing out on unknown name keeps ID None
    dialog.customer_combo.lineEdit().setText("No Such Customer")
    dialog.customer_combo.lineEdit().editingFinished.emit()
    assert dialog.selected_customer_id is None

    # Unambiguous exact name + tab out resolves ID
    dialog.customer_combo.lineEdit().setText("Alpha Traders")
    dialog.customer_combo.lineEdit().textEdited.emit("Alpha Traders")
    dialog.customer_combo.lineEdit().editingFinished.emit()
    assert dialog.selected_customer_id == c_a.id

    # Clearing invalidates ID
    dialog.customer_combo.lineEdit().setText("")
    dialog.customer_combo.lineEdit().textEdited.emit("")
    dialog.customer_combo.lineEdit().editingFinished.emit()
    assert dialog.selected_customer_id is None


def test_issue_1127_c01_identical_customer_names_require_explicit_selection(db_session):
    c1 = Customer(name="Same Name Shop", phone=f"072{_seq():07d}", is_active=True)
    c2 = Customer(name="Same Name Shop", phone=f"073{_seq():07d}", is_active=True)
    db_session.add_all([c1, c2])
    db_session.commit()

    dialog = ProformaDialog()
    dialog.customer_combo.lineEdit().setText("Same Name Shop")
    dialog.customer_combo.lineEdit().textEdited.emit("Same Name Shop")
    dialog.customer_combo.lineEdit().editingFinished.emit()
    assert dialog.selected_customer_id is None

    # Explicit index selection preserves distinct IDs
    indices = [i for i in range(dialog.customer_combo.count()) if dialog.customer_combo.itemText(i) == "Same Name Shop"]
    assert len(indices) == 2
    dialog.customer_combo.setCurrentIndex(indices[0])
    first_id = dialog.selected_customer_id
    dialog.customer_combo.setCurrentIndex(indices[1])
    second_id = dialog.selected_customer_id
    assert {first_id, second_id} == {c1.id, c2.id}


def test_issue_1127_c01_typing_then_picking_duplicate_from_completer_and_view(db_session):
    c1 = Customer(name="Dup Picker Co", phone=f"075{_seq():07d}", is_active=True)
    c2 = Customer(name="Dup Picker Co", phone=f"076{_seq():07d}", is_active=True)
    db_session.add_all([c1, c2])
    db_session.commit()

    dialog = ProformaDialog()
    # Calling load_customers again stays idempotent (no duplicate rows or signals)
    count_before = dialog.customer_combo.count()
    dialog.load_customers()
    assert dialog.customer_combo.count() == count_before

    indices = [i for i in range(dialog.customer_combo.count()) if dialog.customer_combo.itemText(i) == "Dup Picker Co"]
    assert len(indices) == 2
    expected_second_id = dialog.customer_combo.itemData(indices[1])

    # Type to filter, then pick 2nd duplicate from QCompleter popup
    dialog.customer_combo.lineEdit().setText("Dup")
    dialog.customer_combo.lineEdit().textEdited.emit("Dup")
    completer = dialog.customer_combo.completer()
    completer.setCompletionPrefix("Dup")
    proxy_model = completer.completionModel()
    second_proxy_idx = proxy_model.index(1, 0)
    completer.activated[QModelIndex].emit(second_proxy_idx)
    assert dialog.selected_customer_id == expected_second_id

    # Tabbing out right after explicit completer pick preserves selected ID
    dialog.customer_combo.lineEdit().editingFinished.emit()
    assert dialog.selected_customer_id == expected_second_id

    # Type to filter, then pick 1st duplicate via dropdown view click
    expected_first_id = dialog.customer_combo.itemData(indices[0])
    dialog.customer_combo.lineEdit().setText("Dup")
    dialog.customer_combo.lineEdit().textEdited.emit("Dup")
    view_idx = dialog.customer_combo.model().index(indices[0], 0)
    dialog.customer_combo.view().pressed.emit(view_idx)
    assert dialog.selected_customer_id == expected_first_id


# --- C02: lock derived cells & parity between keyboard edit and context menu ---


def test_issue_1127_c02_derived_cells_locked_and_keyboard_matches_context_menu(db_session, monkeypatch):
    kg = _unit(db_session, "UI_KG", "kg", 3)
    prod = _prod(db_session, name_en="Rice", price="100.00", unit=kg, is_weighted=True)

    dialog = ProformaDialog()
    dialog.product_search.setText(prod.barcode)
    dialog.add_product()

    # Only col 1 (Qty) is editable; 0, 2, 3, 4, 5 are locked
    for col in (0, 2, 3, 4, 5):
        item = dialog.items_table.item(0, col)
        assert not (item.flags() & Qt.ItemFlag.ItemIsEditable), f"Column {col} should be locked"
    assert dialog.items_table.item(0, 1).flags() & Qt.ItemFlag.ItemIsEditable

    # Keyboard edit commits and recalculates total
    dialog.items_table.item(0, 1).setText("2.500")
    kb_item = dict(dialog.items[0])
    assert kb_item["quantity"] == Decimal("2.500")
    assert kb_item["line_total"] == Decimal("250.00")

    # Reset and apply same change via context menu dialog
    dialog.items_table.item(0, 1).setText("1.000")
    with patch("PyQt6.QtWidgets.QInputDialog.getDouble", return_value=(2.5, True)):
        dialog.edit_item_qty(0)
    menu_item = dict(dialog.items[0])

    assert menu_item == kb_item


# --- C03: barcode index priority across both sort orders ---


@pytest.mark.parametrize("code_first", [True, False])
def test_issue_1127_c03_exact_barcode_beats_translated_name_both_orders(db_session, code_first):
    if code_first:
        p_code = _prod(db_session, barcode="12345", name_en="Alpha Code Product", price="200.00")
        _p_name = _prod(db_session, barcode="99999", name_en="Zebra Other", name_si="12345", price="50.00")
    else:
        _p_name = _prod(db_session, barcode="99999", name_en="Alpha Other", name_si="12345", price="50.00")
        p_code = _prod(db_session, barcode="12345", name_en="Zebra Code Product", price="200.00")

    dialog = ProformaDialog()
    dialog.product_search.setText("12345")
    dialog.add_product()

    assert len(dialog.items) == 1
    assert dialog.items[0]["product_id"] == p_code.id
    assert dialog.items[0]["unit_price"] == Decimal("200.00")


# --- C04: ambiguous names require explicit choice with barcode and price ---


def test_issue_1127_c04_ambiguous_name_prompts_with_barcode_and_price(db_session):
    p1 = _prod(db_session, barcode="SG-001", name_en="White Sugar", price="220.00")
    p2 = _prod(db_session, barcode="SG-002", name_en="White Sugar", price="250.00")

    dialog = ProformaDialog()
    captured_choices: list[str] = []

    def _pick_second(parent, title, label, items, current, editable):
        captured_choices.extend(items)
        return items[1], True

    with patch("PyQt6.QtWidgets.QInputDialog.getItem", side_effect=_pick_second):
        dialog.product_search.setText("White Sugar")
        dialog.add_product()

    assert len(captured_choices) == 2
    assert "SG-001" in captured_choices[0] and "220.00" in captured_choices[0]
    assert "SG-002" in captured_choices[1] and "250.00" in captured_choices[1]
    assert len(dialog.items) == 1
    assert dialog.items[0]["product_id"] == p2.id

    # Picking first explicitly adds p1
    with patch(
        "PyQt6.QtWidgets.QInputDialog.getItem",
        side_effect=lambda *a: (a[3][0], True),
    ):
        dialog.product_search.setText("White Sugar")
        dialog.add_product()
    assert {it["product_id"] for it in dialog.items} == {p1.id, p2.id}


# --- C05: validity submission validation ---


@pytest.mark.parametrize("raw_val", ["", "0", "366", "999"])
def test_issue_1127_c05_dialog_blocks_invalid_validity_submission(db_session, monkeypatch, raw_val):
    prod = _prod(db_session, name_en="Soap", price="50.00")
    dialog = ProformaDialog()
    dialog.product_search.setText(prod.barcode)
    dialog.add_product()
    dialog.validity_spin.setText(raw_val)

    warnings = []
    monkeypatch.setattr(proforma_dialog.QMessageBox, "warning", lambda *a, **k: warnings.append(a))
    monkeypatch.setattr(proforma_dialog.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(proforma_dialog.QMessageBox, "critical", lambda *a, **k: None)
    with patch.object(proforma_dialog.ProformaService, "create_proforma") as mock_create:
        dialog.create_proforma()

    assert warnings
    mock_create.assert_not_called()


# --- C07 & C08: precision and rounding in dialog ---


def test_issue_1127_c08_piece_vs_weight_precision_and_rounding(db_session, monkeypatch):
    pcs = _unit(db_session, "UI_PCS", "pcs", 0)
    kg = _unit(db_session, "UI_KG2", "kg", 3)
    piece_prod = _prod(db_session, name_en="Bottle", price="100.01", unit=pcs, is_weighted=False)
    weight_prod = _prod(db_session, name_en="Sugar", price="100.01", unit=kg, is_weighted=True)

    dialog = ProformaDialog()
    dialog.product_search.setText(piece_prod.barcode)
    dialog.add_product()
    dialog.product_search.setText(weight_prod.barcode)
    dialog.add_product()

    assert dialog.items_table.item(0, 1).text() == "1"
    assert dialog.items_table.item(1, 1).text() == "1.000"

    # Reject fractional edit for whole-piece product
    warnings = []
    monkeypatch.setattr(proforma_dialog.QMessageBox, "warning", lambda *a, **k: warnings.append(a))
    dialog.items_table.item(0, 1).setText("1.5")
    assert dialog.items[0]["quantity"] == Decimal("1")
    assert dialog.items_table.item(0, 1).text() == "1"
    assert warnings

    # Accept 0.333 for weighted product -> ROUND_HALF_UP(0.333 * 100.01) = 33.30
    dialog.items_table.item(1, 1).setText("0.333")
    assert dialog.items[1]["quantity"] == Decimal("0.333")
    assert dialog.items[1]["line_total"] == Decimal("33.30")

    # Reject inline qty above 99999 matching edit_item_qty dialog cap
    warnings.clear()
    dialog.items_table.item(1, 1).setText("100000")
    assert dialog.items[1]["quantity"] == Decimal("0.333")
    assert dialog.items_table.item(1, 1).text() == "0.333"
    assert warnings


# --- OPT-45: incremental row append/update/remove ---


def test_issue_1127_opt_45_incremental_row_updates_preserve_existing_items(db_session):
    p1 = _prod(db_session, name_en="One", price="10.00")
    p2 = _prod(db_session, name_en="Two", price="20.00")
    p3 = _prod(db_session, name_en="Three", price="30.00")

    dialog = ProformaDialog()
    dialog.product_search.setText(p1.barcode)
    dialog.add_product()
    row0_name_item = dialog.items_table.item(0, 0)

    # Append second row -> row 0 item identity preserved
    dialog.product_search.setText(p2.barcode)
    dialog.add_product()
    assert dialog.items_table.item(0, 0) is row0_name_item
    assert dialog.items_table.rowCount() == 2

    # Increment p1 -> row 0 item identity preserved
    row1_name_item = dialog.items_table.item(1, 0)
    dialog.product_search.setText(p1.barcode)
    dialog.add_product()
    assert dialog.items_table.item(0, 0) is row0_name_item
    assert dialog.items_table.item(1, 0) is row1_name_item
    assert "40.00" in dialog.total_label.text()

    # Append third row, remove middle row -> total accurate
    dialog.product_search.setText(p3.barcode)
    dialog.add_product()
    assert "70.00" in dialog.total_label.text()
    dialog._remove_item_row(1)
    assert dialog.items_table.rowCount() == 2
    assert "50.00" in dialog.total_label.text()


# --- OPT-46: ProformaDialog loads customers without contacts ---


def test_issue_1127_opt_46_dialog_load_customers_zero_contact_queries(db_session):
    c = Customer(name="NoContact Load", phone=f"074{_seq():07d}", is_active=True)
    db_session.add(c)
    db_session.flush()
    db_session.add(CustomerContact(customer_id=c.id, name="Ignored Contact", phone="0110000002"))
    db_session.commit()

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    engine = Database().engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        dialog = ProformaDialog()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert not any("customer_contacts" in s for s in statements), f"Unexpected contact query: {statements}"
    assert dialog.customer_combo.findText("NoContact Load") >= 0
