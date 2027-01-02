"""
#535 (REC-01): after adding an item, selecting a customer or completing a
sale, the search box must have focus so the cashier stays on the keyboard
between scans. Each test first parks focus on another control (the way a
mouse click on Pay or a customer button does), then runs the path.
"""

from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from cbpos.core.models import Customer, Product
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.views import sales_view as sales_view_module
from cbpos.ui.views.sales_view import SalesView

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _shutdown_print_worker():
    yield
    PrintWorker.shutdown()


@pytest.fixture
def view(qapp, db_session, monkeypatch):
    monkeypatch.setattr(sales_view_module, "receipt_printer_configured", lambda: True)
    v = SalesView()
    v.resize(1366, 768)
    v.show()
    QTest.qWaitForWindowExposed(v)
    yield v
    v.hide()
    v.deleteLater()


def _park_focus_elsewhere(view: SalesView) -> None:
    view.action_panel.btn_pay.setFocus()
    assert view.focusWidget() is view.action_panel.btn_pay


def _search_has_focus(view: SalesView) -> bool:
    return view.focusWidget() is view.barcode_input


def _product(price: str = "100.00") -> MagicMock:
    product = MagicMock()
    product.id = 1
    product.name_en = "Focus Product"
    product.barcode = "FOCUS001"
    product.price = Decimal(price)
    product.stock_qty = Decimal("10")
    product.unit = None
    product.category_id = None
    product.is_age_restricted = False
    return product


def _fake_dialog_cls(accept: bool = True, **attrs) -> MagicMock:
    dialog = MagicMock()
    dialog.exec.return_value = 1 if accept else 0
    for name, value in attrs.items():
        setattr(dialog, name, value)
    return MagicMock(return_value=dialog)


class TestAddingAnItemReturnsFocusToSearch:
    def test_scan_that_opens_the_quantity_dialog(self, view, monkeypatch):
        monkeypatch.setattr(view.product_service, "search_products", lambda *a, **k: [_product()])
        monkeypatch.setattr(
            sales_view_module, "QuantityDialog", _fake_dialog_cls(get_quantity=MagicMock(return_value=Decimal("1")))
        )
        _park_focus_elsewhere(view)

        view.process_barcode_external("FOCUS001")

        assert len(view.cart_service.items) == 1
        assert _search_has_focus(view)

    def test_selecting_a_product_in_advanced_search(self, view, monkeypatch):
        monkeypatch.setattr(
            sales_view_module, "QuantityDialog", _fake_dialog_cls(get_quantity=MagicMock(return_value=Decimal("2")))
        )
        _park_focus_elsewhere(view)

        view.on_advanced_search_product_selected(_product())

        assert len(view.cart_service.items) == 1
        assert _search_has_focus(view)


class TestSelectingACustomerReturnsFocusToSearch:
    def test_customer_dialog(self, view, db_session, monkeypatch):
        customer = Customer(name="Dialog Customer", phone="0710000001")
        db_session.add(customer)
        db_session.flush()
        monkeypatch.setattr(sales_view_module, "CustomerSelectionDialog", _fake_dialog_cls(selected_customer=customer))
        _park_focus_elsewhere(view)

        view.select_customer()

        assert view.customer is customer
        assert _search_has_focus(view)

    def test_loyalty_card_scan(self, view, db_session):
        customer = Customer(name="Card Customer", phone="0710000002", loyalty_card_code="CARD-FOCUS-535")
        db_session.add(customer)
        db_session.commit()
        _park_focus_elsewhere(view)

        view.process_barcode_external("CARD-FOCUS-535")

        assert view.customer is not None and view.customer.id == customer.id
        assert _search_has_focus(view)

    def test_clearing_the_customer_with_the_clear_button(self, view, db_session):
        customer = Customer(name="Clear Me", phone="0710000003")
        db_session.add(customer)
        db_session.flush()
        view.set_customer(customer)
        QTest.mouseClick(view.action_panel.btn_cust_clear, Qt.MouseButton.LeftButton)

        assert view.customer is None
        assert _search_has_focus(view)


class TestCompletingASaleReturnsFocusToSearch:
    def test_payment_dialog_confirmed(self, view, monkeypatch):
        view.cart_service.add_item(_product(), qty=Decimal("1"))
        view.update_cart_display()
        monkeypatch.setattr(
            sales_view_module, "PaymentDialog", _fake_dialog_cls(payment_data=([{"method": "CASH"}], None))
        )
        monkeypatch.setattr(sales_view_module.TransactionService, "process_sale", lambda *a, **k: MagicMock())
        monkeypatch.setattr(sales_view_module.ConfigService, "get", lambda *a, **k: False)
        _park_focus_elsewhere(view)

        view.process_payment()

        assert view.cart_service.items == []
        assert _search_has_focus(view)

    def test_payment_dialog_cancelled(self, view, monkeypatch):
        view.cart_service.add_item(_product(), qty=Decimal("1"))
        view.update_cart_display()
        monkeypatch.setattr(sales_view_module, "PaymentDialog", _fake_dialog_cls(accept=False))
        _park_focus_elsewhere(view)

        view.process_payment()

        assert _search_has_focus(view)

    def test_pay_on_an_empty_cart(self, view):
        _park_focus_elsewhere(view)

        view.process_payment()

        assert _search_has_focus(view)

    def test_quick_pay_when_disabled(self, view, monkeypatch):
        monkeypatch.setattr(sales_view_module.ConfigService, "get", lambda *a, **k: False)
        monkeypatch.setattr(sales_view_module.QMessageBox, "information", lambda *a, **k: None)
        _park_focus_elsewhere(view)

        view.quick_pay()

        assert _search_has_focus(view)


