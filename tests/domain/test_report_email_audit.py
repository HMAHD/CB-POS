from unittest.mock import Mock, patch

import pytest

from cbpos.core.models import AuditLog
from cbpos.ui.workers import ReportEmailWorker


@pytest.mark.parametrize("failure", [None, RuntimeError("send failed")])
def test_email_audited_only_on_success(db_session, failure):
    worker = ReportEmailWorker(Mock(), None, "sales", "test@example.invalid", "subject", "body")
    logs = db_session.query(AuditLog).filter_by(action="REPORT_EMAILED")
    before = logs.count()
    with patch("cbpos.core.services.email_service.deliver_email", side_effect=failure):
        worker.run()
    assert logs.count() == before + int(failure is None)


def test_audit_failure_does_not_report_delivery_failure(caplog):
    worker = ReportEmailWorker(Mock(), None, "sales", "test@example.invalid", "subject", "body")
    delivered = []
    errors = []
    worker.result.connect(delivered.append)
    worker.error.connect(lambda *args: errors.append(args))
    with (
        patch("cbpos.core.services.email_service.deliver_email") as send,
        patch(
            "cbpos.core.services.email_service.record_report_delivery", side_effect=RuntimeError("audit unavailable")
        ),
    ):
        worker.run()
    send.assert_called_once()
    assert delivered == ["test@example.invalid"]
    assert not errors
    assert "Could not record REPORT_EMAILED audit event" in caplog.text
