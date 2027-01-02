"""
Tests for RefundDialog (UI master-detail and partial refund interactions) (#812).
"""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QDialog, QInputDialog, QMessageBox

from cbpos.core.models import Customer, Permission, Product, Role, Sale, User
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.refund_service import RefundService
from cbpos.core.services.transaction_service import TransactionService
from cbpos.ui.dialogs.refund_dialog import RefundDialog, RefundTenderOverrideDialog

_uid_seq = 0


@pytest.fixture
def manager_user(db_session):
    global _uid_seq
    _uid_seq += 1
    perm_refund = db_session.query(Permission).filter_by(code="sales.refund").first()
    if not perm_refund:
        perm_refund = Permission(code="sales.refund", description="Refund")
        db_session.add(perm_refund)

    perm_override = db_session.query(Permission).filter_by(code="sales.refund_override_tender").first()
    if not perm_override:
        perm_override = Permission(code="sales.refund_override_tender", description="Override Tender")
        db_session.add(perm_override)

    role = Role(name=f"RefundManagerRole_{_uid_seq}", permissions=[perm_refund, perm_override])
    user = User(username=f"mgr_{_uid_seq}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


@pytest.fixture
def sample_sale(db_session, manager_user):
    p1 = Product(
        name_en="Anchor Milk 400g", barcode=f"BAR-M-{_uid_seq}", price=Decimal("100.00"), stock_qty=Decimal("50")
    )
    p2 = Product(
        name_en="Sugar kg",
        barcode=f"BAR-S-{_uid_seq}",
        price=Decimal("120.00"),
        stock_qty=Decimal("50"),
        is_weighted=True,
    )
    c = Customer(name="Perera", credit_limit=Decimal("5000.00"), current_debt=Decimal("0.00"))
    db_session.add_all([p1, p2, c])
    db_session.flush()

    with patch("cbpos.core.services.auth_service.AuthService.get_current_user", return_value=manager_user):
        cart = CartService()
        cart.add_item(p1, qty=Decimal("2.000"))  # 200.00
        cart.add_item(p2, qty=Decimal("1.500"))  # 180.00
        sale = TransactionService.process_sale(
            cart,
            [
                {"method": "Cash", "amount": Decimal("200.00")},
                {"method": "Credit", "amount": Decimal("180.00")},
            ],
            customer_id=c.id,
        )
    return sale


@pytest.mark.usefixtures("qapp")
class TestRefundDialogUI:
    """UI test suite for RefundDialog."""

    def test_load_sale_populates_table_and_initial_state(self, sample_sale):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)

        assert dialog.found_sale.id == sample_sale.id
        assert dialog.items_table.rowCount() == 2
        assert dialog.btn_return_all.isEnabled()
        assert dialog.btn_change_tender.isEnabled()
        assert not dialog.btn_refund.isEnabled()  # 0 qty initially selected
        assert dialog.lbl_status_banner.isVisible() is False

        # First item: 2 sold, 0 refunded, spinbox max 2
        item_name = dialog.items_table.item(0, 0).text()
        assert "Anchor Milk" in item_name
        sb1 = dialog._spinboxes[0]
        assert sb1 is not None
        assert sb1.maximum() == 2
        assert sb1.value() == 0

        # Second item: weighed, 1.500 sold, spinbox max 1.500
        sb2 = dialog._spinboxes[1]
        assert sb2 is not None
        assert pytest.approx(sb2.maximum(), 0.001) == 1.500
        assert sb2.value() == 0.000

        dialog.deleteLater()

    def test_spinbox_value_change_updates_preview(self, sample_sale):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)

        sb1 = dialog._spinboxes[0]
        sb1.setValue(1)  # 1 Anchor Milk = 100.00

        assert dialog.btn_refund.isEnabled()
        assert "100.00" in dialog.lbl_refund_total.text()
        assert "Cash" in dialog.lbl_give_back.text()
        assert "Credit" in dialog.lbl_give_back.text()
        assert "100.00" in dialog.btn_refund.text()

        dialog.deleteLater()

    def test_return_all_button(self, sample_sale):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)

        dialog.btn_return_all.click()

        sb1 = dialog._spinboxes[0]
        sb2 = dialog._spinboxes[1]
        assert sb1.value() == 2
        assert pytest.approx(sb2.value(), 0.001) == 1.500
        assert dialog.btn_refund.isEnabled()
        assert "380.00" in dialog.lbl_refund_total.text()

        dialog.deleteLater()

    def test_tender_override_dialog_workflow(self, sample_sale, manager_user):
        override_dlg = RefundTenderOverrideDialog(has_customer=True)
        assert override_dlg.rb_credit.isEnabled()
        assert override_dlg.rb_cash.isChecked()

        # Without reason, apply fails
        with patch.object(QMessageBox, "warning") as mock_warn:
            override_dlg._on_apply()
            assert mock_warn.called

        # With reason, succeeds
        override_dlg.txt_reason.setText("Customer requested cash instead of store credit")
        override_dlg._on_apply()
        assert override_dlg.selected_tender == "CASH"
        assert override_dlg.override_reason == "Customer requested cash instead of store credit"
        override_dlg.deleteLater()

    def test_tender_override_integration_in_refund_dialog(self, sample_sale, manager_user):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)
        dialog._spinboxes[0].setValue(1)

        with (
            patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
            patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Accepted),
        ):
            # Simulate override applied
            dialog._tender_override = "CASH"
            dialog._override_reason = "Customer insisted on cash"
            dialog._recalculate()

            assert "Overridden: CASH" in dialog.lbl_give_back.text()

        dialog.deleteLater()

    def test_process_refund_executes_service_and_accepts(self, sample_sale, manager_user):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)
        dialog._spinboxes[0].setValue(1)  # 1 milk
        dialog.txt_reason.setText("Customer returned milk")

        with (
            patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QMessageBox, "information") as mock_info,
            patch.object(dialog, "accept") as mock_accept,
        ):
            dialog.process_refund()
            assert mock_info.called
            assert mock_accept.called

        # Verify sale state is now PARTIAL
        assert RefundService.refund_state(sample_sale.id) == "PARTIAL"

        dialog.deleteLater()

    def test_fully_refunded_sale_shows_banner_and_disables_actions(self, db_session, sample_sale, manager_user):
        # Fully refund the sale first
        refundable = RefundService.refundable_lines(sample_sale.id)
        from cbpos.core.services.refund_service import RefundLineRequest

        RefundService.refund(
            sample_sale.id,
            [RefundLineRequest(sale_item_id=line.sale_item_id, qty=line.remaining_qty) for line in refundable],
            reason="Full return",
            user_id=manager_user.id,
        )

        dialog = RefundDialog()
        dialog.load_sale(sample_sale)

        assert not dialog.lbl_status_banner.isHidden()
        assert not dialog.btn_return_all.isEnabled()
        assert not dialog.btn_change_tender.isEnabled()
        assert not dialog.btn_refund.isEnabled()

        dialog.deleteLater()

    def test_partial_refund_with_serials_invokes_selection_dialog(self, db_session, sample_sale, manager_user):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)

        # Set qty 1 for line 0
        dialog._spinboxes[0].setValue(1)

        with (
            patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
            patch(
                "cbpos.core.services.refund_service.RefundService.get_active_serials_by_sale_item",
                return_value={sample_sale.items[0].id: ["SN-A", "SN-B"]},
            ),
            patch(
                "cbpos.ui.dialogs.serial_refund_selection_dialog.SerialRefundSelectionDialog.exec",
                return_value=QDialog.DialogCode.Accepted,
            ),
            patch(
                "cbpos.ui.dialogs.serial_refund_selection_dialog.SerialRefundSelectionDialog.get_selected_serials",
                return_value=["SN-B"],
            ),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QMessageBox, "information"),
            patch.object(RefundService, "refund") as mock_refund,
            patch.object(dialog, "accept"),
        ):
            dialog.process_refund()
            mock_refund.assert_called_once()
            called_lines = mock_refund.call_args[1]["lines"]
            assert called_lines[0].selected_serials == ["SN-B"]

        dialog.deleteLater()

    def test_issue_1129_t16_partial_and_full_refund_preserve_blank_serial_slot(
        self, db_session, sample_sale, manager_user
    ):
        dialog = RefundDialog()
        dialog.load_sale(sample_sale)

        # Case 1: qty=1 with ["SN-A", ""] -> dialog invoked, blank slot returned as ""
        dialog._spinboxes[0].setValue(1)
        with (
            patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
            patch(
                "cbpos.core.services.refund_service.RefundService.get_active_serials_by_sale_item",
                return_value={sample_sale.items[0].id: ["SN-A", ""]},
            ),
            patch(
                "cbpos.ui.dialogs.serial_refund_selection_dialog.SerialRefundSelectionDialog.exec",
                return_value=QDialog.DialogCode.Accepted,
            ),
            patch(
                "cbpos.ui.dialogs.serial_refund_selection_dialog.SerialRefundSelectionDialog.get_selected_serials",
                return_value=[""],
            ),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QMessageBox, "information"),
            patch.object(RefundService, "refund") as mock_refund,
            patch.object(dialog, "accept"),
        ):
            dialog.process_refund()
            mock_refund.assert_called_once()
            assert mock_refund.call_args[1]["lines"][0].selected_serials == [""]

        # Case 2: qty=2 with ["SN-A", ""] -> auto-selected preserving ""
        dialog._refunding = False
        dialog._spinboxes[0].setValue(2)
        with (
            patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
            patch(
                "cbpos.core.services.refund_service.RefundService.get_active_serials_by_sale_item",
                return_value={sample_sale.items[0].id: ["SN-A", ""]},
            ),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QMessageBox, "information"),
            patch.object(RefundService, "refund") as mock_refund,
            patch.object(dialog, "accept"),
        ):
            dialog.process_refund()
            mock_refund.assert_called_once()
            assert mock_refund.call_args[1]["lines"][0].selected_serials == ["SN-A", ""]

        dialog.deleteLater()


