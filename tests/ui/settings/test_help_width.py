"""Help text should fill its row before wrapping, including on macOS."""

from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QFormLayout

from cbpos.core.constants.hardware import PrinterType
from cbpos.ui.views.settings_pages import DocumentPage, HardwarePage, ReceiptPage, ShopInfoPage, SystemPage


@pytest.mark.parametrize(
    "page_type,attribute",
    [
        (SystemPage, "lbl_auto_update_help"),
        (ReceiptPage, "lbl_logo_hint"),
        (HardwarePage, "lbl_usb_hint"),
        (HardwarePage, "lbl_auto_cut_hint"),
        (DocumentPage, "_lbl_fmt_legend"),
        (ShopInfoPage, "lbl_restart"),
    ],
)
def test_help_uses_available_width(qtbot, db_session, page_type, attribute):
    with patch("cbpos.ui.views.settings_pages.QPrinterInfo.availablePrinterNames", return_value=[]):
        page = page_type()
    qtbot.addWidget(page)
    if attribute == "lbl_usb_hint":
        page.combo_printer_type.setCurrentIndex(page.combo_printer_type.findData(PrinterType.USB))
    label = getattr(page, attribute)
    form = next(f for f in page.findChildren(QFormLayout) if f.indexOf(label) >= 0)
    for i in range(page.tabs.count()):
        if page.tabs.widget(i).isAncestorOf(label):
            page.tabs.setCurrentIndex(i)
            break
    page.resize(1250, 720)
    page.show()
    qtbot.waitUntil(lambda: label.isVisible())
    assert label.wordWrap()
    assert label.width() >= form.contentsRect().width() - 2
    if page_type is SystemPage:
        assert label.fontMetrics().horizontalAdvance(label.text()) < label.width()
        assert label.heightForWidth(label.width()) <= label.fontMetrics().height() + 2
        page.resize(500, 600)
        qtbot.waitUntil(lambda: label.width() < 600)
        assert label.heightForWidth(label.width()) > label.fontMetrics().height()
        assert label.height() >= label.heightForWidth(label.width())
