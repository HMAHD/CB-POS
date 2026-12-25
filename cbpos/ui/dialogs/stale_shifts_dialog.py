"""Dialog listing stale open shifts with actions to force-close them (#884)."""

import logging
from decimal import Decimal

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.shift_service import ShiftService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_currency, format_datetime
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.i18n import _t
from cbpos.ui.dialogs.force_close_shift_dialog import ForceCloseShiftDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.widgets.dialog_footer import make_close_footer
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class StaleShiftsDialog(QDialog):
    """View and force-close stale open shifts across terminals."""

    def __init__(
        self,
        parent=None,
        *,
        current_terminal_id: str | None = None,
        exclude_shift_id: int | None = None,
    ):
        """Build the dialog showing stale shifts older than 24h or on other terminals."""
        super().__init__(parent)
        self.setObjectName("StaleShiftsDialog")
        self.setMinimumSize(1000, 440)
        self.resize(1080, 480)
        self._current_terminal_id = (
            current_terminal_id if current_terminal_id is not None else (ConfigService.get("terminal_id") or "TERM-01")
        )
        self._exclude_shift_id = exclude_shift_id
        install_wheel_guard(self)
        self._init_ui()
        self.retranslate_ui()
        self.load_shifts()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        self.lbl_title = QLabel()
        self.lbl_title.setProperty("class", "dialog-title")
        layout.addWidget(self.lbl_title)

        self.lbl_heading = QLabel()
        self.lbl_heading.setProperty("class", "muted")
        layout.addWidget(self.lbl_heading)

        self.table = QTableWidget()
        self.table.setObjectName("StaleShiftsTable")
        self.table.setColumnCount(6)
        self.table.horizontalHeader().setMinimumSectionSize(88)
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.Stretch,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.Fixed,
            },
            stretch_last_section=False,
        )
        self.table.setColumnWidth(5, 160)
        align_numeric_headers(self.table, (0, 4))
        attach_table_empty_state(self.table, Icons.HISTORY, "stale_shifts.empty")
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(48)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 1)

        self.lbl_empty = QLabel()
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setProperty("class", "muted")
        self.lbl_empty.setVisible(False)
        layout.addWidget(self.lbl_empty)

        footer_layout, self.btn_close = make_close_footer(on_close=self.accept)
        layout.addLayout(footer_layout)

    def retranslate_ui(self) -> None:
        """Update user-facing text from current translations."""
        self.setWindowTitle(_t("stale_shifts.title"))
        self.lbl_title.setText(_t("stale_shifts.title"))
        self.lbl_heading.setText(_t("stale_shifts.heading"))
        self.lbl_empty.setText(_t("stale_shifts.empty"))
        self.btn_close.setText(_t("common.close"))

        headers = [
            _t("stale_shifts.col_id"),
            _t("stale_shifts.col_terminal"),
            _t("stale_shifts.col_cashier"),
            _t("stale_shifts.col_started"),
            _t("stale_shifts.col_expected"),
            _t("common.actions"),
        ]
        self.table.setHorizontalHeaderLabels(headers)
        align_numeric_headers(self.table, (0, 4))

    def load_shifts(self) -> None:
        """Populate the table with stale open shifts across terminals."""
        service = ShiftService()
        try:
            stale_shifts = service.get_stale_shifts(current_terminal_id=self._current_terminal_id)
            if self._exclude_shift_id is not None:
                stale_shifts = [s for s in stale_shifts if s.id != self._exclude_shift_id]
        except Exception as e:
            logger.exception("Failed to load stale shifts: %s", e)
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            stale_shifts = []

        if not stale_shifts:
            self.table.setRowCount(0)
            self.table.setVisible(False)
            self.lbl_empty.setVisible(True)
            return

        self.table.setVisible(True)
        self.lbl_empty.setVisible(False)

        action_col_w = 160
        with batch_table_update(self.table):
            self.table.setRowCount(len(stale_shifts))
            for row, shift in enumerate(stale_shifts):
                try:
                    summary = service.get_shift_summary(shift.id)
                except Exception as e:
                    logger.warning("Failed to summarize shift #%s: %s", shift.id, e)
                    summary = {}

                expected = summary.get("expected_cash") or Decimal("0")
                cashier_name = summary.get("user_name") or str(shift.user_id)
                started_str = format_datetime(shift.start_time) if shift.start_time else ""
                terminal_str = shift.terminal_id or "—"

                id_item = QTableWidgetItem(f"#{shift.id}")
                id_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.table.setItem(row, 0, id_item)
                self.table.setItem(row, 1, QTableWidgetItem(terminal_str))
                self.table.setItem(row, 2, QTableWidgetItem(cashier_name))
                self.table.setItem(row, 3, QTableWidgetItem(started_str))

                exp_item = QTableWidgetItem(format_currency(expected))
                exp_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.table.setItem(row, 4, exp_item)

                cell = QWidget()
                cell.setObjectName("StaleShiftActionsCell")
                cell_layout = QHBoxLayout(cell)
                cell_layout.setContentsMargins(2, 2, 2, 2)
                cell_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

                btn_action = QPushButton(_t("stale_shifts.action_force_close"))
                btn_action.setObjectName("StaleShiftForceCloseBtn")
                btn_action.setProperty("class", "danger")
                btn_action.setAutoDefault(False)
                btn_action.ensurePolished()
                btn_fm = btn_action.fontMetrics()
                btn_w = max(btn_action.sizeHint().width(), btn_fm.horizontalAdvance(btn_action.text()) + 40)
                btn_h = max(34, btn_action.sizeHint().height(), btn_fm.height() + 14)
                btn_action.setMinimumSize(btn_w, btn_h)
                btn_action.clicked.connect(
                    lambda _checked=False, s_id=shift.id, term=shift.terminal_id: self._force_close_shift(s_id, term)
                )
                cell_layout.addWidget(btn_action)

                cell.ensurePolished()
                row_h = max(56, btn_h + 18)
                action_col_w = max(action_col_w, btn_w + 32)
                self.table.setCellWidget(row, 5, cell)
                self.table.setRowHeight(row, row_h)

        self.table.setColumnWidth(5, action_col_w)

    def _force_close_shift(self, shift_id: int, terminal_id: str | None = None) -> None:
        authorized_user = check_permission_with_override(Permissions.SHIFT_FORCE_CLOSE, self)
        if not authorized_user:
            return
        dialog = ForceCloseShiftDialog(
            shift_id,
            parent=self,
            terminal_id=terminal_id,
            authorized_user=authorized_user,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.load_shifts()