@pytest.fixture
def similar_receipts(db_session, manager_user):
    product = Product(name_en="Milk", barcode=f"MILK-{_uid_seq}", price=Decimal("100"), stock_qty=Decimal("10"))
    db_session.add(product)
    db_session.flush()
    ids = []
    with patch("cbpos.core.services.auth_service.AuthService.get_current_user", return_value=manager_user):
        for number, qty in (("INV-10", 1), ("INV-100", 3)):
            cart = CartService()
            cart.add_item(product, qty=Decimal(qty))
            sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal(100 * qty)}])
            db_session.get(Sale, sale.id).document_number = number
            db_session.flush()
            ids.append(sale.id)
    return ids


def test_exact_receipt_wins(qtbot, db_session, similar_receipts, manager_user):
    original, newer = similar_receipts
    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.search_input.setText("INV-10")
    dialog.btn_lookup.click()
    assert dialog.found_sale.id == original

    dialog.btn_return_all.click()
    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "information"),
    ):
        dialog.btn_refund.click()
    returned = db_session.query(Sale).filter(Sale.refund_of_sale_id.isnot(None)).one()
    assert returned.refund_of_sale_id == original
    assert RefundService.refund_state(newer) == "NONE"


def test_ambiguous_partial_requires_choice(qtbot, similar_receipts):
    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.search_input.setText("INV-1")
    with patch.object(QInputDialog, "getItem", return_value=("", False)) as choose:
        dialog.btn_lookup.click()
        assert dialog.found_sale is None
        assert not dialog.btn_refund.isEnabled()
        assert set(choose.call_args.args[3]) == {"INV-10", "INV-100"}
        choose.return_value = ("INV-10", True)
        dialog.btn_lookup.click()
    assert dialog.found_sale.id == similar_receipts[0]
    assert dialog.search_input.text() == "INV-10"


