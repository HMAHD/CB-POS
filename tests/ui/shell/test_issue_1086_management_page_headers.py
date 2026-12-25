"""Regression tests for #1086 (D58): PageHeader & DetailHeader rollout across ManagementView."""

from __future__ import annotations

import gc
import weakref
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from cbpos.core.models import Customer
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t, set_language
from cbpos.ui.components.detail_header import DetailHeader
from cbpos.ui.views.credit_book_view import CreditBookView
from cbpos.ui.views.dashboard_view import DashboardView
from cbpos.ui.views.document_view import DocumentBrowserView
from cbpos.ui.views.inventory_view import InventoryView
from cbpos.ui.views.management_view import ManagementView
from cbpos.ui.views.pricelist_view import PriceListView
from cbpos.ui.views.promotion_view import PromotionView
from cbpos.ui.views.purchase_view import PurchaseView
from cbpos.ui.views.reorder_view import ReorderView
from cbpos.ui.views.reports.report_viewer import ReportViewer
from cbpos.ui.views.stock_control_view import StockAdjustmentsTab
from cbpos.ui.views.stock_take_view import StockTakeView
from cbpos.ui.views.user_view import UserView
from cbpos.ui.views.warranty_claims_board_view import WarrantyClaimsBoardView
from cbpos.ui.views.warranty_policies_view import WarrantyPoliciesView
from cbpos.ui.widgets.page_header import PageHeader

pytestmark = pytest.mark.usefixtures("qapp")


def _assert_header_translated(header: PageHeader, label: str) -> None:
    title = header._title_label.text().strip()
    subtitle = header._subtitle_label.text().strip()
    assert title, f"{label}: title is empty"
    assert subtitle, f"{label}: subtitle is empty"
    assert "." not in title or " " in title, f"{label}: raw i18n title key {title!r}"
    assert "." not in subtitle or " " in subtitle, f"{label}: raw i18n subtitle key {subtitle!r}"


def test_issue_1086_page_header_align_top_and_bottom_margin():
    header = PageHeader(icon_name="fa5s.boxes", title="Inventory", subtitle="Line 1\nLine 2")
    try:
        assert bool(header._icon_label.alignment() & Qt.AlignmentFlag.AlignTop)
        margins = header.layout().contentsMargins()
        assert margins.bottom() == 8
    finally:
        header.deleteLater()


def test_issue_1086_shared_headers_do_not_create_gc_cycle():
    gc.collect()
    gc.disable()
    try:
        for cls in (PageHeader, DetailHeader):
            widget = cls()
            ref = weakref.ref(widget)
            widget.deleteLater()
            del widget
            QApplication.processEvents()
            assert ref() is None, f"{cls.__name__} retained a GC reference cycle via theme callback"
    finally:
        gc.enable()


@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_issue_1086_standard_management_surfaces_mount_page_header_and_retranslate(db_session, lang):
    set_language(lang)
    try:
        pv = PurchaseView()
        inv = InventoryView()
        cb = CreditBookView()
        dv = DocumentBrowserView(load_on_init=False)
        uv = UserView()
        pr = PromotionView()
        rv = ReorderView()
        st = StockTakeView()
        sa = StockAdjustmentsTab(load_on_init=False)
        wp = WarrantyPoliciesView(load_on_init=False)
        wc = WarrantyClaimsBoardView(load_on_init=False)
        views = [pv, inv, cb, dv, uv, pr, rv, st, sa, wp, wc]
        try:
            headers = {
                "purchase.suppliers": pv.suppliers_header,
                "purchase.grn_history": pv.grn_history_header,
                "inventory": inv._page_header,
                "credit_book": cb._page_header,
                "documents": dv._page_header,
                "users": uv.users_header,
                "users.activity": uv.activity_header,
                "promotions": pr._page_header,
                "reorder": rv._page_header,
                "stock_take": st._page_header,
                "stock_adjustments": sa._page_header,
                "warranty_policies": wp._page_header,
                "warranty_claims": wc._page_header,
            }
            for name, header in headers.items():
                assert isinstance(header, PageHeader), f"{name} must be a PageHeader"
                _assert_header_translated(header, f"{name}[{lang}]")

            assert pv.grn_tab.findChildren(PageHeader) == []
            assert uv._page_header is uv.users_header
            assert cb.btn_add_customer.parentWidget() is cb.search_input.parentWidget()
            assert dv.lbl_subtitle.text() == _t("document_browser.subtitle")
            assert dv.new_proforma_btn.parentWidget() is dv._page_header
            assert pr.btn_add.parentWidget() is pr._page_header
            assert wp.lbl_title is wp._page_header._title_label
            assert wc.lbl_title is wc._page_header._title_label
        finally:
            for v in views:
                v.deleteLater()
            QApplication.processEvents()
    finally:
        set_language("en")


