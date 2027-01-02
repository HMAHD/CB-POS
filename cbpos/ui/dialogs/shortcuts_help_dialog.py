from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t
from cbpos.ui.styles.tokens import THEME_TOKENS


class ShortcutsHelpDialog(QDialog):
    """F1 keyboard shortcuts overlay for the Sales view."""

    @staticmethod
    def _get_shortcuts():
        from cbpos.core.constants.features import Features
        from cbpos.core.services.feature_flags import feature_visible
        from cbpos.core.utils.terminal_guard import catalog_is_read_only

        shortcuts = [
            ("F1", _t("shortcuts.help_screen")),
            ("F2", _t("shortcuts.select_customer")),
            ("F3", _t("shortcuts.advanced_search")),
            ("F4", _t("shortcuts.change_quantity")),
            ("F5", _t("shortcuts.process_payment")),
            ("F6", _t("shortcuts.hold_bill")),
            ("F7", _t("shortcuts.recall_bill")),
            ("F8", _t("shortcuts.open_drawer")),
            ("F9", _t("shortcuts.warranty_check")),
            ("F10", _t("shortcuts.process_payment")),
        ]
        if feature_visible(Features.PRICE_BOARD) and not catalog_is_read_only():
            shortcuts.append(("F11", _t("shortcuts.price_board")))
        shortcuts.extend(
            [
                ("F12", _t("shortcuts.quick_close")),
                ("Ctrl+B", _t("shortcuts.bill_discount")),
                ("Ctrl+L", _t("shortcuts.line_discount")),
                ("Ctrl+P", _t("shortcuts.price_override")),
                ("Ctrl+Backspace", _t("shortcuts.remove_line")),
                ("Ctrl+N", _t("shortcuts.add_note")),
                ("Ctrl+D", _t("shortcuts.open_drawer")),
                ("Ctrl+Z", _t("shortcuts.undo_remove")),
                ("Ctrl+Alt+C", _t("shortcuts.calculator")),
                ("PgUp", _t("shortcuts.first_cart_item")),
                ("PgDn", _t("shortcuts.last_cart_item")),
                ("↑ / ↓", _t("shortcuts.navigate_cart")),
                ("Enter", _t("shortcuts.add_product")),
                ("Delete", _t("shortcuts.void_bill")),
                ("Esc", _t("shortcuts.close_cancel")),
            ]
        )
        return shortcuts

    def __init__(self, parent=None):
        """Build the dialog listing the Sales view's keyboard shortcuts."""
        super().__init__(parent)
        self.setWindowTitle(_t("shortcuts.title"))
        self.setMinimumSize(450, 580)
        self.resize(450, 580)
        self.setObjectName("ShortcutsHelpDialog")
        self.init_ui()

    def init_ui(self):
        """Build the title, shortcuts table, and close button."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 25, 25, 25)
        layout.setSpacing(15)

        title = QLabel(_t("shortcuts.title"))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setProperty("class", "dialog-title")
        layout.addWidget(title)

        subtitle = QLabel(_t("shortcuts.subtitle"))
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setProperty("class", "muted")
        layout.addWidget(subtitle)

        shortcuts = self._get_shortcuts()
        table = QTableWidget()
        self.table = table
        table.setColumnCount(2)
        table.setHorizontalHeaderLabels([_t("shortcuts.col_shortcut"), _t("shortcuts.col_action")])
        table.setRowCount(len(shortcuts))
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)

        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.setColumnWidth(0, 120)

        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        key_color = QColor(tokens["ACCENT"] if ThemeService.current_theme == "Dark" else tokens["ACCENT_HOVER"])
        text_color = QColor(tokens["TEXT"])
        key_brush = QBrush(key_color)
        text_brush = QBrush(text_color)

        for row, (key, action) in enumerate(shortcuts):
            key_item = QTableWidgetItem(key)
            key_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            key_item.setForeground(key_brush)
            table.setItem(row, 0, key_item)

            action_item = QTableWidgetItem(action)
            action_item.setForeground(text_brush)
            table.setItem(row, 1, action_item)

        if shortcuts:
            table.selectRow(0)
        table.installEventFilter(self)

        layout.addWidget(table)

        btn_close = QPushButton(_t("shortcuts.close_esc"))
        self.btn_close = btn_close
        btn_close.setObjectName("BtnCancel")
        btn_close.setFixedHeight(35)
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close)

        table.setFocus()

    def eventFilter(self, obj, event):
        """Make Home and End jump to the first and last shortcut rows cleanly."""
        if obj is getattr(self, "table", None) and event.type() == QEvent.Type.KeyPress:
            count = self.table.rowCount()
            if count > 0:
                if event.key() == Qt.Key.Key_End:
                    self.table.selectRow(count - 1)
                    self.table.scrollToBottom()
                    return True
                if event.key() == Qt.Key.Key_Home:
                    self.table.selectRow(0)
                    self.table.scrollToTop()
                    return True
        return super().eventFilter(obj, event)