def test_edit_invalidates_refund_until_successful_lookup(qtbot, similar_receipts):
    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.search_input.setText("INV-100")
    dialog.btn_lookup.click()
    dialog.btn_return_all.click()
    assert dialog.btn_refund.isEnabled()

    dialog.search_input.backspace()
    assert dialog.search_input.text() == "INV-10"
    assert dialog.found_sale is None
    assert dialog.items_table.rowCount() == 0
    assert not dialog.btn_refund.isEnabled()
    assert not dialog.btn_return_all.isEnabled()
    assert not dialog.btn_change_tender.isEnabled()

    dialog.search_input.setText("NO-SUCH-RECEIPT")
    with patch.object(QMessageBox, "warning") as warning:
        dialog.btn_lookup.click()
        warning.assert_called_once()
    assert dialog.found_sale is None
    assert not dialog.btn_refund.isEnabled()

    dialog.search_input.setText("-100")
    dialog.btn_lookup.click()
    assert dialog.found_sale.id == similar_receipts[1]
    dialog.btn_return_all.click()
    assert dialog.btn_refund.isEnabled()


def test_reason_survives_refresh_but_not_switching_sales(qtbot, db_session, similar_receipts):
    original, newer = similar_receipts
    dialog = RefundDialog(sale=db_session.get(Sale, original))
    qtbot.addWidget(dialog)
    dialog.txt_reason.setText("Wrong size")
    dialog.btn_lookup.click()
    assert dialog.txt_reason.text() == "Wrong size"

    dialog.load_sale(db_session.get(Sale, newer))
    assert dialog.found_sale.id == newer
    assert dialog.txt_reason.text() == ""


