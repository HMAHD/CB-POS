"""Regression tests for Team Q Wave 4 sales/quote hooks:
- #1123 Z05: SalesView wires AdvancedSearchDialog.product_selected_with_qty
- #1127 T04: Unified checkout context builder so F12 consumes a converted quote once
- #1127 T14: Stage proforma quote first, honor preserve_quoted_terms, Hold/Discard/Cancel
"""

from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QMessageBox, QStackedWidget, QWidget

from cbpos.core.models import Customer, PriceList, PriceListItem, Product
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_service import CustomerService
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.dialogs.advanced_search_dialog import AdvancedSearchDialog
from cbpos.ui.main_window import MainWindow
from cbpos.ui.views import sales_view as sales_view_module
from cbpos.ui.views.sales_view import SalesView

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _shutdown_print_worker():
    yield
    PrintWorker.shutdown()


@pytest.fixture
def view(qapp, db_session):
    v = SalesView()
    v.current_search_mode = "ALL"
    yield v
    if not sip.isdeleted(v):
        v.deleteLater()


def _make_product(db_session, name: str, barcode: str, price: str = "100.00", stock: str = "20.000") -> Product:
    prod = Product(
        name_en=name,
        barcode=barcode,
        price=Decimal(price),
        stock_qty=Decimal(stock),
        is_active=True,
    )
    db_session.add(prod)
    db_session.flush()
    return prod


def _make_customer(db_session, name: str, phone: str, price_list_id: int | None = None) -> Customer:
    cust = Customer(name=name, phone=phone, price_list_id=price_list_id, is_active=True)
    db_session.add(cust)
    db_session.flush()
    return cust


# ── #1123 Z05: product_selected_with_qty wired into SalesView ─────────────────


@pytest.mark.parametrize("selected_code", ["123", "1234"])
def test_issue_1123_z05_open_advanced_search_carries_parsed_qty_into_cart(view, db_session, monkeypatch, selected_code):
    p123 = _make_product(db_session, "Item 123", "123", price="50.00")
    p1234 = _make_product(db_session, "Item 1234", "1234", price="75.00")
    db_session.commit()
    target = p123 if selected_code == "123" else p1234

    captured: dict = {}

    class _FakeAdvancedSearch(AdvancedSearchDialog):
        def __init__(self, parent=None):
            super().__init__(parent)
            captured["dialog"] = self

        def perform_search(self):
            pass

        def exec(self):
            self.search_input.setText("3*123")
            self.parsed_query_qty = Decimal("3")
            self._search_gen += 1
            self._on_search_results(self._search_gen, [p123, p1234], "")
            row = 0 if target.barcode == "123" else 1
            self.table.selectRow(row)
            self.on_select()
            return True

    monkeypatch.setattr(sales_view_module, "AdvancedSearchDialog", _FakeAdvancedSearch)
    monkeypatch.setattr(
        sales_view_module,
        "QuantityDialog",
        MagicMock(side_effect=AssertionError("QuantityDialog should not prompt when multiplier qty is given")),
    )

    view.open_advanced_search()

    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].barcode == selected_code
    assert view.cart_service.items[0]["qty"] == Decimal("3")