class TestSwitchingOrdersReturnsFocusToSearch:
    def test_switching_to_a_held_order_tab(self, view, monkeypatch):
        monkeypatch.setattr(sales_view_module.SuspendedTransactionService, "recall_bill", lambda *a, **k: True)
        _park_focus_elsewhere(view)

        view.switch_to_order(7)

        assert _search_has_focus(view)

    def test_new_order_tab_while_the_cart_has_items(self, view, monkeypatch):
        view.cart_service.add_item(_product(), qty=Decimal("1"))
        monkeypatch.setattr(sales_view_module.SuspendedTransactionService, "hold_bill", lambda *a, **k: 1)
        _park_focus_elsewhere(view)

        view.create_new_order()

        assert view.cart_service.items == []
        assert _search_has_focus(view)


class TestNoFocusStealWhileADialogIsOpen:
    def test_selecting_from_advanced_search_leaves_the_open_dialog_alone(self, view, monkeypatch):
        """Advanced search stays open after a pick; the search box takes focus once it closes."""
        from PyQt6.QtWidgets import QApplication, QDialog, QLineEdit

        dialog = QDialog(view)
        dialog_field = QLineEdit(dialog)
        dialog.setModal(True)
        dialog.show()
        dialog_field.setFocus()
        monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: dialog))
        monkeypatch.setattr(
            sales_view_module, "QuantityDialog", _fake_dialog_cls(get_quantity=MagicMock(return_value=Decimal("1")))
        )
        _park_focus_elsewhere(view)

        view.on_advanced_search_product_selected(_product())

        assert view.focusWidget() is view.action_panel.btn_pay
        dialog.hide()
        dialog.deleteLater()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_accepts_highlighted_product_once(view, db_session, monkeypatch, key):
    for i, name in enumerate(["Tea Green Large", "Tea Green", "Tea Black"]):
        db_session.add(Product(name_en=name, barcode=f"TEA{i}", price=Decimal("125"), stock_qty=Decimal("10")))
    db_session.commit()
    monkeypatch.setattr(sales_view_module, "AdvancedSearchDialog", MagicMock())
    quantity = _fake_dialog_cls(get_quantity=MagicMock(return_value=Decimal("1")))
    monkeypatch.setattr(sales_view_module, "QuantityDialog", quantity)
    view._on_autocomplete_loaded(["Tea Black", "Tea Green", "Tea White"])
    field = view.barcode_input
    field.setFocus()
    QTest.keyClicks(field, "Tea")
    popup = field.completer().popup()
    assert popup.isVisible()
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Up)
    assert popup.currentIndex().data() == "Tea Green"
    QTest.keyClick(popup, key)
    quantity.assert_called_once()
    assert quantity.call_args.args[0].barcode == "TEA1"
    assert len(view.cart_service.items) == 1
    assert not field.text()
    assert not popup.isVisible()
    assert _search_has_focus(view)


def test_backspace_edits_highlighted_suggestion_without_submitting(view, monkeypatch):
    search = MagicMock()
    monkeypatch.setattr(view.product_service, "get_suggestion_matches", search)
    view._on_autocomplete_loaded(["Tea Black", "Tea Green"])
    field = view.barcode_input
    field.setFocus()
    QTest.keyClicks(field, "Tea")
    popup = field.completer().popup()
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Backspace)
    assert field.text() == "Tea Blac"
    search.assert_not_called()
    assert not view.cart_service.items


def test_duplicate_suggestion_names_require_disambiguation(view, db_session, monkeypatch):
    for barcode in ("APPLE1", "APPLE2"):
        db_session.add(Product(name_en="Apple", barcode=barcode, price=Decimal("25")))
    db_session.commit()
    advanced = MagicMock()
    monkeypatch.setattr(sales_view_module, "AdvancedSearchDialog", advanced)
    view.set_search_mode("NAME", "")
    view._on_autocomplete_loaded(["Apple", "Apple"])
    field = view.barcode_input
    field.setFocus()
    QTest.keyClicks(field, "App")
    popup = field.completer().popup()
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Return)
    advanced.return_value.search_input.setText.assert_called_once_with("Apple")
    advanced.return_value.exec.assert_called_once()
    assert not view.cart_service.items


def test_external_scan_supersedes_highlighted_suggestion(view, monkeypatch):
    search = MagicMock(return_value=[_product()])
    monkeypatch.setattr(view.product_service, "search_products", search)
    monkeypatch.setattr(sales_view_module, "QuantityDialog", _fake_dialog_cls(accept=False))
    view._on_autocomplete_loaded(["Tea Green"])
    field = view.barcode_input
    field.setFocus()
    QTest.keyClicks(field, "Tea")
    popup = field.completer().popup()
    QTest.keyClick(popup, Qt.Key.Key_Down)
    assert popup.currentIndex().isValid()
    view.process_barcode_external("FOCUS001")
    search.assert_called_once_with("FOCUS001", mode=view.current_search_mode)
    assert not popup.isVisible()
