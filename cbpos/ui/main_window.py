import logging

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.shift_service import ShiftService
from cbpos.i18n import _t, register_language_callback
from cbpos.infrastructure.hardware.scanner import BarcodeScanner
from cbpos.infrastructure.session_watchdog import SessionWatchdog
from cbpos.ui.dialogs.start_shift_dialog import StartShiftDialog
from cbpos.ui.views.login_view import LoginView
from cbpos.ui.views.management_view import ManagementView
from cbpos.ui.views.sales_view import SalesView
from cbpos.ui.views.settings_view import SettingsView

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """Top-level window: owns the view stack (login/sales/management/settings),
    the barcode scanner and session watchdog, and cross-view navigation/signal wiring.
    """

    def __init__(self):
        """Build the window chrome, hook the scanner/watchdog, and initialize all views."""
        super().__init__()
        self.setWindowTitle("")
        self.resize(1280, 800)

        # Scanner Hook
        self.scanner = BarcodeScanner(QApplication.instance(), parent=self)
        self.scanner.barcode_scanned.connect(self.on_barcode_scanned)

        # Modal Dimming Overlay Filter (#538)
        from cbpos.ui.widgets.modal_dimmer import install_modal_dimmer_filter

        install_modal_dimmer_filter()

        # Session Watchdog (0 = disabled)
        timeout = int(ConfigService.get("session_timeout_minutes") or 0)
        self.watchdog = SessionWatchdog(timeout_minutes=max(timeout, 0), parent=self)
        self.watchdog.session_expired.connect(self._on_session_expired)

        # Central Widget
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        self.main_layout = QVBoxLayout(central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        # Sync Status Bar (top-right, only visible in main/terminal mode)
        from cbpos.ui.widgets.sync_status_widget import SyncStatusWidget

        self._sync_status_bar = QWidget()
        sync_bar_layout = QHBoxLayout(self._sync_status_bar)
        sync_bar_layout.setContentsMargins(0, 0, 0, 0)
        sync_bar_layout.addStretch()
        self.sync_status = SyncStatusWidget()
        sync_bar_layout.addWidget(self.sync_status)
        self.main_layout.addWidget(self._sync_status_bar)

        # Sync server/client references (set by main.py)
        self._sync_server = None
        self._sync_client = None
        self.user = None
        self._management_view: ManagementView | None = None
        self._settings_view: SettingsView | None = None
        self._last_non_settings_widget: QWidget | None = None

        # Stack
        self.stack = QStackedWidget()
        self.main_layout.addWidget(self.stack)

        # Initialize Views
        self.init_views()

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)
        self._schedule_auto_cleanup()

    def retranslate_ui(self) -> None:
        """Update all translatable text in the window."""
        self.setWindowTitle(_t("main_window.title"))

    def init_views(self):
        """Create login/sales/management/settings views, wire their signals, and add them to the stack."""
        # 0. Login View
        self.login_view = LoginView()
        self.login_view.login_success.connect(self.on_login_success)
        self.stack.addWidget(self.login_view)

        # 1. Sales View
        self.sales_view = SalesView()
        # Connect Side Menu Signals
        self.sales_view.side_menu.management_clicked.connect(self.switch_to_management)
        self.sales_view.side_menu.documents_clicked.connect(self.switch_to_documents)
        self.sales_view.side_menu.receive_payment_clicked.connect(self.sales_view.open_receive_payment)
        self.sales_view.side_menu.reprint_receipt_clicked.connect(self.sales_view.open_reprint_receipt)
        self.sales_view.side_menu.refund_clicked.connect(self.sales_view.open_refund)
        if hasattr(self.sales_view.side_menu, "warranty_clicked") and hasattr(self.sales_view, "open_warranty_lookup"):
            self.sales_view.side_menu.warranty_clicked.connect(self.sales_view.open_warranty_lookup)
        self.sales_view.side_menu.history_clicked.connect(self.sales_view.open_sale_history)
        self.sales_view.side_menu.shift_clicked.connect(self.sales_view.open_shift_management)
        if hasattr(self.sales_view, "about_requested"):
            self.sales_view.about_requested.connect(self.open_about_dialog)
        self.sales_view.shift_closed.connect(self.logout)
        self.sales_view.printer_setup_requested.connect(self.open_hardware_settings)
        self.sales_view.side_menu.logout_clicked.connect(self.logout)
        self.sales_view.side_menu.settings_clicked.connect(self.switch_to_settings)
        self.sales_view.side_menu.fullscreen_clicked.connect(self.toggle_fullscreen)
        self.sales_view.side_menu.power_clicked.connect(self.close)
        self.stack.addWidget(self.sales_view)

        # ManagementView and SettingsView are constructed lazily on first authorized visit (#1051).
        self.stack.setCurrentWidget(self.login_view)

        # Fullscreen Shortcut
        self.shortcut_esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.shortcut_esc.activated.connect(self.exit_fullscreen)

        # Global Help & About Shortcut (distinct from Sales F1 shortcut help, #1056)
        self.shortcut_about = QShortcut(QKeySequence("Shift+F1"), self)
        self.shortcut_about.activated.connect(self._open_about_if_authenticated)

        # Track history for "Back" button
        self.last_index = 0
        self._last_non_settings_widget = self.login_view
        self.stack.currentChanged.connect(self.on_stack_changed)

    def _get_or_create_management_view(self) -> ManagementView | None:
        """Construct and wire ManagementView on first use (#1051)."""
        if self._management_view is not None:
            return self._management_view
        try:
            view = ManagementView()
            view.logout_requested.connect(self.logout)
            view.request_pos_view.connect(self._navigate_to_pos)
            view.convert_proforma_to_sale.connect(self.on_convert_proforma)
            view.open_settings_requested.connect(self.open_settings)
            if hasattr(view, "about_requested"):
                view.about_requested.connect(self.open_about_dialog)
            if self.user is not None and hasattr(view, "set_user"):
                view.set_user(self.user)
            self.stack.addWidget(view)
            self._management_view = view
            return view
        except Exception as exc:
            logger.exception("Failed to initialize ManagementView")
            QMessageBox.critical(self, _t("common.error"), str(exc))
            self._management_view = None
            return None

    def _get_or_create_settings_view(self) -> SettingsView | None:
        """Construct and wire SettingsView on first use (#1051)."""
        if self._settings_view is not None:
            return self._settings_view
        try:
            view = SettingsView()
            view.close_requested.connect(self.go_back)
            view.logout_requested.connect(self.logout)
            view.settings_saved.connect(self._apply_session_timeout)
            view.request_pos_view.connect(self._navigate_to_pos)
            if hasattr(view, "about_requested"):
                view.about_requested.connect(self.open_about_dialog)
            if self.user is not None and hasattr(view, "set_user"):
                view.set_user(self.user)
            self.stack.addWidget(view)
            self._settings_view = view
            return view
        except Exception as exc:
            logger.exception("Failed to initialize SettingsView")
            QMessageBox.critical(self, _t("common.error"), str(exc))
            self._settings_view = None
            return None

    @property
    def management_view(self) -> ManagementView | None:
        """Lazily construct and return ManagementView for callers expecting the attribute."""
        return self._get_or_create_management_view()

    @management_view.setter
    def management_view(self, value: ManagementView | None) -> None:
        self._management_view = value

    @property
    def settings_view(self) -> SettingsView | None:
        """Lazily construct and return SettingsView for callers expecting the attribute."""
        return self._get_or_create_settings_view()

    @settings_view.setter
    def settings_view(self, value: SettingsView | None) -> None:
        self._settings_view = value

    def on_stack_changed(self, index):
        """Record the last non-Settings view so Settings Back returns to it regardless of stack order."""
        widget = self.stack.widget(index)
        if widget is not None and widget is not self._settings_view:
            self.last_index = index
            self._last_non_settings_widget = widget

    def go_back(self):
        """Return to whichever view was active before switching to Settings."""
        if self._last_non_settings_widget is not None and self.stack.indexOf(self._last_non_settings_widget) >= 0:
            self.stack.setCurrentWidget(self._last_non_settings_widget)
        else:
            self.stack.setCurrentIndex(self.last_index)

    def _navigate_to_pos(self) -> None:
        """Switch to the POS/Sales view."""
        self.stack.setCurrentWidget(self.sales_view)

    def _apply_session_timeout(self) -> None:
        """Hand the saved idle-lock minutes to the running watchdog, so a change applies without a restart (#641)."""
        timeout = int(ConfigService.get("session_timeout_minutes") or 0)
        self.watchdog.set_timeout(max(timeout, 0))

    def on_login_success(self, user):
        """Start the session watchdog, propagate the logged-in user to views, and show Sales."""
        self.user = user

        # Start Watchdog
        self.watchdog.start_monitoring()

        # Pass user to views already constructed (lazy views receive user on creation, #1051)
        if self._management_view is not None and hasattr(self._management_view, "set_user"):
            self._management_view.set_user(user)

        if self._settings_view is not None and hasattr(self._settings_view, "set_user"):
            self._settings_view.set_user(user)

        if hasattr(self.sales_view, "side_menu"):
            self.sales_view.side_menu.set_user(user)

        # Switch to Sales View first (#526) -- StartShiftDialog is modal and
        # blocks synchronously, so if it opened before this the login/PIN
        # page would still be the visually active page underneath it the
        # whole time the dialog is open.
        self.stack.setCurrentWidget(self.sales_view)

        # A shift must be open before reaching Sales -- prompt for the
        # starting float if one isn't already (e.g. after a crash/relogin
        # mid-shift, the existing shift is reused instead of re-prompting).
        if ShiftService().get_current_shift(user.id) is None:
            dialog = StartShiftDialog(user.id, parent=self)
            dialog.exec()
            if (
                getattr(dialog, "_force_closing", False)
                or self.user is None
                or self.user.id != user.id
                or self.stack.currentWidget() is self.login_view
            ):
                if self.user is not None:
                    self.logout(reason="TIMEOUT")
                return

        # Check for settings recovery notices (#838)
        self._check_config_recovery_notices()

    def _check_config_recovery_notices(self) -> None:
        """Show one-time recovery notice after login if settings were damaged (#838, #875)."""
        notice = ConfigService.recovery_notice()
        if notice == "restored_from_backup":
            QMessageBox.warning(
                self,
                _t("settings.recovery_title"),
                _t("settings.recovered_from_backup"),
            )
        elif notice == "defaults_after_corruption":
            corrupt_file = ConfigService.corrupt_filename() or "settings.json.corrupt"
            QMessageBox.warning(
                self,
                _t("settings.recovery_title"),
                _t("settings.reset_after_corruption", filename=corrupt_file),
            )

        if not getattr(self, "_secrets_notice_shown", False):
            secrets = ConfigService.secrets_needing_reentry()
            if secrets:
                self._secrets_notice_shown = True
                label_map = {
                    "smtp_pass": _t("settings.shop_info.smtp_password").rstrip(": "),
                    "network_db_password": _t("settings.network.password").rstrip(": "),
                    "sync_shared_secret": _t("settings.network.sync_secret").rstrip(": "),
                }
                names = ", ".join(label_map.get(s, s) for s in secrets)
                msg_box = QMessageBox(self)
                msg_box.setIcon(QMessageBox.Icon.Warning)
                msg_box.setWindowTitle(_t("settings.recovery_title"))
                msg_box.setText(_t("settings.secrets_reentry", names=names))
                open_btn = msg_box.addButton(_t("settings.btn_open_settings"), QMessageBox.ButtonRole.AcceptRole)
                msg_box.addButton(QMessageBox.StandardButton.Ok)
                msg_box.exec()
                if msg_box.clickedButton() == open_btn:
                    target_page = 0 if "smtp_pass" in secrets else 6
                    self.open_settings(target_page)

    def _on_session_expired(self):
        """Handle session expiration signal from watchdog with TIMEOUT reason."""
        self.logout(reason="TIMEOUT")

    def logout(self, reason: str = "LOGOUT"):
        """Terminate the active session: close modal dialogs, auto-hold open cart, clear auth and return to login."""
        # 1. Close open modal and top-level dialogs
        iterations = 0
        while (w := QApplication.activeModalWidget()) is not None and iterations < 10:
            if hasattr(w, "force_close_for_session_end"):
                w.force_close_for_session_end()
            else:
                w.reject()
            if w.isVisible():
                w.close()
            iterations += 1

        for w in QApplication.topLevelWidgets():
            if isinstance(w, QDialog) and w.isVisible():
                if hasattr(w, "force_close_for_session_end"):
                    w.force_close_for_session_end()
                else:
                    w.reject()
                if w.isVisible():
                    w.close()

        # 2. Protect the cart
        held_id = None
        if hasattr(self, "sales_view") and hasattr(self.sales_view, "end_session"):
            result = self.sales_view.end_session(reason=reason)
            if result is False:
                # Failed to preserve cart; abort logout to prevent loss of items
                if hasattr(self, "watchdog") and hasattr(self.watchdog, "start_monitoring"):
                    self.watchdog.start_monitoring()
                return False
            held_id = result if isinstance(result, int) else None

        if hasattr(self, "login_view"):
            if held_id and hasattr(self.login_view, "show_held_bill_notice"):
                self.login_view.show_held_bill_notice(held_id)
            elif hasattr(self.login_view, "clear_held_bill_notice"):
                self.login_view.clear_held_bill_notice()

        # 3. End auth session
        AuthService.logout(reason=reason)

        # 4. Clear window state
        self.user = None
        settings_view = getattr(self, "_settings_view", None)
        if settings_view is not None and hasattr(settings_view, "set_user"):
            settings_view.set_user(None)
        if (
            hasattr(self, "sales_view")
            and hasattr(self.sales_view, "side_menu")
            and hasattr(self.sales_view.side_menu, "set_user")
        ):
            self.sales_view.side_menu.set_user(None)
        if hasattr(self, "watchdog") and hasattr(self.watchdog, "stop_monitoring"):
            self.watchdog.stop_monitoring()
        if hasattr(self, "stack") and hasattr(self.stack, "setCurrentWidget") and hasattr(self, "login_view"):
            self.stack.setCurrentWidget(self.login_view)
        return True

    def on_barcode_scanned(self, barcode):
        """Route a global scanner event to whichever view is currently active."""
        modal = QApplication.activeModalWidget()
        if modal is not None:
            if getattr(modal, "accepts_scans", False) and hasattr(modal, "process_barcode_external"):
                modal.process_barcode_external(barcode)
            return

        # Pass to current view
        current = self.stack.currentWidget()
        if hasattr(current, "process_barcode_external"):
            current.process_barcode_external(barcode)

    def switch_to_management(self):
        """Show the Management view for authorized users and close the Sales view's side menu."""
        user = self.user or AuthService.get_current_user()
        if user is not None and not PermissionService.can_open_management(user):
            return
        view = self._get_or_create_management_view()
        if view is None:
            return
        self.stack.setCurrentWidget(view)
        # Hide side menu in sales view if open
        self.sales_view.side_menu.setVisible(False)

    def switch_to_documents(self):
        """Show Management pre-switched to its Documents tab for authorized users."""
        user = self.user or AuthService.get_current_user()
        if user is not None and "documents" not in PermissionService.management_tabs(user):
            return
        view = self._get_or_create_management_view()
        if view is None:
            return
        self.stack.setCurrentWidget(view)
        view.switch_tab(5)  # Documents is index 5
        self.sales_view.side_menu.setVisible(False)

    def switch_to_settings(self) -> bool:
        """Show Settings for authorized users, remembering the prior non-Settings view."""
        user = self.user or AuthService.get_current_user()
        if user is not None and not PermissionService.can_open_settings(user):
            return False
        current = self.stack.currentWidget()
        if current is not None and current is not self._settings_view:
            self.last_index = self.stack.currentIndex()
            self._last_non_settings_widget = current
        view = self._get_or_create_settings_view()
        if view is None:
            return False
        self.stack.setCurrentWidget(view)
        # Hide side menu in sales view if open
        self.sales_view.side_menu.setVisible(False)
        return True

    def _open_about_if_authenticated(self) -> None:
        """Open AboutDialog via Shift+F1 for any authenticated screen outside LoginView (#1056)."""
        if hasattr(self, "login_view") and self.stack.currentWidget() is self.login_view:
            return
        self.open_about_dialog()

    def open_about_dialog(self) -> None:
        """Open the Help & About dialog."""
        from cbpos.ui.dialogs.about_dialog import AboutDialog

        if hasattr(self.sales_view, "side_menu") and self.sales_view.side_menu.isVisible():
            self.sales_view.side_menu.setVisible(False)
            self.sales_view.side_menu.clear_active()

        dialog = AboutDialog(self)
        dialog.exec()

    def open_settings(self, page_index: int = 0, subtab_index: int | None = None) -> None:
        """Show Settings on a specific page index and optional subtab (#875, #882)."""
        if not self.switch_to_settings():
            return
        if self._settings_view is not None and hasattr(self._settings_view, "switch_page"):
            self._settings_view.switch_page(page_index, subtab_index=subtab_index)

    def open_hardware_settings(self) -> None:
        """Show Settings on its Hardware page (from the Sales no-printer notice)."""
        self.open_settings(SettingsView.HARDWARE_PAGE)

    def toggle_fullscreen(self):
        """Toggle between fullscreen and normal window state."""
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
            # Optional: Show notification/toast here
            logger.info(_t("main_window.fullscreen_hint"))

    def on_convert_proforma(self, cart_data: dict) -> None:
        """Handle proforma-to-sale conversion by loading items into the SalesView cart."""
        from decimal import Decimal

        # Clear existing cart and customer -- routed through the view's own
        # clear_customer() (not cart_service directly) so the action panel
        # display and self.customer stay in sync with cart_service instead
        # of silently keeping whatever customer was selected before this
        # conversion started.
        self.sales_view.cart_service.clear()
        self.sales_view.clear_customer()

        # Load proforma items into cart
        for item in cart_data.get("items", []):
            product = item.get("product")
            qty = Decimal(str(item.get("quantity", 1)))
            if product:
                self.sales_view.cart_service.add_item(product, qty)

        # Set customer if specified -- via the view's own set_customer() so
        # the action panel actually shows who the proforma was for, instead
        # of the customer being attached to cart_service (for pricing) while
        # the display and self.customer (used for the resulting Sale's own
        # customer_id) stayed on Walk-in.
        if cart_data.get("customer_id"):
            from cbpos.core.services.customer_service import CustomerService

            customer = CustomerService().get_customer(cart_data["customer_id"])
            if customer:
                self.sales_view.set_customer(customer)

        # Store proforma_id for marking as converted after sale completes
        self.sales_view._pending_proforma_id = cart_data.get("proforma_id")

        # Switch to SalesView
        self.stack.setCurrentWidget(self.sales_view)
        self.sales_view.update_cart_display()

    def closeEvent(self, event) -> None:
        """Warn about an active cart, auto-backup on close if enabled, stop sync threads."""
        cart_items = self.sales_view.cart_service.items
        if cart_items:
            from PyQt6.QtWidgets import QMessageBox

            box = QMessageBox(self)
            box.setWindowTitle(_t("main_window.exit_confirm_title"))
            box.setText(_t("main_window.exit_confirm_message", count=len(cart_items)))
            box.setIcon(QMessageBox.Icon.Warning)
            hold_btn = box.addButton(_t("main_window.exit_hold_and_exit"), QMessageBox.ButtonRole.AcceptRole)
            box.addButton(_t("main_window.exit_without_saving"), QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = box.addButton(_t("main_window.exit_cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()

            clicked = box.clickedButton()
            if clicked is cancel_btn:
                event.ignore()
                return
            if clicked is hold_btn:
                if not self.sales_view.hold_bill():
                    event.ignore()
                    return

        # Detach global scanner filter before teardown
        if hasattr(self, "scanner") and self.scanner is not None:
            self.scanner.detach()

        # Stop sync server/client
        if self._sync_server:
            self._sync_server.stop()
        if self._sync_client:
            self._sync_client.stop()

        # Stop the shared print/drawer worker thread (if one was ever
        # started) -- QThread aborts the process if destroyed while still
        # running, so it must be joined before the app exits.
        from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

        PrintWorker.shutdown()

        # Same for report jobs (run/export/print/email) still going (#643).
        from cbpos.ui.workers import wait_for_background_jobs

        wait_for_background_jobs()

        if ConfigService.get("auto_backup_on_close"):
            self._auto_backup_on_close()
        super().closeEvent(event)

    def _schedule_auto_cleanup(self) -> None:
        """Finish any pending retention check off the UI thread at next startup."""
        from cbpos.core.services.backup_service import BackupService
        from cbpos.ui.workers import BackupCleanupWorker, start_background_job

        if not ConfigService.get("auto_backup_on_close") or not BackupService.is_supported():
            return
        backup_dir = ConfigService.get("backup_dir") or BackupService.get_default_backup_dir()
        try:
            keep = int(ConfigService.get("backup_retention_count") or 5)
        except (TypeError, ValueError):
            return
        start_background_job(BackupCleanupWorker(backup_dir, keep, deferred_auto=True))

    def _auto_backup_on_close(self) -> None:
        """Make the automatic backup with the shop backup password (#619).

        With no backup password set nothing is written -- an archive nobody
        can open is worse than none -- and the user is told why.
        """
        try:
            from cbpos.core.services.backup_service import BackupService

            if not BackupService.is_supported():
                logging.getLogger(__name__).info("Auto-backup on close skipped: network database mode")
                return

            backup_dir = ConfigService.get("backup_dir") or BackupService.get_default_backup_dir()
            keep = int(ConfigService.get("backup_retention_count") or 5)
            if BackupService.run_auto_backup(backup_dir, keep, defer_cleanup=True) is None:
                from PyQt6.QtWidgets import QMessageBox

                QMessageBox.warning(
                    self,
                    _t("main_window.auto_backup_skipped_title"),
                    _t("main_window.auto_backup_skipped_msg"),
                )
        except Exception:
            logging.getLogger(__name__).exception("Auto-backup on close failed")

    def exit_fullscreen(self):
        """Leave fullscreen mode if currently fullscreen (bound to the Escape shortcut)."""
        if self.isFullScreen():
            self.showNormal()

    def changeEvent(self, event) -> None:
        """Handle window state changes, e.g. recompute layouts on restore."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and not self.isMinimized():
            current = self.stack.currentWidget()
            if current is not None:
                if current.layout() is not None:
                    current.layout().activate()
                if hasattr(current, "sidebar") and hasattr(current.sidebar, "handle_resize"):
                    w = current.width()
                    if w > 0:
                        current.sidebar.handle_resize(w)
