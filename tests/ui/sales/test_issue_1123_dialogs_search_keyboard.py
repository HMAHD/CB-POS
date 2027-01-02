"""TDD regression tests for AU09 Batch 2 (#1123): dialogs, search, and keyboard access.

Covers: U02, U05, U06, U09, U10, U12, U13, W07, W08, W09, W10, Z05.
"""

from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QLocale, QPoint, Qt
from PyQt6.QtGui import QColor, QValidator
from PyQt6.QtWidgets import QBoxLayout, QDialog, QPushButton, QTableWidget

from cbpos.core.constants.features import ShopTypes
from cbpos.core.constants.status import PaymentMethodKind
from cbpos.core.models import Category, Customer, PaymentMethod, Product
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import get_language, set_language
from cbpos.ui.dialogs.advanced_search_dialog import AdvancedSearchDialog
from cbpos.ui.dialogs.payment_dialog import PaymentDialog
from cbpos.ui.dialogs.quantity_dialog import QuantityDialog
from cbpos.ui.dialogs.set_item_price_dialog import SetItemPriceDialog
from cbpos.ui.dialogs.setup_wizard import SetupWizard
from cbpos.ui.dialogs.shortcuts_help_dialog import ShortcutsHelpDialog
from cbpos.ui.styles.tokens import THEME_TOKENS
from tests.helpers.qss import rendered_qss

pytestmark = pytest.mark.usefixtures("qapp")