def test_issue_1086_credit_book_detail_uses_detail_header_with_wrapped_secondary_bar(db_session):
    customer = Customer(
        name="Nimal Perera",
        phone="0771234567",
        address="45 Galle Road",
        company_name="Perera Stores",
        current_debt=Decimal("12500.00"),
        credit_limit=Decimal("50000.00"),
        loyalty_points=240,
    )
    db_session.add(customer)
    db_session.flush()

    cb = CreditBookView()
    try:
        assert isinstance(cb.detail_header, DetailHeader)
        assert cb.detail_header.action_count() == 1
        assert cb.btn_receive_payment.parentWidget() is cb.detail_header
        assert cb.btn_adjust.objectName() == "CreditAdjustBtn"
        assert cb.btn_edit_customer.objectName() == "CreditEditBtn"
        assert cb.btn_adjust.parentWidget() is not cb.detail_header
        assert cb.btn_print_statement.parentWidget() is not cb.detail_header
        assert cb.btn_edit_customer.parentWidget() is not cb.detail_header

        with patch.object(ConfigService, "get", return_value=True):
            cb.selected_customer = customer
            cb.update_header(customer)
            assert cb.lbl_debt.property("meaning") == "danger"
            assert not cb.chip_points.isHidden()

        with patch.object(ConfigService, "get", return_value=False):
            cb.update_header(customer)
            assert cb.chip_points.isHidden()

        for theme in ("Dark", "Light"):
            ThemeService.apply_theme(theme)
            for lang in ("en", "si", "ta"):
                set_language(lang)
                cb.retranslate_ui()
                cb.update_header(customer)
                cb.stack.setCurrentIndex(1)
                cb.resize(1120, 768)
                cb.show()
                QApplication.processEvents()
                assert cb.detail_header.sizeHint().width() <= 1120, (
                    f"CreditBook DetailHeader overflows post-sidebar 1120px in {theme}/{lang}"
                )
        assert cb.lbl_cust_address.wordWrap() is True
        assert cb.lbl_cust_tier.wordWrap() is True
        assert "0771234567" in cb.btn_customer_info.toolTip()
        assert "45 Galle Road" in cb.btn_customer_info.toolTip()
        assert "Perera Stores" in cb.btn_customer_info.toolTip()
        cb.populate_ledger([])
        assert cb.ledger_footer.isHidden()
        cb._toggle_customer_info_popover()
        assert cb._info_popover.isVisible()
        cb._info_popover.hide()
    finally:
        set_language("en")
        cb.close()
        cb.deleteLater()


def test_issue_1086_warranty_views_support_load_on_init_false(db_session):
    with patch.object(WarrantyPoliciesView, "load_data") as mock_pol_load:
        wp_lazy = WarrantyPoliciesView(load_on_init=False)
        try:
            mock_pol_load.assert_not_called()
        finally:
            wp_lazy.deleteLater()

        wp_eager = WarrantyPoliciesView()
        try:
            mock_pol_load.assert_called_once()
        finally:
            wp_eager.deleteLater()

    with patch.object(WarrantyClaimsBoardView, "load_data") as mock_claim_load:
        wc_lazy = WarrantyClaimsBoardView(load_on_init=False)
        try:
            mock_claim_load.assert_not_called()
        finally:
            wc_lazy.deleteLater()

        wc_eager = WarrantyClaimsBoardView()
        try:
            mock_claim_load.assert_called_once()
        finally:
            wc_eager.deleteLater()

    with patch.object(WarrantyPoliciesView, "load_data") as mock_mgmt_pol_load:
        mgmt = ManagementView()
        try:
            view = mgmt._create_view(10)
            try:
                assert isinstance(view, WarrantyPoliciesView)
                mock_mgmt_pol_load.assert_not_called()
            finally:
                view.deleteLater()
        finally:
            mgmt.deleteLater()


def test_issue_1086_credit_book_dark_only_qss_removed():
    root = Path(__file__).resolve().parents[3]
    dark_qss = (root / "cbpos" / "ui" / "styles" / "dark.qss").read_text(encoding="utf-8")
    light_qss = (root / "cbpos" / "ui" / "styles" / "light.qss").read_text(encoding="utf-8")
    parity_test = (root / "tests" / "guardrails" / "test_qss_theme_parity.py").read_text(encoding="utf-8")
    assert "QWidget#CreditBookView QLabel" not in dark_qss
    assert '"QWidget#CreditBookView QLabel"' not in parity_test
    for selector in ("QLineEdit#CreditSearchInput", "QLineEdit#PayableSearchInput"):
        assert selector not in dark_qss, f"{selector} should inherit global QLineEdit in dark.qss"
        assert selector not in light_qss, f"{selector} should inherit global QLineEdit in light.qss"


def test_issue_1086_excluded_views_remain_without_page_header(db_session):
    for cls in (DashboardView, ReportViewer, PriceListView):
        v = cls()
        try:
            assert v.findChildren(PageHeader) == []
        finally:
            v.deleteLater()
