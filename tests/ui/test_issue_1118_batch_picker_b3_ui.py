"""UI regression tests for #1118 AU04 Batch 3 (Z01, Z02, W12, OPT-37)."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog
from sqlalchemy import event

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, ProductBatch, Role, User
from cbpos.core.services.batch_service import BatchService
from cbpos.core.services.price_board_service import PriceBoardItem
from cbpos.ui.dialogs.batch_picker import BatchPickerModal
from cbpos.ui.dialogs.expiring_batches_dialog import ExpiringBatchesDialog
from cbpos.ui.dialogs.price_board_dialog import PriceBoardDialog

pytestmark = pytest.mark.usefixtures("qapp")

_counter = 0


@pytest.fixture
def pricing_operator(db_session):
    global _counter
    _counter += 1
    perm = db_session.query(Permission).filter_by(code=Permissions.PRICING_MANAGE).first()
    if not perm:
        perm = Permission(code=Permissions.PRICING_MANAGE, description="Manage prices", group="Pricing")
        db_session.add(perm)
    role = Role(name=f"AU04B3Pricing_{_counter}", permissions=[perm])
    user = User(username=f"au04_b3_pricing_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _make_product_with_three_lots(db_session):
    prod = Product(
        name_en="Tea Pack",
        barcode="BAR-Z01-Z02",
        price=Decimal("100.00"),
        cost=Decimal("60.00"),
        stock_qty=Decimal("15.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()

    today = date.today()
    b_inherited = ProductBatch(
        product_id=prod.id,
        batch_no="LOT-INHERIT",
        expiry_date=today + timedelta(days=20),
        mrp=None,
        qty_on_hand=Decimal("5.000"),
        is_active=True,
    )
    b_explicit = ProductBatch(
        product_id=prod.id,
        batch_no="LOT-120",
        expiry_date=today + timedelta(days=40),
        mrp=Decimal("120.00"),
        qty_on_hand=Decimal("5.000"),
        is_active=True,
    )
    b_zero = ProductBatch(
        product_id=prod.id,
        batch_no="LOT-FREE",
        expiry_date=today + timedelta(days=60),
        mrp=Decimal("0.00"),
        qty_on_hand=Decimal("5.000"),
        is_active=True,
    )
    db_session.add_all([b_inherited, b_explicit, b_zero])
    db_session.commit()
    return prod, b_inherited, b_explicit, b_zero


def test_issue_1118_z01_return_matches_ok_after_filter_clear_retype_and_zero_matches(qtbot, db_session):
    """Return uses the same confirmation path as OK after narrowing, clearing, retyping, and blocks zero matches."""
    prod, b_inherited, b_explicit, _b_zero = _make_product_with_three_lots(db_session)

    dlg = BatchPickerModal(prod)
    qtbot.addWidget(dlg)

    # Initial row 0 is LOT-INHERIT
    assert dlg.tbl_batches.rowCount() == 3
    assert dlg.tbl_batches.item(0, 0).data(Qt.ItemDataRole.UserRole).id == b_inherited.id

    # Narrow filter to LOT-120 (replaces row 0!)
    dlg.txt_filter.setText("LOT-120")
    assert dlg.tbl_batches.rowCount() == 1
    assert dlg.tbl_batches.currentRow() == 0
    assert dlg.btn_ok.isEnabled()

    # Clear filter -> restores all 3 rows, row 0 is LOT-INHERIT again
    dlg.txt_filter.clear()
    assert dlg.tbl_batches.rowCount() == 3
    assert dlg.tbl_batches.currentRow() == 0

    # Retype filter to LOT-120 and confirm via Return on the filter input
    dlg.txt_filter.setText("LOT-120")
    assert dlg.tbl_batches.rowCount() == 1
    qtbot.keyClick(dlg.txt_filter, Qt.Key.Key_Return)
    assert dlg.result() == QDialog.DialogCode.Accepted
    selected = dlg.get_selected_batch()
    assert selected is not None
    assert selected.id == b_explicit.id
    assert BatchService.effective_batch_mrp(selected.mrp, prod.price) == Decimal("120.00")

    # Zero matches blocks both Return and OK confirmation without closing dialog
    dlg2 = BatchPickerModal(prod)
    qtbot.addWidget(dlg2)
    dlg2.txt_filter.setText("NO-SUCH-LOT-XYZ")
    assert dlg2.tbl_batches.rowCount() == 0
    assert not dlg2.btn_ok.isEnabled()
    assert dlg2.get_selected_batch() is None

    qtbot.keyClick(dlg2, Qt.Key.Key_Return)
    assert dlg2.result() == 0
    assert dlg2.get_selected_batch() is None

    dlg2._on_confirm()
    assert dlg2.result() == 0
    assert dlg2.get_selected_batch() is None

    # Cancelling via Esc clears any previously highlighted selection
    dlg3 = BatchPickerModal(prod)
    qtbot.addWidget(dlg3)
    assert dlg3.get_selected_batch() is not None
    qtbot.keyClick(dlg3, Qt.Key.Key_Escape)
    assert dlg3.result() == QDialog.DialogCode.Rejected
    assert dlg3.get_selected_batch() is None


def test_issue_1118_z02_filter_matches_inherited_explicit_and_zero_prices(qtbot, db_session):
    """Display and search share effective price calculation for inherited, explicit, and zero prices."""
    prod, b_inherited, b_explicit, b_zero = _make_product_with_three_lots(db_session)

    dlg = BatchPickerModal(prod)
    qtbot.addWidget(dlg)

    # Searching inherited base price 100 matches LOT-INHERIT only (not LOT-FREE whose MRP is 0.00)
    dlg.txt_filter.setText("100")
    matched_ids = [
        dlg.tbl_batches.item(r, 0).data(Qt.ItemDataRole.UserRole).id for r in range(dlg.tbl_batches.rowCount())
    ]
    assert matched_ids == [b_inherited.id]

    # Searching explicit price 120 matches LOT-120
    dlg.txt_filter.setText("120")
    matched_ids = [
        dlg.tbl_batches.item(r, 0).data(Qt.ItemDataRole.UserRole).id for r in range(dlg.tbl_batches.rowCount())
    ]
    assert matched_ids == [b_explicit.id]

    # Searching zero price "0.00" matches LOT-FREE (and inherited/explicit that end in .00 — check LOT-FREE is present!)
    dlg.txt_filter.setText("0.00")
    matched_ids = [
        dlg.tbl_batches.item(r, 0).data(Qt.ItemDataRole.UserRole).id for r in range(dlg.tbl_batches.rowCount())
    ]
    assert b_zero.id in matched_ids

    # Narrow to LOT-FREE and confirm effective price is 0.00, not inherited 100.00
    dlg.txt_filter.setText("LOT-FREE")
    assert dlg.tbl_batches.rowCount() == 1
    assert "0.00" in dlg.tbl_batches.item(0, 2).text()
    qtbot.keyClick(dlg, Qt.Key.Key_Return)
    selected = dlg.get_selected_batch()
    assert selected is not None
    assert selected.id == b_zero.id
    assert BatchService.effective_batch_mrp(selected.mrp, prod.price) == Decimal("0.00")


def test_issue_1118_w12_clearance_hidden_when_feature_off_or_readonly(qtbot, db_session):
    """Discount / Clearance button is hidden and disabled when Price Board is off or catalog is read-only."""
    with (
        patch("cbpos.core.services.feature_flags.feature_visible", return_value=False),
        patch("cbpos.core.utils.terminal_guard.catalog_is_read_only", return_value=False),
    ):
        dlg_off = ExpiringBatchesDialog()
        qtbot.addWidget(dlg_off)
        assert dlg_off.btn_clearance.isHidden()
        assert not dlg_off.btn_clearance.isEnabled()

        with patch("cbpos.ui.dialogs.price_board_dialog.PriceBoardDialog") as mock_pb:
            dlg_off._on_clearance()
            mock_pb.assert_not_called()

    with (
        patch("cbpos.core.services.feature_flags.feature_visible", return_value=True),
        patch("cbpos.core.utils.terminal_guard.catalog_is_read_only", return_value=True),
    ):
        dlg_ro = ExpiringBatchesDialog()
        qtbot.addWidget(dlg_ro)
        assert dlg_ro.btn_clearance.isHidden()
        assert not dlg_ro.btn_clearance.isEnabled()


def test_issue_1118_w12_clearance_routes_through_authorized_opener_with_operator_and_query(
    qtbot, db_session, pricing_operator
):
    """Enabled Discount / Clearance authorizes operator, passes acting_user_id and locates selected product."""
    prod = Product(
        name_en="Expiring Milk",
        barcode="BAR-W12-MILK",
        price=Decimal("300.00"),
        cost=Decimal("220.00"),
        stock_qty=Decimal("5.000"),
        tracks_batches=True,
        price_changes_often=True,
    )
    db_session.add(prod)
    db_session.flush()
    db_session.add(
        ProductBatch(
            product_id=prod.id,
            batch_no="MILK-EXP-01",
            expiry_date=date.today() + timedelta(days=5),
            mrp=Decimal("300.00"),
            qty_on_hand=Decimal("5.000"),
            is_active=True,
        )
    )
    db_session.commit()

    def _feat(name):
        return name == Features.PRICE_BOARD

    with (
        patch("cbpos.core.services.feature_flags.feature_visible", side_effect=_feat),
        patch("cbpos.core.utils.terminal_guard.catalog_is_read_only", return_value=False),
    ):
        dlg = ExpiringBatchesDialog()
        qtbot.addWidget(dlg)
        assert not dlg.btn_clearance.isHidden()
        assert dlg.btn_clearance.isEnabled()

        # Permission denied / cancelled override does not open PriceBoardDialog
        with (
            patch(
                "cbpos.core.utils.permission_helper.check_permission_with_override",
                return_value=None,
            ) as mock_auth,
            patch("cbpos.ui.dialogs.price_board_dialog.PriceBoardDialog") as mock_pb,
        ):
            dlg._on_clearance()
            mock_auth.assert_called_once_with(Permissions.PRICING_MANAGE, dlg)
            mock_pb.assert_not_called()

        # Authorized operator opens PriceBoardDialog with acting_user_id and selected product query
        mock_instance = MagicMock()
        mock_instance.exec.return_value = False
        with (
            patch(
                "cbpos.core.utils.permission_helper.check_permission_with_override",
                return_value=pricing_operator,
            ) as mock_auth,
            patch(
                "cbpos.ui.dialogs.price_board_dialog.PriceBoardDialog",
                return_value=mock_instance,
            ) as mock_pb,
            patch.object(dlg, "_load_data") as mock_reload,
        ):
            dlg._on_clearance()
            mock_auth.assert_called_once_with(Permissions.PRICING_MANAGE, dlg)
            mock_pb.assert_called_once_with(
                acting_user_id=pricing_operator.id,
                parent=dlg,
                initial_query="BAR-W12-MILK",
            )
            mock_instance.exec.assert_called_once()
            mock_reload.assert_called_once()

    # PriceBoardDialog filters to initial_query and focuses the matching visible row
    items = [
        PriceBoardItem(1, "BAR-OTHER", "Alpha Item", None, None, Decimal("100.00"), 1),
        PriceBoardItem(2, "BAR-W12-MILK", "Expiring Milk", None, None, Decimal("300.00"), 1),
    ]
    pb_dlg = PriceBoardDialog(
        acting_user_id=pricing_operator.id,
        initial_items=items,
        initial_query="BAR-W12-MILK",
    )
    qtbot.addWidget(pb_dlg)
    assert pb_dlg.search_input.text() == "BAR-W12-MILK"
    assert pb_dlg.table.isRowHidden(0)
    assert not pb_dlg.table.isRowHidden(1)
    assert pb_dlg.table.currentRow() == 1


def test_issue_1118_opt37_check_plus_batch_picker_modal_loads_at_most_20_batches(qtbot, db_session):
    """Running differing-MRP check then opening BatchPickerModal loads at most 20 ProductBatch objects."""
    prod = Product(
        barcode="OPT37-MODAL-20",
        name_en="Modal Twenty Lots",
        price=Decimal("100.00"),
        cost=Decimal("60.00"),
        stock_qty=Decimal("20.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()

    today = date.today()
    for i in range(20):
        db_session.add(
            ProductBatch(
                product_id=prod.id,
                batch_no=f"M37-{i:02d}",
                expiry_date=today + timedelta(days=10 + i),
                mrp=None if i < 10 else Decimal("120.00"),
                qty_on_hand=Decimal("1.000"),
                is_active=True,
            )
        )
    db_session.commit()
    db_session.expire_all()

    loaded_ids: list[int] = []

    def _on_load(target, context):
        loaded_ids.append(target.id)

    event.listen(ProductBatch, "load", _on_load)
    try:
        mrps = BatchService.get_active_differing_mrps(prod.id)
        dlg = BatchPickerModal(prod)
        qtbot.addWidget(dlg)
    finally:
        event.remove(ProductBatch, "load", _on_load)

    assert mrps == [Decimal("100.00"), Decimal("120.00")]
    assert dlg.tbl_batches.rowCount() == 20
    assert len(loaded_ids) <= 20
