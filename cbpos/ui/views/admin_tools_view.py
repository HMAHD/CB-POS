"""
Admin Tools view — embedded in Settings view.

Provides a tabbed interface for admin diagnostic tools:
- Database: file info, SQLite version, table row counts
- Error Logs: view/filter/export application warning & error logs
- Hardware: test receipt printer, cash drawer, barcode scanner
"""

import logging
import time
from datetime import datetime
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cbpos.config import Config
from cbpos.core.constants.hardware import DRAWER_PINS, PrinterType
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.error_log_service import ErrorLogService
from cbpos.core.services.hardware_test_service import HardwareTestResult, HardwareTestService
from cbpos.core.services.maintenance_service import MaintenanceService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.formatters import format_number, format_relative_time
from cbpos.i18n import _t, register_language_callback
from cbpos.infrastructure.hardware.escpos_driver import drawer_pin_setting
from cbpos.ui.constants import SPACING_SM
from cbpos.ui.dialogs.log_detail_dialog import LogDetailDialog
from cbpos.ui.hardware_test_feedback import set_hardware_test_status, show_hardware_test_result
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, NEUTRAL, WARNING, status_color
from cbpos.ui.utils.style_helpers import set_status_class
from cbpos.ui.widgets.pagination_widget import PaginationWidget
from cbpos.ui.widgets.status_pill_delegate import StatusPillDelegate, set_status_pill
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)

logger = logging.getLogger(__name__)

_PRINTER_TYPE_KEYS = {
    PrinterType.WIN32: "printer.type_win32",
    PrinterType.NETWORK: "printer.type_network",
    PrinterType.USB: "printer.type_usb",
}

# Log level -> palette meaning. Only the Level cell is coloured: tinting
# whole rows made the log hard to read in both themes (#559).
_LEVEL_MEANINGS = {
    "WARNING": WARNING,
    "ERROR": DANGER,
    "CRITICAL": DANGER,
}


