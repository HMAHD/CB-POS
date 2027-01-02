"""#641: Settings -> System -> "Auto-Select on Barcode Match" was saved but
never read. In the default ALL search mode a scan is a LIKE match, so a
barcode that is also part of a longer one (4791001 vs 47910012) found two
products and opened the multi-result search -- even though one product's
barcode matched the scan exactly. With the setting on, that exact match
goes straight to the quantity dialog; off, the search list opens as before.
"""

from decimal import Decimal

import pytest

from cbpos.core.models import Product
from cbpos.core.services.config_service import ConfigService
from cbpos.i18n import _t
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.views.sales_view import SalesView

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _shutdown_print_worker():
    yield
    PrintWorker.shutdown()


@pytest.fixture
def products(db_session):
    short = Product(name_en="AutoSel Short", barcode="7410641001", price=Decimal("100"))
    longer = Product(name_en="AutoSel Longer", barcode="74106410012", price=Decimal("200"))
    db_session.add_all([short, longer])
    db_session.commit()
    return short, longer


@pytest.fixture
def opened(monkeypatch):
    """Record which dialog the scan opened, without showing either."""
    calls: dict[str, object] = {}

    class _FakeQty:
        def __init__(self, product, parent=None, **_kw):
            calls["quantity"] = product

        def exec(self):
            return False

    class _FakeSearch:
        def __init__(self, parent=None):
            calls["search"] = True
            self.search_input = type("_In", (), {"setText": lambda *_a: None})()
            self.product_selected = type("_Sig", (), {"connect": lambda *_a: None})()
            self.product_selected_with_qty = type("_Sig", (), {"connect": lambda *_a: None})()

        def perform_search(self):
            pass

        def exec(self):
            return False

    monkeypatch.setattr("cbpos.ui.views.sales_view.QuantityDialog", _FakeQty)
    monkeypatch.setattr("cbpos.ui.views.sales_view.AdvancedSearchDialog", _FakeSearch)
    return calls


def _with_setting(monkeypatch, value: bool, instant: bool = False):
    real_get = ConfigService.get
    monkeypatch.setattr(
        ConfigService,
        "get",
        staticmethod(
            lambda key: (
                value
                if key == "auto_select_barcode_match"
                else (instant if key == "instant_barcode_scan" else real_get(key))
            )
        ),
    )


@pytest.fixture
def view(qapp, db_session):
    v = SalesView()
    v.current_search_mode = "ALL"
    yield v
    v.deleteLater()


def test_exact_barcode_goes_straight_to_quantity_when_on(view, products, opened, monkeypatch):
    _with_setting(monkeypatch, True, instant=False)
    short, _ = products

    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert "search" not in opened
    assert opened["quantity"].id == short.id


def test_exact_barcode_adds_qty_1_directly_when_instant_scan_on(view, products, opened, monkeypatch):
    _with_setting(monkeypatch, True, instant=True)
    short, _ = products

    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert "search" not in opened
    assert "quantity" not in opened
    assert len(view.cart_service.items) == 1
    assert view.cart_service.items[0]["product"].id == short.id
    assert view.cart_service.items[0]["qty"] == Decimal("1")


def test_exact_barcode_still_opens_the_search_list_when_off(view, products, opened, monkeypatch):
    _with_setting(monkeypatch, False)
    short, _ = products

    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert opened.get("search") is True
    assert "quantity" not in opened


def test_partial_text_with_no_exact_barcode_opens_the_search_list(view, products, opened, monkeypatch):
    _with_setting(monkeypatch, True)

    view.barcode_input.setText("AutoSel")
    view.process_barcode()

    assert opened.get("search") is True


# --- #1110 (M03): Truthful scan feedback ---


def _ean13(body: str) -> str:
    odd = sum(int(d) for d in body[0::2])
    even = sum(int(d) for d in body[1::2])
    return body + str((10 - (odd + even * 3) % 10) % 10)


def _with_scan_settings(monkeypatch, overrides: dict):
    real_get = ConfigService.get
    monkeypatch.setattr(
        ConfigService,
        "get",
        staticmethod(lambda key: overrides[key] if key in overrides else real_get(key)),
    )


def _record_scan_events(monkeypatch, view):
    """Record cart mutations and scan_success plays in exact call order."""
    events: list[tuple] = []
    real_add = view.cart_service.add_item

    def tracked_add(*args, **kwargs):
        idx = real_add(*args, **kwargs)
        events.append(("cart_add", idx, view.cart_service.items[idx]["qty"] if idx is not None else None))
        return idx

    monkeypatch.setattr(view.cart_service, "add_item", tracked_add)
    monkeypatch.setattr(
        "cbpos.ui.views.sales_view.SoundService.play",
        lambda name: events.append(("sound", name)),
    )
    return events


