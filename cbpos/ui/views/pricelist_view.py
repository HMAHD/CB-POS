"""Price list view for managing named price lists and per-item price overrides."""

import logging
from datetime import time, timedelta
from decimal import Decimal

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.price_list_service import PriceListService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import NO_VALUE, format_date, format_number, money_header
from cbpos.core.utils.terminal_guard import catalog_is_read_only
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.components.activation import Activatable
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.dialogs.bulk_price_adjust_dialog import BulkPriceAdjustDialog
from cbpos.ui.dialogs.price_list_dialog import PriceListDialog
from cbpos.ui.dialogs.set_item_price_dialog import SetItemPriceDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import INFO, NEUTRAL, SUCCESS, status_color
from cbpos.ui.styles.style_helpers import refresh_style
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.widgets.elided_label import ElidedLabel
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.widgets.read_only_banner import ReadOnlyBanner
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)

logger = logging.getLogger(__name__)

# Price cells keep their raw Decimal here; the text is display-only (#557).
PRICE_ROLE = Qt.ItemDataRole.UserRole
BATCH_SIZE = 50


def _validity(price_list) -> str:
    start = format_date(price_list.start_date) if price_list.start_date else _t("common.na")
    if price_list.end_date:
        end_day = (
            price_list.end_date.date() - timedelta(days=1)
            if price_list.end_date.time() == time.min
            else price_list.end_date.date()
        )
        end = format_date(end_day)
    else:
        end = _t("common.na")
    return _t("pricelist.valid_range", start=start, end=end)


class _PriceCard(QPushButton):
    def __init__(self, price_list, count, parent):
        super().__init__(parent)
        self.setObjectName("PriceListCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(price_list.name)
        self.setToolTip(price_list.name)
        self.status = PriceListService.get_status(price_list)
        self.title = ElidedLabel()
        self.title.setObjectName("PriceListCardName")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setText(price_list.name)
        status = QLabel(_t(f"pricelist.status_{self.status}"))
        status.setObjectName("PriceListStatusBadge")
        status.setProperty("status", _status_style(self.status))
        dates = QLabel(_validity(price_list))
        dates.setObjectName("PriceListDates")
        dates.setWordWrap(True)
        overrides = QLabel(_t("pricelist.override_count", count=count))
        self.setAccessibleDescription(", ".join([status.text(), dates.text(), overrides.text()]))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(5)
        for label in (self.title, status, dates, overrides):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label)

    def sizeHint(self):
        return QSize(280, self.layout().totalHeightForWidth(280))

    def minimumSizeHint(self):
        return QSize(0, self.sizeHint().height())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


def _status_style(status):
    return {"disabled": "neutral", "expired": "neutral", "upcoming": "accent"}.get(status, "success")


