"""UI regression tests for AU10 (#1124): X02, X03, X04, X05, C15."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QMessageBox, QSpinBox

from cbpos.core.services.shift_service import ShiftExpectedCashChangedError
from cbpos.ui.dialogs.cash_movement_dialog import CashMovementDialog
from cbpos.ui.dialogs.shift_closing_dialog import ShiftClosingDialog
from cbpos.ui.widgets.denomination_widget import DenominationWidget

pytestmark = pytest.mark.usefixtures("qapp")


# ── X03: default denominations represent 127 without fictitious variance ──


def test_x03_default_denominations_can_count_127():
    widget = DenominationWidget()
    try:
        # Must represent Rs 127 cleanly (notes + coins or remainder field)
        assert 100 in widget.counts
        assert 20 in widget.counts
        widget.counts[100].setValue(1)
        widget.counts[20].setValue(1)
        if 5 in widget.counts and 2 in widget.counts:
            widget.counts[5].setValue(1)
            widget.counts[2].setValue(1)
        else:
            widget.remainder_spin.setValue(7.00)
        assert widget.get_total() == Decimal("127.00")
    finally:
        widget.deleteLater()


def test_x03_remainder_handles_custom_notes_only_config():
    widget = DenominationWidget(denominations=[5000, 1000, 500, 100, 50, 20])
    try:
        widget.counts[100].setValue(1)
        widget.counts[20].setValue(1)
        widget.remainder_spin.setValue(7.00)
        assert widget.get_total() == Decimal("127.00")
    finally:
        widget.deleteLater()


# ── X04: whole counts for all physical denominations ────────────────────


def test_x04_small_denominations_use_whole_integer_counts():
    widget = DenominationWidget(denominations=[10, 5, 1])
    try:
        for denom in (10, 5, 1):
            spin = widget.counts[denom]
            assert isinstance(spin, QSpinBox)
            assert spin.singleStep() == 1

        # Arrow step up increases count by 1 (Rs 10), never 0.01 (Rs 0.10)
        widget.counts[10].stepUp()
        assert widget.counts[10].value() == 1
        assert widget.get_total() == Decimal("10.00")

        # Direct integer typing works
        widget.counts[5].lineEdit().setText("3")
        assert widget.get_total() == Decimal("25.00")

        # Clearing the count updates total immediately to 0 for that row
        widget.counts[10].lineEdit().setText("")
        assert widget.get_total() == Decimal("15.00")
    finally:
        widget.deleteLater()


# ── X05: ShiftClosingDialog unavailable summary vs zero ─────────────────


def test_x05_summary_load_failure_shows_unavailable_and_retry():
    summary_data = {"expected_cash": Decimal("0.00"), "shift_id": 1}
    with patch("cbpos.ui.dialogs.shift_closing_dialog.ShiftService") as svc_cls:
        svc = svc_cls.return_value
        svc.get_shift_summary.side_effect = RuntimeError("DB offline")
        dlg = ShiftClosingDialog(1)
        try:
            assert dlg._summary_available is False
            assert dlg.summary is None
            assert dlg.btn_retry_summary.isVisibleTo(dlg) is True

            # Attempting to close while unavailable must not call close_shift
            with patch.object(QMessageBox, "warning"):
                dlg._close_shift()
            svc.close_shift.assert_not_called()

            # Retry succeeds with an explicit zero expected cash (distinct from unavailable)
            svc.get_shift_summary.side_effect = None
            svc.get_shift_summary.return_value = summary_data
            dlg.btn_retry_summary.click()
            assert dlg._summary_available is True
            assert dlg.summary["expected_cash"] == Decimal("0.00")
            assert dlg.btn_retry_summary.isVisibleTo(dlg) is False
        finally:
            dlg.deleteLater()


# ── X02: ShiftClosingDialog returns to review when expected cash changes ─


def test_x02_closing_dialog_refreshes_review_when_expected_cash_changed():
    stale_summary = {"expected_cash": Decimal("100.00"), "shift_id": 7}
    fresh_summary = {"expected_cash": Decimal("125.00"), "shift_id": 7}

    with (
        patch("cbpos.ui.dialogs.shift_closing_dialog.ShiftService") as svc_cls,
        patch.object(QMessageBox, "warning") as warn_mock,
    ):
        svc = svc_cls.return_value
        svc.get_shift_summary.return_value = stale_summary
        svc.close_shift.side_effect = ShiftExpectedCashChangedError(
            expected_cash=Decimal("100.00"),
            actual_expected_cash=Decimal("125.00"),
            summary=fresh_summary,
        )
        dlg = ShiftClosingDialog(7)
        try:
            dlg.counted_cash = Decimal("100.00")
            dlg._next_step()  # Step 1 -> Step 2 (review shows 100 expected, 0 variance)
            assert dlg.stack.currentIndex() == 1
            assert dlg._reviewed_expected_cash == Decimal("100.00")

            dlg._close_shift()  # Intervening cash-in detected at commit

            # Must remain on review page, NOT closed, with updated expected/variance
            assert dlg._final_summary is None
            assert dlg.stack.currentIndex() == 1
            assert dlg._reviewed_expected_cash == Decimal("125.00")
            assert "125.00" in dlg.lbl_expected.text()
            assert "-25.00" in dlg.lbl_variance.text()
            warn_mock.assert_called_once()
        finally:
            dlg.deleteLater()


# ── C15: CashMovementDialog currency syntax + parsed preview ────────────


@pytest.mark.parametrize(
    "raw", ["1e2", "1E2", "1_2", "1_000.00", "1,25", "1,2345", "12.345", "-5", "+5", "0", "0.00", "abc"]
)
def test_c15_cash_movement_rejects_invalid_currency_syntax(raw):
    dlg = CashMovementDialog("OUT")
    try:
        dlg.txt_amount.setText(raw)
        dlg.txt_reason.setText("Petty cash")
        with patch.object(QMessageBox, "warning") as warn_mock:
            dlg.validate_and_save()
        warn_mock.assert_called_once()
        assert dlg.result() != CashMovementDialog.DialogCode.Accepted
    finally:
        dlg.deleteLater()


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("1,250", Decimal("1250.00")),
        ("1,250.5", Decimal("1250.50")),
        (" 12,345.67 ", Decimal("12345.67")),
        ("500", Decimal("500.00")),
    ],
)
def test_c15_cash_movement_accepts_grouped_currency_and_shows_preview(raw, expected):
    dlg = CashMovementDialog("IN")
    try:
        dlg.txt_amount.setText(raw)
        assert f"{expected:,.2f}" in dlg.lbl_parsed_amount.text()
        dlg.txt_reason.setText("Change float")
        dlg.validate_and_save()
        assert dlg.result() == CashMovementDialog.DialogCode.Accepted
        assert dlg.amount == expected
        assert dlg.reason == "Change float"
    finally:
        dlg.deleteLater()


# ── Round 1 Review Fixes (#4, #5, #6) ───────────────────────────────────


def test_denomination_widget_ascii_no_double_emit_and_remainder_visibility():
    default_widget = DenominationWidget(denominations=[100, 50, 1])
    notes_only_widget = DenominationWidget(denominations=[100, 50, 20])
    try:
        # Remainder hidden when denomination 1 is present, visible otherwise
        assert default_widget.remainder_spin.isVisibleTo(default_widget) is False
        assert notes_only_widget.remainder_spin.isVisibleTo(notes_only_widget) is True

        # Non-ASCII digits ignored cleanly
        default_widget.counts[100].lineEdit().setText("\u0661")
        assert default_widget.get_total() == Decimal("0.00")

        # Programmatic setValue emits total_changed exactly once
        emitted: list[Decimal] = []
        default_widget.total_changed.connect(emitted.append)
        default_widget.counts[50].setValue(2)
        assert emitted == [Decimal("100.00")]
    finally:
        default_widget.deleteLater()
        notes_only_widget.deleteLater()


def test_shift_closing_dialog_guards_none_counted_and_localizes_expected_changed():
    stale_summary = {"expected_cash": Decimal("100.00"), "shift_id": 9}
    fresh_summary = {"expected_cash": Decimal("140.00"), "shift_id": 9}
    with (
        patch("cbpos.ui.dialogs.shift_closing_dialog.ShiftService") as svc_cls,
        patch.object(QMessageBox, "warning") as warn_mock,
    ):
        svc = svc_cls.return_value
        svc.get_shift_summary.return_value = stale_summary
        dlg = ShiftClosingDialog(9)
        try:
            dlg.counted_cash = None
            dlg._close_shift()
            svc.close_shift.assert_not_called()
            assert warn_mock.call_count == 1

            dlg.counted_cash = Decimal("100.00")
            svc.close_shift.side_effect = ShiftExpectedCashChangedError(
                expected_cash=Decimal("100.00"),
                actual_expected_cash=Decimal("140.00"),
                summary=fresh_summary,
            )
            dlg._close_shift()
            warn_msg = warn_mock.call_args.args[2]
            assert "100.00" in warn_msg and "140.00" in warn_msg
            assert "review before closing" in warn_msg.lower()
        finally:
            dlg.deleteLater()


def test_cash_movement_dialog_invalid_type_shows_type_message():
    dlg = CashMovementDialog("BAD")
    try:
        dlg.txt_amount.setText("50")
        dlg.txt_reason.setText("Reason")
        with patch.object(QMessageBox, "warning") as warn_mock:
            dlg.validate_and_save()
        warn_mock.assert_called_once()
        msg = warn_mock.call_args.args[2]
        assert "type" in msg.lower()
        assert "numeric" not in msg.lower()
    finally:
        dlg.deleteLater()