@pytest.mark.parametrize(
    "failure", ["SaleQueryService.find_receipts", "SaleQueryService.get_sale_details", "RefundService.refundable_lines"]
)
def test_refresh_failure_clears_enabled_refund(qtbot, sample_sale, failure):
    dialog = RefundDialog(sale=sample_sale)
    qtbot.addWidget(dialog)
    dialog.btn_return_all.click()
    assert dialog.btn_refund.isEnabled()

    with (
        patch(f"cbpos.ui.dialogs.refund_dialog.{failure}", side_effect=RuntimeError("database unavailable")),
        patch.object(QMessageBox, "warning") as warning,
    ):
        dialog.lookup_sale()
        warning.assert_called_once()
    assert dialog.found_sale is None
    assert dialog.items_table.rowCount() == 0
    assert not dialog.btn_refund.isEnabled()
    assert not dialog.btn_return_all.isEnabled()


def test_expired_receipt_cannot_match_newer_partial_in_different_case(qtbot, db_session, similar_receipts):
    db_session.get(Sale, similar_receipts[0]).date = datetime.now() - timedelta(days=366)
    db_session.flush()
    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.search_input.setText("inv-10")
    with patch.object(QMessageBox, "warning") as warning:
        dialog.btn_lookup.click()
        assert dialog.found_sale is None
        warning.assert_called_once()
    assert not dialog.btn_return_all.isEnabled()


def test_d08_reason_summary_from_selected_lines_only(qtbot, sample_sale, manager_user):
    """D08: Confirmation and audit log derive reason summary strictly from selected lines."""
    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(sample_sale)
    # Row 0 stays unselected ("Damaged" default); select row 1 with "Customer changed mind"
    dialog._combos[0].setCurrentText("Damaged")
    dialog._combos[1].setCurrentText("Customer changed mind")
    dialog._spinboxes[1].setValue(1.0)

    captured = {}

    def _capture_q(parent, title, text, buttons):
        captured["confirm"] = text
        return QMessageBox.StandardButton.Yes

    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
        patch.object(QMessageBox, "question", side_effect=_capture_q),
        patch.object(QMessageBox, "information"),
        patch.object(dialog, "accept"),
    ):
        dialog.process_refund()

    assert "Customer changed mind" in captured["confirm"]
    assert "Damaged" not in captured["confirm"]

    # Also test multiple distinct reasons
    dialog2 = RefundDialog()
    qtbot.addWidget(dialog2)
    dialog2.load_sale(sample_sale)
    dialog2._combos[0].setCurrentText("Expired")
    dialog2._combos[1].setCurrentText("Wrong item")
    dialog2._spinboxes[0].setValue(1)
    dialog2._spinboxes[1].setValue(0.5)
    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
        patch.object(QMessageBox, "question", side_effect=_capture_q),
        patch.object(QMessageBox, "information"),
        patch.object(dialog2, "accept"),
    ):
        dialog2.process_refund()
    assert "Expired" in captured["confirm"]
    assert "Wrong item" in captured["confirm"]


