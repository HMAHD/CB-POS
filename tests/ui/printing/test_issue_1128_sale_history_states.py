"""Regression tests for AU14 B02 & B05 in SaleHistoryDialog."""

from unittest.mock import patch

import pytest

from cbpos.i18n import _t
from cbpos.ui.dialogs.sale_history_dialog import SaleHistoryDialog


@pytest.fixture
def dialog(qapp, db_session):
    with patch("cbpos.ui.workers.start_background_job"):
        dlg = SaleHistoryDialog()
    yield dlg
    dlg.deleteLater()


def test_b02_sale_history_all_date_scope_visible_and_restored(dialog):
    """Non-empty search pauses period chips and reveals all-date scope banner; clearing restores chip."""
    with patch("cbpos.ui.workers.start_background_job"):
        dialog.search_input.setText("INV-100")
        dialog._load_sales()
        assert dialog.lbl_search_scope.isHidden() is False
        assert all(not b.isChecked() for b in dialog._filter_buttons.values())

        dialog._filter_buttons["this_week"].click()
        assert dialog._active_filter == "this_week"
        assert dialog.lbl_search_scope.isHidden() is False

        dialog.search_input.clear()
        dialog._load_sales()
        assert dialog.lbl_search_scope.isHidden() is True
        assert dialog._filter_buttons["this_week"].isChecked() is True


def test_b05_sale_history_error_state_distinct_from_empty_with_retry(dialog):
    """Failed load shows error banner + Retry instead of 'No sales found'; empty success restores normal empty state."""
    dialog._load_gen = 1
    dialog._on_sales_loaded(1, [], {}, "db offline")

    assert dialog.error_banner.isHidden() is False
    assert dialog.btn_retry.isHidden() is False
    assert _t("sale_history.no_sales_found") not in dialog.lbl_record_count.text()

    # Clicking Retry triggers a reload
    with patch("cbpos.ui.workers.start_background_job") as mock_start:
        dialog.btn_retry.click()
        mock_start.assert_called_once()
        assert dialog._load_gen == 2

    # Successful empty response clears error banner and shows ordinary empty state
    dialog._load_gen = 2
    dialog._on_sales_loaded(2, [], {}, "")
    assert dialog.error_banner.isHidden() is True
    assert dialog.lbl_record_count.text() == _t("sale_history.no_sales_found")
    assert dialog.sales_table.item(0, 0).text() == _t("sale_history.no_sales_found")


def test_b04_sale_history_filter_and_retry_stop_debounce_timer(dialog, qtbot):
    """Clicking a filter chip or Retry stops the pending debounce timer so only one load fires."""
    with patch("cbpos.ui.workers.start_background_job") as mock_start:
        dialog.search_input.setText("INV-42")
        assert dialog._search_timer.isActive() is True

        dialog._filter_buttons["yesterday"].click()
        assert dialog._search_timer.isActive() is False
        assert mock_start.call_count == 1

        qtbot.wait(400)
        assert mock_start.call_count == 1

        # Same guarantee when Retry is clicked while debounce timer is pending
        mock_start.reset_mock()
        dialog.search_input.setText("INV-43")
        assert dialog._search_timer.isActive() is True
        dialog.btn_retry.click()
        assert dialog._search_timer.isActive() is False
        assert mock_start.call_count == 1
        qtbot.wait(400)
        assert mock_start.call_count == 1


def _make_history_sale(
    sale_id: int,
    doc: str,
    status: str = "COMPLETED",
    payment_method: str = "CASH",
    refund_of_sale_id: int | None = None,
):
    from datetime import datetime
    from decimal import Decimal
    from unittest.mock import MagicMock

    sale = MagicMock()
    sale.id = sale_id
    sale.document_number = doc
    sale.date = datetime(2026, 10, 20, 10, 0, 0)
    sale.total_amount = Decimal("500.00")
    sale.net_revenue = Decimal("500.00")
    sale.payment_method = payment_method
    sale.status = status
    sale.customer = None
    sale.user = None
    sale.items = []
    sale.payments = []
    sale.tax_vat = Decimal("0")
    sale.tax_sscl = Decimal("0")
    sale.additional_discount_type = "NONE"
    sale.additional_discount_value = Decimal("0")
    sale.refund_of_sale_id = refund_of_sale_id
    return sale