def test_issue_1123_z05_barcode_multi_match_preserves_multiplier_and_default_is_one(view, db_session, monkeypatch):
    p123 = _make_product(db_session, "Multi 123", "123", price="50.00")
    p1234 = _make_product(db_session, "Multi 1234", "1234", price="75.00")
    db_session.commit()

    captured_queries: list[str] = []

    class _FakeMultiSearch(AdvancedSearchDialog):
        def perform_search(self):
            captured_queries.append(self.search_input.text())

        def exec(self):
            from cbpos.ui.dialogs.input_parsing import parse_search_query_and_qty

            qty, _ = parse_search_query_and_qty(self.search_input.text())
            self.parsed_query_qty = qty
            self._search_gen += 1
            self._on_search_results(self._search_gen, [p123, p1234], "")
            self.table.selectRow(1)  # code 1234
            self.on_select()
            return True

    monkeypatch.setattr(sales_view_module, "AdvancedSearchDialog", _FakeMultiSearch)
    monkeypatch.setattr(ConfigService, "get", staticmethod(lambda key, *a, **kw: False))

    # 1. Multiplier search via barcode input: 3*123 -> carries qty 3 into cart for 1234
    with monkeypatch.context() as mp:
        mp.setattr(
            sales_view_module,
            "QuantityDialog",
            MagicMock(side_effect=AssertionError("QuantityDialog should not prompt when multiplier qty is given")),
        )
        view.barcode_input.setText("3*123")
        view.process_barcode()

    assert captured_queries[-1] == "3*123"
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].barcode == "1234"
    assert view.cart_service.items[0]["qty"] == Decimal("3")

    # 2. Ordinary search (no multiplier) -> defaults to quantity 1 via QuantityDialog
    view.cart_service.clear()
    qty_dialog_opened: list[bool] = []

    class _FakeQtyDialog:
        def __init__(self, product, parent=None, initial_qty=None):
            qty_dialog_opened.append(True)
            self._initial = initial_qty

        def exec(self):
            return True

        def get_quantity(self):
            return Decimal("1") if self._initial is None else self._initial

    monkeypatch.setattr(sales_view_module, "QuantityDialog", _FakeQtyDialog)
    view.barcode_input.setText("123")
    view.process_barcode()

    assert captured_queries[-1] == "123"
    assert qty_dialog_opened == [True]
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].barcode == "1234"
    assert view.cart_service.items[0]["qty"] == Decimal("1")


# ── #1127 T04: Unified checkout context builder for payment & quick_pay ───────


def test_issue_1127_t04_quick_pay_and_payment_share_builder_and_consume_quote_once(view, db_session, monkeypatch):
    prod = _make_product(db_session, "Quote Item", "QITEM-T04", price="100.00")
    db_session.commit()

    class _FakeCashMethod:
        name = "Cash"

    monkeypatch.setattr(ConfigService, "get", staticmethod(lambda key, *a, **kw: key == "quick_pay_enabled"))
    monkeypatch.setattr(
        sales_view_module.PaymentService, "get_default_cash_method", staticmethod(lambda: _FakeCashMethod())
    )

    # 1. Both contexts carry proforma_id via the single builder
    view.cart_service.add_item(prod, Decimal("1"))
    view._pending_proforma_id = 42

    captured_ctxs = []

    def _capture_start(ctx):
        captured_ctxs.append(ctx)

    monkeypatch.setattr(view, "_start_sale_checkout_attempt", _capture_start)

    # Test quick_pay (F12)
    view.quick_pay()
    assert len(captured_ctxs) == 1
    assert captured_ctxs[0].mode == "quick_pay"
    assert captured_ctxs[0].proforma_id == 42

    # Simulate failed checkout -> _pending_proforma_id stays intact for retry
    view._finish_checkout_failure(captured_ctxs[0])
    assert view._pending_proforma_id == 42

    # Retry quick_pay -> succeeds with proforma_converted=True -> clears _pending_proforma_id
    view.quick_pay()
    assert len(captured_ctxs) == 2
    assert captured_ctxs[1].proforma_id == 42
    monkeypatch.setattr(view, "_finalize_sale", lambda sale: None)
    result = type(
        "_Res", (), {"outcome": "ok", "sale": object(), "proforma_converted": True, "tax_invoice_serial": None}
    )()
    view._on_sale_checkout_finished(result)
    assert view._pending_proforma_id is None

    # Subsequent F12 does NOT send the consumed proforma_id again
    view.quick_pay()
    assert len(captured_ctxs) == 3
    assert captured_ctxs[2].proforma_id is None

    # 2. process_payment uses the exact same builder and carries proforma_id
    view._finish_checkout_failure(captured_ctxs[2])
    view._pending_proforma_id = 77

    class _FakePayDialog:
        def __init__(self, *args, on_finish=None, **kwargs):
            self.payment_data = ([{"method": "Cash", "amount": Decimal("100.00")}], None)
            self.loyalty_points_redeemed = 0
            self.tax_invoice_details = None
            self._on_finish = on_finish

        def exec(self):
            self._on_finish(self)
            return True

    monkeypatch.setattr(sales_view_module, "PaymentDialog", _FakePayDialog)
    view.process_payment()
    assert len(captured_ctxs) == 4
    assert captured_ctxs[3].mode == "payment"
    assert captured_ctxs[3].proforma_id == 77