def _wcag_luminance(color: QColor) -> float:
    def _chan(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * _chan(color.redF()) + 0.7152 * _chan(color.greenF()) + 0.0722 * _chan(color.blueF())


def _contrast_ratio(c1: QColor, c2: QColor) -> float:
    l1 = _wcag_luminance(c1)
    l2 = _wcag_luminance(c2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _make_methods(db_session):
    cash = db_session.query(PaymentMethod).filter_by(name="Cash").first()
    if cash is None:
        cash = PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, is_active=True, shortcut="F12")
        db_session.add(cash)
    card = db_session.query(PaymentMethod).filter_by(name="Card").first()
    if card is None:
        card = PaymentMethod(name="Card", kind=PaymentMethodKind.CARD, is_cash=False, is_active=True, shortcut="F9")
        db_session.add(card)
    db_session.commit()
    return cash, card


def _make_product(name_en="Test Item", barcode="123456", price="100.00", stock_qty="1.000", unit=None):
    p = MagicMock()
    p.id = 1
    p.name_en = name_en
    p.name_si = ""
    p.name_ta = ""
    p.barcode = barcode
    p.price = Decimal(price)
    p.stock_qty = Decimal(stock_qty)
    p.unit = unit
    p.category = None
    p.get_display_name = lambda lang=None: name_en
    return p


def _make_unit(name="Kilogram", abbr="kg", decimal_places=3):
    u = MagicMock()
    u.name = name
    u.abbreviation = abbr
    u.decimal_places = decimal_places
    return u


# ── U02: PaymentDialog F12 quick cash gated by setting & accurate labels ────


class TestIssue1123U02PaymentF12:
    @pytest.mark.parametrize("quick_pay_on", [True, False])
    def test_issue_1123_u02_covered_bill_f12_finishes_without_switching_to_cash(self, db_session, quick_pay_on):
        _make_methods(db_session)
        ConfigService.set("quick_pay_enabled", quick_pay_on)
        dlg = PaymentDialog(Decimal("500.00"))
        try:
            card_method, card_btn = next((m, b) for b, m in dlg._method_buttons if not m.is_cash)
            dlg.select_method(card_method, card_btn)
            dlg.txt_amount.setText("500.00")
            dlg.add_payment()
            assert dlg.btn_finish.isEnabled()

            with patch.object(dlg, "_finish_sale") as spy_finish:
                dlg.quick_pay_cash()

            spy_finish.assert_called_once()
            assert len(dlg.payments) == 1
            assert dlg.payments[0]["method"] == "Card"
            assert "(F12)" in dlg.btn_finish.text()
        finally:
            dlg.deleteLater()

    def test_issue_1123_u02_unpaid_and_partial_quick_pay_off_blocks_auto_cash(self, db_session):
        _make_methods(db_session)
        ConfigService.set("quick_pay_enabled", False)
        dlg = PaymentDialog(Decimal("500.00"))
        try:
            # Unpaid
            assert not dlg.btn_finish.isEnabled()
            assert "(F12)" not in dlg.btn_finish.text()
            with patch.object(dlg, "_finish_sale") as spy_finish:
                dlg.quick_pay_cash()
            spy_finish.assert_not_called()
            assert dlg.payments == []

            # Partial (Card 200)
            card_method, card_btn = next((m, b) for b, m in dlg._method_buttons if not m.is_cash)
            dlg.select_method(card_method, card_btn)
            dlg.txt_amount.setText("200.00")
            dlg.add_payment()
            assert not dlg.btn_finish.isEnabled()
            with patch.object(dlg, "_finish_sale") as spy_finish:
                dlg.quick_pay_cash()
            spy_finish.assert_not_called()
            assert len(dlg.payments) == 1
            assert dlg.payments[0]["method"] == "Card"
        finally:
            dlg.deleteLater()

    def test_issue_1123_u02_unpaid_and_partial_quick_pay_on_adds_cash_and_labels_hint(self, db_session):
        _make_methods(db_session)
        ConfigService.set("quick_pay_enabled", True)

        # Unpaid bill
        dlg1 = PaymentDialog(Decimal("500.00"))
        try:
            assert not dlg1.btn_finish.isEnabled()
            assert "(F12)" not in dlg1.btn_finish.text()
            assert "F12" in dlg1.lbl_f12_hint.text()
            assert "500.00" in dlg1.lbl_f12_hint.text()
            with patch.object(dlg1, "_finish_sale") as spy_finish:
                dlg1.quick_pay_cash()
            spy_finish.assert_called_once()
            assert dlg1.payments == [{"method": "Cash", "amount": Decimal("500.00")}]
        finally:
            dlg1.deleteLater()

        # Partial bill (Card 200, remaining 300)
        dlg2 = PaymentDialog(Decimal("500.00"))
        try:
            card_method, card_btn = next((m, b) for b, m in dlg2._method_buttons if not m.is_cash)
            dlg2.select_method(card_method, card_btn)
            dlg2.txt_amount.setText("200.00")
            dlg2.add_payment()
            assert not dlg2.btn_finish.isEnabled()
            assert "300.00" in dlg2.lbl_f12_hint.text()
            with patch.object(dlg2, "_finish_sale") as spy_finish:
                dlg2.quick_pay_cash()
            spy_finish.assert_called_once()
            assert dlg2.payments == [
                {"method": "Card", "amount": Decimal("200.00")},
                {"method": "Cash", "amount": Decimal("300.00")},
            ]
        finally:
            dlg2.deleteLater()


# ── U05 & U06: Precision, finite values, range, and single locale policy ────


class TestIssue1123U05U06QuantityAndLocale:
    @pytest.mark.parametrize(
        "bad_value",
        ["", "0", "-1", "0.0009", "1.2345", "999999999.001", "1000000000", "NaN", "Infinity", "-Infinity", "1e2"],
    )
    def test_issue_1123_u05_quantity_dialog_rejects_invalid_on_button_and_return(self, qtbot, bad_value):
        prod = _make_product(unit=_make_unit("Kilogram", "kg", 3))
        dlg = QuantityDialog(prod)
        qtbot.addWidget(dlg)
        dlg.qty_input.setText(bad_value)

        with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn:
            dlg.btn_ok.click()
        assert mock_warn.call_count == 1
        assert dlg.result() == 0

        with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn2:
            dlg.qty_input.returnPressed.emit()
        assert mock_warn2.call_count == 1
        assert dlg.result() == 0

    @pytest.mark.parametrize("good_value,expected", [("0.001", Decimal("0.001")), ("999999999", Decimal("999999999"))])
    def test_issue_1123_u05_quantity_dialog_accepts_exact_bounds(self, qtbot, good_value, expected):
        prod = _make_product(unit=_make_unit("Kilogram", "kg", 3))
        dlg = QuantityDialog(prod)
        qtbot.addWidget(dlg)
        dlg.qty_input.setText(good_value)
        assert dlg.qty_input.hasAcceptableInput() is True

        with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn:
            dlg.btn_ok.click()
        mock_warn.assert_not_called()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert dlg.get_quantity() == expected

    def test_issue_1123_u05_piece_unit_enforces_integer_precision(self, qtbot):
        prod = _make_product(unit=_make_unit("Piece", "pcs", 0))
        dlg = QuantityDialog(prod)
        qtbot.addWidget(dlg)
        dlg.qty_input.setText("1.5")
        assert dlg.qty_input.hasAcceptableInput() is False
        with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn:
            dlg.qty_input.returnPressed.emit()
        assert mock_warn.call_count == 1
        assert dlg.result() == 0

        dlg.qty_input.setText("1")
        assert dlg.qty_input.hasAcceptableInput() is True
        with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn2:
            dlg.btn_ok.click()
        mock_warn2.assert_not_called()
        assert dlg.get_quantity() == Decimal("1")

    def test_issue_1123_u05_set_item_price_dialog_rejects_non_finite_and_out_of_range(self, qtbot):
        dlg = SetItemPriceDialog("Rice 5kg", Decimal("450.00"))
        qtbot.addWidget(dlg)
        for bad in ("NaN", "Infinity", "1e3", "10.123", "999999999.999", "0.009"):
            dlg.price_input.setText(bad)
            with patch("cbpos.ui.dialogs.set_item_price_dialog.QMessageBox.warning") as mock_warn:
                dlg.btn_ok.click()
            assert mock_warn.call_count == 1, f"should reject {bad}"
            assert dlg.result() == 0

    def test_issue_1123_u06_comma_decimal_locale_consistent_for_dot_and_comma(self, qtbot):
        prev_locale = QLocale()
        try:
            QLocale.setDefault(QLocale(QLocale.Language.French, QLocale.Country.France))
            prod = _make_product(unit=_make_unit("Kilogram", "kg", 3))
            dlg = QuantityDialog(prod)
            qtbot.addWidget(dlg)

            validator = dlg.qty_input.validator()
            assert validator.locale().decimalPoint() == "."
            assert validator.locale().numberOptions() & QLocale.NumberOption.RejectGroupSeparator

            # Dot decimal "1.5" MUST be accepted and parsed under comma-decimal locale
            state_dot, _, _ = validator.validate("1.5", 0)
            assert state_dot == QValidator.State.Acceptable
            dlg.qty_input.setText("1.5")
            assert dlg.qty_input.hasAcceptableInput() is True
            with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn:
                dlg.accept()
            mock_warn.assert_not_called()
            assert dlg.get_quantity() == Decimal("1.5")

            # Comma decimal "1,5" MUST be rejected by BOTH validator and parser
            dlg2 = QuantityDialog(prod)
            qtbot.addWidget(dlg2)
            state_comma, _, _ = dlg2.qty_input.validator().validate("1,5", 0)
            assert state_comma == QValidator.State.Invalid
            dlg2.qty_input.setText("1,5")
            with patch("cbpos.ui.dialogs.quantity_dialog.QMessageBox.warning") as mock_warn2:
                dlg2.accept()
            mock_warn2.assert_called_once()
            assert dlg2.result() == 0
        finally:
            QLocale.setDefault(prev_locale)


# ── U09: PaymentDialog focus, keyboard nav, Delete, accessible remove ───────


class TestIssue1123U09PaymentKeyboard:
    def test_issue_1123_u09_initial_focus_tab_order_named_remove_and_delete_key(self, qapp, qtbot, db_session):
        _make_methods(db_session)
        ConfigService.set("quick_pay_enabled", True)
        dlg = PaymentDialog(Decimal("1000.00"))
        qtbot.addWidget(dlg)
        dlg.show()
        qapp.processEvents()

        # Initial focus on amount input with value selected
        assert dlg.focusWidget() is dlg.txt_amount
        assert dlg.txt_amount.hasSelectedText()

        # Method buttons, add button, and list are keyboard focusable
        assert dlg.btn_add.focusPolicy() != Qt.FocusPolicy.NoFocus
        for btn, _ in dlg._method_buttons:
            assert btn.focusPolicy() != Qt.FocusPolicy.NoFocus
        assert dlg.list_payments.focusPolicy() != Qt.FocusPolicy.NoFocus

        # Keyboard split payment: Cash 400 + Card 600
        dlg.txt_amount.setText("400.00")
        dlg._on_enter_pressed()
        assert dlg.payments == [{"method": "Cash", "amount": Decimal("400.00")}]

        card_method, card_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Card")
        dlg.select_method(card_method, card_btn)
        assert dlg.txt_amount.text() == "600.00"
        dlg._on_enter_pressed()
        assert len(dlg.payments) == 2
        assert dlg.btn_finish.isEnabled()

        # Named remove action on each row + focusable
        item0 = dlg.list_payments.item(0)
        widget0 = dlg.list_payments.itemWidget(item0)
        btn_rem = widget0.findChild(QPushButton, "BtnRemovePayment")
        assert btn_rem.focusPolicy() != Qt.FocusPolicy.NoFocus
        assert "Cash" in btn_rem.accessibleName()
        assert "400.00" in btn_rem.accessibleName()

        # Delete key on payment list removes selected row (correction)
        dlg.list_payments.setFocus()
        dlg.list_payments.setCurrentRow(0)
        qapp.processEvents()
        qtbot.keyClick(dlg.list_payments, Qt.Key.Key_Delete)
        qapp.processEvents()
        assert len(dlg.payments) == 1
        assert dlg.payments[0]["method"] == "Card"
        assert not dlg.btn_finish.isEnabled()
        assert dlg.get_remaining_amount() == Decimal("400.00")

        # Re-add remaining Cash 400 and finish via keyboard Enter
        cash_method, cash_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Cash")
        dlg.select_method(cash_method, cash_btn)
        dlg._on_enter_pressed()
        assert dlg.btn_finish.isEnabled()
        with patch.object(dlg, "_finish_sale") as spy_finish:
            dlg._on_enter_pressed()
        spy_finish.assert_called_once()


# ── U10: ShortcutsHelpDialog focus, PageDown/End, theme contrast ────────────


class TestIssue1123U10ShortcutsHelp:
    @pytest.mark.parametrize("theme", ["Dark", "Light"])
    def test_issue_1123_u10_focus_navigation_and_contrast(self, qapp, qtbot, theme):
        prev_theme = ThemeService.current_theme
        ThemeService.current_theme = theme
        try:
            dlg = ShortcutsHelpDialog()
            qtbot.addWidget(dlg)
            dlg.show()
            qapp.processEvents()

            table = dlg.findChild(QTableWidget)
            assert table is not None
            assert table.focusPolicy() != Qt.FocusPolicy.NoFocus
            assert table.editTriggers() == QTableWidget.EditTrigger.NoEditTriggers
            assert table.selectionMode() != QTableWidget.SelectionMode.NoSelection
            assert dlg.focusWidget() is table

            # Page Down advances selection
            start_row = table.currentRow()
            assert start_row == 0
            qtbot.keyClick(table, Qt.Key.Key_PageDown)
            qapp.processEvents()
            assert table.currentRow() > start_row

            # End reaches the last shortcut row
            qtbot.keyClick(table, Qt.Key.Key_End)
            qapp.processEvents()
            assert table.currentRow() == table.rowCount() - 1

            # Contrast check for shortcut key foreground on SURFACE_1 and SURFACE_2
            tokens = THEME_TOKENS[theme]
            key_fg = table.item(0, 0).foreground().color()
            assert key_fg != QColor(Qt.GlobalColor.cyan), "hardcoded cyan breaks light theme contrast"
            for bg_key in ("SURFACE_1", "SURFACE_2", "SELECTION"):
                ratio = _contrast_ratio(key_fg, QColor(tokens[bg_key]))
                assert ratio >= 4.5, f"{theme} {key_fg.name()} on {bg_key} ({tokens[bg_key]}) contrast={ratio:.2f}"
        finally:
            ThemeService.current_theme = prev_theme


# ── U12: SetupWizard responsive columns, wrapped names, tile contrast ───────


class TestIssue1123U12SetupWizardTiles:
    def test_issue_1123_u12_reduces_columns_for_long_labels_and_wraps(self, qtbot):
        with patch("cbpos.ui.dialogs.setup_wizard.QPrinterInfo.availablePrinterNames", return_value=[]):
            w = SetupWizard(ask_admin_pin=False)
        qtbot.addWidget(w)
        w.show()
        w.stack.setCurrentIndex(1)

        # Simulate very long translated labels (e.g. Sinhala/Tamil)
        long_text = "Pharmaceutical & Medical Supply Store"
        for btn in w.shop_type_buttons.values():
            btn.setText(long_text)
        w._relayout_shop_type_grid()

        # Column count must drop below 4 when labels don't fit 4 columns
        assert w._shop_type_cols < 4
        # Every tile reports a minimum height that accommodates wrapped lines
        sample_btn = w.shop_type_buttons[ShopTypes.GROCERY]
        assert sample_btn.sizeHint().height() >= 80
        assert sample_btn.text() == long_text

    @pytest.mark.parametrize("qss_file,theme", [("dark.qss", "Dark"), ("light.qss", "Light")])
    def test_issue_1123_u12_selected_and_idle_tile_distinct_in_qss(self, qss_file, theme):
        qss = rendered_qss(qss_file)
        assert "QToolButton#ShopTypeTile {" in qss
        assert "QToolButton#ShopTypeTile:checked {" in qss
        idle_block = qss[
            qss.index("QToolButton#ShopTypeTile {") : qss.index("}", qss.index("QToolButton#ShopTypeTile {"))
        ]
        checked_block = qss[
            qss.index("QToolButton#ShopTypeTile:checked {") : qss.index(
                "}", qss.index("QToolButton#ShopTypeTile:checked {")
            )
        ]
        tokens = THEME_TOKENS[theme]
        assert tokens["SELECTION"] in checked_block
        assert tokens["SURFACE_1"] in idle_block
        assert idle_block != checked_block


# ── U13: PaymentDialog narrow & translated layout keeps balance & Finish ────


class TestIssue1123U13PaymentResponsiveLayout:
    @pytest.mark.parametrize("lang", ["en", "si", "ta"])
    def test_issue_1123_u13_loyalty_and_vat_stack_and_keep_balance_finish_visible(self, qapp, qtbot, db_session, lang):
        prev_lang = get_language()
        _make_methods(db_session)
        ConfigService.set("enable_loyalty", True)
        ConfigService.set("loyalty_point_value", "1.00")
        cust = Customer(name="Saman Perera Long Customer Name", phone="0771234567", loyalty_points=500)
        db_session.add(cust)
        db_session.commit()

        try:
            set_language(lang)
            with patch(
                "cbpos.core.services.tax_invoice_service.TaxInvoiceService.can_issue_invoices",
                return_value=(True, None),
            ):
                dlg = PaymentDialog(Decimal("2500.00"), customer=cust)
                qtbot.addWidget(dlg)
                dlg.resize(920, 691)  # 1366x768 sized dialog
                dlg.show()
                dlg.btn_tax_invoice_details.setVisible(True)
                dlg._update_responsive_layouts()
                qapp.processEvents()

                # Balance and Finish stay visible within dialog geometry
                assert dlg.lbl_remaining.isVisible()
                assert dlg.btn_finish.isVisible()
                assert dlg.rect().contains(dlg.lbl_remaining.mapTo(dlg, QPoint(0, 0)))
                assert dlg.rect().contains(dlg.btn_finish.mapTo(dlg, QPoint(0, dlg.btn_finish.height() - 1)))

                # At minimum narrow width, loyalty and tax invoice rows stack vertically
                dlg.resize(640, 520)
                qapp.processEvents()
                assert dlg._loyalty_row_layout.direction() == QBoxLayout.Direction.TopToBottom
                assert dlg._tax_invoice_row_layout.direction() == QBoxLayout.Direction.TopToBottom
                assert dlg.lbl_remaining.isVisible()
                assert dlg.btn_finish.isVisible()
                assert dlg.rect().contains(dlg.btn_finish.mapTo(dlg, QPoint(0, dlg.btn_finish.height() - 1)))
        finally:
            set_language(prev_lang)


# ── W07, W08, W09, W10, Z05: AdvancedSearchDialog ───────────────────────────


class TestIssue1123AdvancedSearch:
    def _make_dialog(self, qtbot):
        with (
            patch("cbpos.ui.dialogs.advanced_search_dialog.CategoryService.get_all", return_value=[]),
            patch("cbpos.ui.dialogs.advanced_search_dialog.SupplierService.get_all_suppliers", return_value=[]),
            patch("cbpos.ui.workers.start_background_job"),
        ):
            dlg = AdvancedSearchDialog()
        qtbot.addWidget(dlg)
        return dlg

    def test_issue_1123_w07_filter_change_invalidates_stale_and_drops_out_of_order(self, qtbot):
        dlg = self._make_dialog(qtbot)
        emitted = []
        dlg.product_selected.connect(emitted.append)

        # Populate valid results for generation 1
        p1 = _make_product("Alpha", "111", "100.00", "5.000")
        dlg._search_gen = 1
        dlg._on_search_results(1, [p1], "")
        assert dlg.table.rowCount() == 1

        # Changing search text immediately clears stale rows and blocks selection
        with patch("cbpos.ui.workers.start_background_job"):
            dlg.search_input.setText("beta")
        assert dlg.table.rowCount() == 0
        assert not dlg.btn_select.isEnabled()
        dlg.on_select()
        assert emitted == []
        assert dlg.result() == 0

        # Out-of-order stale completion (gen 1) is ignored
        stale_gen = dlg._search_gen - 1
        dlg._on_search_results(stale_gen, [p1], "")
        assert dlg.table.rowCount() == 0
        assert not dlg.btn_select.isEnabled()

        # Fresh result arrives (current gen), still blocked until a row is selected
        p2 = _make_product("Beta", "222", "200.00", "2.000")
        dlg._on_search_results(dlg._search_gen, [p2], "")
        assert dlg.table.rowCount() == 1
        assert not dlg.btn_select.isEnabled()
        dlg.on_select()
        assert emitted == []

        # Selecting the fresh row enables Select and emits
        dlg.table.selectRow(0)
        assert dlg.btn_select.isEnabled()
        dlg.on_select()
        assert emitted == [p2]
        assert dlg.result() == QDialog.DialogCode.Accepted

    def test_issue_1123_w08_respects_unit_precision_and_retains_nonzero_stock(self, qtbot):
        dlg = self._make_dialog(qtbot)
        pcs = _make_unit("Piece", "pcs", 0)
        kg = _make_unit("Kilogram", "kg", 3)

        items = [
            _make_product("Pcs Zero", "1", "10.00", "0", unit=pcs),
            _make_product("Kg Tiny", "2", "100.00", "0.001", unit=kg),
            _make_product("Kg Exact", "3", "200.00", "1.125", unit=kg),
        ]
        dlg._search_gen = 1
        dlg._on_search_results(1, items, "")

        assert dlg.table.item(0, 2).text() == "0"
        assert dlg.table.item(1, 2).text() == "0.001"
        assert dlg.table.item(2, 2).text() == "1.125"

    def test_issue_1123_w09_error_state_distinct_from_empty_success_with_retry(self, qtbot):
        dlg = self._make_dialog(qtbot)
        dlg.show()
        with patch("cbpos.ui.workers.start_background_job"):
            dlg.search_input.setText("sugar")
            dlg.price_min.setValue(10.0)
        gen = dlg._search_gen

        # Error state
        dlg._on_search_results(gen, [], "database timeout")
        assert dlg.error_banner.isVisible()
        assert dlg.btn_retry.isVisible()
        assert not dlg.btn_select.isEnabled()
        assert not dlg.table.isVisible()
        assert dlg.search_input.text() == "sugar"
        assert dlg.price_min.value() == 10.0

        # Retry re-runs search with kept filters
        captured = []
        with patch("cbpos.ui.workers.start_background_job", side_effect=captured.append):
            dlg.btn_retry.click()
        assert len(captured) == 1
        assert captured[0].query == "sugar"
        assert captured[0].min_price == Decimal("10.0")

        # Empty success is distinct (error banner hidden, table visible showing empty state)
        dlg._on_search_results(dlg._search_gen, [], "")
        assert not dlg.error_banner.isVisible()
        assert dlg.table.isVisible()
        assert dlg.table.rowCount() == 0
        assert not dlg.btn_select.isEnabled()
        assert "0" in dlg.lbl_count.text()

    def test_issue_1123_w10_truncation_detection_continuation_and_deterministic_sort(self, qtbot, db_session):
        cat = Category(name="W10Cat")
        db_session.add(cat)
        db_session.flush()
        # Same name_en to test (name_en, id) tie determinism
        p_a = Product(
            name_en="SameName", barcode="W10-A", price=Decimal("10.00"), stock_qty=Decimal("1"), category_id=cat.id
        )
        p_b = Product(
            name_en="SameName", barcode="W10-B", price=Decimal("10.00"), stock_qty=Decimal("1"), category_id=cat.id
        )
        p_c = Product(
            name_en="SameName", barcode="W10-C", price=Decimal("10.00"), stock_qty=Decimal("1"), category_id=cat.id
        )
        db_session.add_all([p_a, p_b, p_c])
        db_session.commit()

        ordered = ProductService().search_products_filtered(category_id=cat.id, limit=3, offset=0)
        assert [p.id for p in ordered] == sorted([p.id for p in ordered])

        page2 = ProductService().search_products_filtered(category_id=cat.id, limit=2, offset=2)
        assert [p.id for p in page2] == [ordered[2].id]

        # UI truncation detection using limit + 1
        dlg = self._make_dialog(qtbot)
        dlg.show()
        dlg.page_size = 2
        dlg._search_gen = 1
        dlg._on_search_results(1, ordered[:3], "")  # 3 rows > page_size 2 => truncated!
        assert dlg.table.rowCount() == 2
        assert dlg.btn_load_more.isVisible()
        assert "+" in dlg.lbl_count.text()

        # Continuation appends page 2 cleanly
        dlg._on_search_results(1, ordered[2:3], "", append=True)
        assert dlg.table.rowCount() == 3
        assert not dlg.btn_load_more.isVisible()

    def test_issue_1123_z05_carries_parsed_qty_for_multiplier_and_defaults_to_one(self, qtbot):
        dlg = self._make_dialog(qtbot)
        p123 = _make_product("Item 123", "123", "50.00", "10.000")
        p1234 = _make_product("Item 1234", "1234", "75.00", "5.000")

        captured_workers = []
        with patch("cbpos.ui.workers.start_background_job", side_effect=captured_workers.append):
            dlg.search_input.setText("3*123")
            dlg.perform_search()

        assert len(captured_workers) == 1
        assert captured_workers[0].query == "123"
        assert dlg.parsed_query_qty == Decimal("3")

        with_qty = []
        dlg.product_selected_with_qty.connect(lambda prod, qty: with_qty.append((prod, qty)))
        dlg._on_search_results(dlg._search_gen, [p123, p1234], "")
        assert dlg.table.rowCount() == 2

        dlg.table.selectRow(1)
        dlg.on_select()
        assert with_qty == [(p1234, Decimal("3"))]
        assert dlg.selected_quantity == Decimal("3")

        # Ordinary search defaults to 1
        dlg2 = self._make_dialog(qtbot)
        with_qty2 = []
        dlg2.product_selected_with_qty.connect(lambda prod, qty: with_qty2.append((prod, qty)))
        with patch("cbpos.ui.workers.start_background_job", side_effect=captured_workers.append):
            dlg2.search_input.setText("123")
            dlg2.perform_search()
        assert dlg2.parsed_query_qty == Decimal("1")
        dlg2._on_search_results(dlg2._search_gen, [p123], "")
        dlg2.table.selectRow(0)
        dlg2.on_select()
        assert with_qty2 == [(p123, Decimal("1"))]

    def test_issue_1123_r2_return_activates_retry_load_more_and_cancel_buttons(self, qapp, qtbot):
        dlg = self._make_dialog(qtbot)
        dlg.show()
        emitted = []
        dlg.product_selected.connect(emitted.append)

        # Focused Retry button handles Return instead of on_select()
        dlg._on_search_results(dlg._search_gen, [], "boom")
        assert dlg.btn_retry.isVisible()
        dlg.btn_retry.setFocus()
        qapp.processEvents()
        captured = []
        with patch("cbpos.ui.workers.start_background_job", side_effect=captured.append):
            dlg._on_return_pressed()
        assert len(captured) == 1
        assert emitted == []

        # Focused Load More button handles Return instead of on_select()
        items = [_make_product(f"Item {i}", str(i), "10.00", "1.000") for i in range(3)]
        dlg.page_size = 2
        dlg._on_search_results(dlg._search_gen, items, "")
        dlg.table.selectRow(0)
        dlg.btn_load_more.setFocus()
        qapp.processEvents()
        more_workers = []
        with patch("cbpos.ui.workers.start_background_job", side_effect=more_workers.append):
            dlg._on_return_pressed()
        assert len(more_workers) == 1
        assert more_workers[0].offset == 2
        assert emitted == []
        assert dlg.result() == 0

        # Focused Cancel button rejects dialog instead of selecting row
        dlg.btn_cancel.setFocus()
        qapp.processEvents()
        dlg._on_return_pressed()
        assert emitted == []
        assert dlg.result() == QDialog.DialogCode.Rejected

    def test_issue_1123_r2_retranslate_preserves_searching_error_and_more_states(self, qtbot):
        captured = []
        with (
            patch("cbpos.ui.dialogs.advanced_search_dialog.CategoryService.get_all", return_value=[]),
            patch("cbpos.ui.dialogs.advanced_search_dialog.SupplierService.get_all_suppliers", return_value=[]),
            patch("cbpos.ui.workers.start_background_job", side_effect=captured.append),
        ):
            dlg = AdvancedSearchDialog()
        qtbot.addWidget(dlg)
        # Init must not trigger a premature search before user interaction
        assert captured == []

        # Searching state preserved across retranslate_ui()
        dlg._invalidate_results()
        dlg.retranslate_ui()
        assert "Searching" in dlg.lbl_count.text()

        # Error state preserved across retranslate_ui()
        dlg._on_search_results(dlg._search_gen, [], "timeout")
        dlg.retranslate_ui()
        assert "error" in dlg.lbl_count.text().lower()

        # Truncated ("+") count preserved across retranslate_ui()
        items = [_make_product(f"Item {i}", str(i), "10.00", "1.000") for i in range(3)]
        dlg.page_size = 2
        dlg._on_search_results(dlg._search_gen, items, "")
        dlg.retranslate_ui()
        assert "+" in dlg.lbl_count.text()


def test_issue_1123_r2_payment_enter_dispatches_focused_finish_and_add(qapp, qtbot, db_session):
    _make_methods(db_session)
    finish_calls = []
    add_clicks = []
    dlg = PaymentDialog(Decimal("100.00"), on_finish=lambda d: (finish_calls.append(d), False)[1])
    dlg.btn_add.clicked.connect(lambda: add_clicks.append(True))
    qtbot.addWidget(dlg)
    dlg.show()
    qapp.processEvents()

    # Covered bill with non-empty txt_amount: focused btn_finish calls _finish_sale, NOT add_payment
    dlg.txt_amount.setText("100.00")
    dlg.add_payment()
    assert dlg.btn_finish.isEnabled()
    dlg.txt_amount.setText("50.00")
    dlg.btn_finish.setFocus()
    qapp.processEvents()
    dlg._on_enter_pressed()
    assert len(finish_calls) == 1
    assert add_clicks == []
    assert len(dlg.payments) == 1

    # Empty txt_amount with focused btn_add: clicks btn_add (does NOT finish sale)
    dlg.txt_amount.clear()
    dlg.btn_add.setFocus()
    qapp.processEvents()
    dlg._on_enter_pressed()
    assert len(add_clicks) == 1
    assert len(finish_calls) == 1


def test_issue_1123_r2_setup_wizard_tile_paint_uses_theme_tokens_and_pixel_font(qapp, qtbot):
    prev_theme = ThemeService.current_theme
    try:
        for theme in ("Dark", "Light"):
            ThemeService.current_theme = theme
            with patch("cbpos.ui.dialogs.setup_wizard.QPrinterInfo.availablePrinterNames", return_value=[]):
                w = SetupWizard(ask_admin_pin=False)
            qtbot.addWidget(w)
            w.show()
            w.stack.setCurrentIndex(1)
            btn = w.shop_type_buttons[ShopTypes.GROCERY]
            f = btn.font()
            f.setPixelSize(13)
            btn.setFont(f)
            assert btn.isChecked()
            btn.repaint()
            qapp.processEvents()
    finally:
        ThemeService.current_theme = prev_theme
