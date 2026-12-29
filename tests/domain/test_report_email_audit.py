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