# ── #1127 T14: preserve_quoted_terms & stage-before-clear Hold/Discard/Cancel ─


class _MainWindowStub(QWidget):
    on_convert_proforma = MainWindow.on_convert_proforma


def _make_main_window_stub(view: SalesView) -> _MainWindowStub:
    mw = _MainWindowStub()
    mw.sales_view = view
    mw.stack = QStackedWidget(mw)
    other = QWidget(mw)
    mw.stack.addWidget(other)
    mw.stack.addWidget(view)
    mw.stack.setCurrentWidget(other)
    return mw


def test_issue_1127_t14_preserve_quoted_terms_true_applies_quoted_price_and_discount(view, db_session, monkeypatch):
    pl = PriceList(name="Wholesale", is_active=True)
    db_session.add(pl)
    db_session.flush()
    quote_cust = _make_customer(db_session, "Quoted Buyer", "0770000111", price_list_id=pl.id)
    prod = _make_product(db_session, "Tea Pack", "TEA-T14", price="150.00")
    db_session.add(PriceListItem(price_list_id=pl.id, product_id=prod.id, price=Decimal("135.00")))
    db_session.commit()

    mw = _make_main_window_stub(view)
    cart_data = {
        "proforma_id": 501,
        "document_number": "PRO-0501",
        "customer_id": quote_cust.id,
        "authorized_by_user_id": 9,
        "preserve_quoted_terms": True,
        "items": [
            {
                "product": prod,
                "quantity": Decimal("2"),
                "quoted_unit_price": Decimal("100.00"),
                "unit_price": Decimal("100.00"),
                "discount_type": "PERCENTAGE",
                "discount_value": Decimal("10.00"),
            }
        ],
    }

    mw.on_convert_proforma(cart_data)

    assert mw.stack.currentWidget() is view
    assert view._pending_proforma_id == 501
    assert view.customer is not None and view.customer.id == quote_cust.id
    assert len(view.cart_service.items) == 1
    line = view.cart_service.items[0]
    assert line["qty"] == Decimal("2")
    assert line["unit_price"] == Decimal("100.00")
    assert line["is_manual_price"] is True
    assert line["override_approved_by"] == 9
    assert line["discount_type"] == "PERCENTAGE"
    assert line["discount_value"] == Decimal("10.00")
    assert line["subtotal"] == Decimal("200.00")
    assert line["total"] == Decimal("180.00")


def test_issue_1127_t14_preserve_quoted_terms_false_uses_live_customer_prices(view, db_session):
    pl = PriceList(name="VIP", is_active=True)
    db_session.add(pl)
    db_session.flush()
    quote_cust = _make_customer(db_session, "VIP Buyer", "0770000222", price_list_id=pl.id)
    prod = _make_product(db_session, "Sugar Pack", "SUG-T14", price="150.00")
    db_session.add(PriceListItem(price_list_id=pl.id, product_id=prod.id, price=Decimal("135.00")))
    db_session.commit()

    mw = _make_main_window_stub(view)
    cart_data = {
        "proforma_id": 502,
        "document_number": "PRO-0502",
        "customer_id": quote_cust.id,
        "authorized_by_user_id": 9,
        "preserve_quoted_terms": False,
        "items": [
            {
                "product": prod,
                "quantity": Decimal("2"),
                "quoted_unit_price": Decimal("100.00"),
                "unit_price": Decimal("100.00"),
                "discount_type": "PERCENTAGE",
                "discount_value": Decimal("10.00"),
            }
        ],
    }

    mw.on_convert_proforma(cart_data)

    assert mw.stack.currentWidget() is view
    assert view._pending_proforma_id == 502
    assert view.customer is not None and view.customer.id == quote_cust.id
    line = view.cart_service.items[0]
    assert line["unit_price"] == Decimal("135.00")
    assert line["is_manual_price"] is False
    assert line["discount_type"] == "NONE"
    assert line["discount_value"] == Decimal("0.00")
    assert line["total"] == Decimal("270.00")


