"""The catalog and detail page share one content column on laptop screens."""

from datetime import datetime

import pytest
from PyQt6.QtWidgets import QLabel, QSplitter

from cbpos.core.services.price_list_service import PriceListService
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.pricelist_view import PriceListView


@pytest.mark.parametrize("theme", ["Dark", "Light"])
@pytest.mark.parametrize("language", ["en", "si", "ta"])
def test_catalog_and_detail_fit_laptop_content_widths(qapp, qtbot, db_session, theme, language):
    service = PriceListService()
    name = "Very long wholesale & retail " * 6
    key = service.create_price_list(name, datetime(2022, 1, 1), datetime(2024, 12, 31)).id
    service.create_price_list("Retail")
    service.create_price_list("Members")
    original = get_language()
    try:
        set_language(language)
        view = PriceListView()
        qtbot.addWidget(view)
        view.setStyleSheet(ThemeService.render_stylesheet(theme))
        view.show()
        assert not view.findChildren(QSplitter)
        for width, height, columns in [(510, 390, 1), (720, 460, 2), (1030, 610, 3), (1116, 658, 3), (1670, 970, 3)]:
            view.resize(width, height)
            qapp.processEvents()
            assert view.width() == width
            card = view.cards[key]
            assert card.toolTip() == name
            assert len({c.x() for c in view.cards.values()}) == columns
            assert card.width() >= 280
            labels = card.findChildren(QLabel)
            assert _t("pricelist.status_expired") in [label.text() for label in labels]
            assert all(card.rect().contains(label.geometry()) for label in labels)
            for button in [view.btn_add, *view.filters.values()]:
                assert button.width() >= button.sizeHint().width()
                assert button.parentWidget().rect().contains(button.geometry())
            card.click()
            qapp.processEvents()
            assert view.lbl_list_name.toolTip() == name
            for button in [
                view.btn_back,
                view.btn_edit,
                view.btn_delete,
                view.btn_set_item_price,
                view.btn_bulk_adjust,
                view.btn_remove_override,
            ]:
                assert button.width() >= button.sizeHint().width()
                assert button.parentWidget().rect().contains(button.geometry())
            view.btn_back.click()
    finally:
        set_language(original)
