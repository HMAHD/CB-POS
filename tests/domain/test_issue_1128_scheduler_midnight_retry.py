"""Regression tests for AU14 T20 — Scheduler persists business date and retry deadline across midnight."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.scheduler_service import SchedulerService

pytestmark = pytest.mark.usefixtures("qapp")


def _reset_scheduler_state():
    SchedulerService._worker = None
    SchedulerService._pending_email_result = None
    SchedulerService._active_business_date = None


@pytest.fixture(autouse=True)
def clean_scheduler_config():
    keys = [
        "auto_report_enabled",
        "auto_report_time",
        "auto_report_last_sent_date",
        "auto_report_last_run",
        "auto_report_in_progress_since",
        "auto_report_failures",
        "auto_report_failures_date",
        "auto_report_next_attempt",
        "auto_report_pending_notice",
        "auto_report_notice_date",
        "auto_report_pending_date",
        "auto_report_last_error",
        "admin_email",
    ]
    for k in keys:
        ConfigService.set(k, 0 if k == "auto_report_failures" else (False if k == "auto_report_enabled" else ""))
    _reset_scheduler_state()
    yield
    for k in keys:
        ConfigService.set(k, 0 if k == "auto_report_failures" else (False if k == "auto_report_enabled" else ""))
    _reset_scheduler_state()


def _set_clock(monkeypatch, now: datetime) -> None:
    fake_dt = MagicMock(
        now=lambda: now,
        strptime=datetime.strptime,
        fromisoformat=datetime.fromisoformat,
    )
    monkeypatch.setattr("cbpos.core.services.scheduler_service.datetime", fake_dt)


def test_t20_retry_crosses_midnight_and_fires_exactly_one_notice_after_restart(monkeypatch):
    """Late failure crossing midnight preserves business date, respects deadline, and emits one notice."""
    ConfigService.set("auto_report_enabled", True)
    ConfigService.set("auto_report_time", "22:00")
    ConfigService.set("admin_email", "owner@example.com")

    # 1. Start report on 2026-10-15 at 23:50
    t0 = datetime(2026, 10, 15, 23, 50)
    _set_clock(monkeypatch, t0)
    started = []
    monkeypatch.setattr("cbpos.core.services.scheduler_service.start_background_job", lambda w: started.append(w))

    SchedulerService.check_automation()
    assert len(started) == 1
    assert started[0].today_str == "2026-10-15"
    assert ConfigService.get("auto_report_pending_date") == "2026-10-15"

    # 2. Simulate 4 failures already recorded for 2026-10-15, deadline crosses midnight into 2026-10-16 00:15
    deadline = datetime(2026, 10, 16, 0, 15)
    ConfigService.set("auto_report_in_progress_since", "")
    ConfigService.set("auto_report_failures", 4)
    ConfigService.set("auto_report_failures_date", "2026-10-15")
    ConfigService.set("auto_report_next_attempt", deadline.isoformat())

    # Simulate process restart (in-memory state cleared)
    _reset_scheduler_state()

    # 3. Tick at 2026-10-16 00:05 — before deadline -> must NOT retry
    _set_clock(monkeypatch, datetime(2026, 10, 16, 0, 5))
    started.clear()
    SchedulerService.check_automation()
    assert len(started) == 0

    # 4. Tick at 2026-10-16 00:20 — after deadline (even though < 22:00!) -> must retry 2026-10-15
    _set_clock(monkeypatch, datetime(2026, 10, 16, 0, 20))
    SchedulerService.check_automation()
    assert len(started) == 1
    assert started[0].today_str == "2026-10-15"

    # 5. Simulate 5th failure arriving after midnight (and after another restart)
    _reset_scheduler_state()
    SchedulerService._on_worker_failure("SMTP still down", business_date="2026-10-15")
    assert ConfigService.get("auto_report_failures") == 5
    assert ConfigService.get("auto_report_failures_date") == "2026-10-15"
    notice = ConfigService.get("auto_report_pending_notice")
    assert "SMTP still down" in notice
    assert ConfigService.get("auto_report_notice_date") == "2026-10-15"
    assert ConfigService.get("auto_report_pending_date") == ""

    # 6. Clear notice as if owner viewed it, then simulate a duplicate late failure callback for 2026-10-15
    ConfigService.set("auto_report_pending_notice", "")
    SchedulerService._on_worker_failure("Duplicate late failure", business_date="2026-10-15")
    assert ConfigService.get("auto_report_pending_notice") == ""

    # 7. Next tick at 2026-10-16 00:30 must NOT retry 2026-10-15 again
    _set_clock(monkeypatch, datetime(2026, 10, 16, 0, 30))
    started.clear()
    SchedulerService.check_automation()
    assert len(started) == 0


def test_t20_success_after_midnight_marks_original_business_date_no_duplicate(monkeypatch):
    """If 2026-10-15 retries and succeeds at 2026-10-16 00:20, no duplicate send occurs for 2026-10-15."""
    ConfigService.set("auto_report_enabled", True)
    ConfigService.set("auto_report_time", "22:00")
    ConfigService.set("admin_email", "owner@example.com")
    ConfigService.set("auto_report_pending_date", "2026-10-15")
    ConfigService.set("auto_report_failures", 2)
    ConfigService.set("auto_report_failures_date", "2026-10-15")
    ConfigService.set("auto_report_next_attempt", datetime(2026, 10, 16, 0, 10).isoformat())

    _set_clock(monkeypatch, datetime(2026, 10, 16, 0, 20))
    started = []
    monkeypatch.setattr("cbpos.core.services.scheduler_service.start_background_job", lambda w: started.append(w))

    SchedulerService.check_automation()
    assert len(started) == 1
    assert started[0].today_str == "2026-10-15"

    # Worker succeeds after midnight
    SchedulerService._on_worker_success("2026-10-15", is_empty=False)
    assert ConfigService.get("auto_report_last_run") == "2026-10-15"
    assert ConfigService.get("auto_report_last_sent_date") == "2026-10-15"
    assert ConfigService.get("auto_report_pending_date") == ""
    assert ConfigService.get("auto_report_next_attempt") == ""
    assert ConfigService.get("auto_report_failures") == 0

    # Immediate next tick at 00:25 does NOT resend
    _set_clock(monkeypatch, datetime(2026, 10, 16, 0, 25))
    started.clear()
    SchedulerService.check_automation()
    assert len(started) == 0

    # When 2026-10-16 22:00 arrives, today's report runs normally
    _set_clock(monkeypatch, datetime(2026, 10, 16, 22, 0))
    SchedulerService.check_automation()
    assert len(started) == 1
    assert started[0].today_str == "2026-10-16"


def test_t20_async_email_failure_triggers_retry_and_backoff(monkeypatch):
    """Async failure delivered via _pending_email_result increments failures and schedules backoff."""
    now = datetime(2026, 10, 15, 23, 58)
    _set_clock(monkeypatch, now)
    ConfigService.set("auto_report_enabled", True)
    ConfigService.set("auto_report_time", "22:00")
    ConfigService.set("admin_email", "owner@example.com")
    ConfigService.set("auto_report_in_progress_since", (now - timedelta(minutes=2)).isoformat())
    ConfigService.set("auto_report_pending_date", "2026-10-15")

    SchedulerService._pending_email_result = (False, "SMTP timeout", "2026-10-15")
    SchedulerService.check_automation()

    assert ConfigService.get("auto_report_in_progress_since") == ""
    assert ConfigService.get("auto_report_failures") == 1
    assert ConfigService.get("auto_report_failures_date") == "2026-10-15"
    assert ConfigService.get("auto_report_last_error") == "SMTP timeout"
    assert ConfigService.get("auto_report_next_attempt") == (now + timedelta(seconds=600)).isoformat()
    assert ConfigService.get("auto_report_last_run") == ""


def test_t20_stale_late_failure_ignored_when_already_sent_or_older_date(monkeypatch):
    """A late failure for an already-sent or older business date must not clobber newer state."""
    now = datetime(2026, 10, 16, 22, 15)
    _set_clock(monkeypatch, now)
    ConfigService.set("auto_report_enabled", True)
    ConfigService.set("auto_report_time", "22:00")
    ConfigService.set("admin_email", "owner@example.com")

    # Case 1: 2026-10-16 already succeeded; late failure for 2026-10-16 is ignored
    ConfigService.set("auto_report_last_run", "2026-10-16")
    ConfigService.set("auto_report_last_sent_date", "2026-10-16")
    ConfigService.set("auto_report_failures", 0)
    ConfigService.set("auto_report_failures_date", "")
    ConfigService.set("auto_report_pending_date", "")
    SchedulerService._on_worker_failure("stale timeout", business_date="2026-10-16")
    assert ConfigService.get("auto_report_failures") == 0
    assert ConfigService.get("auto_report_pending_date") == ""

    # Case 2: 2026-10-16 has 2 failures; late failure from older 2026-10-15 must not reset or overwrite
    ConfigService.set("auto_report_last_run", "")
    ConfigService.set("auto_report_last_sent_date", "")
    ConfigService.set("auto_report_failures", 2)
    ConfigService.set("auto_report_failures_date", "2026-10-16")
    ConfigService.set("auto_report_pending_date", "2026-10-16")
    SchedulerService._on_worker_failure("very late 10-15 err", business_date="2026-10-15")
    assert ConfigService.get("auto_report_failures") == 2
    assert ConfigService.get("auto_report_failures_date") == "2026-10-16"
    assert ConfigService.get("auto_report_pending_date") == "2026-10-16"