def test_b08_sale_history_shared_status_mapping_and_voided_return(dialog):
    """SaleHistoryDialog table pills and inspector badge match shared mapping including voided CN."""
    s_ok = _make_history_sale(1, "INV-1")
    s_part = _make_history_sale(2, "INV-2")
    s_full = _make_history_sale(3, "INV-3")
    s_cn = _make_history_sale(4, "CN-4", payment_method="CASH")  # CN- prefix only
    s_void_cn = _make_history_sale(5, "CN-5", status="VOID", payment_method="REFUND", refund_of_sale_id=1)

    dialog._load_gen = 10
    dialog._on_sales_loaded(
        10,
        [s_ok, s_part, s_full, s_cn, s_void_cn],
        {1: "NONE", 2: "PARTIAL", 3: "FULL", 4: "NONE", 5: "NONE"},
        "",
    )

    assert dialog.sales_table.item(0, 4).text() == _t("sale_history.status_completed")
    assert dialog.sales_table.item(1, 4).text() == _t("history.pill_part_refunded")
    assert dialog.sales_table.item(2, 4).text() == _t("history.pill_refunded")
    assert dialog.sales_table.item(3, 4).text() == _t("sale_history.status_refunded")
    assert dialog.sales_table.item(4, 4).text() == _t("sale_history.status_void")

    # Inspector badge matches translated text too (no hardcoded "REFUND")
    dialog.sales_table.setCurrentCell(3, 0)
    assert dialog.lbl_info_status.text() == _t("sale_history.status_refunded")
    dialog.sales_table.setCurrentCell(4, 0)
    assert dialog.lbl_info_status.text() == _t("sale_history.status_void")


def test_opt_44_sale_history_defers_receipt_preview_until_requested(dialog):
    """Selecting rows with hidden preview_scroll does not build receipt commands eagerly."""
    s1 = _make_history_sale(1, "INV-OPT44-1")
    s2 = _make_history_sale(2, "INV-OPT44-2")

    dialog._load_gen = 11
    dialog._on_sales_loaded(11, [s1, s2], {1: "NONE", 2: "NONE"}, "")

    with patch(
        "cbpos.ui.dialogs.sale_history_dialog.ReceiptBuilder.build_receipt", return_value=[{"type": "text"}]
    ) as m:
        dialog.sales_table.setCurrentCell(0, 0)
        assert dialog.btn_copy_invoice.text().endswith("INV-OPT44-1")
        assert dialog.btn_refund.isEnabled() is True
        m.assert_not_called()

        dialog.sales_table.setCurrentCell(1, 0)
        assert dialog.btn_copy_invoice.text().endswith("INV-OPT44-2")
        m.assert_not_called()

        # Explicit preview request builds exactly once for current selection
        dialog.ensure_receipt_preview_built()
        m.assert_called_once_with(s2)
        dialog.ensure_receipt_preview_built()
        m.assert_called_once_with(s2)

        # Showing preview_scroll directly builds newly selected sale lazily
        dialog.sales_table.setCurrentCell(0, 0)
        assert m.call_count == 1
        dialog.preview_scroll.show()
        assert m.call_count == 2
        m.assert_called_with(s1)


