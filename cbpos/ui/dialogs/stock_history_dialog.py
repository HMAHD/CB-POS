from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cbpos.core.models import Product
from cbpos.core.services.stock_service import StockService
from cbpos.i18n import _t
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, SUCCESS, status_color
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    RelativeTimeTableWidgetItem,
    StatusPillDelegate,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
    set_status_pill,
)


class StockHistoryDialog(QDialog):
    """Dialog listing a product's stock movement history (audit trail of every quantity change)."""

    DEFAULT_PAGE_SIZE = 50

    def __init__(self, product: Product, parent=None, page_size: int = DEFAULT_PAGE_SIZE):
        """Build the dialog and load the stock movement history for `product`."""
        super().__init__(parent)
        self.product = product
        self.stock_service = StockService()
        self.page_size = max(1, int(page_size))
        self.page_offset = 0
        self.total_count = 0
        self.setWindowTitle(_t("stock_history.title", name=product.name_en))
        self.setMinimumWidth(800)
        self.setMinimumHeight(500)

        self.setup_ui()
        self.load_data()

    def setup_ui(self):
        """Build the header, movement history table, and close button."""
        layout = QVBoxLayout(self)

        # Header
        lbl_header = QLabel(_t("stock_history.heading", product=self.product.name_en))
        lbl_header.setProperty("class", "dialog-title")
        layout.addWidget(lbl_header)

        # Table
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(
            [
                _t("common.date"),
                _t("common.type"),
                _t("stock_history.reference"),
                _t("stock_history.user"),
                _t("stock_history.change"),
                _t("stock_history.balance"),
            ]
        )
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.Stretch,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        align_numeric_headers(self.table.horizontalHeader(), (4, 5))
        self.table.setItemDelegateForColumn(1, StatusPillDelegate(self.table))
        self.table.setAlternatingRowColors(True)
        attach_table_empty_state(self.table, Icons.INVENTORY, "common.no_items")
        layout.addWidget(self.table)

        # Pagination bar (W11)
        pager_layout = QHBoxLayout()
        self.btn_prev = QPushButton(_t("common.previous", default="Previous"))
        self.btn_prev.setProperty("class", "secondary")
        self.btn_prev.clicked.connect(self._prev_page)
        self.lbl_range = QLabel(_t("stock_history.page_empty"))
        self.btn_next = QPushButton(_t("common.next", default="Next"))
        self.btn_next.setProperty("class", "secondary")
        self.btn_next.clicked.connect(self._next_page)
        pager_layout.addWidget(self.btn_prev)
        pager_layout.addStretch()
        pager_layout.addWidget(self.lbl_range)
        pager_layout.addStretch()
        pager_layout.addWidget(self.btn_next)
        layout.addLayout(pager_layout)

        # Close Button
        btn_close = QPushButton(_t("common.close"))
        btn_close.setObjectName("BtnCancel")
        btn_close.setProperty("class", "secondary")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close)

    def _prev_page(self) -> None:
        if self.page_offset > 0:
            self.page_offset = max(0, self.page_offset - self.page_size)
            self.load_data()

    def _next_page(self) -> None:
        if self.page_offset + self.page_size < self.total_count:
            self.page_offset += self.page_size
            self.load_data()

    def load_data(self):
        """Fetch a deterministic page of stock movement history and populate the table."""
        history, total = self.stock_service.get_history_page(
            self.product.id,
            limit=self.page_size,
            offset=self.page_offset,
        )
        if total > 0 and self.page_offset >= total:
            self.page_offset = ((total - 1) // self.page_size) * self.page_size
            history, total = self.stock_service.get_history_page(
                self.product.id,
                limit=self.page_size,
                offset=self.page_offset,
            )
        self.total_count = total
        if total == 0:
            self.lbl_range.setText(_t("stock_history.page_empty"))
        else:
            start = self.page_offset + 1
            end = self.page_offset + len(history)
            self.lbl_range.setText(_t("stock_history.page_range", start=start, end=end, total=total))
        self.btn_prev.setEnabled(self.page_offset > 0)
        self.btn_next.setEnabled(self.page_offset + len(history) < total)
        with batch_table_update(self.table):
            self.table.setRowCount(0)
            type_labels = {
                "SALE": _t("stock_history.type_sale"),
                "PURCHASE": _t("stock_history.type_purchase"),
                "ADJUSTMENT": _t("stock_history.type_adjustment"),
                "RETURN": _t("stock_history.type_return"),
                "VOID": _t("stock_history.type_void"),
                "WARRANTY": _t("stock_history.type_warranty", default="Warranty"),
            }
            type_meanings = {
                "SALE": "neutral",
                "PURCHASE": "success",
                "ADJUSTMENT": "info",
                "RETURN": "warning",
                "VOID": "danger",
                "WARRANTY": "info",
            }

            TableItem = QTableWidgetItem
            RelTimeItem = RelativeTimeTableWidgetItem
            num_align = NUMERIC_ALIGNMENT
            set_pill = set_status_pill
            succ_color = status_color(SUCCESS)
            dang_color = status_color(DANGER)
            set_item = self.table.setItem
            insert_row = self.table.insertRow
            system_user = _t("stock_history.system")

            for move in history:
                row = self.table.rowCount()
                insert_row(row)

                set_item(row, 0, RelTimeItem(move.timestamp))

                type_text = type_labels.get(move.type, move.type)
                type_item = TableItem(type_text)
                set_pill(type_item, type_text, type_meanings.get(move.type, "neutral"))
                set_item(row, 1, type_item)

                set_item(row, 2, TableItem(move.document.document_number if move.document else ""))

                user_name = move.user.username if move.user else system_user
                set_item(row, 3, TableItem(user_name))

                # Change Column (Color Coded & Numeric Alignment)
                change_item = TableItem(f"{move.qty_change:+.3f}")
                if move.qty_change > 0:
                    change_item.setForeground(succ_color)
                elif move.qty_change < 0:
                    change_item.setForeground(dang_color)
                change_item.setTextAlignment(num_align)
                set_item(row, 4, change_item)

                bal_item = TableItem(f"{move.balance_after:.3f}")
                bal_item.setTextAlignment(num_align)
                set_item(row, 5, bal_item)
