"""Top-level Settings screen with sidebar navigation to configuration pages."""

import contextlib
import logging

from PyQt6.QtCore import QDateTime, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.error_messages import translate_error
from cbpos.i18n import _t, get_language, register_language_callback, translate_in
from cbpos.ui.app_restart import restart_application
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.views.settings_pages import (
    DocumentPage,
    FeaturesPage,
    HardwarePage,
    NetworkPage,
    ReceiptPage,
    SalesTaxPage,
    ShopInfoPage,
    SystemPage,
)
from cbpos.ui.widgets.collapsible_sidebar import CollapsibleSidebar

logger = logging.getLogger(__name__)


class SettingsView(QWidget):
    """Settings screen with a sidebar for config pages and operational tools (payments, data safety, admin)."""

    close_requested = pyqtSignal()
    logout_requested = pyqtSignal()
    request_pos_view = pyqtSignal()
    about_requested = pyqtSignal()
    # Emitted after a successful save, so the window can apply settings
    # it holds live (e.g. the idle-lock timeout, #641).
    settings_saved = pyqtSignal()

    SHOP_INFO_PAGE = 0  # stack index of ShopInfoPage
    SALES_TAX_PAGE = 1  # stack index of SalesTaxPage
    DOCUMENTS_PAGE = 2  # stack index of DocumentPage
    HARDWARE_PAGE = 3  # stack index of HardwarePage
    NETWORK_PAGE = 6  # stack index of NetworkPage

    def __init__(self):
        """Build the UI, load current settings, and register the translation callback."""
        super().__init__()
        self._settings_dirty = False
        self._saved_snapshot: dict = {}
        self._page_snapshots: list[dict | None] = []
        self._dirty_pages: list[int] = []
        self._current_user = None
        self.init_ui()
        self.load_settings()
        self._watch_page_edits()

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

        self._update_clock()
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start()

        self._update_header_icons()
        ThemeService.register_theme_callback(self._update_header_icons, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, self._update_header_icons)

    def init_ui(self):
        """Build the sidebar and, beside it, the stacked pages over one action bar."""
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # --- Sidebar ---
        self.sidebar = CollapsibleSidebar()
        self.sidebar.nav_clicked.connect(self.switch_page)

        # Navigation buttons — config pages
        self.btn_shop_info = self.sidebar.add_nav_button("", "fa5s.store", 0)
        self.btn_sales_tax = self.sidebar.add_nav_button("", "fa5s.shopping-cart", 1)
        self.btn_documents = self.sidebar.add_nav_button("", "fa5s.file-invoice", 2)
        self.btn_hardware = self.sidebar.add_nav_button("", "fa5s.print", self.HARDWARE_PAGE)
        self.btn_receipt = self.sidebar.add_nav_button("", "fa5s.receipt", 4)
        self.btn_system = self.sidebar.add_nav_button("", "fa5s.cogs", 5)
        self.btn_network = self.sidebar.add_nav_button("", "fa5s.network-wired", 6)
        self.btn_payment_methods = self.sidebar.add_nav_button("", "fa5s.credit-card", 7)

        # Operational buttons
        self.btn_data_safety = self.sidebar.add_nav_button("", "fa5s.shield-alt", 8)
        self.btn_admin_tools = self.sidebar.add_nav_button("", "fa5s.toolbox", 9)
        self.btn_features = self.sidebar.add_nav_button("", Icons.FEATURES, 10)

        self.sidebar.finalize()
        self.sidebar.highlight(0)

        # Page name (key of SETTINGS_PAGE_PERMISSIONS) -> its sidebar button, for set_user()
        self._page_buttons = {
            "shop_info": self.btn_shop_info,
            "sales_tax": self.btn_sales_tax,
            "documents": self.btn_documents,
            "hardware": self.btn_hardware,
            "receipt": self.btn_receipt,
            "system": self.btn_system,
            "network": self.btn_network,
            "payment_methods": self.btn_payment_methods,
            "data_safety": self.btn_data_safety,
            "admin_tools": self.btn_admin_tools,
            "features": self.btn_features,
        }
        main_layout.addWidget(self.sidebar)

        # --- Content Area ---
        self.stack = QStackedWidget()
        self.stack.setObjectName("SettingsContent")
        self.stack.currentChanged.connect(self.sidebar.highlight)

        # Config pages (participate in load/save)
        self.pages = [
            ShopInfoPage(),
            SalesTaxPage(),
            DocumentPage(),
            HardwarePage(),
            ReceiptPage(),
            SystemPage(),
            NetworkPage(),
        ]

        for page in self.pages:
            self.stack.addWidget(page)
            # Re-measure after mounting under QWidget#SettingsContent (14px QSS).
            page.equalize_form_labels()

        # Money spin boxes follow the currency symbol as it is typed (#555).
        self.pages[self.SHOP_INFO_PAGE].input_currency.textChanged.connect(
            self.pages[self.SALES_TAX_PAGE].set_currency_symbol
        )

        # Keep DocumentPage and NetworkPage terminal_id in sync so NetworkPage.save()
        # never silently clobbers edits made on the Documents page (#1093).
        doc_page = self.pages[self.DOCUMENTS_PAGE]
        net_page = self.pages[self.NETWORK_PAGE]
        doc_tid = doc_page.input_terminal_id
        net_tid = net_page.input_terminal_id

        def _sync_doc_to_net(text: str) -> None:
            if net_tid.text() != text:
                net_tid.blockSignals(True)
                net_tid.setText(text)
                net_tid.blockSignals(False)

        def _sync_net_to_doc(text: str) -> None:
            if doc_tid.text() != text:
                doc_tid.blockSignals(True)
                doc_tid.setText(text)
                doc_tid.blockSignals(False)
                doc_page._update_previews()

        doc_tid.textChanged.connect(_sync_doc_to_net)
        net_tid.textChanged.connect(_sync_net_to_doc)
        doc_page.defaults_restored.connect(lambda: _sync_doc_to_net(doc_tid.text()))

        # Operational views (self-contained, no load/save) are built on first
        # visit, not on Settings open: they cost ~300 ms of UI-thread time (#1080).
        # Each sits in a scroll area: Admin Tools alone needs ~770px, which
        # pushed Settings past a 1366x768 screen and clipped POS/Logout (#591).
        self._tool_scrolls: dict[int, QScrollArea] = {}
        self._tool_views: dict[int, QWidget] = {}
        for index in self._TOOL_FACTORIES:
            scroll = self._scrollable(QWidget())
            self._tool_scrolls[index] = scroll
            self.stack.addWidget(scroll)
        self.stack.currentChanged.connect(self._ensure_tool)

        self._page_title_keys = {
            0: "settings.sidebar_shop_info",
            1: "settings.sidebar_sales_tax",
            2: "settings.sidebar_documents",
            3: "settings.sidebar_hardware",
            4: "settings.sidebar_receipt",
            5: "settings.sidebar_system",
            6: "settings.sidebar_network",
            7: "settings.sidebar_payments",
            8: "settings.sidebar_data_safety",
            9: "settings.sidebar_admin_tools",
            10: "settings.sidebar_features",
        }

        # --- Content column: header + pages over one Settings-wide action bar ---
        # The bar sits under the content only, never under the sidebar, so
        # the sidebar keeps its full height (#616, #591). It stays visible on
        # every page so no page's content area jumps in height (#317).
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # Persistent Settings Header bar
        self.settings_header = QFrame()
        self.settings_header.setObjectName("SettingsHeader")
        self.settings_header.setFixedHeight(56)
        header_layout = QHBoxLayout(self.settings_header)
        header_layout.setContentsMargins(16, 0, 16, 0)
        header_layout.setSpacing(14)

        self.lbl_header_title = QLabel()
        self.lbl_header_title.setObjectName("SettingsHeaderTitle")
        header_layout.addWidget(self.lbl_header_title, 0, Qt.AlignmentFlag.AlignVCenter)

        header_layout.addStretch(1)

        self.lbl_header_clock = QLabel()
        self.lbl_header_clock.setObjectName("SettingsHeaderClock")
        clock_font = self.lbl_header_clock.font()
        clock_font.setFeature(QFont.Tag(b"tnum"), 1)
        self.lbl_header_clock.setFont(clock_font)
        header_layout.addWidget(self.lbl_header_clock, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_header_help = QToolButton()
        self.btn_header_help.setObjectName("SettingsHeaderHelpBtn")
        self.btn_header_help.setProperty("class", "secondary")
        self.btn_header_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_help.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_header_help.clicked.connect(self.about_requested.emit)
        header_layout.addWidget(self.btn_header_help, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_header_pos = QToolButton()
        self.btn_header_pos.setObjectName("SettingsHeaderPosBtn")
        self.btn_header_pos.setProperty("class", "primary")
        self.btn_header_pos.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_pos.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_header_pos.clicked.connect(self._on_pos_clicked)
        header_layout.addWidget(self.btn_header_pos, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_header_logout = QToolButton()
        self.btn_header_logout.setObjectName("SettingsHeaderLogoutBtn")
        self.btn_header_logout.setProperty("class", "secondary")
        self.btn_header_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_logout.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_header_logout.clicked.connect(self._on_logout_clicked)
        header_layout.addWidget(self.btn_header_logout, 0, Qt.AlignmentFlag.AlignVCenter)

        content_layout.addWidget(self.settings_header)
        content_layout.addWidget(self.stack, 1)

        self.action_bar = QFrame()
        self.action_bar.setObjectName("SettingsActionBar")
        self.action_bar.setFixedHeight(52)
        bar_layout = QHBoxLayout(self.action_bar)
        bar_layout.setContentsMargins(20, 6, 20, 6)
        bar_layout.setSpacing(12)

        # Unsaved pages on config pages; "changes save automatically" on tool pages
        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("SettingsSaveStatus")
        bar_layout.addWidget(self.lbl_status, 1)

        # Saves every config page at once -- kept apart from each page's own
        # Reset to Defaults (top of the page), which only resets that page.
        self.btn_save = QPushButton("")
        self.btn_save.setObjectName("BtnSave")
        self.btn_save.setMinimumWidth(170)
        self.btn_save.setFixedHeight(40)
        self.btn_save.clicked.connect(self.save_all)
        bar_layout.addWidget(self.btn_save)

        content_layout.addWidget(self.action_bar)
        main_layout.addWidget(content, 1)

        self.stack.currentChanged.connect(self._update_status_text)
        self.stack.currentChanged.connect(self._update_header_title)

    @staticmethod
    def _make_payment_methods() -> QWidget:
        from cbpos.ui.views.payment_methods_view import PaymentMethodsView

        return PaymentMethodsView()

    @staticmethod
    def _make_data_safety() -> QWidget:
        from cbpos.ui.views.data_safety_view import DataSafetyView

        return DataSafetyView()

    @staticmethod
    def _make_admin_tools() -> QWidget:
        from cbpos.ui.views.admin_tools_view import AdminToolsView

        return AdminToolsView()

    @staticmethod
    def _make_features() -> QWidget:
        return FeaturesPage()

    _TOOL_FACTORIES = {
        7: "_make_payment_methods",
        8: "_make_data_safety",
        9: "_make_admin_tools",
        10: "_make_features",
    }

    def _ensure_tool(self, index: int) -> QWidget | None:
        """Build the operational view for stack *index* on first use and mount it."""
        factory_name = self._TOOL_FACTORIES.get(index)
        if factory_name is None:
            return None
        view = self._tool_views.get(index)
        if view is None:
            view = getattr(self, factory_name)()
            self._tool_views[index] = view
            self._tool_scrolls[index].setWidget(view)
            if index == 10 and self._current_user is not None:
                view.set_user(self._current_user)
        return view

    @property
    def payment_methods_view(self):
        """Payments view, built lazily."""
        return self._ensure_tool(7)

    @property
    def data_safety_view(self):
        """Data Safety view, built lazily."""
        return self._ensure_tool(8)

    @property
    def admin_tools_view(self):
        """Admin Tools view, built lazily."""
        return self._ensure_tool(9)

    @property
    def features_page(self):
        """Features page, built lazily."""
        return self._ensure_tool(10)

    @staticmethod
    def _scrollable(page: QWidget) -> QScrollArea:
        """Wrap a tool page so a short screen scrolls it instead of growing Settings."""
        scroll = QScrollArea()
        scroll.setObjectName("SettingsScrollArea")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _update_clock(self) -> None:
        """Update header clock label with current date and time."""
        if hasattr(self, "lbl_header_clock"):
            now = QDateTime.currentDateTime()
            self.lbl_header_clock.setText(now.toString("ddd, d MMM yyyy  hh:mm:ss"))

    def _update_header_icons(self) -> None:
        """Refresh header icons with theme-appropriate colors."""
        if not hasattr(self, "btn_header_pos") or not hasattr(self, "btn_header_logout"):
            return
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if hasattr(self, "btn_header_help"):
            self.btn_header_help.setIcon(Icons.get(Icons.INFO, tokens["TEXT_SECONDARY"]))
        self.btn_header_pos.setIcon(Icons.get(Icons.DRAWER, tokens["ON_ACCENT"]))
        self.btn_header_logout.setIcon(Icons.get(Icons.LOGOUT, tokens["DANGER"]))

    def _update_header_title(self) -> None:
        """Update breadcrumb / section title in the header."""
        if not hasattr(self, "lbl_header_title") or not hasattr(self, "stack"):
            return
        current_idx = self.stack.currentIndex()
        title_key = self._page_title_keys.get(current_idx)
        sub_title = _t(title_key).replace("&&", "&") if title_key else ""
        if sub_title:
            self.lbl_header_title.setText(f"{_t('settings.title')} / {sub_title}")
        else:
            self.lbl_header_title.setText(_t("settings.title"))

    def retranslate_ui(self) -> None:
        """Update all translatable text in the view."""
        self.setWindowTitle(_t("settings.title"))

        # Nav buttons
        self.btn_shop_info.setText(_t("settings.sidebar_shop_info"))
        self.btn_sales_tax.setText(_t("settings.sidebar_sales_tax"))
        self.btn_documents.setText(_t("settings.sidebar_documents"))
        self.btn_hardware.setText(_t("settings.sidebar_hardware"))
        self.btn_receipt.setText(_t("settings.sidebar_receipt"))
        self.btn_system.setText(_t("settings.sidebar_system"))
        self.btn_network.setText(_t("settings.sidebar_network"))
        self.btn_payment_methods.setText(_t("settings.sidebar_payments"))
        self.btn_data_safety.setText(_t("settings.sidebar_data_safety"))
        self.btn_admin_tools.setText(_t("settings.sidebar_admin_tools"))
        self.btn_features.setText(_t("settings.sidebar_features"))

        # Header actions & title
        self._update_header_title()
        help_label = _t("side_menu.help_about")
        self.btn_header_help.setText(help_label.replace("&", "&&"))
        self.btn_header_help.setToolTip(f"{help_label} (Shift+F1)")
        self.btn_header_pos.setText(_t("management.sidebar_pos"))
        self.btn_header_pos.setToolTip(_t("management.sidebar_pos"))
        self.btn_header_logout.setText(_t("management.sidebar_logout"))
        self.btn_header_logout.setToolTip(_t("management.sidebar_logout"))

        # Action bar
        self.btn_save.setText(_t("settings.btn_save_all"))
        self._refresh_unsaved_markers()

    # ------------------------------------------------------------------
    # Page switching
    # ------------------------------------------------------------------

    def _take_snapshot(self) -> dict:
        """Collect current values from all config pages for dirty comparison."""
        snapshot: dict = {}
        for page in self.pages:
            with contextlib.suppress(ValueError, Exception):
                snapshot.update(page.save())
        return snapshot

    def switch_page(self, index: int, subtab_index: int | None = None) -> None:
        """Switch the stacked widget to the given page index and optional subtab.

        Edits on other pages are kept (their sidebar items show the unsaved
        marker), so several pages can be edited and saved together.
        """
        if self.stack.currentIndex() == index:
            self._ensure_tool(index)
        else:
            self.stack.setCurrentIndex(index)
        self.sidebar.highlight(index)
        self._update_header_title()
        if subtab_index is not None and 0 <= index < len(self.pages):
            page = self.pages[index]
            if hasattr(page, "tabs") and hasattr(page.tabs, "setCurrentIndex"):
                page.tabs.setCurrentIndex(subtab_index)

    # ------------------------------------------------------------------
    # Unsaved-changes markers
    # ------------------------------------------------------------------

    @staticmethod
    def _page_values(page) -> dict | None:
        """Return a config page's current values, or None if they can't be read yet."""
        try:
            return page.save()
        except Exception:
            return None

    def _watch_page_edits(self) -> None:
        """Re-check the unsaved markers whenever any input on a config page changes."""
        for page in self.pages:
            page.defaults_restored.connect(self._on_defaults_restored)
            for w in page.findChildren(QLineEdit):
                w.textChanged.connect(self._refresh_unsaved_markers)
            for w in page.findChildren(QTextEdit) + page.findChildren(QPlainTextEdit):
                w.textChanged.connect(self._refresh_unsaved_markers)
            for w in page.findChildren(QComboBox):
                w.currentIndexChanged.connect(self._refresh_unsaved_markers)
                w.editTextChanged.connect(self._refresh_unsaved_markers)
            for w in page.findChildren(QAbstractButton):
                if w.isCheckable():
                    w.toggled.connect(self._refresh_unsaved_markers)
            for w in page.findChildren(QSpinBox) + page.findChildren(QDoubleSpinBox) + page.findChildren(QSlider):
                w.valueChanged.connect(self._refresh_unsaved_markers)
            for w in page.findChildren(QDateTimeEdit):
                w.dateTimeChanged.connect(self._refresh_unsaved_markers)

    def _refresh_unsaved_markers(self, *_args) -> None:
        """Mark each sidebar item whose page differs from what's saved, and update the status text."""
        if len(self._page_snapshots) != len(self.pages):
            return
        tooltip = _t("settings.unsaved_marker_tooltip")
        self._dirty_pages = []
        for i, page in enumerate(self.pages):
            dirty = self._page_values(page) != self._page_snapshots[i]
            self.sidebar.nav_buttons[i].set_unsaved(dirty, tooltip)
            if dirty:
                self._dirty_pages.append(i)
        self._update_status_text()

    def _on_defaults_restored(self) -> None:
        """A page's Reset to Defaults saved its defaults: treat them as saved."""
        page = self.sender()
        if page in self.pages:
            values = self._page_values(page)
            self._page_snapshots[self.pages.index(page)] = values
            self._saved_snapshot.update(values or {})
        self._refresh_unsaved_markers()

    def _update_status_text(self, *_args) -> None:
        """Say what Save will do: which pages are unsaved, or that a tool page saves itself."""
        if self.stack.currentIndex() >= len(self.pages):
            text, state = _t("settings.auto_save_hint"), "auto"
        elif self._dirty_pages:
            # Button text escapes "&" as "&&" (mnemonics); show it plainly here
            names = ", ".join(self.sidebar.nav_buttons[i].text().replace("&&", "&") for i in self._dirty_pages)
            text, state = _t("settings.unsaved_pages", pages=names), "unsaved"
        else:
            text, state = _t("settings.all_saved"), "saved"
        self.lbl_status.setText(text)
        if self.lbl_status.property("state") != state:
            self.lbl_status.setProperty("state", state)
            refresh_style(self.lbl_status)

    def _check_discard_unsaved(self) -> bool:
        """Check for unsaved changes and prompt user. Returns True if safe to proceed."""
        if self._saved_snapshot and self._take_snapshot() != self._saved_snapshot:
            reply = QMessageBox.question(
                self,
                _t("settings.unsaved_title"),
                _t("settings.unsaved_message"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.No:
                return False
            self.load_settings()
        return True

    def _on_pos_clicked(self) -> None:
        """Navigate to POS/Sales view, prompting for unsaved changes."""
        if self._check_discard_unsaved():
            self.request_pos_view.emit()

    def _on_logout_clicked(self) -> None:
        """Logout, prompting for unsaved changes."""
        if self._check_discard_unsaved():
            self.logout_requested.emit()

    # ------------------------------------------------------------------
    # User / permissions
    # ------------------------------------------------------------------

    def set_user(self, user) -> None:
        """Show only the sidebar pages this user may see and reload settings on session change (#728)."""
        prev_user_id = getattr(self._current_user, "id", None)
        new_user_id = getattr(user, "id", None)

        visible = PermissionService.settings_pages(user) if user is not None else set()
        for page, button in self._page_buttons.items():
            button.setVisible(page in visible)

        self._current_user = user
        features = self._tool_views.get(10)
        if features is not None:
            features.set_user(user)

        if user is None or prev_user_id != new_user_id:
            self.load_settings()

        for i, button in enumerate(self.sidebar.nav_buttons):
            if not button.isHidden():
                current_idx = self.stack.currentIndex()
                if 0 <= current_idx < len(self.sidebar.nav_buttons):
                    if self.sidebar.nav_buttons[current_idx].isHidden():
                        self.switch_page(i)
                break

    # ------------------------------------------------------------------
    # Load / Save
    # ------------------------------------------------------------------

    def load_settings(self):
        """Load current settings into every config page and snapshot the values for dirty-checking."""
        settings = ConfigService.get_all()
        for page in self.pages:
            page.load(settings)
        self._page_snapshots = [self._page_values(page) for page in self.pages]
        self._saved_snapshot = self._take_snapshot()
        self._refresh_unsaved_markers()

    def save_all(self):
        """Validate and save all config pages, then apply the changes live.

        Checks the ADMIN_SETTINGS permission, saves through SettingsAuditService
        (which audits real tax-rate changes in the same save, or reports an
        error and changes nothing), restarts the scheduler timer if the
        auto-report toggle changed, and if theme, language, font size or
        terminal/db mode changed, asks to restart now or apply them at the
        next launch (they are never applied live, #581).
        """
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.ADMIN_SETTINGS, self):
            return

        current_config = ConfigService.get_all()
        current_lang = current_config.get("language", "en")
        current_theme = current_config.get("theme", "Dark")
        current_font_size = current_config.get("font_size", 12)

        all_settings = {}
        try:
            for page in self.pages:
                page.validate()
                all_settings.update(page.save())
        except ValueError as e:
            logger.warning("Settings validation error on %s: %s", getattr(page, "__class__", type(page)).__name__, e)
            # Show the page holding the bad field so its inline error is visible
            self.stack.setCurrentWidget(page)
            QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
            return

        warnings = [w for page in self.pages for w in getattr(page, "save_warnings", list)()]
        if warnings:
            reply = QMessageBox.warning(
                self,
                _t("common.warning"),
                "\n\n".join(warnings),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        # The service saves and writes the audit row together: a failed save logs nothing (#729)
        from cbpos.core.services.settings_audit_service import SettingsAuditService

        try:
            SettingsAuditService.save_settings(all_settings)
        except Exception:
            logger.exception("Settings save failed")
            QMessageBox.critical(self, _t("common.error"), _t("settings.save_failed"))
            return

        # Start/stop the auto-report scheduler timer live (#320) -- it used
        # to only be read once at process launch, so toggling this
        # checkbox had no effect until the next full app restart.
        if all_settings.get("auto_report_enabled") != current_config.get("auto_report_enabled"):
            from cbpos.core.services.scheduler_service import SchedulerService

            if all_settings.get("auto_report_enabled"):
                SchedulerService.start_timer()
            else:
                SchedulerService.stop_timer()

        new_theme = all_settings.get("theme", current_theme)
        new_lang = all_settings.get("language", current_lang)
        new_font_size = all_settings.get("font_size", current_font_size)

        # Theme/language/font size are only saved here, never applied live:
        # a live switch left screens whose retranslate_ui()/theme colors are
        # incomplete half-switched (#581). They apply at the next launch.
        restart_required = (
            new_theme != current_theme
            or new_lang != current_lang
            or new_font_size != current_font_size
            or all_settings.get("db_mode", "standalone") != current_config.get("db_mode", "standalone")
            or all_settings.get("terminal_mode", "standalone") != current_config.get("terminal_mode", "standalone")
        )

        self._page_snapshots = [self._page_values(page) for page in self.pages]
        self._saved_snapshot = self._take_snapshot()
        self._refresh_unsaved_markers()
        self.settings_saved.emit()

        if restart_required:
            if self._prompt_restart(get_language(), new_lang):
                return
        else:
            QMessageBox.information(
                self,
                _t("settings.saved_title"),
                _t("settings.saved_message"),
            )

        self.close_requested.emit()

    def _sale_in_progress(self) -> bool:
        """Return True if the sales screen has items in its cart.

        A payment can only be in progress with items in the cart (the
        payment dialog is modal over Sales), so this covers both.
        """
        sales_view = getattr(self.window(), "sales_view", None)
        cart = getattr(sales_view, "cart_service", None)
        return bool(cart is not None and cart.items)

    def _prompt_restart(self, old_lang: str, new_lang: str) -> bool:
        """Ask to restart now or apply the saved settings at the next launch.

        Text is shown in the old language and, if it changed, the new one too.
        Restart now is never offered while a sale is in progress.

        Args:
            old_lang: The language the app is displayed in right now.
            new_lang: The language just saved.

        Returns:
            bool: True if the app is restarting.
        """

        def both(key: str, sep: str = "\n\n") -> str:
            text = translate_in(old_lang, key)
            other = translate_in(new_lang, key)
            return text if other == text else f"{text}{sep}{other}"

        if self._sale_in_progress():
            QMessageBox.information(
                self, translate_in(old_lang, "settings.saved_title"), both("settings.restart_prompt.busy_message")
            )
            return False

        if not self._ask_restart_now(
            translate_in(old_lang, "settings.restart_prompt.title"),
            both("settings.restart_prompt.message"),
            both("settings.restart_prompt.restart_now", " / "),
            both("settings.restart_prompt.later", " / "),
        ):
            return False
        return restart_application(self.window())

    def _ask_restart_now(self, title: str, text: str, restart_label: str, later_label: str) -> bool:
        """Show the Restart now / Apply next launch box; True if Restart now was chosen."""
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Icon.Question)
        restart_btn = box.addButton(restart_label, QMessageBox.ButtonRole.AcceptRole)
        later_btn = box.addButton(later_label, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(restart_btn)
        box.setEscapeButton(later_btn)
        box.exec()
        return box.clickedButton() is restart_btn

    # ------------------------------------------------------------------
    # Responsive
    # ------------------------------------------------------------------

    def resizeEvent(self, event) -> None:
        """Auto-collapse sidebar on narrow screens."""
        super().resizeEvent(event)
        self.sidebar.handle_resize(event.size().width())