def test_b08_sale_history_load_worker_excludes_voided_credit_note(db_session, dialog):
    """SaleHistoryLoadWorker uses VOID-safe refund states so voided credit notes don't mark original FULL."""
    from datetime import datetime
    from decimal import Decimal

    from cbpos.core.models import Product, Role, Sale, SaleItem, User
    from cbpos.ui.workers import SaleHistoryLoadWorker

    role = Role(name="B08WorkerRole", permissions=[])
    user = User(username="b08_worker_user", pin_hash="hash", role=role)
    prod = Product(name_en="B08 Worker Item", price=Decimal("100.00"), stock_qty=Decimal("10"), barcode="B08WRK")
    db_session.add_all([role, user, prod])
    db_session.flush()

    now = datetime.now()
    orig = Sale(
        document_number="INV-B08-WRK",
        date=now,
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=user.id,
    )
    db_session.add(orig)
    db_session.flush()
    db_session.add_all(
        [
            SaleItem(
                sale_id=orig.id,
                product_id=prod.id,
                qty=Decimal("1.000"),
                refunded_qty=Decimal("0.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("100.00"),
            ),
            Sale(
                document_number="CN-B08-WRK-VOID",
                date=now,
                total_amount=Decimal("-100.00"),
                payment_method="REFUND",
                status="VOID",
                user_id=user.id,
                refund_of_sale_id=orig.id,
            ),
        ]
    )
    db_session.commit()

    captured: list[tuple[int, list, dict, str]] = []
    worker = SaleHistoryLoadWorker(generation=7, from_date=None, to_date=None, search_term="INV-B08-WRK", limit=50)
    worker.finished_result.connect(lambda g, s, rs, e: captured.append((g, s, rs, e)))
    worker.run()

    assert len(captured) == 1
    gen, sales, states, err = captured[0]
    assert err == ""
    assert states[orig.id] == "NONE"

    dialog._load_gen = gen
    dialog._on_sales_loaded(gen, sales, states, err)
    assert dialog.sales_table.item(0, 4).text() == _t("sale_history.status_completed")
    dialog.sales_table.setCurrentCell(0, 0)
    assert dialog.btn_refund.isEnabled() is True


def test_b10_sale_history_reprint_outcome_recorded(dialog):
    """SaleHistoryDialog tracks overlapping reprints, survives early close, and logs outcomes off UI thread."""
    import threading
    import time
    from unittest.mock import MagicMock

    from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

    sale = _make_history_sale(9, "INV-B10-SH")
    dialog._selected_sale = sale
    mock_user = MagicMock(id=5, username="cashier")
    job = MagicMock(commands=[{"type": "text", "val": "R"}])
    main_thread = threading.current_thread()
    recorded: list[tuple[dict, threading.Thread]] = []
    lock = threading.Lock()

    def _capture_outcome(**kwargs):
        with lock:
            recorded.append((kwargs, threading.current_thread()))

    def _wait_count(n: int) -> None:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with lock:
                if len(recorded) >= n:
                    return
            time.sleep(0.01)
        raise AssertionError(f"Expected {n} outcome writes, got {len(recorded)}")

    def _async_dispatch(fn):
        t = threading.Thread(target=fn, name="reprint-audit-test", daemon=True)
        t.start()
        return t

    with (
        patch(
            "cbpos.core.services.receipt_reprint_service.ReceiptReprintService._dispatch_outcome",
            side_effect=_async_dispatch,
        ),
        patch("cbpos.core.utils.permission_helper.check_permission_with_override", return_value=mock_user),
        patch("cbpos.core.services.auth_service.AuthService.get_current_user", return_value=mock_user),
        patch("cbpos.core.services.receipt_reprint_service.ReceiptReprintService.reprint", return_value=job),
        patch(
            "cbpos.core.services.receipt_reprint_service.ReceiptReprintService.record_print_outcome",
            side_effect=_capture_outcome,
        ),
        patch("cbpos.ui.dialogs.sale_history_dialog.QMessageBox.information") as mock_info,
        patch("cbpos.ui.dialogs.sale_history_dialog.QMessageBox.critical") as mock_crit,
    ):
        # 1. Queue rejection -> off UI thread
        with patch.object(PrintWorker, "add_job", side_effect=RuntimeError("offline")):
            dialog._reprint_receipt()
        mock_crit.assert_called_once()
        _wait_count(1)
        assert recorded[0][1] is not main_thread
        assert recorded[0][0]["outcome"] == "REJECTED"
        assert recorded[0][0]["error"] == "offline"

        # 2. Overlapping reprints: BOTH notify & log outcomes and clear metadata
        with patch.object(PrintWorker, "add_job", side_effect=["sh-fail", "sh-ok"]):
            dialog._reprint_receipt()
            dialog._reprint_receipt()
            PrintWorker.instance().job_result.emit("sh-fail", False, "no paper")
            PrintWorker.instance().job_result.emit("sh-ok", True, "")
        _wait_count(3)
        assert dialog._reprint_job_meta == {}
        assert dialog._reprint_job_id is None
        assert mock_crit.call_count == 2
        assert mock_info.call_count == 1
        by_job = {entry[0]["job_id"]: entry for entry in recorded[1:]}
        assert by_job["sh-fail"][1] is not main_thread
        assert by_job["sh-fail"][0]["outcome"] == "FAILED"
        assert by_job["sh-ok"][1] is not main_thread
        assert by_job["sh-ok"][0]["outcome"] == "COMPLETED"

        # 3. Early dialog close before completion still logs outcome
        with patch.object(PrintWorker, "add_job", return_value="sh-closed"):
            dialog._reprint_receipt()
            dialog.done(0)
            PrintWorker.instance().job_result.emit("sh-closed", True, "")
        _wait_count(4)
        closed_entry = recorded[3]
        assert closed_entry[1] is not main_thread
        assert closed_entry[0]["job_id"] == "sh-closed"
        assert closed_entry[0]["outcome"] == "COMPLETED"