def _success_count(events) -> int:
    return sum(1 for e in events if e == ("sound", "scan_success"))


def _shown_view(view):
    from PyQt6.QtTest import QTest

    view.resize(1366, 768)
    view.show()
    QTest.qWaitForWindowExposed(view)
    return view


def _seed_stale_confirmation(view, products, monkeypatch):
    """Perform one valid instant scan so a confirmation is visibly displayed."""
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": True},
    )
    short, _ = products
    view.barcode_input.setText(short.barcode)
    view.process_barcode()
    assert not view.undo_toast.isHidden()
    assert short.name_en in view.undo_toast.text()


def test_declined_age_verification_never_signals_scan_success(view, db_session, products, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    _seed_stale_confirmation(view, products, monkeypatch)
    restricted = Product(
        name_en="Age Restricted Item", barcode="AGE-1110", price=Decimal("150"), is_age_restricted=True
    )
    db_session.add(restricted)
    db_session.commit()

    events = _record_scan_events(monkeypatch, view)
    toast_during_prompt = []

    def decline_age(*_a, **_k):
        toast_during_prompt.append((view.undo_toast.isHidden(), view.undo_toast.text()))
        return QMessageBox.StandardButton.No

    monkeypatch.setattr("cbpos.ui.views.sales_view.QMessageBox.question", decline_age)
    initial_count = len(view.cart_service.items)

    view.barcode_input.setText("2*AGE-1110")
    view.process_barcode()

    assert len(view.cart_service.items) == initial_count
    assert toast_during_prompt == [(True, "")]
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()


def test_cancelled_quantity_dialog_never_signals_scan_success(view, products, opened, monkeypatch):
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": False, "enable_sounds": True},
    )
    short, _ = products
    events = _record_scan_events(monkeypatch, view)

    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert "quantity" in opened
    assert view.cart_service.items == []
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()


def test_ambiguous_match_picker_cancelled_never_signals_scan_success(view, products, opened, monkeypatch):
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": False, "instant_barcode_scan": False, "enable_sounds": True},
    )
    short, _ = products
    events = _record_scan_events(monkeypatch, view)

    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert opened.get("search") is True
    assert view.cart_service.items == []
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()


def test_cancelled_serial_capture_never_signals_scan_success(view, db_session, monkeypatch):
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": True},
    )
    serial_prod = Product(name_en="Phone X", barcode="SER-1110", price=Decimal("50000"), serial_mode="REQUIRED")
    db_session.add(serial_prod)
    db_session.commit()

    class _FakeSerialDlg:
        def __init__(self, **_kw):
            pass

        def exec(self):
            return False

    monkeypatch.setattr("cbpos.ui.dialogs.serial_entry_dialog.SerialEntryDialog", _FakeSerialDlg)
    events = _record_scan_events(monkeypatch, view)

    view.barcode_input.setText(serial_prod.barcode)
    view.process_barcode()

    assert view.cart_service.items == []
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()


def test_cancelled_batch_picker_never_signals_scan_success(view, db_session, monkeypatch):
    from datetime import date, timedelta

    from cbpos.core.models import ProductBatch

    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": True},
    )
    batched = Product(name_en="Lot Item", barcode="LOT-1110", price=Decimal("100"), tracks_batches=True)
    db_session.add(batched)
    db_session.flush()
    db_session.add_all(
        [
            ProductBatch(
                product_id=batched.id,
                batch_no="B1",
                mrp=Decimal("100"),
                qty_on_hand=Decimal("5"),
                expiry_date=date.today() + timedelta(days=30),
            ),
            ProductBatch(
                product_id=batched.id,
                batch_no="B2",
                mrp=Decimal("120"),
                qty_on_hand=Decimal("5"),
                expiry_date=date.today() + timedelta(days=60),
            ),
        ]
    )
    db_session.commit()

    class _FakeBatchDlg:
        def __init__(self, *_a, **_kw):
            pass

        def exec(self):
            return False

    monkeypatch.setattr("cbpos.ui.dialogs.batch_picker.BatchPickerModal", _FakeBatchDlg)
    events = _record_scan_events(monkeypatch, view)

    view.barcode_input.setText(batched.barcode)
    view.process_barcode()

    assert view.cart_service.items == []
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()


def test_invalid_cart_addition_value_error_retains_error_and_no_success(view, products, monkeypatch):
    _seed_stale_confirmation(view, products, monkeypatch)
    _, longer = products
    warnings = []
    monkeypatch.setattr(
        "cbpos.ui.views.sales_view.QMessageBox.warning",
        lambda *_a, **_k: warnings.append(_a[2]),
    )
    sounds = []
    monkeypatch.setattr("cbpos.ui.views.sales_view.SoundService.play", lambda name: sounds.append(name))

    def fail_add(*_a, **_k):
        raise ValueError("Invalid quantity")

    monkeypatch.setattr(view.cart_service, "add_item", fail_add)

    view.barcode_input.setText(longer.barcode)
    view.process_barcode()

    assert len(warnings) == 1
    assert "scan_success" not in sounds
    assert view.undo_toast.isHidden()