def test_issue_1127_t14_cancel_hold_discard_and_staging_failure_preserve_active_cart(view, db_session, monkeypatch):
    orig_cust = _make_customer(db_session, "Original Buyer", "0771111000")
    orig_prod = _make_product(db_session, "Original Item", "ORIG-T14", price="80.00")
    quote_cust = _make_customer(db_session, "Quote Buyer", "0772222000")
    quote_prod = _make_product(db_session, "Quote Item", "QUOT-T14", price="200.00")
    db_session.commit()

    def _seed_active_cart():
        view.cart_service.clear()
        view.set_customer(orig_cust)
        view.cart_service.add_item(orig_prod, Decimal("4"))
        view.cart_service.restore_line_discount(0, "FIXED", Decimal("20.00"))
        view._pending_proforma_id = 11

    def _assert_active_cart_intact():
        assert view.customer is not None and view.customer.id == orig_cust.id
        assert view._pending_proforma_id == 11
        assert len(view.cart_service.items) == 1
        line = view.cart_service.items[0]
        assert line["product"].id == orig_prod.id
        assert line["qty"] == Decimal("4")
        assert line["discount_type"] == "FIXED"
        assert line["discount_value"] == Decimal("20.00")
        assert line["total"] == Decimal("300.00")

    mw = _make_main_window_stub(view)
    other_widget = mw.stack.currentWidget()

    valid_quote = {
        "proforma_id": 503,
        "document_number": "PRO-0503",
        "customer_id": quote_cust.id,
        "authorized_by_user_id": 5,
        "preserve_quoted_terms": True,
        "items": [
            {
                "product": quote_prod,
                "quantity": Decimal("1"),
                "quoted_unit_price": Decimal("190.00"),
                "discount_type": "NONE",
                "discount_value": Decimal("0.00"),
            }
        ],
    }

    # 1. Staging failure (missing product) preserves active cart without prompting
    _seed_active_cart()
    prompt_called = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **kw: None)
    monkeypatch.setattr(QMessageBox, "exec", lambda self: prompt_called.append(True) or 0)
    bad_quote = dict(valid_quote, items=[{"product": None, "quantity": Decimal("1")}])
    mw.on_convert_proforma(bad_quote)
    assert prompt_called == []
    assert mw.stack.currentWidget() is other_widget
    _assert_active_cart_intact()

    # 2. Customer lookup failure during staging preserves active cart
    with monkeypatch.context() as mp:
        mp.setattr(CustomerService, "get_customer", lambda self, cid: (_ for _ in ()).throw(RuntimeError("db down")))
        mw.on_convert_proforma(valid_quote)
    assert prompt_called == []
    assert mw.stack.currentWidget() is other_widget
    _assert_active_cart_intact()

    # Helper to click Hold / Discard / Cancel inside QMessageBox
    def _mock_choice(choice_role: str):
        role_map = {
            "hold": QMessageBox.ButtonRole.AcceptRole,
            "discard": QMessageBox.ButtonRole.DestructiveRole,
            "cancel": QMessageBox.ButtonRole.RejectRole,
        }
        target_role = role_map[choice_role]

        def _exec(self):
            self._clicked = next(btn for btn in self.buttons() if self.buttonRole(btn) == target_role)
            return 0

        monkeypatch.setattr(QMessageBox, "exec", _exec)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: getattr(self, "_clicked", None))

    # 3. Cancel preserves active cart completely
    _seed_active_cart()
    _mock_choice("cancel")
    mw.on_convert_proforma(valid_quote)
    assert mw.stack.currentWidget() is other_widget
    _assert_active_cart_intact()

    # 4. Hold fails -> preserves active cart completely
    _seed_active_cart()
    _mock_choice("hold")
    monkeypatch.setattr(view, "hold_bill", lambda: False)
    mw.on_convert_proforma(valid_quote)
    assert mw.stack.currentWidget() is other_widget
    _assert_active_cart_intact()

    # 5. Hold succeeds -> loads quote and switches to sales_view
    _seed_active_cart()
    held_calls = []

    def _succeed_hold():
        held_calls.append(True)
        view._reset_bill_state(clear_active_order=True)
        return True

    monkeypatch.setattr(view, "hold_bill", _succeed_hold)
    _mock_choice("hold")
    mw.on_convert_proforma(valid_quote)
    assert held_calls == [True]
    assert mw.stack.currentWidget() is view
    assert view._pending_proforma_id == 503
    assert view.customer is not None and view.customer.id == quote_cust.id
    assert view.cart_service.items[0]["unit_price"] == Decimal("190.00")

    # 6. Discard replaces active cart with quote and switches to sales_view
    mw.stack.setCurrentWidget(other_widget)
    _seed_active_cart()
    _mock_choice("discard")
    mw.on_convert_proforma(valid_quote)
    assert mw.stack.currentWidget() is view
    assert view._pending_proforma_id == 503
    assert view.customer is not None and view.customer.id == quote_cust.id
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].id == quote_prod.id
    assert view.cart_service.items[0]["unit_price"] == Decimal("190.00")