def test_d09_card_and_credit_shown_in_preview_confirm_and_success(qtbot, db_session, manager_user):
    """D09: Card 120 + Credit 80 refund of 100 renders card 60 reversal and credit 40 in preview, confirm, and success."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import SaleItem, SalePayment

    prod = Product(name_en="CardCreditItem", barcode="D09-CC", price=Decimal("100.00"), stock_qty=Decimal("10"))
    cust = Customer(name="D09Cust", credit_limit=Decimal("500.00"), current_debt=Decimal("80.00"))
    db_session.add_all([prod, cust])
    db_session.flush()
    sale = Sale(
        document_number="INV-D09-01",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        net_revenue=Decimal("200.00"),
        payment_method="SPLIT",
        status="COMPLETED",
        user_id=manager_user.id,
        customer_id=cust.id,
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add_all(
        [
            SaleItem(
                sale_id=sale.id,
                product_id=prod.id,
                qty=Decimal("2"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("200.00"),
            ),
            SalePayment(
                sale_id=sale.id, payment_method="Card", method_kind=PaymentMethodKind.CARD, amount=Decimal("120.00")
            ),
            SalePayment(
                sale_id=sale.id, payment_method="Credit", method_kind=PaymentMethodKind.CREDIT, amount=Decimal("80.00")
            ),
        ]
    )
    db_session.commit()

    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(sale)
    dialog._spinboxes[0].setValue(1)

    preview_txt = dialog.lbl_give_back.text()
    assert "60.00" in preview_txt
    assert "40.00" in preview_txt

    msgs = {}

    def _cap_q(parent, title, text, buttons):
        msgs["confirm"] = text
        return QMessageBox.StandardButton.Yes

    def _cap_i(parent, title, text):
        msgs["done"] = text

    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
        patch.object(QMessageBox, "question", side_effect=_cap_q),
        patch.object(QMessageBox, "information", side_effect=_cap_i),
        patch.object(dialog, "accept"),
    ):
        dialog.process_refund()

    for key in ("confirm", "done"):
        assert "60.00" in msgs[key], f"missing card 60.00 in {key}: {msgs[key]}"
        assert "40.00" in msgs[key], f"missing credit 40.00 in {key}: {msgs[key]}"
        assert "all on credit" not in msgs[key].lower()


def test_d10_dialog_rechecks_changed_preview_and_reports_committed_values(qtbot, db_session, manager_user):
    """D10: Intervening refunds changing amount cause re-confirmation and success reports committed total."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import SaleItem, SalePayment
    from cbpos.core.services.refund_service import RefundLineRequest

    prod = Product(name_en="D10Prod", barcode="D10-P", price=Decimal("0.33"), stock_qty=Decimal("10"))
    db_session.add(prod)
    db_session.flush()
    sale = Sale(
        document_number="INV-D10-UI",
        date=datetime.now(),
        total_amount=Decimal("1.00"),
        net_revenue=Decimal("1.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=manager_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = SaleItem(
        sale_id=sale.id,
        product_id=prod.id,
        qty=Decimal("3"),
        unit_price=Decimal("0.33"),
        original_price=Decimal("0.33"),
        subtotal=Decimal("1.00"),
    )
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("1.00")
            ),
        ]
    )
    db_session.commit()

    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(sale)
    dialog._spinboxes[0].setValue(1)
    assert "0.33" in dialog.lbl_refund_total.text()

    # One intervening return consumes 0.33, shifting the next unit's cumulative refund to 0.34
    RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "R1", manager_user.id)

    prompts = []
    done_msgs = []

    def _cap_q(parent, title, text, buttons):
        prompts.append(text)
        return QMessageBox.StandardButton.Yes

    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
        patch.object(QMessageBox, "question", side_effect=_cap_q),
        patch.object(QMessageBox, "information", side_effect=lambda p, t, m: done_msgs.append(m)),
        patch.object(dialog, "accept"),
    ):
        dialog.process_refund()

    assert prompts and "0.34" in prompts[-1]
    assert done_msgs and "0.34" in done_msgs[-1]


def test_g05_zero_value_return_enables_refund_button(qtbot, db_session, manager_user):
    """G05: Selecting a zero-value free item enables the Refund button."""
    from cbpos.core.models import SaleItem

    prod = Product(name_en="FreeItemUI", barcode="G05-UI", price=Decimal("0.00"), stock_qty=Decimal("5"))
    db_session.add(prod)
    db_session.flush()
    sale = Sale(
        document_number="INV-G05-UI",
        date=datetime.now(),
        total_amount=Decimal("0.00"),
        net_revenue=Decimal("0.00"),
        payment_method="FREE",
        status="COMPLETED",
        user_id=manager_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            qty=Decimal("1"),
            unit_price=Decimal("0.00"),
            original_price=Decimal("0.00"),
            subtotal=Decimal("0.00"),
        )
    )
    db_session.commit()

    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(sale)
    dialog._spinboxes[0].setValue(1)
    assert dialog.btn_refund.isEnabled()