def test_cart_addition_returning_none_retains_error_and_no_success(view, products, monkeypatch):
    _seed_stale_confirmation(view, products, monkeypatch)
    _, longer = products
    warnings = []
    monkeypatch.setattr(
        "cbpos.ui.views.sales_view.QMessageBox.warning",
        lambda *_a, **_k: warnings.append(_a[2]),
    )
    sounds = []
    monkeypatch.setattr("cbpos.ui.views.sales_view.SoundService.play", lambda name: sounds.append(name))
    monkeypatch.setattr(view.cart_service, "add_item", lambda *_a, **_k: None)

    view.barcode_input.setText(longer.barcode)
    view.process_barcode()

    assert len(warnings) == 1
    assert "scan_success" not in sounds
    assert view.undo_toast.isHidden()


def test_exact_match_and_qty_prefix_emit_success_after_mutation_even_when_muted(view, products, monkeypatch):
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": False},
    )
    short, _ = products
    events = _record_scan_events(monkeypatch, view)

    # First scan adds to row index 0 (tests index 0 is never treated as falsy!)
    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert events == [("cart_add", 0, Decimal("1")), ("sound", "scan_success")]
    assert not view.undo_toast.isHidden()
    assert view.undo_toast.text() == _t("sales.scan_added", product=short.name_en, added="1", qty="1")

    # Quantity-prefixed scan merges into row index 0
    events.clear()
    view.barcode_input.setText(f"3*{short.barcode}")
    view.process_barcode()

    assert events == [("cart_add", 0, Decimal("4")), ("sound", "scan_success")]
    assert view.undo_toast.text() == _t("sales.scan_added", product=short.name_en, added="3", qty="4")


def test_two_rapid_scans_of_first_row_show_accurate_merged_qty(view, products, monkeypatch):
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": True},
    )
    short, longer = products
    events = _record_scan_events(monkeypatch, view)

    # Put short at index 0, longer at index 1
    view.barcode_input.setText(short.barcode)
    view.process_barcode()
    view.barcode_input.setText(longer.barcode)
    view.process_barcode()
    events.clear()

    # Two rapid scans of short (index 0, NOT last row!)
    view.barcode_input.setText(short.barcode)
    view.process_barcode()
    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert events == [
        ("cart_add", 0, Decimal("2")),
        ("sound", "scan_success"),
        ("cart_add", 0, Decimal("3")),
        ("sound", "scan_success"),
    ]
    assert not view.undo_toast.isHidden()
    assert view.undo_toast.text() == _t("sales.scan_added", product=short.name_en, added="1", qty="3")
    assert longer.name_en not in view.undo_toast.text()