class AdminToolsView(QWidget):
    """Tabbed view for database info, error logs, and hardware testing."""

    def __init__(self) -> None:
        """Build the Database, Error Logs, and Hardware tabs."""
        super().__init__()
        self._current_log_entries: list = []
        self._printer_worker = None
        self._drawer_worker = None
        self._init_ui()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

    def showEvent(self, event) -> None:
        """Refresh data when the view becomes visible."""
        super().showEvent(event)
        self._load_db_info()
        self._load_logs()
        self._load_printer_info()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        self.lbl_title = QLabel()
        self.lbl_title.setProperty("class", "dialog-title")
        layout.addWidget(self.lbl_title)

        # Version + update check row
        version_layout = QHBoxLayout()
        version_layout.setSpacing(12)

        self.lbl_subtitle = QLabel()
        self.lbl_subtitle.setProperty("class", "muted")
        version_layout.addWidget(self.lbl_subtitle, 1)

        version_lbl = QLabel(f"v{Config.VERSION}")
        version_lbl.setProperty("class", "muted")
        version_layout.addWidget(version_lbl)

        self.btn_update = QPushButton()
        self.btn_update.setMinimumWidth(160)
        self.btn_update.clicked.connect(self._check_for_updates)
        version_layout.addWidget(self.btn_update)

        layout.addLayout(version_layout)

        self.tabs = QTabWidget()
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.addTab(self._make_scrollable(self._build_database_tab()), "")
        self.tabs.addTab(self._build_logs_tab(), "")
        self.tabs.addTab(self._make_scrollable(self._build_hardware_tab()), "")
        layout.addWidget(self.tabs, 1)

    @staticmethod
    def _make_scrollable(widget: QWidget) -> QScrollArea:
        """Wrap tab contents in a borderless scroll area for 1366x768 screens (#587)."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(widget)
        return scroll

    def _check_for_updates(self) -> None:
        """Manually trigger an update check (non-silent — shows result either way)."""
        from cbpos.ui.dialogs.update_dialog import check_for_updates_async

        self._update_thread = check_for_updates_async(parent=self, silent=False, button=self.btn_update)

    # ── Database Tab ─────────────────────────────────────────────────────

    def _build_database_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 16, 8, 8)
        layout.setSpacing(12)

        # Database File group
        self.grp_file = QGroupBox()
        file_layout = QFormLayout(self.grp_file)
        file_layout.setVerticalSpacing(10)
        file_layout.setHorizontalSpacing(20)

        path_layout = QHBoxLayout()
        path_layout.setSpacing(8)

        self.lbl_db_path = QLabel("--")
        self.lbl_db_path.setWordWrap(True)
        # QFormLayout can't compute a wrapped QLabel's sizeHint correctly
        # at layout time (chicken/egg: the wrap depends on the width it
        # hasn't been given yet), so without an explicit minimum only the
        # first fragment of a real path ever painted.
        self.lbl_db_path.setMinimumWidth(350)
        self.lbl_db_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path_layout.addWidget(self.lbl_db_path, 1)

        self.btn_copy_db_path = QPushButton()
        self.btn_copy_db_path.setMinimumWidth(100)
        self.btn_copy_db_path.clicked.connect(self._copy_db_path)
        path_layout.addWidget(self.btn_copy_db_path)

        self.btn_open_db_folder = QPushButton()
        self.btn_open_db_folder.setMinimumWidth(110)
        self.btn_open_db_folder.clicked.connect(self._open_db_folder)
        path_layout.addWidget(self.btn_open_db_folder)

        self.lbl_db_path_label = QLabel()
        file_layout.addRow(self.lbl_db_path_label, path_layout)

        self.lbl_db_size = QLabel("--")
        self.lbl_db_size.setProperty("class", "bold")
        self.lbl_db_size.setMinimumHeight(self.fontMetrics().height() + 8)
        self.lbl_db_size_label = QLabel()
        file_layout.addRow(self.lbl_db_size_label, self.lbl_db_size)

        self.lbl_db_modified = QLabel("--")
        self.lbl_db_modified.setMinimumHeight(self.fontMetrics().height() + 8)
        self.lbl_db_modified_label = QLabel()
        file_layout.addRow(self.lbl_db_modified_label, self.lbl_db_modified)

        self.lbl_sqlite_version = QLabel("--")
        self.lbl_sqlite_version.setMinimumHeight(self.fontMetrics().height() + 8)
        self.lbl_sqlite_version_label = QLabel()
        file_layout.addRow(self.lbl_sqlite_version_label, self.lbl_sqlite_version)

        layout.addWidget(self.grp_file)

        # Table Row Counts group
        self.grp_tables = QGroupBox()
        tables_layout = QVBoxLayout(self.grp_tables)

        self.table_counts = QTableWidget()
        self.table_counts.setColumnCount(2)
        self.table_counts.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_counts.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_counts.setAlternatingRowColors(True)
        self.table_counts.verticalHeader().setVisible(False)

        header = self.table_counts.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        attach_table_empty_state(self.table_counts, Icons.ADMIN_TOOLS, "common.no_items")
        tables_layout.addWidget(self.table_counts)

        layout.addWidget(self.grp_tables, 1)

        # Refresh / Integrity Check buttons
        btn_layout = QHBoxLayout()
        self.btn_db_refresh = QPushButton()
        self.btn_db_refresh.setProperty("class", "accent")
        self.btn_db_refresh.setMinimumWidth(120)
        self.btn_db_refresh.clicked.connect(self._load_db_info)
        btn_layout.addWidget(self.btn_db_refresh)

        self.btn_check_integrity = QPushButton()
        self.btn_check_integrity.setProperty("class", "accent")
        self.btn_check_integrity.setMinimumWidth(180)
        self.btn_check_integrity.clicked.connect(self._check_integrity)
        btn_layout.addWidget(self.btn_check_integrity)

        self.btn_reload_catalog = QPushButton()
        self.btn_reload_catalog.setMinimumWidth(180)
        self.btn_reload_catalog.clicked.connect(self._reload_catalog)
        self.btn_reload_catalog.setVisible(ConfigService.get("terminal_mode") == "terminal")
        btn_layout.addWidget(self.btn_reload_catalog)

        self.lbl_integrity_status = QLabel("")
        self.lbl_integrity_status.setWordWrap(True)
        btn_layout.addWidget(self.lbl_integrity_status, 1)

        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        return tab

    def _load_db_info(self) -> None:
        """Load database information into the Database tab."""
        try:
            info = MaintenanceService.get_full_database_info()
            self.lbl_db_path.setText(info.get("path", "--"))
            self.lbl_db_size.setText(info.get("size", "--"))
            last_mod = info.get("last_modified")
            if last_mod and last_mod != "--":
                rel_mod = format_relative_time(last_mod)
                self.lbl_db_modified.setText(f"{rel_mod} ({last_mod})")
                self.lbl_db_modified.setToolTip(str(last_mod))
            else:
                self.lbl_db_modified.setText(info.get("last_modified", "--"))
                self.lbl_db_modified.setToolTip("")
            self.lbl_sqlite_version.setText(info.get("sqlite_version", "--"))

            tables = info.get("tables", [])
            with batch_table_update(self.table_counts):
                self.table_counts.setRowCount(len(tables))
                set_item = self.table_counts.setItem
                TableItem = QTableWidgetItem
                num_align = NUMERIC_ALIGNMENT
                fmt_num = format_number
                for row, t in enumerate(tables):
                    set_item(row, 0, TableItem(t["name"]))
                    rows_item = TableItem(fmt_num(t["rows"], 0))
                    rows_item.setTextAlignment(num_align)
                    set_item(row, 1, rows_item)
        except Exception as e:
            logger.warning("Could not load full DB info: %s", e)

    def _check_integrity(self) -> None:
        """Run PRAGMA integrity_check in a background thread.

        Reuses the same IntegrityCheckWorker already wired up on the
        Data Safety screen's Maintenance section, rather than
        duplicating it -- only the call site here was missing (#344).
        """
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        user = check_permission_with_override(Permissions.ADMIN_TOOLS, self)
        if not user:
            return

        self.btn_check_integrity.setEnabled(False)
        self.btn_check_integrity.setText(_t("admin_tools.db_integrity_checking"))
        self.lbl_integrity_status.setText("")

        from cbpos.ui.workers import IntegrityCheckWorker

        self._integrity_worker = IntegrityCheckWorker()
        self._integrity_worker.result.connect(self._on_integrity_check_finished)
        self._integrity_worker.start()

    def _on_integrity_check_finished(self, ok: bool, message: str) -> None:
        self.btn_check_integrity.setEnabled(True)
        self.btn_check_integrity.setText(_t("admin_tools.db_btn_check_integrity"))
        if ok:
            set_status_class(self.lbl_integrity_status, "credit", _t("admin_tools.db_integrity_passed"))
        else:
            set_status_class(
                self.lbl_integrity_status,
                "debit",
                _t("admin_tools.db_integrity_failed", message=message),
            )

    def _reload_catalog(self) -> None:
        """Trigger a full catalog replacement from the Main PC (#871)."""
        reply = QMessageBox.question(
            self,
            _t("sync.reload_catalog_title"),
            _t("sync.reload_catalog_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.btn_reload_catalog.setEnabled(False)

        win = self.window()
        sync_client = getattr(win, "_sync_client", None)
        if sync_client is None:
            app_win = QApplication.activeWindow()
            sync_client = getattr(app_win, "_sync_client", None)

        if sync_client is not None and sync_client.isRunning():
            self._pending_reload_client = sync_client
            sync_client.catalog_reloaded.connect(self._on_catalog_reloaded)
            sync_client.request_full_catalog_sync()
        else:
            self._start_reload_worker()

    def _start_reload_worker(self) -> None:
        from cbpos.ui.workers import ReloadCatalogWorker

        terminal_id = ConfigService.get("terminal_id") or "TERM-01"
        server_address = ConfigService.get("main_pc_address") or ""
        shared_secret = ConfigService.get("sync_shared_secret") or ""

        self._reload_worker = ReloadCatalogWorker(terminal_id, server_address, shared_secret)
        self._reload_worker.finished_result.connect(self._on_catalog_reloaded)
        self._reload_worker.start()

    def _on_catalog_reloaded(self, ok: bool, error: str) -> None:
        self.btn_reload_catalog.setEnabled(True)
        if hasattr(self, "_pending_reload_client") and self._pending_reload_client:
            try:
                self._pending_reload_client.catalog_reloaded.disconnect(self._on_catalog_reloaded)
            except Exception:
                pass
            self._pending_reload_client = None

        if ok:
            QMessageBox.information(
                self,
                _t("sync.reload_catalog_title"),
                _t("sync.reload_catalog_success"),
            )
            self._load_db_info()
        else:
            QMessageBox.warning(
                self,
                _t("sync.reload_catalog_title"),
                f"Catalog reload failed ({error}).",
            )

    def _copy_db_path(self) -> None:
        """Copy the database file path to clipboard."""
        path = self.lbl_db_path.text().strip()
        if path and path != "--":
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(path)

    def _open_db_folder(self) -> None:
        """Open the directory containing the database in the file explorer."""
        text = self.lbl_db_path.text().strip()
        if not text or text == "--":
            return
        path = Path(text)
        folder = path.parent if path.is_file() or not path.is_dir() else path
        if folder.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ── Error Logs Tab ───────────────────────────────────────────────────

    def _build_logs_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 16, 8, 8)
        layout.setSpacing(12)

        # Filter bar
        filter_layout = QHBoxLayout()
        filter_layout.setSpacing(8)

        self.lbl_level = QLabel()
        self.lbl_level.setProperty("class", "muted")
        filter_layout.addWidget(self.lbl_level)

        self.combo_log_level = QComboBox()
        self.combo_log_level.addItem(_t("admin_tools.logs_level_all"), "All")
        for level in ("WARNING", "ERROR", "CRITICAL"):
            self.combo_log_level.addItem(level, level)
        self.combo_log_level.setMinimumWidth(120)
        self.combo_log_level.currentIndexChanged.connect(self._load_logs)
        filter_layout.addWidget(self.combo_log_level)

        from cbpos.ui.widgets.date_range_picker import DateRangePicker

        self.lbl_from = QLabel()
        self.lbl_to = QLabel()

        self.log_date_picker = DateRangePicker(
            self,
            default_preset="last_30_days",
        )
        self.date_log_from = self.log_date_picker.start_date_edit
        self.date_log_to = self.log_date_picker.end_date_edit
        self.log_date_picker.range_changed.connect(lambda *_: self._load_logs())
        filter_layout.addWidget(self.log_date_picker)

        self.input_log_search = QLineEdit()
        self.input_log_search.setMinimumWidth(160)
        self.input_log_search.returnPressed.connect(self._load_logs)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._load_logs)
        self.input_log_search.textChanged.connect(self._search_timer.start)
        filter_layout.addWidget(self.input_log_search)

        self.btn_apply = QPushButton()
        self.btn_apply.setProperty("class", "accent")
        self.btn_apply.setMinimumWidth(90)
        self.btn_apply.clicked.connect(self._load_logs)
        filter_layout.addWidget(self.btn_apply)

        filter_layout.addStretch()
        layout.addLayout(filter_layout)

        # Stats label (spaced so it never crowds or overlaps dividers)
        self.lbl_log_stats = QLabel("")
        self.lbl_log_stats.setProperty("class", "muted")
        layout.addSpacing(SPACING_SM)
        layout.addWidget(self.lbl_log_stats)
        layout.addSpacing(SPACING_SM)

        # Log table
        self.log_table = QTableWidget()
        self.log_table.setColumnCount(4)
        self.log_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.log_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.log_table.setAlternatingRowColors(True)
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.itemSelectionChanged.connect(self._on_log_selection_changed)
        self.log_table.doubleClicked.connect(self._open_log_detail_dialog)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.log_table).activated.connect(self._open_log_detail_dialog)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self.log_table).activated.connect(self._open_log_detail_dialog)

        configure_table_columns(
            self.log_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Interactive,
                1: QHeaderView.ResizeMode.Interactive,
                2: QHeaderView.ResizeMode.Interactive,
                3: QHeaderView.ResizeMode.Stretch,
            },
        )
        self.log_table.setColumnWidth(0, 160)
        self.log_table.setColumnWidth(1, 80)
        self.log_table.setColumnWidth(2, 200)
        self.log_table.setItemDelegateForColumn(1, StatusPillDelegate(self.log_table))
        self.empty_logs_state = attach_table_empty_state(self.log_table, Icons.ADMIN_TOOLS, "common.no_items")

        layout.addWidget(self.log_table, 1)

        # Pagination
        self.log_pagination = PaginationWidget()
        self.log_pagination.page_changed.connect(self._on_log_page_changed)
        layout.addWidget(self.log_pagination)

        # Bottom buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        self.btn_view_details = QPushButton()
        self.btn_view_details.setEnabled(False)
        self.btn_view_details.clicked.connect(self._open_log_detail_dialog)
        btn_layout.addWidget(self.btn_view_details)

        self.btn_export = QPushButton()
        self.btn_export.clicked.connect(self._export_logs)
        btn_layout.addWidget(self.btn_export)

        self.btn_clear = QPushButton()
        self.btn_clear.setProperty("class", "secondary")
        self.btn_clear.clicked.connect(self._clear_logs)
        btn_layout.addWidget(self.btn_clear)

        self.btn_refresh_logs = QPushButton()
        self.btn_refresh_logs.clicked.connect(self._load_logs)
        btn_layout.addWidget(self.btn_refresh_logs)

        btn_layout.addStretch()

        self.lbl_log_count = QLabel("")
        self.lbl_log_count.setProperty("class", "muted")
        btn_layout.addWidget(self.lbl_log_count)

        layout.addLayout(btn_layout)

        return tab

    def _load_logs(self) -> None:
        """Load and display log entries based on current filters."""
        try:
            level = self.combo_log_level.currentData()
            if level == "All":
                level = None

            date_from = datetime(
                self.date_log_from.date().year(),
                self.date_log_from.date().month(),
                self.date_log_from.date().day(),
            )
            date_to = datetime(
                self.date_log_to.date().year(),
                self.date_log_to.date().month(),
                self.date_log_to.date().day(),
            )
            search = self.input_log_search.text().strip() or None

            entries = ErrorLogService.read_logs(level=level, date_from=date_from, date_to=date_to, search=search)
            self._current_log_entries = entries

            self.log_pagination.set_total(len(entries))
            self._populate_log_page()

            self.lbl_log_count.setText(_t("admin_tools.logs_entries_count", count=len(entries)))

            # Update stats
            stats = ErrorLogService.get_log_stats()
            log_size = ErrorLogService.get_total_log_size()
            self.lbl_log_stats.setText(
                _t(
                    "admin_tools.logs_stats",
                    warnings=stats["WARNING"],
                    errors=stats["ERROR"],
                    critical=stats["CRITICAL"],
                    size=log_size,
                )
            )
        except Exception as e:
            logger.warning("Could not load logs: %s", e)

    def _populate_log_page(self) -> None:
        """Populate the log table with entries for the current page."""
        entries = self._current_log_entries
        page_entries = self.log_pagination.get_page_slice(entries)

        with batch_table_update(self.log_table):
            self.log_table.setRowCount(len(page_entries))

            set_item = self.log_table.setItem
            TableItem = QTableWidgetItem
            level_meanings = _LEVEL_MEANINGS
            neutral_meaning = NEUTRAL
            pill_setter = set_status_pill
            get_color = status_color

            for row, entry in enumerate(page_entries):
                time_item = TableItem(entry["timestamp"])
                level_str = entry["level"]
                level_item = TableItem(level_str)
                source_item = TableItem(entry["source"])

                raw_message = entry.get("message", "")
                first_line = raw_message.split("\n", 1)[0]
                msg_item = TableItem(first_line)
                msg_item.setToolTip(raw_message)

                meaning = level_meanings.get(level_str, neutral_meaning)
                pill_setter(level_item, level_str, meaning)
                if meaning:
                    level_item.setForeground(get_color(meaning))

                if level_str == "CRITICAL":
                    font = level_item.font()
                    font.setBold(True)
                    level_item.setFont(font)

                set_item(row, 0, time_item)
                set_item(row, 1, level_item)
                set_item(row, 2, source_item)
                set_item(row, 3, msg_item)

        if hasattr(self, "btn_view_details"):
            self.btn_view_details.setEnabled(False)

    def _on_log_selection_changed(self) -> None:
        """Enable or disable View Details button based on selection."""
        selection_model = self.log_table.selectionModel()
        selected_rows = selection_model.selectedRows() if selection_model is not None else []
        has_selection = bool(selected_rows and selected_rows[0].row() >= 0)
        if hasattr(self, "btn_view_details"):
            self.btn_view_details.setEnabled(has_selection)

    def _open_log_detail_dialog(self) -> None:
        """Open modal dialog showing full details and traceback for selected log entry."""
        selection_model = self.log_table.selectionModel()
        selected_rows = selection_model.selectedRows() if selection_model is not None else []
        if not selected_rows:
            return
        row = selected_rows[0].row()
        page_entries = self.log_pagination.get_page_slice(self._current_log_entries)
        if 0 <= row < len(page_entries):
            entry = page_entries[row]
            dialog = LogDetailDialog(entry, parent=self)
            dialog.exec()

    def _on_log_page_changed(self, _page: int) -> None:
        self._populate_log_page()

    def _export_logs(self) -> None:
        """Export displayed log entries to a text file."""
        entries = self._current_log_entries
        if not entries:
            QMessageBox.information(
                self,
                _t("admin_tools.logs_no_entries"),
                _t("admin_tools.logs_no_entries_msg"),
            )
            return

        filepath, _ = QFileDialog.getSaveFileName(
            self, _t("admin_tools.logs_export_title"), "cbpos_logs.txt", "Text Files (*.txt)"
        )
        if not filepath:
            return

        try:
            ErrorLogService.export_logs(filepath, entries)
            QMessageBox.information(
                self,
                _t("admin_tools.logs_export_complete"),
                _t("admin_tools.logs_export_complete_msg", count=len(entries), path=filepath),
            )
        except Exception as e:
            QMessageBox.critical(
                self,
                _t("admin_tools.logs_export_failed"),
                _t("admin_tools.logs_export_failed_msg", error=e),
            )

    def _clear_logs(self) -> None:
        """Clear all log files after confirmation."""
        reply = QMessageBox.question(
            self,
            _t("admin_tools.logs_clear_title"),
            _t("admin_tools.logs_clear_msg"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            ErrorLogService.clear_logs()
            self._load_logs()
        except Exception as e:
            QMessageBox.critical(
                self,
                _t("common.error"),
                _t("admin_tools.logs_clear_error", error=e),
            )

    # ── Hardware Tab ─────────────────────────────────────────────────────

    def _build_hardware_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 16, 8, 8)
        layout.setSpacing(12)

        # Printer Configuration group
        self.grp_config = QGroupBox()
        config_box_layout = QVBoxLayout(self.grp_config)
        config_box_layout.setContentsMargins(14, 18, 14, 14)
        config_box_layout.setSpacing(12)

        # Device Overview Cards (Receipt Printer & A4 / Reports Printer)
        devices_row = QHBoxLayout()
        devices_row.setSpacing(12)

        # Card 1: Receipt Printer Card
        card_receipt = QFrame()
        card_receipt.setObjectName("StatCard")
        receipt_layout = QVBoxLayout(card_receipt)
        receipt_layout.setContentsMargins(14, 12, 14, 12)
        receipt_layout.setSpacing(8)

        rcpt_hdr = QHBoxLayout()
        rcpt_hdr.setSpacing(8)
        rcpt_icon = QLabel()
        rcpt_icon.setPixmap(Icons.get(Icons.PRINT, ThemeService.get_accent_color()).pixmap(20, 20))
        rcpt_hdr.addWidget(rcpt_icon)
        self.lbl_hw_receipt_label = QLabel()
        self.lbl_hw_receipt_label.setObjectName("StatLabel")
        rcpt_hdr.addWidget(self.lbl_hw_receipt_label, 1)
        receipt_layout.addLayout(rcpt_hdr)

        self.lbl_hw_receipt = QLabel("--")
        self.lbl_hw_receipt.setObjectName("AdminHardwareHeading")
        self.lbl_hw_receipt.setMinimumHeight(self.fontMetrics().height() + 8)
        receipt_layout.addWidget(self.lbl_hw_receipt)

        rcpt_grid = QGridLayout()
        rcpt_grid.setHorizontalSpacing(10)
        rcpt_grid.setVerticalSpacing(4)

        self.lbl_hw_type_label = QLabel()
        self.lbl_hw_type_label.setProperty("class", "muted")
        self.lbl_hw_type = QLabel("--")
        self.lbl_hw_type.setMinimumHeight(self.fontMetrics().height() + 8)
        rcpt_grid.addWidget(self.lbl_hw_type_label, 0, 0)
        rcpt_grid.addWidget(self.lbl_hw_type, 0, 1)

        self.lbl_hw_path_label = QLabel()
        self.lbl_hw_path_label.setProperty("class", "muted")
        self.lbl_hw_path = QLabel("--")
        self.lbl_hw_path.setMinimumHeight(self.fontMetrics().height() + 8)
        rcpt_grid.addWidget(self.lbl_hw_path_label, 1, 0)
        rcpt_grid.addWidget(self.lbl_hw_path, 1, 1)

        self.lbl_hw_paper_label = QLabel()
        self.lbl_hw_paper_label.setProperty("class", "muted")
        self.lbl_hw_paper = QLabel("--")
        self.lbl_hw_paper.setMinimumHeight(self.fontMetrics().height() + 8)
        rcpt_grid.addWidget(self.lbl_hw_paper_label, 2, 0)
        rcpt_grid.addWidget(self.lbl_hw_paper, 2, 1)

        receipt_layout.addLayout(rcpt_grid)
        devices_row.addWidget(card_receipt, 1)

        # Card 2: A4 / Documents Printer Card
        card_a4 = QFrame()
        card_a4.setObjectName("StatCard")
        a4_layout = QVBoxLayout(card_a4)
        a4_layout.setContentsMargins(14, 12, 14, 12)
        a4_layout.setSpacing(8)

        a4_hdr = QHBoxLayout()
        a4_hdr.setSpacing(8)
        a4_icon = QLabel()
        a4_icon.setPixmap(Icons.get(Icons.DOCUMENTS, ThemeService.get_accent_color()).pixmap(20, 20))
        a4_hdr.addWidget(a4_icon)
        self.lbl_hw_a4_label = QLabel()
        self.lbl_hw_a4_label.setObjectName("StatLabel")
        a4_hdr.addWidget(self.lbl_hw_a4_label, 1)
        a4_layout.addLayout(a4_hdr)

        self.lbl_hw_a4 = QLabel("--")
        self.lbl_hw_a4.setObjectName("AdminHardwareHeading")
        self.lbl_hw_a4.setMinimumHeight(self.fontMetrics().height() + 8)
        a4_layout.addWidget(self.lbl_hw_a4)

        a4_sub = QVBoxLayout()
        a4_sub.setSpacing(4)
        lbl_a4_hint = QLabel(_t("admin_tools.default_print_spooler"))
        lbl_a4_hint.setProperty("class", "muted")
        a4_sub.addWidget(lbl_a4_hint)
        a4_layout.addLayout(a4_sub)
        a4_layout.addStretch(1)

        devices_row.addWidget(card_a4, 1)
        config_box_layout.addLayout(devices_row)

        # Notice callout clarifying read-only nature with Settings -> Hardware hint
        hint_frame = QFrame()
        hint_frame.setObjectName("PrinterNotice")
        hint_layout = QHBoxLayout(hint_frame)
        hint_layout.setContentsMargins(12, 8, 12, 8)
        hint_layout.setSpacing(10)

        hint_icon = QLabel()
        hint_icon.setPixmap(Icons.get(Icons.INFO, ThemeService.get_accent_color()).pixmap(18, 18))
        hint_layout.addWidget(hint_icon)

        self.lbl_hw_config_hint = QLabel()
        self.lbl_hw_config_hint.setProperty("class", "muted")
        self.lbl_hw_config_hint.setWordWrap(True)
        hint_layout.addWidget(self.lbl_hw_config_hint, 1)

        config_box_layout.addWidget(hint_frame)
        layout.addWidget(self.grp_config)

        # Receipt Printer Test group
        self.grp_printer = QGroupBox()
        printer_layout = QVBoxLayout(self.grp_printer)
        printer_layout.setSpacing(8)

        self.lbl_printer_desc = QLabel()
        self.lbl_printer_desc.setProperty("class", "muted")
        self.lbl_printer_desc.setWordWrap(True)
        printer_layout.addWidget(self.lbl_printer_desc)

        printer_btn_row = QHBoxLayout()
        self.btn_test_printer = QPushButton()
        self.btn_test_printer.setProperty("class", "accent")
        self.btn_test_printer.setMinimumWidth(180)
        self.btn_test_printer.clicked.connect(self._test_printer)
        printer_btn_row.addWidget(self.btn_test_printer)

        self.lbl_printer_status = QLabel("")
        self.lbl_printer_status.setWordWrap(True)
        self.lbl_printer_status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        printer_btn_row.addWidget(self.lbl_printer_status, 1)

        printer_layout.addLayout(printer_btn_row)
        layout.addWidget(self.grp_printer)

        # Cash Drawer Test group
        self.grp_drawer = QGroupBox()
        drawer_layout = QVBoxLayout(self.grp_drawer)
        drawer_layout.setSpacing(8)

        self.lbl_drawer_desc = QLabel()
        self.lbl_drawer_desc.setProperty("class", "muted")
        self.lbl_drawer_desc.setWordWrap(True)
        drawer_layout.addWidget(self.lbl_drawer_desc)

        drawer_btn_row = QHBoxLayout()
        self.btn_test_drawer = QPushButton()
        self.btn_test_drawer.setProperty("class", "accent")
        self.btn_test_drawer.setMinimumWidth(180)
        self.btn_test_drawer.clicked.connect(self._test_drawer)
        drawer_btn_row.addWidget(self.btn_test_drawer)

        # Drawer kick pin for this test (2 or 5, #624); starts on the saved one.
        self.lbl_drawer_pin = QLabel()
        drawer_btn_row.addWidget(self.lbl_drawer_pin)
        self.combo_drawer_pin = QComboBox()
        for pin in DRAWER_PINS:
            self.combo_drawer_pin.addItem(str(pin), pin)
        drawer_btn_row.addWidget(self.combo_drawer_pin)

        self.lbl_drawer_status = QLabel("")
        self.lbl_drawer_status.setWordWrap(True)
        self.lbl_drawer_status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        drawer_btn_row.addWidget(self.lbl_drawer_status, 1)

        drawer_layout.addLayout(drawer_btn_row)
        layout.addWidget(self.grp_drawer)

        # Barcode Scanner Test group
        self.grp_scanner = QGroupBox()
        scanner_layout = QVBoxLayout(self.grp_scanner)
        scanner_layout.setSpacing(8)

        self.lbl_scanner_desc = QLabel()
        self.lbl_scanner_desc.setProperty("class", "muted")
        self.lbl_scanner_desc.setWordWrap(True)
        scanner_layout.addWidget(self.lbl_scanner_desc)

        scanner_row = QHBoxLayout()
        self.input_scanner_test = QLineEdit()
        self.input_scanner_test.textChanged.connect(self._on_scanner_input)
        self.input_scanner_test.returnPressed.connect(self._on_scanner_enter)
        scanner_row.addWidget(self.input_scanner_test, 1)

        self.btn_clear_scan = QPushButton()
        self.btn_clear_scan.setProperty("class", "secondary")
        self.btn_clear_scan.setMinimumWidth(90)
        self.btn_clear_scan.clicked.connect(self._clear_scanner)
        scanner_row.addWidget(self.btn_clear_scan)

        scanner_layout.addLayout(scanner_row)

        self.lbl_scanner_status = QLabel("")
        self.lbl_scanner_status.setWordWrap(True)
        self.lbl_scanner_status.setVisible(False)
        scanner_layout.addWidget(self.lbl_scanner_status)

        self.lbl_scanner_detection = QLabel("")
        self.lbl_scanner_detection.setWordWrap(True)
        self.lbl_scanner_detection.setProperty("class", "muted")
        self.lbl_scanner_detection.setVisible(False)
        scanner_layout.addWidget(self.lbl_scanner_detection)

        # Timing tracking for scanner detection
        self._scanner_keystroke_times: list[float] = []

        layout.addWidget(self.grp_scanner)

        layout.addStretch()

        return tab

    def _load_printer_info(self) -> None:
        """Load printer configuration into the Hardware tab."""
        try:
            info = HardwareTestService.get_printer_info()
            type_key = _PRINTER_TYPE_KEYS.get(info.get("type", ""), "printer.type_none")
            self.lbl_hw_type.setText(_t(type_key))
            not_set = _t("printer.not_set")
            self.lbl_hw_path.setText(info.get("path") or not_set)
            self.lbl_hw_receipt.setText(info.get("receipt_printer") or not_set)
            self.lbl_hw_a4.setText(info.get("a4_printer") or not_set)
            self.lbl_hw_paper.setText(info.get("paper_width", "--"))
            pin_idx = self.combo_drawer_pin.findData(drawer_pin_setting())
            self.combo_drawer_pin.setCurrentIndex(max(0, pin_idx))
        except Exception as e:
            logger.warning("Could not load printer info: %s", e)

    def _test_printer(self) -> None:
        """Test the receipt printer in a background thread."""
        worker = self._printer_worker
        if worker is not None and not sip.isdeleted(worker) and worker.isRunning():
            return

        self.btn_test_printer.setEnabled(False)
        self.btn_test_printer.setText(_t("admin_tools.hw_printer_testing"))
        self.lbl_printer_status.setText("")

        from cbpos.ui.workers import PrinterTestWorker

        self._printer_worker = PrinterTestWorker()
        self._printer_worker.result.connect(self._on_printer_test_done)
        self._printer_worker.start()
        QTimer.singleShot(15000, self._on_printer_test_timeout)

    def _on_printer_test_timeout(self) -> None:
        """Handle printer test timeout after 15 seconds."""
        worker = self._printer_worker
        # The worker deletes itself via QThread.finished -> deleteLater (#632).
        if worker is not None and not sip.isdeleted(worker) and worker.isRunning():
            self.btn_test_printer.setEnabled(False)
            set_hardware_test_status(self.lbl_printer_status, _t("admin_tools.hw_printer_timeout"), "warning-hint")

    def _on_printer_test_done(self, result: HardwareTestResult) -> None:
        """Show the translated, styled test print outcome and re-enable the button."""
        self.btn_test_printer.setEnabled(True)
        self.btn_test_printer.setText(_t("admin_tools.hw_btn_test_printer"))
        show_hardware_test_result(self.lbl_printer_status, result)

    def _test_drawer(self) -> None:
        """Test the cash drawer in a background thread."""
        worker = self._drawer_worker
        if worker is not None and not sip.isdeleted(worker) and worker.isRunning():
            return

        self.btn_test_drawer.setEnabled(False)
        self.btn_test_drawer.setText(_t("admin_tools.hw_drawer_testing"))
        self.lbl_drawer_status.setText("")

        from cbpos.ui.workers import DrawerTestWorker

        self._drawer_worker = DrawerTestWorker(pin=self.combo_drawer_pin.currentData())
        self._drawer_worker.result.connect(self._on_drawer_test_done)
        self._drawer_worker.start()
        QTimer.singleShot(15000, self._on_drawer_test_timeout)

    def _on_drawer_test_timeout(self) -> None:
        """Handle drawer test timeout after 15 seconds."""
        worker = self._drawer_worker
        # The worker deletes itself via QThread.finished -> deleteLater (#632).
        if worker is not None and not sip.isdeleted(worker) and worker.isRunning():
            self.btn_test_drawer.setEnabled(False)
            set_hardware_test_status(self.lbl_drawer_status, _t("admin_tools.hw_drawer_timeout"), "warning-hint")

    def _on_drawer_test_done(self, result: HardwareTestResult) -> None:
        """Show the translated, styled drawer test outcome and re-enable the button."""
        self.btn_test_drawer.setEnabled(True)
        self.btn_test_drawer.setText(_t("admin_tools.hw_btn_open_drawer"))
        show_hardware_test_result(self.lbl_drawer_status, result)

    def _on_scanner_input(self, text: str) -> None:
        """Handle barcode scanner input and record keystroke timing."""
        self._scanner_keystroke_times.append(time.monotonic())

        if text.strip():
            self.lbl_scanner_status.setVisible(True)
            set_status_class(
                self.lbl_scanner_status,
                "credit",
                _t("admin_tools.hw_scanner_barcode_received", barcode=text.strip()),
            )
        else:
            self.lbl_scanner_status.setVisible(False)
            set_status_class(self.lbl_scanner_status, "", "")
            self._scanner_keystroke_times.clear()
            self.lbl_scanner_detection.setText("")
            self.lbl_scanner_detection.setVisible(False)

    def _on_scanner_enter(self) -> None:
        """Evaluate keystroke timing when Enter is pressed to detect scanner vs manual input."""
        self._evaluate_scanner_timing()

    def _evaluate_scanner_timing(self) -> None:
        """Check average time between keystrokes to determine input source."""
        times = self._scanner_keystroke_times
        if len(times) < 2:
            self.lbl_scanner_detection.setText("")
            self.lbl_scanner_detection.setVisible(False)
            return

        intervals = [times[i] - times[i - 1] for i in range(1, len(times))]
        avg_ms = (sum(intervals) / len(intervals)) * 1000

        self.lbl_scanner_detection.setVisible(True)
        if avg_ms < 50:
            set_status_class(
                self.lbl_scanner_detection,
                "credit",
                _t("admin_tools.hw_scanner_detected", ms=f"{avg_ms:.0f}"),
            )
        else:
            set_status_class(
                self.lbl_scanner_detection,
                "debit",
                _t("admin_tools.hw_scanner_manual", ms=f"{avg_ms:.0f}"),
            )

    def _clear_scanner(self) -> None:
        """Clear the scanner test input."""
        self.input_scanner_test.clear()
        self.lbl_scanner_status.setText("")
        self.lbl_scanner_status.setVisible(False)
        self.lbl_scanner_detection.setText("")
        self.lbl_scanner_detection.setVisible(False)
        self._scanner_keystroke_times.clear()
        self.input_scanner_test.setFocus()

    def retranslate_ui(self) -> None:
        """Update all translatable strings."""
        self.lbl_title.setText(_t("admin_tools.title"))
        self.lbl_subtitle.setText(_t("admin_tools.subtitle"))
        self.btn_update.setText(_t("admin_tools.btn_check_updates"))

        # Tab titles
        self.tabs.setTabText(0, _t("admin_tools.tab_database"))
        self.tabs.setTabText(1, _t("admin_tools.tab_error_logs"))
        self.tabs.setTabText(2, _t("admin_tools.tab_hardware"))

        # Database tab
        self.grp_file.setTitle(_t("admin_tools.db_group_file"))
        self.lbl_db_path_label.setText(_t("admin_tools.db_path"))
        self.btn_copy_db_path.setText(_t("admin_tools.db_btn_copy_path"))
        self.btn_open_db_folder.setText(_t("admin_tools.db_btn_open_folder"))
        self.lbl_db_size_label.setText(_t("admin_tools.db_size"))
        self.lbl_db_modified_label.setText(_t("admin_tools.db_last_modified"))
        self.lbl_sqlite_version_label.setText(_t("admin_tools.db_sqlite_version"))
        self.btn_check_integrity.setText(_t("admin_tools.db_btn_check_integrity"))
        self.btn_reload_catalog.setText(_t("sync.reload_catalog_btn"))
        self.grp_tables.setTitle(_t("admin_tools.db_group_table_counts"))
        self.table_counts.setHorizontalHeaderLabels(
            [_t("admin_tools.db_header_table"), _t("admin_tools.db_header_rows")]
        )
        align_numeric_headers(self.table_counts, (1,))  # Rows
        self.btn_db_refresh.setText(_t("admin_tools.db_btn_refresh"))

        # Logs tab
        self.lbl_level.setText(_t("admin_tools.logs_level"))
        self.combo_log_level.setItemText(0, _t("admin_tools.logs_level_all"))
        self.lbl_from.setText(_t("admin_tools.logs_from"))
        self.lbl_to.setText(_t("admin_tools.logs_to"))
        self.input_log_search.setPlaceholderText(_t("admin_tools.logs_search_placeholder"))
        self.btn_apply.setText(_t("admin_tools.logs_btn_apply"))
        self.log_table.setHorizontalHeaderLabels(
            [
                _t("admin_tools.logs_header_time"),
                _t("admin_tools.logs_header_level"),
                _t("admin_tools.logs_header_source"),
                _t("admin_tools.logs_header_message"),
            ]
        )
        self.btn_view_details.setText(_t("admin_tools.logs_btn_view_details"))
        self.btn_export.setText(_t("admin_tools.logs_btn_export"))
        self.btn_clear.setText(_t("admin_tools.logs_btn_clear"))
        self.btn_refresh_logs.setText(_t("admin_tools.logs_btn_refresh"))

        # Hardware tab
        self.grp_config.setTitle(_t("admin_tools.hw_group_printer"))
        self.lbl_hw_type_label.setText(_t("admin_tools.hw_printer_type"))
        self.lbl_hw_path_label.setText(_t("admin_tools.hw_printer_path"))
        self.lbl_hw_receipt_label.setText(_t("admin_tools.hw_receipt_printer"))
        self.lbl_hw_a4_label.setText(_t("admin_tools.hw_a4_printer"))
        self.lbl_hw_paper_label.setText(_t("admin_tools.hw_paper_width"))
        self.lbl_hw_config_hint.setText(_t("admin_tools.hw_config_hint"))
        self.grp_printer.setTitle(_t("admin_tools.hw_group_receipt_test"))
        self.lbl_printer_desc.setText(_t("admin_tools.hw_receipt_desc"))
        self.btn_test_printer.setText(_t("admin_tools.hw_btn_test_printer"))
        self.grp_drawer.setTitle(_t("admin_tools.hw_group_drawer_test"))
        self.lbl_drawer_desc.setText(_t("admin_tools.hw_drawer_desc"))
        self.btn_test_drawer.setText(_t("admin_tools.hw_btn_open_drawer"))
        self.lbl_drawer_pin.setText(_t("settings.hardware.drawer_pin"))
        self.combo_drawer_pin.setToolTip(_t("settings.hardware.tooltip_drawer_pin"))
        self.grp_scanner.setTitle(_t("admin_tools.hw_group_scanner_test"))
        self.lbl_scanner_desc.setText(_t("admin_tools.hw_scanner_desc"))
        self.input_scanner_test.setPlaceholderText(_t("admin_tools.hw_scanner_placeholder"))
        self.btn_clear_scan.setText(_t("common.clear"))
