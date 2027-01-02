"""Dialog for managing units of measurement (CRUD) with 2-pane master-detail layout (#1085)."""

from __future__ import annotations

import logging
import weakref

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.theme_service import ThemeService
from cbpos.core.services.unit_service import UnitService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.terminal_guard import CatalogReadOnlyError, catalog_is_read_only
from cbpos.i18n import _t
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import NEUTRAL, SUCCESS
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.dialog_footer import make_close_footer
from cbpos.ui.widgets.read_only_banner import ReadOnlyBanner
from cbpos.ui.widgets.status_pill_delegate import StatusPillDelegate, set_status_pill
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)

UNIT_ACTIVE_ROLE = Qt.ItemDataRole.UserRole


class UnitManagerDialog(QDialog):
    """Dialog to search, add, edit, deactivate, and reactivate units of measurement."""

    def __init__(self, parent=None):
        """Build the dialog and load the current list of units."""
        super().__init__(parent)
        self.setWindowTitle(_t("unit_manager.title"))
        self.setMinimumSize(680, 480)
        self.resize(840, 600)
        self.setObjectName("UnitManagerDialog")

        self._editing_id: int | None = None
        self._loaded_snapshot: tuple[str, str, int] | None = None
        self._visible_row_count = 0
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._hide_status_feedback)

        self._init_ui()
        self._setup_shortcuts()
        self._load_units()
        self._apply_read_only_state()
        self._refresh_theme_icons()

        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            dlg = self_ref()
            if dlg is not None:
                dlg._refresh_theme_icons()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    @staticmethod
    def _tokens() -> dict[str, str]:
        return THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        # ── Compact Orientation Header ──
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        self.lbl_subtitle = QLabel(_t("unit_manager.subtitle"))
        self.lbl_subtitle.setObjectName("CrudHeaderSubtitle")
        self.lbl_subtitle.setWordWrap(True)
        header_row.addWidget(self.lbl_subtitle, 1)

        self.lbl_count_badge = QLabel(_t("unit_manager.count_badge", count=0))
        self.lbl_count_badge.setObjectName("CrudCountBadge")
        header_row.addWidget(self.lbl_count_badge)
        root.addLayout(header_row)

        # ── Read-Only Till Banner ──
        self.read_only_banner = ReadOnlyBanner()
        root.addWidget(self.read_only_banner)

        # ── 2-Pane Resizable Master-Detail Body ──
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left pane: Search + New + 5-column Table
        left_widget = QWidget()
        left = QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(8)

        list_toolbar = QHBoxLayout()
        list_toolbar.setSpacing(8)
        self.txt_search = QLineEdit()
        self.txt_search.setObjectName("CrudSearchInput")
        self.txt_search.setPlaceholderText(_t("unit_manager.search_placeholder"))
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.textChanged.connect(self._apply_search_filter)
        list_toolbar.addWidget(self.txt_search, 1)

        self.btn_new = QPushButton(_t("unit_manager.btn_new"))
        self.btn_new.setProperty("class", "secondary")
        self.btn_new.setAutoDefault(False)
        self.btn_new.clicked.connect(self._clear_form)
        list_toolbar.addWidget(self.btn_new)
        left.addLayout(list_toolbar)

        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(
            [
                _t("common.id"),
                _t("common.name"),
                _t("unit_manager.col_abbr"),
                _t("unit_manager.col_decimals"),
                _t("unit_manager.col_status"),
            ]
        )
        self.table.setColumnHidden(0, True)
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        align_numeric_headers(self.table, (3,))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegateForColumn(4, StatusPillDelegate(self.table))
        self.empty_state = attach_table_empty_state(self.table, Icons.INVENTORY, "common.no_items")
        table_model = self.table.model()
        if table_model is not None:
            for sig in (
                table_model.rowsInserted,
                table_model.rowsRemoved,
                table_model.modelReset,
                table_model.layoutChanged,
            ):
                sig.connect(self._sync_empty_state)
        self.table.currentItemChanged.connect(self._on_selection_changed)
        left.addWidget(self.table, 1)
        splitter.addWidget(left_widget)

        # Right pane: Scrollable Flat Detail Card
        scroll = QScrollArea()
        scroll.setObjectName("CrudDetailScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        card = QFrame()
        card.setObjectName("CrudDetailCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(6)

        self.lbl_mode_heading = QLabel(_t("unit_manager.new_title"))
        self.lbl_mode_heading.setObjectName("CrudModeHeading")
        self.lbl_mode_heading.setWordWrap(True)
        card_layout.addWidget(self.lbl_mode_heading)

        card_layout.addWidget(QLabel(_t("unit_manager.name_label")))
        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText(_t("unit_manager.name_placeholder"))
        self.txt_name.textChanged.connect(lambda _t: self._clear_field_error(self.txt_name))
        self.txt_name.returnPressed.connect(self._save_unit)
        card_layout.addWidget(self.txt_name)

        card_layout.addWidget(QLabel(_t("unit_manager.abbreviation")))
        self.txt_abbr = QLineEdit()
        self.txt_abbr.setPlaceholderText(_t("unit_manager.abbr_placeholder"))
        self.txt_abbr.setMaxLength(10)
        self.txt_abbr.textChanged.connect(lambda _t: self._clear_field_error(self.txt_abbr))
        self.txt_abbr.returnPressed.connect(self._save_unit)
        card_layout.addWidget(self.txt_abbr)

        card_layout.addWidget(QLabel(_t("unit_manager.decimal_places")))
        self.spin_decimals = QSpinBox()
        self.spin_decimals.setMinimum(0)
        self.spin_decimals.setMaximum(3)
        self.spin_decimals.setToolTip(_t("unit_manager.decimals_tooltip"))
        card_layout.addWidget(self.spin_decimals)

        self.lbl_decimals_hint = QLabel(_t("unit_manager.decimals_tooltip"))
        self.lbl_decimals_hint.setProperty("class", "muted")
        self.lbl_decimals_hint.setWordWrap(True)
        self.lbl_decimals_hint.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        card_layout.addWidget(self.lbl_decimals_hint)

        # Inline validation error label
        self.lbl_inline_error = QLabel()
        self.lbl_inline_error.setObjectName("CrudInlineError")
        self.lbl_inline_error.setWordWrap(True)
        self.lbl_inline_error.hide()
        card_layout.addWidget(self.lbl_inline_error)

        # Primary action row: Save + Clear
        primary_row = QHBoxLayout()
        primary_row.setSpacing(8)
        self.btn_save = QPushButton(_t("unit_manager.save_new"))
        self.btn_save.setProperty("class", "primary")
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._save_unit)
        primary_row.addWidget(self.btn_save, 1)

        self.btn_clear = QPushButton(_t("unit_manager.clear_new"))
        self.btn_clear.setProperty("class", "secondary")
        self.btn_clear.setAutoDefault(False)
        self.btn_clear.clicked.connect(self._clear_form)
        primary_row.addWidget(self.btn_clear)
        card_layout.addLayout(primary_row)

        # Hairline divider separating destructive / state toggle from Save
        divider = QFrame()
        divider.setObjectName("CrudDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        card_layout.addWidget(divider)

        state_row = QHBoxLayout()
        self.btn_delete = QPushButton(_t("unit_manager.delete_selected"))
        self.btn_delete.setProperty("class", "danger")
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.setEnabled(False)
        self.btn_delete.clicked.connect(self._delete_unit)
        state_row.addWidget(self.btn_delete)

        self.btn_reactivate = QPushButton(_t("unit_manager.btn_reactivate"))
        self.btn_reactivate.setProperty("class", "secondary")
        self.btn_reactivate.setAutoDefault(False)
        self.btn_reactivate.clicked.connect(self._reactivate_unit)
        self.btn_reactivate.hide()
        state_row.addWidget(self.btn_reactivate)
        state_row.addStretch()
        card_layout.addLayout(state_row)

        # Quiet inline status feedback (no modal QMessageBox.information)
        self.lbl_status_feedback = QLabel()
        self.lbl_status_feedback.setObjectName("CrudStatusFeedback")
        self.lbl_status_feedback.setWordWrap(True)
        self.lbl_status_feedback.hide()
        card_layout.addWidget(self.lbl_status_feedback)

        card_layout.addStretch()
        scroll.setWidget(card)
        splitter.addWidget(scroll)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([430, 410])
        root.addWidget(splitter, 1)

        # ── Dialog Footer ──
        footer_layout, self.btn_close = make_close_footer(on_close=self.accept)
        root.addLayout(footer_layout)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._clear_form)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_unit)
        del_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table)
        del_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        del_shortcut.activated.connect(self._delete_unit)

    def _refresh_theme_icons(self) -> None:
        tokens = self._tokens()
        icon_color = ThemeService.get_icon_color()
        disabled = tokens["TEXT_DISABLED"]
        Icons.apply_button_icon(
            self.btn_new, Icons.ADD, icon_color if self.btn_new.isEnabled() else disabled, size=14, gap=6
        )
        Icons.apply_button_icon(
            self.btn_save, Icons.SAVE, tokens["ON_PRIMARY"] if self.btn_save.isEnabled() else disabled, size=14, gap=6
        )
        Icons.apply_button_icon(
            self.btn_delete,
            Icons.DELETE,
            tokens["ON_PRIMARY"] if self.btn_delete.isEnabled() else disabled,
            size=14,
            gap=6,
        )
        Icons.apply_button_icon(
            self.btn_reactivate,
            "fa5s.undo",
            icon_color if self.btn_reactivate.isEnabled() else disabled,
            size=14,
            gap=6,
        )

    def _apply_read_only_state(self) -> None:
        is_ro = catalog_is_read_only()
        self.read_only_banner.refresh_visibility()
        tip = _t("catalog.read_only_tooltip") if is_ro else ""
        for widget in (
            self.txt_name,
            self.txt_abbr,
            self.spin_decimals,
            self.btn_save,
            self.btn_clear,
            self.btn_new,
            self.btn_reactivate,
        ):
            widget.setEnabled(not is_ro)
            widget.setToolTip(tip)
        if is_ro:
            self.btn_delete.setEnabled(False)
            self.btn_delete.setToolTip(tip)
        else:
            self.btn_delete.setEnabled(self._editing_id is not None)
            self.btn_delete.setToolTip("")
        self._refresh_theme_icons()

    # ── Loading & filtering ──

    def _load_units(self) -> None:
        """Load all units (active and inactive) into the 5-column table."""
        units = UnitService.get_all(active_only=False)
        self.table.blockSignals(True)
        with batch_table_update(self.table):
            self.table.setRowCount(0)
            for unit in units:
                row = self.table.rowCount()
                self.table.insertRow(row)

                id_item = QTableWidgetItem(str(unit.id))
                id_item.setData(UNIT_ACTIVE_ROLE, bool(unit.is_active))
                self.table.setItem(row, 0, id_item)
                self.table.setItem(row, 1, QTableWidgetItem(unit.name))
                self.table.setItem(row, 2, QTableWidgetItem(unit.abbreviation))

                dec_item = QTableWidgetItem(str(unit.decimal_places))
                dec_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.table.setItem(row, 3, dec_item)

                status_item = QTableWidgetItem()
                set_status_pill(
                    status_item,
                    _t("common.active") if unit.is_active else _t("common.inactive"),
                    SUCCESS if unit.is_active else NEUTRAL,
                )
                self.table.setItem(row, 4, status_item)

        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)
        self.table.blockSignals(False)

        self.lbl_count_badge.setText(_t("unit_manager.count_badge", count=len(units)))
        self._apply_search_filter(self.txt_search.text())

    def _apply_search_filter(self, text: str) -> None:
        """Filter table rows by unit name or abbreviation."""
        needle = text.strip().lower()
        visible_count = 0
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 1)
            abbr_item = self.table.item(row, 2)
            haystack = f"{name_item.text() if name_item else ''} {abbr_item.text() if abbr_item else ''}".lower()
            match = not needle or needle in haystack
            self.table.setRowHidden(row, not match)
            if match:
                visible_count += 1
        self._visible_row_count = visible_count
        # Clear selection when filtering hides the currently selected row (C13)
        current_row = self.table.currentRow()
        if current_row >= 0 and self.table.isRowHidden(current_row):
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        self._sync_empty_state()

    def _sync_empty_state(self, *_args) -> None:
        """Keep empty-state overlay aligned with filtered visibility after model signals."""
        self.empty_state.setVisible(self._visible_row_count == 0)

    # ── Selection ──

    def _on_selection_changed(self) -> None:
        """Populate form and toggle Deactivate vs Reactivate based on row status."""
        row = self.table.currentRow()
        id_item = self.table.item(row, 0) if row >= 0 else None
        if row < 0 or id_item is None:
            self._editing_id = None
            self._loaded_snapshot = None
            self._clear_all_field_errors()
            self.lbl_mode_heading.setText(_t("unit_manager.new_title"))
            self.btn_save.setText(_t("unit_manager.save_new"))
            self.btn_delete.setEnabled(False)
            self.btn_delete.show()
            self.btn_reactivate.hide()
            self._refresh_theme_icons()
            return

        is_ro = catalog_is_read_only()
        raw_active = id_item.data(UNIT_ACTIVE_ROLE)
        is_active = True if raw_active is None else bool(raw_active)

        name = self.table.item(row, 1).text()
        abbr = self.table.item(row, 2).text()
        decimals = int(self.table.item(row, 3).text())
        self._editing_id = int(id_item.text())
        self._loaded_snapshot = (name, abbr, decimals)
        self._clear_all_field_errors()
        self.txt_name.setText(name)
        self.txt_abbr.setText(abbr)
        self.spin_decimals.setValue(decimals)
        self.lbl_mode_heading.setText(_t("unit_manager.edit_title", name=name))
        self.btn_save.setText(_t("common.update"))

        if is_active:
            self.btn_reactivate.hide()
            self.btn_delete.show()
            self.btn_delete.setEnabled(not is_ro)
        else:
            self.btn_delete.hide()
            self.btn_reactivate.show()
            self.btn_reactivate.setEnabled(not is_ro)
        self._refresh_theme_icons()

    # ── Validation & feedback helpers ──

    def _show_inline_error(self, field: QLineEdit, message: str) -> None:
        field.setProperty("error", True)
        refresh_style(field)
        self.lbl_inline_error.setText(message)
        self.lbl_inline_error.show()
        field.setFocus()

    def _clear_field_error(self, field: QLineEdit) -> None:
        if field.property("error"):
            field.setProperty("error", False)
            refresh_style(field)
        if not self.txt_name.property("error") and not self.txt_abbr.property("error"):
            self.lbl_inline_error.hide()

    def _clear_all_field_errors(self) -> None:
        for field in (self.txt_name, self.txt_abbr):
            if field.property("error"):
                field.setProperty("error", False)
                refresh_style(field)
        self.lbl_inline_error.hide()

    def _show_status_feedback(self, message: str) -> None:
        self.lbl_status_feedback.setText(message)
        self.lbl_status_feedback.show()
        self._feedback_timer.start(5000)

    def _hide_status_feedback(self) -> None:
        self.lbl_status_feedback.hide()

    def _validate(self) -> bool:
        """Validate form fields inline without modal warning popups."""
        self._clear_all_field_errors()
        if not self.txt_name.text().strip():
            self._show_inline_error(self.txt_name, _t("unit_manager.name_required"))
            return False
        if not self.txt_abbr.text().strip():
            self._show_inline_error(self.txt_abbr, _t("unit_manager.abbr_required"))
            return False
        return True

    # ── Actions ──

    def _save_unit(self) -> None:
        """Add or update a unit quietly based on current editing state."""
        if catalog_is_read_only():
            return
        if not self._validate():
            return

        name = self.txt_name.text().strip()
        abbr = self.txt_abbr.text().strip()
        decimals = self.spin_decimals.value()
        is_edit = bool(self._editing_id)

        try:
            if is_edit:
                snap = self._loaded_snapshot
                patch_kwargs: dict = {}
                if snap is None or name != snap[0]:
                    patch_kwargs["name"] = name
                if snap is None or abbr != snap[1]:
                    patch_kwargs["abbreviation"] = abbr
                if snap is None or decimals != snap[2]:
                    patch_kwargs["decimal_places"] = decimals
                if patch_kwargs:
                    UnitService.update(unit_id=self._editing_id, **patch_kwargs)
            else:
                UnitService.create(name=name, abbreviation=abbr, decimal_places=decimals)
        except (ValueError, PermissionError, CatalogReadOnlyError) as e:
            QMessageBox.warning(self, _t("common.error"), translate_error(str(e)))
            return
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        self._load_units()
        self._clear_form()
        msg_key = "unit_manager.unit_updated" if is_edit else "unit_manager.unit_added"
        self._show_status_feedback(_t(msg_key, name=name))

    def _delete_unit(self) -> None:
        """Deactivate selected active unit."""
        if catalog_is_read_only():
            return

        row = self.table.currentRow()
        if row < 0:
            return
        id_item = self.table.item(row, 0)
        if id_item is None:
            return
        raw_active = id_item.data(UNIT_ACTIVE_ROLE)
        if raw_active is False:
            return

        unit_id = int(id_item.text())
        unit_name = self.table.item(row, 1).text()

        reply = QMessageBox.question(
            self,
            _t("unit_manager.confirm_delete_title"),
            _t("unit_manager.confirm_delete_message", name=unit_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            UnitService.delete(unit_id)
        except (ValueError, PermissionError, CatalogReadOnlyError) as e:
            QMessageBox.warning(self, _t("common.error"), translate_error(str(e)))
            return
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        self._load_units()
        self._clear_form()
        self._show_status_feedback(_t("unit_manager.unit_deactivated", name=unit_name))

    def _reactivate_unit(self) -> None:
        """Reactivate the currently selected inactive unit."""
        if catalog_is_read_only() or self._editing_id is None:
            return

        row = self.table.currentRow()
        name_item = self.table.item(row, 1) if row >= 0 else None
        fallback_name = name_item.text() if name_item is not None else ""
        try:
            unit = UnitService.set_active(self._editing_id, True)
        except (ValueError, PermissionError, CatalogReadOnlyError) as e:
            QMessageBox.warning(self, _t("common.error"), translate_error(str(e)))
            return
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        display_name = unit.name if unit is not None else fallback_name
        self._load_units()
        self._clear_form()
        self._show_status_feedback(_t("unit_manager.unit_reactivated", name=display_name))

    def _clear_form(self) -> None:
        """Clear form and reset to 'add new' mode."""
        if catalog_is_read_only():
            return
        self._editing_id = None
        self._loaded_snapshot = None
        self._clear_all_field_errors()
        self.txt_name.clear()
        self.txt_abbr.clear()
        self.spin_decimals.setValue(0)
        self.lbl_mode_heading.setText(_t("unit_manager.new_title"))
        self.btn_save.setText(_t("unit_manager.save_new"))
        self.btn_delete.setEnabled(False)
        self.btn_delete.show()
        self.btn_reactivate.hide()
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)
        self.table.blockSignals(False)
        self._refresh_theme_icons()
        self.txt_name.setFocus()