def test_scale_barcode_emits_success_only_after_cart_add_and_not_on_decline(view, db_session, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    _with_scan_settings(
        monkeypatch,
        {"scale_barcode_prefix": "21", "scale_decimal_places": 3, "enable_sounds": True},
    )
    rice = Product(
        name_en="Scale Rice 1110",
        barcode="SCALE-1110",
        price=Decimal("240"),
        is_weighted=True,
        is_age_restricted=True,
    )
    db_session.add(rice)
    db_session.commit()
    code = _ean13(f"21{rice.id:05d}01250")

    events = _record_scan_events(monkeypatch, view)

    # Declined age check on scale label -> 0 adds, 0 scan_success
    monkeypatch.setattr(
        "cbpos.ui.views.sales_view.QMessageBox.question",
        lambda *_a, **_k: QMessageBox.StandardButton.No,
    )
    view.barcode_input.setText(code)
    view.process_barcode()
    assert view.cart_service.items == []
    assert _success_count(events) == 0

    # Accepted age check -> add happens BEFORE scan_success, confirmation shows weight
    monkeypatch.setattr(
        "cbpos.ui.views.sales_view.QMessageBox.question",
        lambda *_a, **_k: QMessageBox.StandardButton.Yes,
    )
    view.barcode_input.setText(code)
    view.process_barcode()
    assert events == [("cart_add", 0, Decimal("1.250")), ("sound", "scan_success")]
    assert not view.undo_toast.isHidden()
    assert view.undo_toast.text() == _t("sales.scan_added", product=rice.name_en, added="1.25", qty="1.25")


def test_scanner_focus_preserved_after_confirmation_and_cancellation(view, products, opened, monkeypatch):
    _shown_view(view)
    short, _ = products
    try:
        # 1. After confirmation
        _with_scan_settings(
            monkeypatch,
            {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": True},
        )
        view.action_panel.btn_pay.setFocus()
        view.barcode_input.setText(short.barcode)
        view.process_barcode()
        assert view.focusWidget() is view.barcode_input
        assert not view.undo_toast.isHidden()

        # 2. After cancellation (next attempt clears stale confirmation first)
        _with_scan_settings(
            monkeypatch,
            {"auto_select_barcode_match": True, "instant_barcode_scan": False, "enable_sounds": True},
        )
        view.action_panel.btn_pay.setFocus()
        view.barcode_input.setText(short.barcode)
        view.process_barcode()
        assert view.focusWidget() is view.barcode_input
        assert view.undo_toast.isHidden()
    finally:
        view.hide()


def test_next_scan_attempt_clears_stale_confirmation_before_prompting(view, products, monkeypatch):
    _seed_stale_confirmation(view, products, monkeypatch)
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": False, "enable_sounds": True},
    )
    short, _ = products
    toast_state_at_dialog = []

    class _SpyQty:
        def __init__(self, product, parent=None, **_kw):
            toast_state_at_dialog.append((view.undo_toast.isHidden(), view.undo_toast.text()))

        def exec(self):
            return False

    monkeypatch.setattr("cbpos.ui.views.sales_view.QuantityDialog", _SpyQty)

    view.barcode_input.setText(short.barcode)
    view.process_barcode()

    assert toast_state_at_dialog == [(True, "")]
    assert view.undo_toast.isHidden()


def test_scan_confirmation_does_not_discard_pending_undo(view, products, monkeypatch):
    _with_scan_settings(
        monkeypatch,
        {"auto_select_barcode_match": True, "instant_barcode_scan": True, "enable_sounds": True},
    )
    short, longer = products
    # Put short in cart, remove via _undo_data directly (simulating pending undo toast)
    removed_line = {
        "line_id": "undo-1",
        "product": short,
        "qty": Decimal("1"),
        "unit_price": short.price,
        "original_price": short.price,
        "applied_rule": None,
        "discount_type": "NONE",
        "discount_value": Decimal("0.00"),
        "is_manual_price": False,
        "total": short.price,
        "subtotal": short.price,
        "tax_exempt": False,
        "vat_exempt": False,
        "sscl_exempt": False,
        "note": None,
        "override_approved_by": None,
        "serials": [None],
    }
    view._undo_data = {"items": [removed_line], "index": 0}
    view.undo_toast.setText("Removed: AutoSel Short — Ctrl+Z to undo")
    view.undo_toast.setVisible(True)

    # Scan another item -> confirmation replaces toast text, _undo_data stays intact
    view.barcode_input.setText(longer.barcode)
    view.process_barcode()
    assert longer.name_en in view.undo_toast.text()
    assert view._undo_data is not None

    # Undo timeout expires _undo_data without hiding active scan confirmation
    view._on_undo_timeout()
    assert view._undo_data is None
    assert not view.undo_toast.isHidden()
    assert longer.name_en in view.undo_toast.text()


def test_open_advanced_search_clears_stale_confirmation_on_cancel(view, products, opened, monkeypatch):
    _seed_stale_confirmation(view, products, monkeypatch)

    view.open_advanced_search()

    assert opened.get("search") is True
    assert view.undo_toast.isHidden()
    assert view.undo_toast.text() == ""


def test_advanced_search_selected_cancelled_qty_or_age_never_signals_scan_success(
    view, db_session, products, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    _seed_stale_confirmation(view, products, monkeypatch)
    restricted = Product(name_en="Adv Restricted", barcode="ADV-AGE-1110", price=Decimal("90"), is_age_restricted=True)
    db_session.add(restricted)
    db_session.commit()
    initial_count = len(view.cart_service.items)
    events = _record_scan_events(monkeypatch, view)

    # 1. Quantity dialog cancelled
    class _CancelQty:
        def __init__(self, *_a, **_kw):
            pass

        def exec(self):
            return False

    monkeypatch.setattr("cbpos.ui.views.sales_view.QuantityDialog", _CancelQty)
    view.on_advanced_search_product_selected(restricted)
    assert len(view.cart_service.items) == initial_count
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()

    # 2. Quantity accepted, age verification declined
    class _AcceptQty:
        def __init__(self, *_a, **_kw):
            pass

        def exec(self):
            return True

        def get_quantity(self):
            return Decimal("2")

    monkeypatch.setattr("cbpos.ui.views.sales_view.QuantityDialog", _AcceptQty)
    monkeypatch.setattr(
        "cbpos.ui.views.sales_view.QMessageBox.question",
        lambda *_a, **_k: QMessageBox.StandardButton.No,
    )
    view.on_advanced_search_product_selected(restricted)
    assert len(view.cart_service.items) == initial_count
    assert _success_count(events) == 0
    assert view.undo_toast.isHidden()
