"""Dialog for managing product categories (CRUD) with 2-pane master-detail layout (#1085)."""

from __future__ import annotations

import logging
import weakref

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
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
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.models import Category
from cbpos.core.services.category_service import CategoryService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.terminal_guard import CatalogReadOnlyError, catalog_is_read_only
from cbpos.i18n import _t
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.dialog_footer import make_close_footer
from cbpos.ui.widgets.read_only_banner import ReadOnlyBanner
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    attach_table_empty_state,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)

CATEGORY_ID_ROLE = Qt.ItemDataRole.UserRole


def _color_icon(hex_color: str, border_color: str, size: int = 14) -> QIcon:
    """Create a rounded, bordered HiDPI colour swatch icon visible on both themes."""
    dpr = 2
    canvas = QPixmap(size * dpr, size * dpr)
    canvas.fill(Qt.GlobalColor.transparent)
    canvas.setDevicePixelRatio(float(dpr))
    painter = QPainter(canvas)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(border_color))
        painter.setBrush(QColor(hex_color))
        painter.drawRoundedRect(1, 1, size - 2, size - 2, 3, 3)
    finally:
        painter.end()
    return QIcon(canvas)


class CategoryManagerDialog(QDialog):
    """Category manager with 2-pane tree browser, searchable filter, and inline validation."""

    def __init__(self, parent=None):
        """Initialize the dialog and load the category tree."""
        super().__init__(parent)
        self.setWindowTitle(_t("category_manager.title"))
        self.setMinimumSize(680, 480)
        self.resize(840, 600)
        self.setObjectName("CategoryManagerDialog")

        tokens = self._tokens()
        self.selected_color = tokens["ACCENT"]
        self._editing_id: int | None = None
        self._visible_row_count = 0
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._hide_status_feedback)

        self._setup_ui()
        self._setup_shortcuts()
        self._load_tree()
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

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        # ── Compact Orientation Header ──
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        self.lbl_subtitle = QLabel(_t("category_manager.subtitle"))
        self.lbl_subtitle.setObjectName("CrudHeaderSubtitle")
        self.lbl_subtitle.setWordWrap(True)
        header_row.addWidget(self.lbl_subtitle, 1)

        self.lbl_count_badge = QLabel(_t("category_manager.count_badge", count=0))
        self.lbl_count_badge.setObjectName("CrudCountBadge")
        header_row.addWidget(self.lbl_count_badge)
        root.addLayout(header_row)

        # ── Read-Only Till Banner ──
        self.read_only_banner = ReadOnlyBanner()
        root.addWidget(self.read_only_banner)

        # ── 2-Pane Resizable Master-Detail Body ──
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left pane: Search + New + Tree
        left_widget = QWidget()
        left = QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(8)

        list_toolbar = QHBoxLayout()
        list_toolbar.setSpacing(8)
        self.txt_search = QLineEdit()
        self.txt_search.setObjectName("CrudSearchInput")
        self.txt_search.setPlaceholderText(_t("category_manager.search_placeholder"))
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.textChanged.connect(self._apply_search_filter)
        list_toolbar.addWidget(self.txt_search, 1)

        self.btn_new = QPushButton(_t("category_manager.btn_new"))
        self.btn_new.setProperty("class", "secondary")
        self.btn_new.setAutoDefault(False)
        self.btn_new.clicked.connect(self._clear_form)
        list_toolbar.addWidget(self.btn_new)
        left.addLayout(list_toolbar)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([_t("category_manager.col_category"), _t("category_manager.col_products")])
        configure_table_columns(
            self.tree.header(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.tree.headerItem().setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.currentItemChanged.connect(self._on_selection_changed)
        self.empty_state = attach_table_empty_state(self.tree, Icons.INVENTORY, "common.no_items")
        tree_model = self.tree.model()
        if tree_model is not None:
            for sig in (
                tree_model.rowsInserted,
                tree_model.rowsRemoved,
                tree_model.modelReset,
                tree_model.layoutChanged,
            ):
                sig.connect(self._sync_empty_state)
        left.addWidget(self.tree, 1)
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

        self.lbl_mode_heading = QLabel(_t("category_manager.new_title"))
        self.lbl_mode_heading.setObjectName("CrudModeHeading")
        self.lbl_mode_heading.setWordWrap(True)
        card_layout.addWidget(self.lbl_mode_heading)

        card_layout.addWidget(QLabel(_t("category_manager.name_label")))
        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText(_t("category_manager.name_placeholder"))
        self.txt_name.textChanged.connect(self._clear_inline_error)
        self.txt_name.returnPressed.connect(self._save_category)
        card_layout.addWidget(self.txt_name)

        card_layout.addWidget(QLabel(_t("category_manager.parent_label")))
        self.combo_parent = QComboBox()
        self.combo_parent.setToolTip(_t("category.parent_hint"))
        card_layout.addWidget(self.combo_parent)

        self.lbl_parent_hint = QLabel(_t("category.parent_hint"))
        self.lbl_parent_hint.setProperty("class", "muted")
        self.lbl_parent_hint.setWordWrap(True)
        self.lbl_parent_hint.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        card_layout.addWidget(self.lbl_parent_hint)

        # Colour picker row with swatch + button + hex readout
        card_layout.addWidget(QLabel(_t("category_manager.color_label")))
        color_row = QHBoxLayout()
        color_row.setSpacing(8)
        self.lbl_color = QLabel()
        self.lbl_color.setFixedSize(28, 28)
        self.btn_pick_color = QPushButton(_t("category_manager.pick_color"))
        self.btn_pick_color.setProperty("class", "secondary")
        self.btn_pick_color.setAutoDefault(False)
        self.btn_pick_color.clicked.connect(self._pick_color)
        self.lbl_color_hex = QLabel()
        self.lbl_color_hex.setObjectName("CrudColorHex")
        self._update_color_preview()
        color_row.addWidget(self.lbl_color)
        color_row.addWidget(self.btn_pick_color)
        color_row.addWidget(self.lbl_color_hex)
        color_row.addStretch()
        card_layout.addLayout(color_row)

        # Tax exemption options
        self.chk_vat_exempt = QCheckBox(_t("category_manager.vat_exempt"))
        self.chk_sscl_exempt = QCheckBox(_t("category_manager.sscl_exempt"))
        self.lbl_tax_exempt_hint = QLabel(_t("category_manager.tax_exemptions_disabled_hint"))
        self.lbl_tax_exempt_hint.setProperty("class", "muted")
        self.lbl_tax_exempt_hint.setWordWrap(True)

        tax_exemptions_enabled = bool(ConfigService.get("item_tax_exemptions"))
        if tax_exemptions_enabled:
            card_layout.addWidget(self.chk_vat_exempt)
            card_layout.addWidget(self.chk_sscl_exempt)
            self.lbl_tax_exempt_hint.hide()
        else:
            self.chk_vat_exempt.hide()
            self.chk_sscl_exempt.hide()
            card_layout.addWidget(self.lbl_tax_exempt_hint)

        from cbpos.core.services.warranty_service import WarrantyService

        if WarrantyService.is_enabled():
            card_layout.addWidget(QLabel(_t("category_manager.default_warranty")))
            self.combo_warranty = QComboBox()
            self._populate_warranty_combo()
            card_layout.addWidget(self.combo_warranty)

        # Inline validation error label
        self.lbl_inline_error = QLabel()
        self.lbl_inline_error.setObjectName("CrudInlineError")
        self.lbl_inline_error.setWordWrap(True)
        self.lbl_inline_error.hide()
        card_layout.addWidget(self.lbl_inline_error)

        # Primary action row: Save + Clear
        primary_row = QHBoxLayout()
        primary_row.setSpacing(8)
        self.btn_save = QPushButton(_t("category_manager.save_new"))
        self.btn_save.setProperty("class", "primary")
        self.btn_save.setAutoDefault(False)
        self.btn_save.clicked.connect(self._save_category)
        primary_row.addWidget(self.btn_save, 1)

        self.btn_clear = QPushButton(_t("category_manager.clear_new"))
        self.btn_clear.setProperty("class", "secondary")
        self.btn_clear.setAutoDefault(False)
        self.btn_clear.clicked.connect(self._clear_form)
        primary_row.addWidget(self.btn_clear)
        card_layout.addLayout(primary_row)

        # Hairline divider separating destructive Delete from Save
        divider = QFrame()
        divider.setObjectName("CrudDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        card_layout.addWidget(divider)

        danger_row = QHBoxLayout()
        self.btn_delete = QPushButton(_t("category_manager.delete_selected"))
        self.btn_delete.setProperty("class", "danger")
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.setEnabled(False)
        self.btn_delete.clicked.connect(self._delete_category)
        danger_row.addWidget(self.btn_delete)
        danger_row.addStretch()
        card_layout.addLayout(danger_row)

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
        splitter.setSizes([380, 460])
        root.addWidget(splitter, 1)

        # ── Dialog Footer ──
        footer_layout, self.btn_close = make_close_footer(on_close=self.accept)
        root.addLayout(footer_layout)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._clear_form)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_category)
        del_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.tree)
        del_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        del_shortcut.activated.connect(self._delete_category)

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
        self._update_color_preview()

    def _apply_read_only_state(self) -> None:
        is_ro = catalog_is_read_only()
        self.read_only_banner.refresh_visibility()
        tip = _t("catalog.read_only_tooltip") if is_ro else ""
        controls = [
            self.txt_name,
            self.combo_parent,
            self.btn_pick_color,
            self.chk_vat_exempt,
            self.chk_sscl_exempt,
            self.btn_save,
            self.btn_clear,
            self.btn_new,
        ]
        if hasattr(self, "combo_warranty"):
            controls.append(self.combo_warranty)
        for widget in controls:
            widget.setEnabled(not is_ro)
            widget.setToolTip(tip)
        if is_ro:
            self.btn_delete.setEnabled(False)
            self.btn_delete.setToolTip(tip)
        else:
            self.btn_delete.setEnabled(self._editing_id is not None)
            self.btn_delete.setToolTip("")
        self._refresh_theme_icons()

    # ── Tree loading & filtering ──

    def _load_tree(self) -> None:
        """Reload the full category tree from service."""
        tokens = self._tokens()
        self.tree.blockSignals(True)
        self.tree.clear()
        categories = CategoryService.get_top_level_with_subcategories_and_products()
        total_count = 0

        for cat in categories:
            item = self._make_tree_item(cat, tokens)
            self.tree.addTopLevelItem(item)
            total_count += 1
            for sub in sorted(cat.subcategories, key=lambda c: c.name):
                child = self._make_tree_item(sub, tokens)
                item.addChild(child)
                total_count += 1

        self.tree.expandAll()
        self.tree.clearSelection()
        self.tree.setCurrentItem(None)
        self.tree.blockSignals(False)

        self.lbl_count_badge.setText(_t("category_manager.count_badge", count=total_count))
        self._populate_parent_combo()
        self._apply_search_filter(self.txt_search.text())

    def _make_tree_item(self, cat: Category, tokens: dict[str, str]) -> QTreeWidgetItem:
        product_count = len(cat.products) if cat.products else 0
        item = QTreeWidgetItem([cat.name, str(product_count)])
        item.setData(0, CATEGORY_ID_ROLE, cat.id)
        item.setTextAlignment(1, NUMERIC_ALIGNMENT)
        swatch = cat.color or tokens["TEXT_SECONDARY"]
        item.setIcon(0, _color_icon(swatch, tokens["BORDER"]))
        return item

    def _apply_search_filter(self, text: str) -> None:
        """Filter tree items while keeping parent branches visible for matching subcategories."""
        needle = text.strip().lower()
        visible_count = 0
        for i in range(self.tree.topLevelItemCount()):
            parent = self.tree.topLevelItem(i)
            parent_matches = not needle or needle in parent.text(0).lower()
            any_child_matches = False
            for j in range(parent.childCount()):
                child = parent.child(j)
                child_matches = not needle or parent_matches or needle in child.text(0).lower()
                child.setHidden(not child_matches)
                if child_matches:
                    any_child_matches = True
            show_parent = parent_matches or any_child_matches
            parent.setHidden(not show_parent)
            if show_parent:
                visible_count += 1
                if needle and any_child_matches:
                    parent.setExpanded(True)
        self._visible_row_count = visible_count
        self._sync_empty_state()

    def _sync_empty_state(self, *_args) -> None:
        """Keep empty-state overlay aligned with filtered visibility after model signals."""
        self.empty_state.setVisible(self._visible_row_count == 0)

    def _populate_parent_combo(self, exclude_id: int | None = None) -> None:
        """Populate parent combo with top-level categories only (#921)."""
        tokens = self._tokens()
        self.combo_parent.clear()
        self.combo_parent.addItem(_t("category_manager.none_top_level"), None)

        top_cats = CategoryService.get_top_level()
        for c in top_cats:
            if c.id != exclude_id:
                swatch = c.color or tokens["TEXT_SECONDARY"]
                self.combo_parent.addItem(_color_icon(swatch, tokens["BORDER"]), c.name, c.id)

    # ── Selection ──

    def _populate_warranty_combo(self, inactive_policy_id: int | None = None) -> None:
        """Populate warranty dropdown with active policies plus at most one assigned inactive policy."""
        from cbpos.core.services.warranty_service import WarrantyService

        self.combo_warranty.clear()
        self.combo_warranty.addItem(_t("category_manager.warranty_none"), None)
        for pol in WarrantyService.list_policies(include_inactive=False):
            self.combo_warranty.addItem(pol.get_display_name(), pol.id)
        if inactive_policy_id is not None and self.combo_warranty.findData(inactive_policy_id) < 0:
            pol = WarrantyService.get_policy(inactive_policy_id)
            if pol:
                self.combo_warranty.addItem(
                    f"{pol.get_display_name()}{_t('common.inactive_suffix')}",
                    pol.id,
                )

    def _on_selection_changed(self, current: QTreeWidgetItem | None, _prev: QTreeWidgetItem | None) -> None:
        has_selection = current is not None
        is_ro = catalog_is_read_only()
        self.btn_delete.setEnabled(has_selection and not is_ro)
        self._refresh_theme_icons()

        if not has_selection:
            self._editing_id = None
            self._clear_inline_error()
            self.lbl_mode_heading.setText(_t("category_manager.new_title"))
            self.btn_save.setText(_t("category_manager.save_new"))
            if hasattr(self, "combo_warranty"):
                self._populate_warranty_combo()
            if not is_ro:
                self.combo_parent.setEnabled(True)
                self.combo_parent.setToolTip(_t("category.parent_hint"))
            self.lbl_parent_hint.setText(_t("category.parent_hint"))
            return

        cat_id = current.data(0, CATEGORY_ID_ROLE)
        self._editing_id = cat_id

        cat = CategoryService.get_by_id(cat_id)
        if not cat:
            return

        tokens = self._tokens()
        self._clear_inline_error()
        self.txt_name.setText(cat.name)
        self.selected_color = cat.color or tokens["ACCENT"]
        self._update_color_preview()
        self.chk_vat_exempt.setChecked(bool(cat.tax_exempt))
        self.chk_sscl_exempt.setChecked(bool(cat.sscl_exempt))
        if hasattr(self, "combo_warranty"):
            assigned_id = getattr(cat, "default_warranty_policy_id", None)
            self._populate_warranty_combo(inactive_policy_id=assigned_id)
            w_idx = self.combo_warranty.findData(assigned_id)
            self.combo_warranty.setCurrentIndex(max(0, w_idx))

        # Rebuild parent combo excluding self
        self._populate_parent_combo(exclude_id=cat_id)
        idx = self.combo_parent.findData(cat.parent_id)
        if idx >= 0:
            self.combo_parent.setCurrentIndex(idx)

        has_subcategories = bool(CategoryService.get_descendant_ids(cat_id))
        self.lbl_parent_hint.setText(
            _t("category.has_children_locked") if has_subcategories else _t("category.parent_hint")
        )
        if not is_ro:
            if has_subcategories:
                self.combo_parent.setEnabled(False)
                self.combo_parent.setToolTip(_t("category.has_children_locked"))
            else:
                self.combo_parent.setEnabled(True)
                self.combo_parent.setToolTip(_t("category.parent_hint"))

        self.lbl_mode_heading.setText(_t("category_manager.edit_title", name=cat.name))
        self.btn_save.setText(_t("category_manager.update"))

    # ── Feedback helpers ──

    def _show_inline_error(self, message: str) -> None:
        self.txt_name.setProperty("error", True)
        refresh_style(self.txt_name)
        self.lbl_inline_error.setText(message)
        self.lbl_inline_error.show()
        self.txt_name.setFocus()

    def _clear_inline_error(self) -> None:
        if self.txt_name.property("error"):
            self.txt_name.setProperty("error", False)
            refresh_style(self.txt_name)
        self.lbl_inline_error.hide()

    def _show_status_feedback(self, message: str) -> None:
        self.lbl_status_feedback.setText(message)
        self.lbl_status_feedback.show()
        self._feedback_timer.start(5000)

    def _hide_status_feedback(self) -> None:
        self.lbl_status_feedback.hide()

    # ── Actions ──

    def _save_category(self) -> None:
        """Add or update a category based on current editing state."""
        if catalog_is_read_only():
            return

        name = self.txt_name.text().strip()
        if not name:
            self._show_inline_error(_t("category_manager.name_required"))
            return

        parent_id = self.combo_parent.currentData()
        tax_exempt = self.chk_vat_exempt.isChecked()
        sscl_exempt = self.chk_sscl_exempt.isChecked()
        is_edit = bool(self._editing_id)

        try:
            kwargs = {
                "name": name,
                "color": self.selected_color,
                "parent_id": parent_id,
                "tax_exempt": tax_exempt,
                "sscl_exempt": sscl_exempt,
            }
            if hasattr(self, "combo_warranty"):
                kwargs["default_warranty_policy_id"] = self.combo_warranty.currentData()

            if is_edit:
                CategoryService.update(self._editing_id, **kwargs)
            else:
                CategoryService.create(**kwargs)
        except (ValueError, PermissionError, CatalogReadOnlyError) as e:
            QMessageBox.warning(self, _t("common.error"), translate_error(str(e)))
            return
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        self._load_tree()
        self._clear_form()
        msg_key = "category_manager.saved_updated" if is_edit else "category_manager.saved_added"
        self._show_status_feedback(_t(msg_key, name=name))

    def _delete_category(self) -> None:
        if catalog_is_read_only():
            return

        current = self.tree.currentItem()
        if not current:
            return

        cat_id = current.data(0, CATEGORY_ID_ROLE)
        cat_name = current.text(0)

        descendant_ids = CategoryService.get_descendant_ids(cat_id)
        all_ids = {cat_id} | descendant_ids
        product_count = CategoryService.get_product_count_for_ids(all_ids)

        if product_count > 0:
            QMessageBox.warning(
                self,
                _t("category_manager.cannot_delete_title"),
                _t(
                    "category_manager.cannot_delete_msg",
                    name=cat_name,
                    count=product_count,
                ),
            )
            return

        sub_count = len(descendant_ids)
        msg = _t("category_manager.confirm_delete_msg", name=cat_name)
        if sub_count > 0:
            msg += "\n\n" + _t("category_manager.confirm_delete_sub", count=sub_count)

        reply = QMessageBox.question(
            self,
            _t("category_manager.confirm_delete_title"),
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            CategoryService.delete_with_descendants(cat_id)
        except (ValueError, PermissionError, CatalogReadOnlyError) as e:
            QMessageBox.warning(self, _t("common.error"), translate_error(str(e)))
            return
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        self._load_tree()
        self._clear_form()
        self._show_status_feedback(_t("category_manager.deleted_feedback", name=cat_name))

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self.selected_color), self, _t("category_manager.select_color"))
        if color.isValid():
            self.selected_color = color.name().upper()
            self._update_color_preview()

    def _update_color_preview(self) -> None:
        """Update the HiDPI colour swatch preview and hex text label."""
        tokens = self._tokens()
        pm = _color_icon(self.selected_color, tokens["BORDER"], size=26).pixmap(26, 26)
        self.lbl_color.setPixmap(pm)
        if hasattr(self, "lbl_color_hex"):
            self.lbl_color_hex.setText(self.selected_color.upper())

    def _clear_form(self) -> None:
        """Clear form and reset to 'add new' mode."""
        if catalog_is_read_only():
            return
        tokens = self._tokens()
        self._editing_id = None
        self._clear_inline_error()
        self.txt_name.clear()
        self.selected_color = tokens["ACCENT"]
        self._update_color_preview()
        self.chk_vat_exempt.setChecked(False)
        self.chk_sscl_exempt.setChecked(False)
        if hasattr(self, "combo_warranty"):
            self._populate_warranty_combo()
            self.combo_warranty.setCurrentIndex(0)
        self.lbl_mode_heading.setText(_t("category_manager.new_title"))
        self.btn_save.setText(_t("category_manager.save_new"))
        self.btn_delete.setEnabled(False)
        self.tree.blockSignals(True)
        self.tree.clearSelection()
        self.tree.setCurrentItem(None)
        self.tree.blockSignals(False)
        self.combo_parent.setEnabled(True)
        self.combo_parent.setToolTip(_t("category.parent_hint"))
        self.lbl_parent_hint.setText(_t("category.parent_hint"))
        self._populate_parent_combo()
        self._refresh_theme_icons()
        self.txt_name.setFocus()
