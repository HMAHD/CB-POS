"""Regression tests for #1055: Inventory toolbar width, ReceiptPreview height, and common.actions."""

import re

import pytest

from cbpos.i18n import get_language, set_language
from cbpos.ui.views.inventory_view import InventoryView
from cbpos.ui.views.warranty_policies_view import WarrantyPoliciesView
from cbpos.ui.widgets.receipt_preview_widget import ReceiptPreviewWidget

pytestmark = pytest.mark.usefixtures("qapp", "db_session")


@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_issue_1055_inventory_search_stays_wide_in_all_languages_at_1366x768(qapp, lang):
    orig = get_language()
    view = InventoryView()
    try:
        set_language(lang)
        view.retranslate_ui()
        view.resize(1120, 700)
        view.show()
        qapp.processEvents()

        assert view.search_input.width() >= 260
        for btn in (view.add_btn, view.adjust_btn, view.import_btn, view.cat_btn, view.unit_btn, view.label_btn):
            assert btn.isVisible()
            assert btn.width() > 0
            assert btn.geometry().right() <= view.width()
    finally:
        set_language(orig)
        view.hide()
        view.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("paper_width", ["80mm", "58mm"])
@pytest.mark.parametrize("preset", ["clear", "compact"])
def test_issue_1055_receipt_preview_reserves_full_height_for_raster_si_ta_rows(qapp, paper_width, preset):
    cmds = [{"type": "text", "val": f"පේළිය {i} - සිංහල"} for i in range(5)] + [
        {"type": "text", "val": f"வரி {i} - தமிழ்"} for i in range(5)
    ]
    widget = ReceiptPreviewWidget()
    try:
        widget.set_paper_width(paper_width)
        widget.set_font_preset(preset)
        widget.set_commands(cmds)
        qapp.processEvents()

        html = widget._browser.toHtml()
        assert "line-height:0" not in html.replace(" ", "")

        img_dims = [
            (int(w), int(h))
            for w, h in re.findall(r"<img\b[^>]*width=['\"]?(\d+)['\"]?[^>]*height=['\"]?(\d+)['\"]?", html)
        ]
        assert len(img_dims) == 10
        max_content_px = ReceiptPreviewWidget._PAPER_PX[paper_width] - 20
        assert all(1 <= w <= max_content_px and h > 0 for w, h in img_dims)
        assert widget._browser.height() >= int(widget._browser.document().size().height()) + 8
    finally:
        widget.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize(
    ("lang", "expected"),
    [("en", "Actions"), ("si", "ක්‍රියා"), ("ta", "செயல்கள்")],
)
def test_issue_1055_warranty_policies_actions_header_is_translated(qapp, lang, expected):
    orig = get_language()
    view = WarrantyPoliciesView()
    try:
        set_language(lang)
        view.retranslate_ui()
        header = view.table.horizontalHeaderItem(6)
        assert header is not None
        assert header.text() == expected
    finally:
        set_language(orig)
        view.deleteLater()
        qapp.processEvents()
