"""ManagementView PageHeader contract per D58 (#1086).

Standard list/tabbed Management screens mount the shared ``PageHeader``
(icon + title + 1-line subtitle), while full-height splitters and overview
screens (``DashboardView``, ``ReportViewer``, ``PriceListView``) and the
focused GRN entry form (``PurchaseView.grn_tab``) stay compact without one.
"""

import pytest

from cbpos.i18n import _t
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


class TestManagementScreensPageHeaderContract:
    def test_standard_management_screens_mount_page_header(self, db_session):
        views = [
            InventoryView(),
            CreditBookView(),
            DocumentBrowserView(load_on_init=False),
            UserView(),
            PromotionView(),
            ReorderView(),
            StockTakeView(),
            StockAdjustmentsTab(load_on_init=False),
            WarrantyPoliciesView(load_on_init=False),
            WarrantyClaimsBoardView(load_on_init=False),
        ]
        for view in views:
            assert isinstance(getattr(view, "_page_header", None), PageHeader), (
                f"{type(view).__name__} must mount _page_header (D58, #1086)"
            )

    def test_tabbed_purchase_and_user_views_mount_page_headers(self, db_session):
        purchase_view = PurchaseView()
        assert isinstance(getattr(purchase_view, "suppliers_header", None), PageHeader)
        assert isinstance(getattr(purchase_view, "po_header", None), PageHeader)
        assert isinstance(getattr(purchase_view, "grn_history_header", None), PageHeader)
        assert isinstance(getattr(purchase_view, "payables_header", None), PageHeader)
        assert purchase_view.grn_tab.findChildren(PageHeader) == []

        user_view = UserView()
        assert isinstance(getattr(user_view, "users_header", None), PageHeader)
        assert isinstance(getattr(user_view, "activity_header", None), PageHeader)

    def test_excluded_overview_and_splitter_screens_do_not_mount_page_header(self, db_session):
        views = [
            DashboardView(),
            ReportViewer(),
            PriceListView(),
        ]
        for view in views:
            assert view.findChildren(PageHeader) == [], (
                f"{type(view).__name__} must remain untouched without PageHeader (D58, #1086)"
            )

    def test_management_header_displays_section_and_screen_titles(self, db_session):
        mgmt = ManagementView()
        # Initial view is dashboard (index 0)
        assert _t("management.sidebar_section_management") in mgmt.lbl_header_title.text()
        assert _t("management.sidebar_dashboard") in mgmt.lbl_header_title.text()

        # Switch to Inventory (index 1)
        mgmt.switch_tab(1)
        assert _t("management.sidebar_inventory") in mgmt.lbl_header_title.text()