def test_issue_1127_t14_duplicate_product_quote_lines_do_not_merge(view, db_session):
    prod = _make_product(db_session, "Dup Quote Item", "DUP-T14", price="200.00")
    db_session.commit()

    mw = _make_main_window_stub(view)
    cart_data = {
        "proforma_id": 601,
        "document_number": "PRO-0601",
        "customer_id": None,
        "authorized_by_user_id": 7,
        "preserve_quoted_terms": True,
        "items": [
            {
                "product": prod,
                "quantity": Decimal("2"),
                "quoted_unit_price": Decimal("180.00"),
                "discount_type": "PERCENTAGE",
                "discount_value": Decimal("10.00"),
            },
            {
                "product": prod,
                "quantity": Decimal("3"),
                "quoted_unit_price": Decimal("150.00"),
                "discount_type": "FIXED",
                "discount_value": Decimal("25.00"),
            },
        ],
    }

    mw.on_convert_proforma(cart_data)

    assert len(view.cart_service.items) == 2
    line0, line1 = view.cart_service.items
    assert line0["qty"] == Decimal("2")
    assert line0["unit_price"] == Decimal("180.00")
    assert line0["discount_type"] == "PERCENTAGE"
    assert line0["discount_value"] == Decimal("10.00")
    assert line0["total"] == Decimal("324.00")
    assert line1["qty"] == Decimal("3")
    assert line1["unit_price"] == Decimal("150.00")
    assert line1["discount_type"] == "FIXED"
    assert line1["discount_value"] == Decimal("25.00")
    assert line1["total"] == Decimal("425.00")
    assert view.cart_service.get_totals()["final_total"] == Decimal("749.00")


def test_issue_1127_t14_sqlalchemy_error_and_inflight_guard_preserve_active_cart(view, db_session, monkeypatch):
    from sqlalchemy.exc import OperationalError

    orig_prod = _make_product(db_session, "Active Keep", "KEEP-T14", price="90.00")
    quote_cust = _make_customer(db_session, "Err Buyer", "0773333000")
    quote_prod = _make_product(db_session, "Err Quote Item", "ERR-T14", price="200.00")
    db_session.commit()

    view.cart_service.add_item(orig_prod, Decimal("2"))
    view._pending_proforma_id = 19
    mw = _make_main_window_stub(view)
    other_widget = mw.stack.currentWidget()

    cart_data = {
        "proforma_id": 602,
        "document_number": "PRO-0602",
        "customer_id": quote_cust.id,
        "preserve_quoted_terms": True,
        "items": [{"product": quote_prod, "quantity": Decimal("1"), "quoted_unit_price": Decimal("190.00")}],
    }

    # 1. SQLAlchemy OperationalError during staging fails closed & preserves active cart
    shown_errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **kw: shown_errors.append(a))
    with monkeypatch.context() as mp:
        mp.setattr(
            CustomerService,
            "get_customer",
            lambda self, cid: (_ for _ in ()).throw(OperationalError("SELECT 1", {}, Exception("locked"))),
        )
        assert view.load_proforma_cart(cart_data, parent=mw) is False
    assert len(shown_errors) == 1
    assert view._pending_proforma_id == 19
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].id == orig_prod.id

    # 2. In-flight checkout guard returns False immediately without prompting or mutating cart
    view._processing = True
    assert view.load_proforma_cart(cart_data, parent=mw) is False
    assert view._pending_proforma_id == 19
    assert mw.stack.currentWidget() is other_widget
    view._processing = False

    view._active_checkout = object()
    assert view.load_proforma_cart(cart_data, parent=mw) is False
    assert view._pending_proforma_id == 19
    view._active_checkout = None


