"""Price list browsing and editor lifecycle."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt

from cbpos.core.services.price_list_service import PriceListService
from cbpos.core.services.product_service import ProductService
from cbpos.i18n import _t
from cbpos.ui.views.pricelist_view import PriceListView

pytestmark = pytest.mark.usefixtures("db_session")


def test_catalog_filters_without_fetching_products_or_individual_prices(qtbot):
    service = PriceListService()
    with (
        patch.object(ProductService, "get_all_products") as products,
        patch.object(PriceListService, "get_items") as prices,
    ):
        view = PriceListView()
        qtbot.addWidget(view)
        view.show()
        assert view.empty_text.text() == _t("pricelist.empty_title")
        assert view.empty_action.isVisible() and view.empty_action.isEnabled()
        now = datetime.now()
        active = service.create_price_list("Special")
        service.create_price_list("Later", start_date=now + timedelta(days=1))
        service.create_price_list("Before", end_date=now - timedelta(days=1))
        service.create_price_list("Off", is_active=False)
        view.on_activated()
        for key, name in zip(
            ("active", "upcoming", "expired", "disabled"), ("Special", "Later", "Before", "Off"), strict=True
        ):
            button = view.filters[key]
            assert "(1)" in button.text()
            button.click()
            assert [card.accessibleName() for card in view.cards.values() if card.isVisible()] == [name]
        view.catalog_search.setText("speC")
        assert view.empty_action.text() == _t("pricelist.clear_filters")
        view.empty_action.click()
        assert all(card.isVisible() for card in view.cards.values())
        assert view.catalog_search.text() == ""
        view.catalog_search.setText("speC")
        assert view.cards[active.id].isVisible()
        assert sum(card.isVisible() for card in view.cards.values()) == 1
        products.assert_not_called()
        prices.assert_not_called()


def test_activation_reloads_renames_and_prices_then_closes_deleted_list(qtbot, db_session):
    from decimal import Decimal

    from cbpos.core.models import Product
    from cbpos.ui.views.pricelist_view import PRICE_ROLE

    product = Product(name_en="Tea", barcode="CAT01", price=Decimal("32.51"), cost=Decimal("10"))
    db_session.add(product)
    db_session.flush()
    service = PriceListService()
    key = service.create_price_list("July").id
    view = PriceListView()
    qtbot.addWidget(view)
    view.show()
    view.cards[key].click()
    view.search_input.setText("CAT01")
    service.update_price_list(key, name="August")
    service.set_item_price(key, product.id, Decimal("29.97"))
    view.on_activated()
    assert view.lbl_list_name.text() == "August"
    assert view.search_input.text() == "CAT01"
    assert view.table.item(0, 3).data(PRICE_ROLE) == Decimal("29.97")
    service.delete_price_list(key)
    view.on_activated()
    assert view.catalog_search.isVisible() and view.notice.isVisible()
    assert view.current_list is None
    assert view.table.rowCount() == 0
    assert not view._all_products and not view._displayed_products and not view._price_map
    with patch("cbpos.ui.views.pricelist_view.SetItemPriceDialog") as dialog:
        view.edit_selected_item_price()
        dialog.assert_not_called()


def test_enter_then_back_restores_filters_focus_and_scroll(qtbot, qapp):
    service = PriceListService()
    for i in range(16):
        key = service.create_price_list(f"Summer {i}").id
    view = PriceListView()
    qtbot.addWidget(view)
    view.resize(650, 400)
    view.show()
    view.activateWindow()
    view.catalog_search.setText("summer")
    view.filters["active"].click()
    qapp.processEvents()
    bar = view.scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    before = bar.value()
    assert before > 0
    card = view.cards[key]
    card.setFocus()
    qtbot.keyClick(card, Qt.Key.Key_Return)
    assert view.search_input.isVisible()
    view.btn_back.click()
    qapp.processEvents()
    assert view.cards[key].hasFocus()
    assert view.catalog_search.text() == "summer" and view.filters["active"].isChecked()
    assert bar.value() == before


def test_large_catalog_keeps_exact_barcode_price_read_only(qtbot, qapp):
    from decimal import Decimal
    from types import SimpleNamespace

    from cbpos.core.services.config_service import ConfigService
    from cbpos.ui.views.pricelist_view import BATCH_SIZE, PRICE_ROLE

    products = [
        SimpleNamespace(id=i, name_en="Coffee", display_name="Coffee", barcode=f"BC{i:05}", price=Decimal("19.95"))
        for i in range(10_000)
    ]
    key = PriceListService().create_price_list("Wholesale").id
    view = PriceListView()
    qtbot.addWidget(view)
    view.show()
    view.activateWindow()
    ConfigService.set("terminal_mode", "terminal")
    try:
        view.on_activated()
        with (
            patch.object(ProductService, "get_all_products", return_value=products),
            patch.object(
                PriceListService, "get_items", return_value=[SimpleNamespace(product_id=9999, price=Decimal("17.83"))]
            ),
        ):
            qtbot.keyClick(view.catalog_search, Qt.Key.Key_Return)
        assert view.current_list.id == key
        assert view.table.rowCount() == BATCH_SIZE
        view.search_input.setText("BC09999")
        assert view.table.rowCount() == 1
        assert view.table.item(0, 3).data(PRICE_ROLE) == Decimal("17.83")
        view.table.setCurrentCell(0, 1)
        view.table.setFocus()
        qapp.processEvents()
        assert not any(
            button.isEnabled()
            for button in [
                view.btn_edit,
                view.btn_delete,
                view.btn_set_item_price,
                view.btn_remove_override,
                view.btn_bulk_adjust,
            ]
        )
        with (
            patch("cbpos.ui.views.pricelist_view.SetItemPriceDialog") as dialog,
            patch("cbpos.ui.views.pricelist_view.build_menu") as menu,
        ):
            qtbot.keyClick(view.table, Qt.Key.Key_Return)
            view.table.doubleClicked.emit(view.table.currentIndex())
            view.table.customContextMenuRequested.emit(view.table.visualItemRect(view.table.item(0, 1)).center())
            dialog.assert_not_called()
            menu.assert_not_called()
    finally:
        ConfigService.set("terminal_mode", "standalone")


def test_removed_card_cannot_open_a_stale_editor(qtbot):
    service = PriceListService()
    key = service.create_price_list("Removed").id
    view = PriceListView()
    qtbot.addWidget(view)
    view.show()
    service.delete_price_list(key)
    view.cards[key].click()
    assert view.current_list is None
    assert view.catalog_search.isVisible() and view.notice.isVisible()