def test_opt_12_plans_indexed_by_covered_item_on_load(qtbot, db_session, manager_user):
    """OPT-12: Linked extended warranty plans are indexed by covered_item_id when loading the sale."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import SaleItem, SalePayment

    p_main = Product(name_en="Phone", barcode="OPT12-P", price=Decimal("100.00"), stock_qty=Decimal("5"))
    p_plan = Product(
        name_en="CarePlan", barcode="OPT12-W", price=Decimal("10.00"), stock_qty=Decimal("5"), is_service=True
    )
    db_session.add_all([p_main, p_plan])
    db_session.flush()
    sale = Sale(
        document_number="INV-OPT12",
        date=datetime.now(),
        total_amount=Decimal("110.00"),
        net_revenue=Decimal("110.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=manager_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    i_main = SaleItem(
        sale_id=sale.id,
        product_id=p_main.id,
        qty=Decimal("1"),
        unit_price=Decimal("100"),
        original_price=Decimal("100"),
        subtotal=Decimal("100"),
    )
    db_session.add(i_main)
    db_session.flush()
    i_plan = SaleItem(
        sale_id=sale.id,
        product_id=p_plan.id,
        qty=Decimal("1"),
        unit_price=Decimal("10"),
        original_price=Decimal("10"),
        subtotal=Decimal("10"),
        covered_item_id=i_main.id,
    )
    db_session.add_all(
        [
            i_plan,
            SalePayment(
                sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("110")
            ),
        ]
    )
    db_session.commit()

    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(sale)
    assert i_main.id in dialog._plans_by_covered_item
    dialog._spinboxes[0].setValue(1)
    assert not dialog.lbl_plan_suggestion.isHidden()
    assert "CarePlan" in dialog.lbl_plan_suggestion.text()


def test_opt_48_process_refund_bulk_fetches_warranties_once(qtbot, db_session, manager_user):
    """OPT-48: Selecting 12 non-serialized rows performs 1 warranty SELECT before confirmation."""
    from sqlalchemy import event

    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import SaleItem, SalePayment

    prods = [
        Product(name_en=f"W12_{i}", barcode=f"W12-{i}", price=Decimal("10"), stock_qty=Decimal("5")) for i in range(12)
    ]
    db_session.add_all(prods)
    db_session.flush()
    sale = Sale(
        document_number="INV-OPT48-UI",
        date=datetime.now(),
        total_amount=Decimal("120.00"),
        net_revenue=Decimal("120.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=manager_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    for p in prods:
        db_session.add(
            SaleItem(
                sale_id=sale.id,
                product_id=p.id,
                qty=Decimal("1"),
                unit_price=Decimal("10"),
                original_price=Decimal("10"),
                subtotal=Decimal("10"),
            )
        )
    db_session.add(
        SalePayment(sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("120"))
    )
    db_session.commit()
    sale_id = sale.id

    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(db_session.get(Sale, sale_id))
    dialog.btn_return_all.click()

    stmts = []

    def _log(conn, cur, stmt, *args):
        if stmt.lstrip().upper().startswith("SELECT") and "warranties" in stmt.lower():
            stmts.append(stmt)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _log)
    try:
        with (
            patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No),
        ):
            dialog.process_refund()
    finally:
        event.remove(engine, "before_cursor_execute", _log)

    assert len(stmts) == 1


def test_issue_1153_d10_refund_dialog_forwards_expected_total_and_tenders(qtbot, sample_sale, manager_user):
    """D10: RefundDialog passes expected_total and expected_tenders through RefundExecuteWorker."""
    dialog = RefundDialog()
    qtbot.addWidget(dialog)
    dialog.load_sale(sample_sale)
    dialog._spinboxes[0].setValue(1)
    dialog.txt_reason.setText("Changed mind")

    with (
        patch("cbpos.ui.dialogs.refund_dialog.check_permission_with_override", return_value=manager_user),
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "information"),
        patch.object(RefundService, "refund") as mock_refund,
        patch.object(dialog, "accept"),
    ):
        dialog.process_refund()
        mock_refund.assert_called_once()
        kwargs = mock_refund.call_args.kwargs
        assert kwargs["expected_total"] == Decimal("100.00")
        assert kwargs["expected_tenders"] is not None
        assert len(kwargs["expected_tenders"]) >= 1
        assert sum(a for _, _, a in kwargs["expected_tenders"]) == Decimal("100.00")
