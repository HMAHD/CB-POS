"""AU04 UI regression tests for StockAdjustmentDialog: D22, D29."""

from decimal import Decimal
from unittest.mock import patch

import pytest

from cbpos.core.constants.permissions import ADMIN_ROLE_NAME
from cbpos.core.models import Product, ProductBatch, Role, User
from cbpos.core.services.inventory_service import InventoryService
from cbpos.ui.dialogs.stock_adjustment_dialog import StockAdjustmentDialog

pytestmark = pytest.mark.usefixtures("qapp")


def _admin_user(db_session, username="adj_au04_admin"):
    role = db_session.query(Role).filter_by(name=ADMIN_ROLE_NAME).first()
    if not role:
        role = Role(name=ADMIN_ROLE_NAME, access_level=9)
        db_session.add(role)
        db_session.flush()
    user = User(username=username, pin_hash="hash", role_id=role.id)
    db_session.add(user)
    db_session.flush()
    return user


def test_d22_depleted_active_lot_shown_for_add_only(db_session):
    prod = Product(
        barcode="D22-UI",
        name_en="Depleted Lot Item",
        price=Decimal("100.00"),
        stock_qty=Decimal("5.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()
    b_ok = ProductBatch(product_id=prod.id, batch_no="LOT-OK", qty_on_hand=Decimal("5.000"), is_active=True)
    b_zero = ProductBatch(product_id=prod.id, batch_no="LOT-ZERO", qty_on_hand=Decimal("0.000"), is_active=True)
    db_session.add_all([b_ok, b_zero])
    db_session.commit()

    dlg = StockAdjustmentDialog(prod)
    try:
        # Default mode is Remove: only lots with qty > 0
        assert dlg.radio_remove.isChecked()
        remove_ids = [dlg.cmb_batch.itemData(i) for i in range(1, dlg.cmb_batch.count())]
        assert remove_ids == [b_ok.id]

        # Switch to Add: depleted active lot appears
        dlg.radio_add.setChecked(True)
        add_ids = [dlg.cmb_batch.itemData(i) for i in range(1, dlg.cmb_batch.count())]
        assert set(add_ids) == {b_ok.id, b_zero.id}
    finally:
        dlg.deleteLater()


def test_d22_removal_exceeding_batch_qty_blocked(db_session):
    user = _admin_user(db_session, "d22_rm_user")
    prod = Product(
        barcode="D22-RM",
        name_en="Batch Limit Item",
        price=Decimal("100.00"),
        stock_qty=Decimal("10.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()
    b1 = ProductBatch(product_id=prod.id, batch_no="LOT-SMALL", qty_on_hand=Decimal("2.000"), is_active=True)
    b2 = ProductBatch(product_id=prod.id, batch_no="LOT-BIG", qty_on_hand=Decimal("8.000"), is_active=True)
    db_session.add_all([b1, b2])
    db_session.commit()

    dlg = StockAdjustmentDialog(prod)
    try:
        dlg.radio_remove.setChecked(True)
        idx = dlg.cmb_batch.findData(b1.id)
        dlg.cmb_batch.setCurrentIndex(idx)
        dlg.qty_spin.setValue(5)

        with (
            patch("cbpos.ui.dialogs.stock_adjustment_dialog.check_permission_with_override", return_value=user),
            patch("cbpos.ui.dialogs.stock_adjustment_dialog.QMessageBox.warning") as mock_warn,
            patch.object(dlg.inventory_service, "adjust_stock") as mock_adj,
        ):
            dlg.save_adjustment()
            mock_warn.assert_called_once()
            mock_adj.assert_not_called()
    finally:
        dlg.deleteLater()


def test_d29_refreshes_projected_balance_on_version_change_and_shows_committed(db_session):
    user = _admin_user(db_session, "d29_ui_user")
    prod = Product(
        barcode="D29-UI",
        name_en="Stale Preview Item",
        price=Decimal("50.00"),
        stock_qty=Decimal("10.000"),
    )
    db_session.add(prod)
    db_session.commit()
    snapshot = InventoryService().get_product(prod.id)

    dlg = StockAdjustmentDialog(snapshot, inventory_service=InventoryService())
    try:
        dlg.radio_add.setChecked(True)
        dlg.qty_spin.setValue(3)
        assert "13" in dlg.lbl_will_be.text()

        # Simulate concurrent stock change in DB (10 -> 7, version bumped)
        svc = InventoryService()
        svc.adjust_stock(prod.id, Decimal("-3.000"), "DAMAGED", user.id)

        # Save must detect changed version, refresh projected balance to 10 (7+3), and NOT commit stale save
        with (
            patch("cbpos.ui.dialogs.stock_adjustment_dialog.check_permission_with_override", return_value=user),
            patch("cbpos.ui.dialogs.stock_adjustment_dialog.QMessageBox.warning") as mock_warn,
        ):
            dlg.save_adjustment()
            mock_warn.assert_called_once()

        assert "7" in dlg.lbl_in_stock.text()
        assert "10" in dlg.lbl_will_be.text()

        # Now confirm save with refreshed version -> displays committed balance 10
        with patch("cbpos.ui.dialogs.stock_adjustment_dialog.check_permission_with_override", return_value=user):
            dlg.save_adjustment()

        assert dlg.committed_balance == Decimal("10.000")
        assert "10" in dlg.lbl_in_stock.text()
        assert "10" in dlg.lbl_will_be.text()
    finally:
        dlg.deleteLater()
