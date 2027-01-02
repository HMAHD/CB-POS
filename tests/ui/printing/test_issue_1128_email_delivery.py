"""Regression tests for AU14 B11 & B12 — Email receipt immediate callback and temp-dir failure."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject, pyqtSignal

from cbpos.core.models import Permission, Role, Sale, User
from cbpos.core.services.email_service import EmailReceiptWorker, EmailService
from cbpos.ui.dialogs.receipt_options_dialog import ReceiptOptionsDialog

_counter = 0


@pytest.fixture
def sale(db_session):
    global _counter
    _counter += 1
    perm = Permission(code=f"email_1128_perm_{_counter}")
    role = Role(name=f"Email1128Role_{_counter}", permissions=[perm])
    user = User(username=f"email_1128_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([perm, role, user])
    db_session.flush()
    s = Sale(
        document_number=f"REC-1128-{_counter:04d}",
        date=datetime.now(),
        total_amount=Decimal("1000.00"),
        user_id=user.id,
        tax_vat=Decimal("0"),
        tax_sscl=Decimal("0"),
        net_revenue=Decimal("1000.00"),
        payment_method="CASH",
        status="COMPLETED",
    )
    db_session.add(s)
    db_session.commit()
    return s


class _ImmediateWorker(QObject):
    finished = pyqtSignal(bool, str)


@pytest.mark.ui
@pytest.mark.parametrize("ok,msg", [(True, ""), (False, "SMTP rejected")])
def test_b11_immediate_completion_inside_send_receipt_restores_button_and_notifies(qapp, sale, ok, msg):
    """If the worker finishes synchronously inside send_receipt(), callback still runs before start()."""

    def _fake_send(sale_or_id, to_email=None, callback=None):
        worker = _ImmediateWorker()
        if callback is not None:
            worker.finished.connect(callback)
        # Simulate finishing before send_receipt() returns
        worker.finished.emit(ok, msg)
        return worker

    with (
        patch.object(EmailService, "is_configured", return_value=True),
        patch.object(EmailService, "send_receipt", side_effect=_fake_send),
        patch("cbpos.ui.dialogs.receipt_options_dialog.QInputDialog.getText", return_value=("buyer@example.com", True)),
        patch("cbpos.ui.dialogs.receipt_options_dialog.QMessageBox.information") as mock_info,
        patch("cbpos.ui.dialogs.receipt_options_dialog.QMessageBox.warning") as mock_warn,
    ):
        dialog = ReceiptOptionsDialog(sale)
        try:
            dialog.email_receipt()
            assert dialog.btn_email.isEnabled() is True
            if ok:
                mock_info.assert_called_once()
                mock_warn.assert_not_called()
            else:
                mock_warn.assert_called_once()
                mock_info.assert_not_called()
        finally:
            dialog.deleteLater()


def test_b12_mkdtemp_failure_emits_single_failure_and_skips_rmtree(qapp, sale):
    """If tempfile.mkdtemp raises OSError, worker emits exactly one failure signal and does not crash."""
    worker = EmailReceiptWorker(sale, "buyer@example.com")
    results: list[tuple[bool, str]] = []
    worker.finished.connect(lambda ok, msg: results.append((ok, msg)))

    with (
        patch("cbpos.core.services.email_service.tempfile.mkdtemp", side_effect=OSError("No space left on device")),
        patch("cbpos.core.services.email_service.shutil.rmtree") as mock_rmtree,
    ):
        worker.run()

    assert len(results) == 1
    assert results[0][0] is False
    assert "No space left on device" in results[0][1]
    mock_rmtree.assert_not_called()