def test_issue_1127_t14_w02_deferred_autosave_and_empty_quote_discard_cleanup(view, db_session, monkeypatch):
    orig_prod = _make_product(db_session, "Draft Orig", "DRAFT-T14", price="60.00")
    quote_prod = _make_product(db_session, "Draft Quote", "DQUOTE-T14", price="80.00")
    db_session.commit()

    def _mock_role(role: QMessageBox.ButtonRole):
        def _exec(self):
            self._clicked = next(btn for btn in self.buttons() if self.buttonRole(btn) == role)
            return 0

        monkeypatch.setattr(QMessageBox, "exec", _exec)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: getattr(self, "_clicked", None))

    non_empty_quote = {
        "proforma_id": 701,
        "customer_id": None,
        "preserve_quoted_terms": True,
        "items": [{"product": quote_prod, "quantity": Decimal("1"), "quoted_unit_price": Decimal("80.00")}],
    }

    # 1. Discard preserves _deferred_autosave_id / _deferred_autosave_revision (W02)
    view.cart_service.add_item(orig_prod, Decimal("1"))
    view._deferred_autosave_id = 55
    view._deferred_autosave_revision = 3
    _mock_role(QMessageBox.ButtonRole.DestructiveRole)
    assert view.load_proforma_cart(non_empty_quote) is True
    assert view._deferred_autosave_id == 55
    assert view._deferred_autosave_revision == 3

    # 2. Hold clears _deferred_autosave_id / _deferred_autosave_revision (consumed by hold_bill)
    def _consume_hold():
        view._deferred_autosave_id = None
        view._deferred_autosave_revision = None
        view._reset_bill_state(clear_active_order=True)
        return True

    monkeypatch.setattr(view, "hold_bill", _consume_hold)
    _mock_role(QMessageBox.ButtonRole.AcceptRole)
    assert view.load_proforma_cart(non_empty_quote) is True
    assert view._deferred_autosave_id is None
    assert view._deferred_autosave_revision is None

    # 3. Discard into an empty quote with no deferred autosave dispatches background delete worker
    started_workers = []
    monkeypatch.setattr("cbpos.ui.workers.start_background_job", started_workers.append)
    empty_quote = {"proforma_id": 702, "customer_id": None, "preserve_quoted_terms": True, "items": []}
    _mock_role(QMessageBox.ButtonRole.DestructiveRole)
    assert view.load_proforma_cart(empty_quote) is True
    delete_workers = [w for w in started_workers if type(w).__name__ == "CartAutosaveDeleteWorker"]
    assert len(delete_workers) == 1


@pytest.mark.parametrize("bad_qty", [Decimal("NaN"), Decimal("Infinity"), "3"])
def test_issue_1123_z05_non_finite_or_non_decimal_qty_falls_back_to_quantity_dialog(
    view, db_session, monkeypatch, bad_qty
):
    prod = _make_product(db_session, "Guard Prod", "GRD-Z05", price="50.00")
    db_session.commit()

    opened = []

    class _FakeQty:
        def __init__(self, product, parent=None):
            opened.append(product.id)

        def exec(self):
            return True

        def get_quantity(self):
            return Decimal("1")

    monkeypatch.setattr(sales_view_module, "QuantityDialog", _FakeQty)
    view.on_advanced_search_product_selected(prod, bad_qty)

    assert opened == [prod.id]
    assert view.cart_service.items[0]["qty"] == Decimal("1")