class _CatalogScroll(QScrollArea):
    """Reflow cards when the usable viewport changes, including scrollbar changes."""

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(12)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        container = QWidget()
        container.setLayout(self.grid)
        self.setWidget(container)
        self.columns = 0
        self.visible_cards = []

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self, cards=None):
        columns = max(1, min(3, (self.viewport().width() + 12) // 292))
        if cards is None and columns == self.columns:
            return
        if cards is not None:
            self.visible_cards = cards
        self.columns = columns
        while self.grid.count():
            self.grid.takeAt(0)
        for i, card in enumerate(self.visible_cards):
            self.grid.addWidget(card, *divmod(i, columns))


class PriceListView(QWidget, Activatable):
    """Searchable price list catalog and full-width price editor."""

    def __init__(self):
        """Initialize services, build the UI, and load existing price lists."""
        super().__init__()
        self.setObjectName("PriceListView")
        self.price_list_service = PriceListService()
        self.product_service = ProductService()
        self.current_list = None
        self.cards: dict[int, _PriceCard] = {}
        self._lists = {}
        self._counts = {}
        self._all_products: list = []
        self._price_map: dict[int, Decimal] = {}
        self._displayed_products: list = []
        self._loaded_count: int = 0
        self._search_query: str = ""
        self.init_ui()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)
        self.load_lists()

    def init_ui(self):
        """Keep the terminal permission banner above both pages."""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.read_only_banner = ReadOnlyBanner()
        root.addWidget(self.read_only_banner)
        self.content_stack = QStackedWidget()
        root.addWidget(self.content_stack, 1)

        catalog = QWidget()
        self.content_stack.addWidget(catalog)
        layout = QVBoxLayout(catalog)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        self.catalog_search = QLineEdit()
        self.catalog_search.setClearButtonEnabled(True)
        self.catalog_search.textChanged.connect(self._filter_cards)
        self.catalog_search.returnPressed.connect(self._open_first)
        header.addWidget(self.catalog_search, 1)
        self.btn_add = QPushButton()
        self.btn_add.setObjectName("PriceListAddBtn")
        self.btn_add.setProperty("class", "primary")
        self.btn_add.clicked.connect(self.add_price_list)
        header.addWidget(self.btn_add)
        layout.addLayout(header)

        filters = FlowLayout()
        self.filters = {}
        self.filter_group = QButtonGroup(self)
        for key in ("all", "active", "upcoming", "expired", "disabled"):
            button = QPushButton()
            button.setObjectName("PriceListFilter")
            button.setCheckable(True)
            self.filter_group.addButton(button)
            button.clicked.connect(self._filter_cards)
            self.filters[key] = button
            filters.addWidget(button)
        self.filters["all"].setChecked(True)
        layout.addLayout(filters)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.scroll = _CatalogScroll()
        layout.addWidget(self.scroll, 1)
        self.empty_page = QWidget()
        empty = QVBoxLayout(self.empty_page)
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_text = QLabel()
        self.empty_text.setObjectName("PriceListEmptyText")
        self.empty_text.setWordWrap(True)
        empty.addWidget(self.empty_text)
        self.empty_action = QPushButton()
        self.empty_action.clicked.connect(self._recover_catalog)
        empty.addWidget(self.empty_action, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_page, 1)

        data_page = QWidget()
        self.content_stack.addWidget(data_page)
        data_layout = QVBoxLayout(data_page)
        data_layout.setContentsMargins(16, 16, 16, 16)
        data_layout.setSpacing(10)
        detail = QFrame()
        detail.setObjectName("PriceListHeader")
        detail_layout = QVBoxLayout(detail)
        actions = QHBoxLayout()
        self.btn_back = QPushButton()
        self.btn_back.clicked.connect(self._close_editor)
        actions.addWidget(self.btn_back)
        self.lbl_list_name = ElidedLabel()
        self.lbl_list_name.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_list_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_list_name.setObjectName("PriceListTitle")
        actions.addWidget(self.lbl_list_name, 1)
        self.btn_edit = QPushButton()
        self.btn_edit.setObjectName("PriceListEditBtn")
        self.btn_edit.clicked.connect(self.edit_price_list)
        actions.addWidget(self.btn_edit)
        self.btn_delete = QPushButton()
        self.btn_delete.setObjectName("PriceListDeleteBtn")
        self.btn_delete.setProperty("class", "danger")
        self.btn_delete.clicked.connect(self.delete_price_list)
        actions.addWidget(self.btn_delete)
        detail_layout.addLayout(actions)
        metadata = FlowLayout()
        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("PriceListStatusBadge")
        metadata.addWidget(self.lbl_status)
        self.lbl_dates = QLabel()
        self.lbl_dates.setObjectName("PriceListDates")
        self.lbl_dates.setWordWrap(True)
        metadata.addWidget(self.lbl_dates)
        detail_layout.addLayout(metadata)
        data_layout.addWidget(detail)

        # Search bar
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("PriceListSearchInput")
        self.search_input.setPlaceholderText(_t("pricelist.search_placeholder"))
        self.search_input.setClearButtonEnabled(True)
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        self.search_input.addAction(
            Icons.get(Icons.SEARCH, tokens["TEXT_SECONDARY"]), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search_input.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self.search_input)
        data_layout.addLayout(search_row)

        # Product table
        self.table = QTableWidget()
        self.table.setObjectName("PriceListDataTable")
        self.table.setColumnCount(4)
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.table.setColumnHidden(0, True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.empty_table_state = attach_table_empty_state(self.table, Icons.PRICE_LIST, "common.no_items")
        self.table.doubleClicked.connect(self.edit_item_price)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_item_context_menu)
        self.table.verticalScrollBar().valueChanged.connect(self._on_table_scroll)
        data_layout.addWidget(self.table)

        set_price_row = FlowLayout(align_right=True)
        self.btn_bulk_adjust = QPushButton()
        self.btn_bulk_adjust.setObjectName("BtnBulkAdjust")
        self.btn_bulk_adjust.clicked.connect(self.open_bulk_adjust_dialog)
        set_price_row.addWidget(self.btn_bulk_adjust)

        self.btn_set_item_price = QPushButton()
        self.btn_set_item_price.setObjectName("BtnSetItemPrice")
        self.btn_set_item_price.clicked.connect(self.edit_selected_item_price)
        set_price_row.addWidget(self.btn_set_item_price)

        self.btn_remove_override = QPushButton()
        self.btn_remove_override.setObjectName("BtnRemoveItemOverride")
        self.btn_remove_override.setProperty("class", "danger")
        self.btn_remove_override.clicked.connect(self.remove_selected_item_override)
        self.btn_remove_override.setEnabled(False)
        set_price_row.addWidget(self.btn_remove_override)

        data_layout.addLayout(set_price_row)

        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)

        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.edit_selected_item_price)

        # Footer
        footer = QFrame()
        footer.setObjectName("PriceListFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(8, 6, 8, 6)
        self.lbl_product_count = QLabel()
        self.lbl_product_count.setObjectName("PriceListFooterLabel")
        self.lbl_count = self.lbl_product_count
        footer_layout.addWidget(self.lbl_product_count)
        footer_layout.addStretch()

        self.hint_label = QLabel()
        self.hint_label.setObjectName("PriceListFooterHint")
        self.hint_label.setWordWrap(True)
        footer_layout.addWidget(self.hint_label)
        data_layout.addWidget(footer)

    def _update_read_only_state(self) -> None:
        """Update action buttons and tooltip based on terminal catalog read-only state."""
        is_ro = self.read_only_banner.refresh_visibility()
        tip = _t("catalog.read_only_tooltip") if is_ro else ""
        for btn in (
            self.btn_add,
            self.btn_edit,
            self.btn_delete,
            self.btn_bulk_adjust,
            self.btn_set_item_price,
        ):
            btn.setEnabled(not is_ro)
            btn.setToolTip(tip)

        if is_ro:
            self.btn_remove_override.setEnabled(False)
            self.btn_remove_override.setToolTip(tip)
        else:
            self.btn_remove_override.setToolTip("")
            self._on_table_selection_changed()

    def retranslate_ui(self) -> None:
        """Update all translatable strings."""
        self.read_only_banner.retranslate_ui()
        self._update_read_only_state()
        self.catalog_search.setPlaceholderText(_t("pricelist.catalog_search"))
        self.btn_add.setText(_t("pricelist.dialog_title"))
        self.btn_back.setText(_t("common.back"))
        self.btn_edit.setText(_t("pricelist.btn_edit"))
        self.btn_delete.setText(_t("pricelist.btn_delete"))
        self.notice.setText(_t("pricelist.unavailable"))
        self._render_catalog()
        if self.current_list:
            self._update_header()
        self.table.setHorizontalHeaderLabels(
            [
                _t("pricelist.header_id"),
                _t("pricelist.header_product"),
                money_header(_t("pricelist.header_base_price")),
                money_header(_t("pricelist.header_list_price")),
            ]
        )
        align_numeric_headers(self.table, (2, 3))  # Base Price, List Price
        self.hint_label.setText(_t("pricelist.footer_hint"))
        self.btn_bulk_adjust.setText(_t("pricelist.btn_bulk_adjust"))
        self.btn_set_item_price.setText(_t("pricelist.btn_set_item_price"))
        self.btn_remove_override.setText(_t("pricelist.btn_remove_override"))
        self.search_input.setPlaceholderText(_t("pricelist.search_placeholder"))
        self._update_product_count_label()

    # ------------------------------------------------------------------
    # Status helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _get_price_list_status(price_list) -> tuple[str, QColor]:
        """Return (label, colour) for the list's status -- the same rule checkout uses.

        Returns:
            A tuple of (status_text, foreground_colour).
        """
        status = PriceListService.get_status(price_list)
        meaning = {"disabled": NEUTRAL, "expired": NEUTRAL, "upcoming": INFO}.get(status, SUCCESS)
        return _t(f"pricelist.status_{status}"), status_color(meaning)

    # ------------------------------------------------------------------
    # Catalog
    # ------------------------------------------------------------------

    def load_lists(self):
        """Read all list metadata in two queries regardless of catalog size."""
        self._lists = {pl.id: pl for pl in self.price_list_service.get_all_lists()}
        self._counts = self.price_list_service.get_override_counts()
        self._render_catalog()
        if self.current_list is not None:
            selected = self._lists.get(self.current_list.id)
            if selected is None:
                self._close_editor(missing=True)
            else:
                self.current_list = selected
                self._update_header()
                self.load_items()

    def _render_catalog(self):
        for card in self.cards.values():
            card.hide()
            card.deleteLater()
        self.cards.clear()
        totals = dict.fromkeys(self.filters, 0)
        totals["all"] = len(self._lists)
        for key, pl in self._lists.items():
            card = _PriceCard(pl, self._counts.get(key, 0), self.scroll.widget())
            card.clicked.connect(lambda checked, list_id=key: self._open_by_id(list_id))
            self.cards[key] = card
            totals[card.status] += 1
        for key, button in self.filters.items():
            label = _t("common.all") if key == "all" else _t(f"pricelist.status_{key}")
            button.setText(f"{label} ({totals[key]})")
        self._filter_cards()

    def _filter_cards(self):
        query = self.catalog_search.text().strip().casefold()
        status = next(key for key, button in self.filters.items() if button.isChecked())
        matches = []
        for card in self.cards.values():
            show = (status == "all" or status == card.status) and query in card.accessibleName().casefold()
            if show:
                matches.append(card)
            card.setVisible(show)
        self.scroll.arrange(matches)
        self.scroll.setVisible(bool(matches))
        self.empty_page.setVisible(not matches)
        self.empty_text.setText(_t("pricelist.no_matches" if self.cards else "pricelist.empty_title"))
        self.empty_action.setText(_t("pricelist.clear_filters" if self.cards else "pricelist.create"))
        self.empty_action.setVisible(bool(self.cards) or self.btn_add.isEnabled())

    def _recover_catalog(self):
        if not self.cards:
            self.add_price_list()
            return
        self.filters["all"].setChecked(True)
        self.catalog_search.clear()
        self._filter_cards()
        self.catalog_search.setFocus()

    def _open_first(self):
        if self.scroll.visible_cards:
            self.scroll.visible_cards[0].click()

    def _close_editor(self, *, missing=False):
        key = self.current_list.id
        self.current_list = None
        self._all_products = []
        self._price_map.clear()
        self.search_input.clear()
        self._apply_filter_and_reset_table()
        self.notice.setVisible(missing)
        if not missing:
            self.load_lists()
        self.content_stack.setCurrentIndex(0)
        card = self.cards.get(key)
        (card if card and not card.isHidden() else self.catalog_search).setFocus()

    def _open_by_id(self, list_id):
        """A card can outlive a remote rename or deletion while browsing."""
        selected = next((pl for pl in self.price_list_service.get_all_lists() if pl.id == list_id), None)
        if selected is None:
            self.load_lists()
            self.notice.show()
            self.catalog_search.setFocus()
            return
        self._on_nav_clicked(selected)

    def _on_nav_clicked(self, price_list):
        self.notice.hide()
        self.current_list = price_list
        self._update_header()
        self.search_input.clear()
        self.load_items()
        self.content_stack.setCurrentIndex(1)
        self.search_input.setFocus()

    def _update_header(self):
        self.lbl_list_name.setText(self.current_list.name)
        self.lbl_dates.setText(_validity(self.current_list))
        status = PriceListService.get_status(self.current_list)
        self.lbl_status.setText(_t(f"pricelist.status_{status}"))
        self.lbl_status.setProperty("status", _status_style(status))
        refresh_style(self.lbl_status)

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def load_items(self):
        """Populate the product table with base prices and any list-price overrides (OPT-38)."""
        if not self.current_list:
            return

        self._all_products = self.product_service.get_all_products()
        self._price_map = self.price_list_service.get_override_prices(self.current_list.id)

        self._apply_filter_and_reset_table()

    def _refresh_item_row(self, row: int, product_id: int, new_price: Decimal | None) -> None:
        """Refresh a single override row, cached map, and list override count in place (OPT-41)."""
        if new_price is None:
            self._price_map.pop(product_id, None)
        else:
            self._price_map[product_id] = new_price

        price_item = self.table.item(row, 3)
        if price_item is not None:
            if new_price is not None:
                price_item.setText(format_number(new_price, 2))
                price_item.setData(PRICE_ROLE, new_price)
                price_item.setForeground(status_color(SUCCESS))
            else:
                price_item.setText(NO_VALUE)
                price_item.setData(PRICE_ROLE, None)
                price_item.setData(Qt.ItemDataRole.ForegroundRole, None)

        if self.current_list is not None:
            list_id = self.current_list.id
            new_count = len(self._price_map)
            self._counts[list_id] = new_count
            self._lists[list_id] = self.current_list
            self._update_header()
            card = self.cards.get(list_id)
            if card is not None:
                count_text = _t("pricelist.override_count", count=new_count)
                # Last label inside _PriceCard displays override count
                labels = card.findChildren(QLabel)
                if labels:
                    labels[-1].setText(count_text)
        self._on_table_selection_changed()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip()
        self._apply_filter_and_reset_table()

    def _apply_filter_and_reset_table(self) -> None:
        query = self._search_query.lower()
        if not query:
            self._displayed_products = list(self._all_products)
        else:
            self._displayed_products = [
                p
                for p in self._all_products
                if query in (p.display_name or "").lower()
                or query in (p.name_en or "").lower()
                or (p.barcode and query in p.barcode.lower())
            ]

        self.table.setRowCount(0)
        self._loaded_count = 0
        self._load_more_items()
        self._update_product_count_label()
        self.table.verticalScrollBar().setValue(0)

    def _load_more_items(self) -> None:
        if self._loaded_count >= len(self._displayed_products):
            return

        next_batch = self._displayed_products[self._loaded_count : self._loaded_count + BATCH_SIZE]
        with batch_table_update(self.table):
            table = self.table
            insert_row = table.insertRow
            set_item = table.setItem
            TableItem = QTableWidgetItem
            num_align = NUMERIC_ALIGNMENT
            price_role = PRICE_ROLE
            fmt_num = format_number
            no_val = NO_VALUE
            color_success = status_color(SUCCESS)
            price_map = self._price_map

            for p in next_batch:
                row = table.rowCount()
                insert_row(row)

                set_item(row, 0, TableItem(str(p.id)))
                set_item(row, 1, TableItem(p.display_name))
                base_item = TableItem(fmt_num(p.price, 2))
                base_item.setTextAlignment(num_align)
                # Edit/context-menu read the raw Decimal, never the display text (#557)
                base_item.setData(price_role, p.price)
                set_item(row, 2, base_item)

                list_price = price_map.get(p.id)
                price_display = fmt_num(list_price, 2) if list_price is not None else no_val

                price_item = TableItem(price_display)
                price_item.setTextAlignment(num_align)
                price_item.setData(price_role, list_price)  # None = no override
                if list_price is not None:
                    price_item.setForeground(color_success)

                set_item(row, 3, price_item)

        self._loaded_count += len(next_batch)
        self._update_product_count_label()
        self._on_table_selection_changed()

    def _on_table_scroll(self, value: int) -> None:
        scrollbar = self.table.verticalScrollBar()
        if scrollbar.maximum() > 0 and value >= scrollbar.maximum() - 5:
            self._load_more_items()

    def _update_product_count_label(self) -> None:
        total_all = len(self._all_products)
        total_filtered = len(self._displayed_products)
        if self._search_query:
            text = _t("pricelist.showing_count", count=self._loaded_count, total=total_filtered)
        else:
            if self._loaded_count < total_all:
                text = _t("pricelist.showing_count", count=self._loaded_count, total=total_all)
            else:
                text = _t("pricelist.product_count", count=total_all)
        self.lbl_product_count.setText(text)

    def add_price_list(self):
        """Open the create dialog and persist a new price list on accept."""
        if catalog_is_read_only():
            return

        dialog = PriceListDialog(self)
        if dialog.exec():
            name, start, end, is_active = dialog.get_data()
            try:
                self.price_list_service.create_price_list(name, start, end, is_active=is_active)
                self.load_lists()
            except Exception as e:
                logger.exception("Failed to create price list: %s", e)
                QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))

    def edit_price_list(self) -> None:
        """Rename the currently selected price list and/or edit its dates."""
        if catalog_is_read_only():
            return

        if not self.current_list:
            QMessageBox.information(
                self,
                _t("pricelist.no_selection_title"),
                _t("pricelist.no_selection_edit_msg"),
            )
            return

        list_id = self.current_list.id
        dialog = PriceListDialog(self, price_list=self.current_list)
        if not dialog.exec():
            return

        name, start, end, is_active = dialog.get_data()
        try:
            self.price_list_service.update_price_list(
                list_id, name=name, start_date=start, end_date=end, is_active=is_active
            )
        except Exception as e:
            logger.exception("Failed to update price list: %s", e)
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        self.load_lists()

    def delete_price_list(self) -> None:
        """Delete the currently selected price list after confirmation."""
        if catalog_is_read_only():
            return

        if not self.current_list:
            QMessageBox.information(
                self,
                _t("pricelist.no_selection_title"),
                _t("pricelist.no_selection_msg"),
            )
            return

        reply = QMessageBox.question(
            self,
            _t("pricelist.confirm_delete_title"),
            _t("pricelist.confirm_delete_msg", name=self.current_list.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            try:
                self.price_list_service.delete_price_list(self.current_list.id)
                self._close_editor()
            except Exception as e:
                logger.exception("Failed to delete price list: %s", e)
                QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))

    def edit_item_price(self, index):
        """Open the price editor for the double-clicked table row."""
        if catalog_is_read_only():
            return
        self._edit_item_price_row(index.row())

    def edit_selected_item_price(self) -> None:
        """Open the price editor for the currently selected row (button/Enter key)."""
        if catalog_is_read_only():
            return
        self._edit_item_price_row(self.table.currentRow())

    def remove_selected_item_override(self) -> None:
        """Remove the list price for the currently selected row via button."""
        if catalog_is_read_only():
            return
        row = self.table.currentRow()
        if row >= 0 and self._list_price(row) is not None:
            self._remove_item_override(row)

    def _on_table_selection_changed(self) -> None:
        if catalog_is_read_only():
            self.btn_remove_override.setEnabled(False)
            return
        row = self.table.currentRow()
        has_override = (row >= 0) and (self._list_price(row) is not None)
        self.btn_remove_override.setEnabled(has_override)

    def open_bulk_adjust_dialog(self) -> None:
        """Open the bulk price adjust dialog for the current price list (#544)."""
        if catalog_is_read_only() or not self.current_list:
            return

        selected_product_ids = []
        selected_indexes = self.table.selectionModel().selectedRows()
        for idx in selected_indexes:
            row = idx.row()
            try:
                pid = int(self.table.item(row, 0).text())
                selected_product_ids.append(pid)
            except (ValueError, AttributeError):
                continue

        dialog = BulkPriceAdjustDialog(
            price_list_id=self.current_list.id,
            price_list_name=self.current_list.name,
            selected_product_ids=selected_product_ids,
            parent=self,
        )
        if dialog.exec():
            self.load_lists()

    def _show_item_context_menu(self, position) -> None:
        if catalog_is_read_only():
            return

        item = self.table.itemAt(position)
        if not item or not self.current_list:
            return

        row = item.row()
        if self._list_price(row) is None:
            return

        menu = build_menu(
            [
                MenuAction(
                    label=_t("pricelist.context_remove_override"),
                    icon=Icons.DELETE,
                    danger=True,
                    callback=lambda: self._remove_item_override(row),
                ),
            ],
            parent=self,
        )
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _remove_item_override(self, row: int) -> None:
        if catalog_is_read_only() or not self.current_list:
            return

        product_id = int(self.table.item(row, 0).text())
        product_name = self.table.item(row, 1).text()

        reply = QMessageBox.question(
            self,
            _t("pricelist.confirm_remove_override_title"),
            _t("pricelist.confirm_remove_override_msg", name=product_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self.price_list_service.delete_item_price(self.current_list.id, product_id)
            self._refresh_item_row(row, product_id, None)
        except Exception as e:
            logger.exception("Failed to delete item price: %s", e)
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))

    def _list_price(self, row: int) -> Decimal | None:
        """The row's price-list override as a Decimal, or None if it has none."""
        return self.table.item(row, 3).data(PRICE_ROLE)

    def _edit_item_price_row(self, row: int) -> None:
        if catalog_is_read_only() or not self.current_list or row < 0:
            return

        product_id = int(self.table.item(row, 0).text())
        product_name = self.table.item(row, 1).text()
        base_price = self.table.item(row, 2).data(PRICE_ROLE)
        list_price = self._list_price(row)
        current_price = list_price if list_price is not None else base_price

        dialog = SetItemPriceDialog(product_name, current_price, parent=self)
        if dialog.exec():
            new_price = dialog.get_price()
            try:
                self.price_list_service.set_item_price(self.current_list.id, product_id, new_price)
                self._refresh_item_row(row, product_id, new_price)
            except Exception as e:
                logger.exception("Failed to set item price: %s", e)
                QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))

    def on_activated(self) -> None:
        """Reload when this view is shown again, so the user never sees stale data."""
        self._update_read_only_state()
        self.load_lists()
