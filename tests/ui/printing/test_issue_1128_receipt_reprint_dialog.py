"""Regression tests for AU14 B01-B07, B09, OPT-43 in ReceiptReprintDialog."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from cbpos.core.models import AuditLog
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.dialogs.receipt_reprint_dialog import ReceiptReprintDialog


def _make_sale(
    sale_id: int = 1,
    doc: str = "INV-2026-00001",
    date: datetime | None = None,
    status: str = "COMPLETED",
    total: Decimal = Decimal("500.00"),
    refund_of_sale_id: int | None = None,
    payment_method: str = "CASH",
):
    sale = MagicMock()
    sale.id = sale_id
    sale.document_number = doc
    sale.date = date or datetime(2026, 10, 10, 11, 30, 0)
    sale.total_amount = total
    sale.net_revenue = total
    sale.payment_method = payment_method
    sale.status = status
    sale.customer = None
    sale.user = None
    sale.items = []
    sale.payments = []
    sale.warranties = []
    sale.tax_vat = Decimal("0")
    sale.tax_sscl = Decimal("0")
    sale.loyalty_points_redeemed = 0
    sale.loyalty_points_value = Decimal("0")
    sale.loyalty_points_earned = 0
    sale.loyalty_points_balance = None
    sale.additional_discount_type = "NONE"
    sale.additional_discount_value = Decimal("0")
    sale.refund_of_sale_id = refund_of_sale_id
    sale.part_refunded_note = None
    return sale


@pytest.fixture
def dialog(qapp, db_session):
    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history", return_value=[]):
        dlg = ReceiptReprintDialog()
    yield dlg
    dlg.deleteLater()


def test_b01_failed_search_invalidates_stale_selection_and_disables_actions(dialog):
    """If a search fails after a valid selection, stale selection/preview/actions are cleared."""
    sale = _make_sale(1, "INV-STALE")
    dialog.results = [sale]
    dialog._populate_table()
    dialog.results_table.setCurrentCell(0, 1)
    assert dialog.btn_reprint.isEnabled() is True

    with (
        patch(
            "cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history",
            side_effect=RuntimeError("db offline"),
        ),
        patch.object(PrintWorker, "add_job") as mock_add_job,
    ):
        dialog.perform_search()
        assert dialog._selected_sale is None
        assert dialog.results == []
        assert dialog.results_table.rowCount() == 0
        assert dialog.btn_reprint.isEnabled() is False
        assert dialog.btn_reprint_warranty.isEnabled() is False
        assert dialog.btn_export_warranty_pdf.isEnabled() is False
        assert dialog.preview_scroll.isHidden() is True
        # Double-click / reprint_selected cannot print stale sale
        dialog.reprint_selected()
        mock_add_job.assert_not_called()


def test_b02_all_date_search_scope_visible_and_restored_on_clear(dialog):
    """Entering a query displays all-date indicator and unchecks period chips; clearing restores chip."""
    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history", return_value=[]):
        dialog.search_input.setText("INV-123")
        dialog.perform_search()
        assert dialog.lbl_search_scope.isHidden() is False
        assert all(not btn.isChecked() for btn in dialog._filter_buttons.values())

        # Changing filter while query present keeps all-date indicator visible
        dialog._filter_buttons["this_week"].click()
        assert dialog._active_filter == "this_week"
        assert dialog.lbl_search_scope.isHidden() is False

        # Clearing query restores selected period chip and hides all-date indicator
        dialog.search_input.clear()
        dialog.perform_search()
        assert dialog.lbl_search_scope.isHidden() is True
        assert dialog._filter_buttons["this_week"].isChecked() is True


def test_b03_truncation_notice_load_more_and_deterministic_order(dialog):
    """100-row result shows truncation notice and Load More button; ties ordered by (date DESC, id DESC)."""
    ts = datetime(2026, 10, 15, 10, 0, 0)
    sales = [_make_sale(i, f"INV-{i:05d}", date=ts) for i in range(1, 101)]

    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history", return_value=sales) as m:
        dialog.perform_search()
        assert dialog.lbl_truncation.isHidden() is False
        assert dialog.btn_load_more.isHidden() is False
        # First row has highest id when timestamps are equal
        assert dialog.results[0].id == 100
        assert dialog.results[-1].id == 1

        # Clicking Load More increases limit
        dialog.btn_load_more.click()
        assert m.call_args.kwargs["limit"] == 200


def test_b04_explicit_submission_stops_debounce_timer(dialog, qtbot):
    """Explicit Return/perform_search stops debounce timer: 1 read and stable selection after 400ms."""
    sale = _make_sale(42, "INV-42")
    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history", return_value=[sale]) as m:
        dialog.search_input.setText("INV-42")
        assert dialog._search_timer.isActive() is True
        dialog.search_input.returnPressed.emit()
        assert dialog._search_timer.isActive() is False
        assert m.call_count == 1
        dialog.results_table.setCurrentCell(0, 1)
        qtbot.wait(400)
        assert m.call_count == 1
        assert dialog.results_table.currentRow() == 0


def test_b05_error_state_distinct_from_empty_state_with_retry(dialog):
    """Failed search displays error banner with Retry; successful empty search hides it."""
    with patch(
        "cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history",
        side_effect=RuntimeError("timeout"),
    ):
        dialog.perform_search()
        assert dialog.error_banner.isHidden() is False
        assert dialog.btn_retry.isHidden() is False

    # Retry succeeds with empty list -> error banner hidden
    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.SaleQueryService.get_sales_history", return_value=[]) as m:
        dialog.btn_retry.click()
        m.assert_called_once()
        assert dialog.error_banner.isHidden() is True


def test_b06_preview_passes_stored_refund_timestamp(dialog):
    """Refund receipt preview passes sale.date as refund_timestamp so reopening later keeps original date."""
    stored_dt = datetime(2026, 9, 1, 14, 15, 0)
    cn = _make_sale(
        sale_id=9,
        doc="CN-2026-00009",
        date=stored_dt,
        total=Decimal("-250.00"),
        refund_of_sale_id=1,
        payment_method="REFUND",
    )
    dialog.results = [cn]
    dialog._populate_table()

    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.ReceiptBuilder.build_refund_receipt", return_value=[]) as m:
        dialog.results_table.setCurrentCell(0, 1)
        m.assert_called_once()
        assert m.call_args.kwargs.get("refund_timestamp") == stored_dt


def test_b07_preview_creates_no_audit_log_and_passes_part_refunded_note(dialog, db_session):
    """Selecting a sale to preview writes zero AuditLog rows and forwards part_refunded_note if present."""
    sale = _make_sale(7, "INV-7")
    sale.part_refunded_note = "Part refunded: CN-1, CN-2"
    dialog.results = [sale]
    dialog._populate_table()

    before = db_session.query(AuditLog).count()
    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.ReceiptBuilder.build_receipt", return_value=[]) as m:
        dialog.results_table.setCurrentCell(0, 1)
        m.assert_called_once()
        assert m.call_args.kwargs.get("part_refunded_note") == "Part refunded: CN-1, CN-2"
    after = db_session.query(AuditLog).count()
    assert after == before


def test_b07_real_db_partial_refund_note_shown_in_preview_without_audit_log(dialog, db_session):
    """Real SQLite partially-refunded Sale shows credit-note reference in preview with zero AuditLog rows."""
    from cbpos.core.models import Product, Role, Sale, SaleItem, User
    from cbpos.core.services.sale_query_service import SaleQueryService

    role = Role(name="B07PreviewRole", permissions=[])
    user = User(username="b07_preview_user", pin_hash="hash", role=role)
    prod = Product(name_en="B07 Lamp", price=Decimal("200.00"), stock_qty=Decimal("10"), barcode="B07LAMP")
    db_session.add_all([role, user, prod])
    db_session.flush()

    orig = Sale(
        document_number="INV-B07-ORIG",
        date=datetime(2026, 10, 10, 10, 0, 0),
        total_amount=Decimal("400.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=user.id,
    )
    db_session.add(orig)
    db_session.flush()

    orig_item = SaleItem(
        sale_id=orig.id,
        product_id=prod.id,
        qty=Decimal("2.000"),
        refunded_qty=Decimal("1.000"),
        unit_price=Decimal("200.00"),
        original_price=Decimal("200.00"),
        subtotal=Decimal("400.00"),
    )
    cn = Sale(
        document_number="CN-B07-0001",
        date=datetime(2026, 10, 11, 12, 0, 0),
        total_amount=Decimal("-200.00"),
        payment_method="REFUND",
        status="COMPLETED",
        user_id=user.id,
        refund_of_sale_id=orig.id,
    )
    db_session.add_all([orig_item, cn])
    db_session.commit()

    detached = [s for s in SaleQueryService.get_sales_history(search_term="INV-B07-ORIG") if s.id == orig.id]
    assert len(detached) == 1
    assert not hasattr(detached[0], "part_refunded_note")

    dialog.results = detached
    dialog._populate_table()

    before = db_session.query(AuditLog).count()
    dialog.results_table.setCurrentCell(0, 1)
    after = db_session.query(AuditLog).count()

    assert after == before
    preview_text = "\n".join(str(c.get("val", "")) for c in dialog.receipt_preview._commands)
    assert "CN-B07-0001" in preview_text


def test_b09_warranty_button_stays_disabled_when_job_pending_or_selection_ineligible(dialog):
    """Warranty reprint button only re-enables when no warranty job is pending and selected sale has warranties."""
    sale_w = _make_sale(10, "INV-WARR")
    sale_w.warranties = [MagicMock()]
    sale_no_w = _make_sale(11, "INV-NOWARR")
    sale_no_w.warranties = []
    sale_void = _make_sale(12, "INV-VOID", status="VOID")
    sale_void.warranties = [MagicMock()]

    dialog.results = [sale_w, sale_no_w, sale_void]
    dialog._populate_table()
    dialog.results_table.setCurrentCell(0, 1)
    assert dialog.btn_reprint_warranty.isEnabled() is True

    # Two pending warranty jobs: completing the first must keep button disabled
    dialog._pending_reprint_jobs["w-1"] = ("warranty", "INV-WARR")
    dialog._pending_reprint_jobs["w-2"] = ("warranty", "INV-WARR")
    dialog._warranty_reprint_job_id = "w-2"
    dialog.btn_reprint_warranty.setEnabled(False)

    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.QMessageBox.information"):
        dialog._on_reprint_job_result("w-1", True, "")
        assert dialog._warranty_reprint_job_id == "w-2"
        assert dialog.btn_reprint_warranty.isEnabled() is False

        # Move selection to warranty-less sale before w-2 completes -> stays disabled
        dialog.results_table.setCurrentCell(1, 1)
        dialog._on_reprint_job_result("w-2", True, "")
        assert dialog._warranty_reprint_job_id is None
        assert dialog.btn_reprint_warranty.isEnabled() is False

        # Move selection to VOID sale with warranty -> still stays disabled on completion
        dialog._pending_reprint_jobs["w-3"] = ("warranty", "INV-WARR")
        dialog._warranty_reprint_job_id = "w-3"
        dialog.results_table.setCurrentCell(2, 1)
        dialog._on_reprint_job_result("w-3", True, "")
        assert dialog.btn_reprint_warranty.isEnabled() is False

        # Move selection back to eligible warranty sale -> re-enables on completion
        dialog._pending_reprint_jobs["w-4"] = ("warranty", "INV-WARR")
        dialog._warranty_reprint_job_id = "w-4"
        dialog.results_table.setCurrentCell(0, 1)
        dialog.btn_reprint_warranty.setEnabled(False)
        dialog._on_reprint_job_result("w-4", True, "")
        assert dialog.btn_reprint_warranty.isEnabled() is True


def test_b09_multiple_reprint_jobs_tracked_by_id_and_document(dialog):
    """Queuing two reprints tracks both by job ID and doc, handling out-of-order completion and selection change."""
    sale_a = _make_sale(1, "INV-AAA")
    sale_b = _make_sale(2, "INV-BBB")
    sale_c = _make_sale(3, "INV-CCC")
    dialog.results = [sale_a, sale_b, sale_c]
    dialog._populate_table()

    mock_user = MagicMock(id=1, username="cashier")
    job_a = MagicMock(commands=[{"type": "text", "val": "A"}])
    job_b = MagicMock(commands=[{"type": "text", "val": "B"}])

    with (
        patch("cbpos.core.utils.permission_helper.check_permission_with_override", return_value=mock_user),
        patch("cbpos.core.services.auth_service.AuthService.get_current_user", return_value=mock_user),
        patch(
            "cbpos.core.services.receipt_reprint_service.ReceiptReprintService.reprint",
            side_effect=[job_a, job_b],
        ),
        patch.object(PrintWorker, "add_job", side_effect=["job-A", "job-B"]),
        patch("cbpos.ui.dialogs.receipt_reprint_dialog.QMessageBox.information") as mock_info,
        patch("cbpos.ui.dialogs.receipt_reprint_dialog.QMessageBox.critical") as mock_err,
    ):
        dialog.results_table.setCurrentCell(0, 1)
        dialog.reprint_selected()
        dialog.results_table.setCurrentCell(1, 1)
        dialog.reprint_selected()
        # Move selection to C while both jobs are still pending
        dialog.results_table.setCurrentCell(2, 1)

        # Complete in reverse order: B succeeds, A fails
        PrintWorker.instance().job_result.emit("job-B", True, "")
        PrintWorker.instance().job_result.emit("job-A", False, "paper jam")

        assert mock_info.call_count == 1
        assert "INV-BBB" in mock_info.call_args[0][2]
        assert mock_err.call_count == 1
        assert "INV-AAA" in mock_err.call_args[0][2]


def test_opt_43_same_row_column_change_skips_preview_rebuild(dialog):
    """Moving between columns of the same row does not rebuild; switching rows does."""
    sale_a = _make_sale(1, "INV-A")
    sale_b = _make_sale(2, "INV-B")
    dialog.results = [sale_a, sale_b]
    dialog._populate_table()

    with patch("cbpos.ui.dialogs.receipt_reprint_dialog.ReceiptBuilder.build_receipt", return_value=[]) as m:
        dialog.results_table.setCurrentCell(0, 1)
        assert m.call_count == 1
        # Same row, different columns
        dialog.results_table.setCurrentCell(0, 2)
        dialog.results_table.setCurrentCell(0, 3)
        assert m.call_count == 1
        # Different row -> MUST rebuild
        dialog.results_table.setCurrentCell(1, 1)
        assert m.call_count == 2
