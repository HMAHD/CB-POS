"""Stock History dialog opens for a product with movements (#631, UI-059).

The dialog used to read ``StockMovement.reference`` (no such attribute) and
lazy-loaded ``move.user`` off an expunged row, so it crashed on every open.
"""

from decimal import Decimal

from cbpos.core.models import Permission, Product, Role, Sale, User
from cbpos.core.services.stock_service import StockService
from cbpos.i18n import _t
from cbpos.ui.dialogs.stock_history_dialog import StockHistoryDialog


def test_stock_history_dialog_shows_document_number_or_type(qapp, db_session):
    permission = Permission(code="stock_hist_test")
    role = Role(name="StockHistRole", permissions=[permission])
    user = User(username="stock_hist_user", pin_hash="hash", role=role)
    product = Product(name_en="StockHistProduct", price=Decimal("100"), stock_qty=Decimal("10"), barcode="SH0001")
    db_session.add_all([permission, role, user, product])
    db_session.flush()
    sale = Sale(document_number="REC-SH-0001", user_id=user.id, total_amount=Decimal("100"), payment_method="Cash")
    db_session.add(sale)
    db_session.flush()

    StockService.record_movement(product.id, Decimal("-1"), "SALE", user.id, document_id=sale.id, session=db_session)
    StockService.record_movement(product.id, Decimal("5"), "ADJUSTMENT", user.id, session=db_session)
    db_session.commit()

    dialog = StockHistoryDialog(product)
    try:
        rows = {
            dialog.table.item(r, 1).text(): (dialog.table.item(r, 2).text(), dialog.table.item(r, 3).text())
            for r in range(dialog.table.rowCount())
        }
        assert rows[_t("stock_history.type_sale")] == ("REC-SH-0001", "stock_hist_user")
        assert rows[_t("stock_history.type_adjustment")] == ("", "stock_hist_user")
    finally:
        dialog.deleteLater()


def test_w11_stock_history_dialog_paginates_with_visible_range(qapp, db_session):
    from datetime import datetime

    permission = Permission(code="stock_hist_w11")
    role = Role(name="StockHistW11Role", permissions=[permission])
    user = User(username="stock_hist_w11_user", pin_hash="hash", role=role)
    product = Product(name_en="PaginatedHist", price=Decimal("100"), stock_qty=Decimal("0"), barcode="SHW11")
    db_session.add_all([permission, role, user, product])
    db_session.flush()

    same_ts = datetime(2026, 6, 1, 10, 0, 0)
    from cbpos.core.models import StockMovement

    for i in range(1, 56):
        db_session.add(
            StockMovement(
                product_id=product.id,
                user_id=user.id,
                timestamp=same_ts,
                qty_change=Decimal("1.000"),
                balance_after=Decimal(str(i)),
                type="PURCHASE",
            )
        )
    db_session.commit()

    dialog = StockHistoryDialog(product)
    try:
        assert dialog.table.rowCount() == 50
        assert "1" in dialog.lbl_range.text() and "50" in dialog.lbl_range.text() and "55" in dialog.lbl_range.text()
        assert not dialog.btn_prev.isEnabled()
        assert dialog.btn_next.isEnabled()
        assert dialog.table.item(0, 5).text() == "55.000"

        dialog.btn_next.click()
        assert dialog.table.rowCount() == 5
        assert "51" in dialog.lbl_range.text() and "55" in dialog.lbl_range.text()
        assert dialog.btn_prev.isEnabled()
        assert not dialog.btn_next.isEnabled()
        assert dialog.table.item(4, 5).text() == "1.000"
    finally:
        dialog.deleteLater()
