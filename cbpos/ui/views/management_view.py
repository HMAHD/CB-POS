import logging

from PyQt6.QtCore import QDateTime, QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.components.activation import activate
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.views.credit_book_view import CreditBookView
from cbpos.ui.views.dashboard_view import DashboardView
from cbpos.ui.views.document_view import DocumentBrowserView
from cbpos.ui.views.inventory_view import InventoryView
from cbpos.ui.views.pricelist_view import PriceListView
from cbpos.ui.views.promotion_view import PromotionView
from cbpos.ui.views.purchase_view import PurchaseView
from cbpos.ui.views.reports.report_viewer import ReportViewer
from cbpos.ui.views.user_view import UserView
from cbpos.ui.widgets.collapsible_sidebar import CollapsibleSidebar

logger = logging.getLogger(__name__)


class ManagementView(QWidget):
    """Sidebar-navigated shell for inventory, purchasing, reports, and admin screens.

    Individual tab views are created lazily on first visit via
    `switch_tab()` rather than all up front.
    """

    logout_requested = pyqtSignal()
    request_pos_view = pyqtSignal()
    convert_proforma_to_sale = pyqtSignal(dict)
    open_settings_requested = pyqtSignal(int, int)
    about_requested = pyqtSignal()

    def __init__(self):
        """Build the sidebar and content stack, then show the Dashboard tab."""
        super().__init__()
        self.user = None
        self._current_tab_index = 0
        self.init_ui()

        self._update_clock()
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start()

        self._update_header_icons()
        ThemeService.register_theme_callback(self._update_header_icons, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, self._update_header_icons)

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

        # Views are now built lazily by switch_tab() (#227), so the stack
        # starts with zero widgets and nothing to show. Before that change,
        # all 10 views were built eagerly and QStackedWidget defaulted to
        # showing the first one added (Dashboard); land on it explicitly
        # here so entering Management isn't blank until a sidebar click (#275).
        self.switch_tab(0)

    def init_ui(self):
        """Build the collapsible sidebar and the (initially empty) content stack."""
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # --- Sidebar ---
        self.sidebar = CollapsibleSidebar()
        self.sidebar.nav_clicked.connect(self.switch_tab)

        self.btn_dashboard = self.sidebar.add_nav_button("", Icons.DASHBOARD, 0)
        self.btn_inventory = self.sidebar.add_nav_button("", Icons.INVENTORY, 1)
        self.btn_purchasing = self.sidebar.add_nav_button("", Icons.PURCHASE, 2)
        self.btn_customers = self.sidebar.add_nav_button("", Icons.CREDIT_BOOK, 3)

        # Section break: day-to-day operational screens above, management
        # and admin screens below -- a resting point instead of one flat,
        # undifferentiated 10-item list (#315).
        self.lbl_sidebar_section_management = self.sidebar.add_section_label("")

        self.btn_reports = self.sidebar.add_nav_button("", Icons.REPORTS, 4)
        self.btn_documents = self.sidebar.add_nav_button("", Icons.DOCUMENTS, 5)
        self.btn_users = self.sidebar.add_nav_button("", Icons.USERS, 6)
        self.btn_pricelists = self.sidebar.add_nav_button("", Icons.PRICE_LIST, 7)
        self.btn_promotions = self.sidebar.add_nav_button("", Icons.PROMOTION, 8)
        self.btn_stock_control = self.sidebar.add_nav_button("", Icons.STOCK_TAKE, 9)
        self.btn_warranty = self.sidebar.add_nav_button("", Icons.WARRANTY, 10)

        self.sidebar.finalize()
        main_layout.addWidget(self.sidebar)

        # Tab name (key of MANAGEMENT_TAB_PERMISSIONS) -> its sidebar button, for set_user()
        self._tab_buttons = {
            "dashboard": self.btn_dashboard,
            "inventory": self.btn_inventory,
            "purchasing": self.btn_purchasing,
            "credit_book": self.btn_customers,
            "reports": self.btn_reports,
            "documents": self.btn_documents,
            "users": self.btn_users,
            "pricelists": self.btn_pricelists,
            "promotions": self.btn_promotions,
            "stock_control": self.btn_stock_control,
            "warranty": self.btn_warranty,
        }

        # Tab index -> i18n title key for header breadcrumb
        self._tab_title_keys = {
            0: "management.sidebar_dashboard",
            1: "management.sidebar_inventory",
            2: "management.sidebar_purchasing",
            3: "management.sidebar_credit_book",
            4: "management.sidebar_reports",
            5: "management.sidebar_documents",
            6: "management.sidebar_users",
            7: "management.sidebar_price_lists",
            8: "management.sidebar_promotions",
            9: "management.sidebar_stock_control",
            10: "management.sidebar_warranty",
        }

        # --- Content Area ---
        content_area = QWidget()
        content_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        content_layout = QVBoxLayout(content_area)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # Persistent Management Header bar (#537)
        self.management_header = QFrame()
        self.management_header.setObjectName("ManagementHeader")
        self.management_header.setFixedHeight(56)
        header_layout = QHBoxLayout(self.management_header)
        header_layout.setContentsMargins(16, 0, 16, 0)
        header_layout.setSpacing(14)

        self.lbl_header_title = QLabel()
        self.lbl_header_title.setObjectName("ManagementHeaderTitle")
        header_layout.addWidget(self.lbl_header_title, 0, Qt.AlignmentFlag.AlignVCenter)

        header_layout.addStretch(1)

        self.lbl_header_clock = QLabel()
        self.lbl_header_clock.setObjectName("ManagementHeaderClock")
        clock_font = self.lbl_header_clock.font()
        clock_font.setFeature(QFont.Tag(b"tnum"), 1)
        self.lbl_header_clock.setFont(clock_font)
        header_layout.addWidget(self.lbl_header_clock, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_header_help = QToolButton()
        self.btn_header_help.setObjectName("ManagementHeaderHelpBtn")
        self.btn_header_help.setProperty("class", "secondary")
        self.btn_header_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_help.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_header_help.clicked.connect(self.about_requested.emit)
        header_layout.addWidget(self.btn_header_help, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_header_pos = QToolButton()
        self.btn_header_pos.setObjectName("ManagementHeaderPosBtn")
        self.btn_header_pos.setProperty("class", "primary")
        self.btn_header_pos.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_pos.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_header_pos.clicked.connect(self.request_pos_view.emit)
        header_layout.addWidget(self.btn_header_pos, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_header_logout = QToolButton()
        self.btn_header_logout.setObjectName("ManagementHeaderLogoutBtn")
        self.btn_header_logout.setProperty("class", "secondary")
        self.btn_header_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_logout.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_header_logout.clicked.connect(self.logout_requested.emit)
        header_layout.addWidget(self.btn_header_logout, 0, Qt.AlignmentFlag.AlignVCenter)

        content_layout.addWidget(self.management_header)

        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        content_layout.addWidget(self.stack, 1)

        main_layout.addWidget(content_area, 1)

        # Views are created lazily by switch_tab(), not all 10 up front here
        # (#227) -- see _get_or_create_view(). The nav-index -> attribute
        # name mapping lets set_user() and switch_tab() find an
        # already-created view without a long if/elif chain.
        self._view_widgets: dict = {}
        self._view_attr_names = {
            0: "dashboard_view",
            1: "inventory_view",
            2: "purchase_view",
            3: "credit_book_view",
            4: "reports_view",
            5: "document_view",
            6: "user_view",
            7: "pricelist_view",
            8: "promotion_view",
            9: "stock_control_view",
            10: "warranty_view",
        }

    def retranslate_ui(self) -> None:
        """Update all translatable text in the view."""
        # Logo fallback
        if self.sidebar.lbl_logo.pixmap() is None or self.sidebar.lbl_logo.pixmap().isNull():
            self.sidebar.lbl_logo.setText(_t("management.logo_fallback"))

        # Nav buttons
        self.btn_dashboard.setText(_t("management.sidebar_dashboard"))
        self.btn_inventory.setText(_t("management.sidebar_inventory"))
        self.btn_purchasing.setText(_t("management.sidebar_purchasing"))
        self.btn_customers.setText(_t("management.sidebar_credit_book"))
        self.lbl_sidebar_section_management.setText(_t("management.sidebar_section_management").upper())
        self.btn_reports.setText(_t("management.sidebar_reports"))
        self.btn_documents.setText(_t("management.sidebar_documents"))
        self.btn_users.setText(_t("management.sidebar_users"))
        self.btn_pricelists.setText(_t("management.sidebar_price_lists"))
        self.btn_promotions.setText(_t("management.sidebar_promotions"))
        self.btn_stock_control.setText(_t("management.sidebar_stock_control"))
        self.btn_warranty.setText(_t("management.sidebar_warranty").replace("&", "&&"))

        # Header actions & title (#537)
        self._update_header_title()
        help_label = _t("side_menu.help_about")
        self.btn_header_help.setText(help_label.replace("&", "&&"))
        self.btn_header_help.setToolTip(f"{help_label} (Shift+F1)")
        self.btn_header_pos.setText(_t("management.sidebar_pos"))
        self.btn_header_pos.setToolTip(_t("management.sidebar_pos"))
        self.btn_header_logout.setText(_t("management.sidebar_logout"))
        self.btn_header_logout.setToolTip(_t("management.sidebar_logout"))

    def switch_tab(self, index: int) -> None:
        """Show the view at the given sidebar nav index, creating it on first use."""
        existing = self._view_widgets.get(index)
        if existing is not None and self.stack.currentWidget() is existing and self._current_tab_index == index:
            self.sidebar.highlight(index)
            return
        self._current_tab_index = index
        self._update_header_title()
        widget = self._get_or_create_view(index)
        self.stack.setCurrentWidget(widget)
        self.sidebar.highlight(index)
        activate(widget)

    def _update_clock(self) -> None:
        """Update live clock text in the management header (#537)."""
        now = QDateTime.currentDateTime()
        self.lbl_header_clock.setText(now.toString("ddd, dd MMM yyyy  hh:mm:ss"))

    def _update_header_icons(self) -> None:
        """Refresh header icons with theme-appropriate colors (#537, #972)."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if hasattr(self, "btn_header_help"):
            self.btn_header_help.setIcon(Icons.get(Icons.INFO, tokens["TEXT_SECONDARY"]))
        self.btn_header_pos.setIcon(Icons.get(Icons.DRAWER, tokens["ON_ACCENT"]))
        self.btn_header_logout.setIcon(Icons.get(Icons.LOGOUT, tokens["DANGER"]))

    def _update_header_title(self) -> None:
        """Update breadcrumb / section title in the header (#537)."""
        key = self._tab_title_keys.get(self._current_tab_index, "management.sidebar_dashboard")
        tab_name = _t(key)
        section = _t("management.sidebar_section_management")
        self.lbl_header_title.setText(f"{section} / {tab_name}")

    def process_barcode_external(self, barcode: str) -> None:
        """Forward a global scan to the current tab if it handles scans (#547)."""
        current = self.stack.currentWidget()
        if hasattr(current, "process_barcode_external"):
            current.process_barcode_external(barcode)

    def _create_view(self, index: int):
        """Factory for the view at a given nav index."""
        if index == 0:
            return DashboardView()
        if index == 1:
            return InventoryView()
        if index == 2:
            return PurchaseView()
        if index == 3:
            return CreditBookView(load_on_init=False)
        if index == 4:
            view = ReportViewer()
            view.open_email_settings_requested.connect(self._open_email_settings)
            return view
        if index == 5:
            view = DocumentBrowserView(load_on_init=False)
            view.convert_to_sale_requested.connect(self.convert_proforma_to_sale.emit)
            return view
        if index == 6:
            return UserView()
        if index == 7:
            return PriceListView()
        if index == 8:
            return PromotionView(load_on_init=False)
        if index == 9:
            from cbpos.ui.views.stock_control_view import StockControlView

            view = StockControlView()
            view.navigate_to_purchase.connect(self._handle_reorder_navigation)
            view.open_product_requested.connect(self._handle_open_product_from_stock_control)
            return view
        if index == 10:
            from cbpos.ui.views.warranty_policies_view import WarrantyPoliciesView

            return WarrantyPoliciesView(load_on_init=False)
        raise ValueError(f"No view factory for nav index {index}")

    def _handle_open_product_from_stock_control(self, product_id: int) -> None:
        """Switch to Inventory and open the selected product's editor dialog."""
        self.switch_tab(1)
        self.inventory_view.open_product_by_id(product_id)

    def _handle_reorder_navigation(self, items: list, purchase_order_id: int) -> None:
        """Check purchasing access (when a user is set), pre-fill a new GRN, and switch via switch_tab(2)."""
        if self.user is not None and "purchasing" not in PermissionService.management_tabs(self.user):
            return
        purchase_view = self._get_or_create_view(2)
        purchase_view.prefill_grn_items(items, purchase_order_id=purchase_order_id)
        self.switch_tab(2)

    def _get_or_create_view(self, index: int):
        if index not in self._view_widgets:
            widget = self._create_view(index)
            self._view_widgets[index] = widget
            setattr(self, self._view_attr_names[index], widget)
            self.stack.addWidget(widget)

            # These views need the current user as soon as they're
            # created, not just on the next login (set_user() already
            # re-applies to existing views below).
            if index in (2, 9):
                if self.user is not None:
                    widget.set_user(self.user)
        return self._view_widgets[index]

    def _refresh_tab_visibility(self) -> bool:
        """Recompute feature- and permission-gated sidebar tabs for the active user (#1081).

        Returns True if the active tab changed (so callers avoid calling activate() twice).
        """
        if self.user is None:
            for button in self._tab_buttons.values():
                button.setVisible(False)
            return False
        visible = PermissionService.management_tabs(self.user)
        for tab, button in self._tab_buttons.items():
            button.setVisible(tab in visible)

        nav = self.sidebar.nav_buttons
        current_widget = self.stack.currentWidget()
        actual_index = next(
            (idx for idx, widget in self._view_widgets.items() if widget is current_widget),
            self._current_tab_index,
        )
        if actual_index != self._current_tab_index:
            self._current_tab_index = actual_index
            self._update_header_title()

        current_hidden = 0 <= actual_index < len(nav) and nav[actual_index].isHidden()
        if not current_hidden:
            if 0 <= actual_index < len(nav):
                self.sidebar.highlight(actual_index)
            return False
        for i, button in enumerate(nav):
            if not button.isHidden():
                self.switch_tab(i)
                return True
        return False

    def set_user(self, user) -> None:
        """Store the logged-in user, apply admin-only nav visibility, and propagate to created views."""
        self.user = user

        # Same definition the side menu uses to offer Management (#728)
        self._refresh_tab_visibility()

        if hasattr(self, "purchase_view"):
            self.purchase_view.set_user(user)
        if hasattr(self, "stock_control_view"):
            self.stock_control_view.set_user(user)

        if self.isVisible():
            self._check_auto_report_notice()

    def _check_auto_report_notice(self) -> None:
        """Show pending notice if auto-report failed 5 times today and user can edit settings (#882)."""
        if not self.user:
            return
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.config_service import ConfigService

        if not PermissionService.user_has_permission(self.user, Permissions.ADMIN_SETTINGS):
            return

        notice = ConfigService.get("auto_report_pending_notice") or ""
        if not notice:
            return

        # Clear immediately so it is only displayed once to an eligible user
        ConfigService.set("auto_report_pending_notice", "")

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(_t("auto_report.notice_title", default="Daily report email failed"))
        box.setText(
            _t(
                "auto_report.failed_notice",
                reason=notice,
                default=f"The daily report email couldn't be sent today ({notice}). Check Settings → Shop Information → Email.",
            )
        )
        btn_open = box.addButton(
            _t("auto_report.btn_open_email_settings", default="Open Email settings"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        box.addButton(_t("common.close", default="Close"), QMessageBox.ButtonRole.RejectRole)
        box.exec()

        if box.clickedButton() == btn_open:
            from cbpos.ui.views.settings_pages.shop_info import ShopInfoPage
            from cbpos.ui.views.settings_view import SettingsView

            self.open_settings_requested.emit(SettingsView.SHOP_INFO_PAGE, ShopInfoPage.TAB_EMAIL)

    def _open_email_settings(self) -> None:
        from cbpos.ui.views.settings_pages.shop_info import ShopInfoPage
        from cbpos.ui.views.settings_view import SettingsView

        self.open_settings_requested.emit(SettingsView.SHOP_INFO_PAGE, ShopInfoPage.TAB_EMAIL)

    def resizeEvent(self, event) -> None:
        """Auto-collapse sidebar on narrow screens and recompute layout."""
        super().resizeEvent(event)
        self.sidebar.handle_resize(event.size().width())
        if self.layout() is not None:
            self.layout().activate()

    def changeEvent(self, event) -> None:
        """Handle window state changes (e.g. restore from minimized)."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            win = self.window()
            if win is not None and not win.isMinimized():
                w = self.width()
                if w > 0:
                    self.sidebar.handle_resize(w)
                if self.layout() is not None:
                    self.layout().activate()
                current = self.stack.currentWidget()
                if current is not None and current.layout() is not None:
                    current.layout().activate()

    def showEvent(self, event) -> None:
        """Recompute layout and refresh the visible page when switching back to this view."""
        super().showEvent(event)
        switched = self._refresh_tab_visibility()
        QTimer.singleShot(0, self._check_auto_report_notice)
        if not switched:
            activate(self.stack.currentWidget())
        w = self.width()
        if w > 0:
            self.sidebar.handle_resize(w)
        if self.layout() is not None:
            self.layout().activate()
        current = self.stack.currentWidget()
        if current is not None and current.layout() is not None:
            current.layout().activate()
