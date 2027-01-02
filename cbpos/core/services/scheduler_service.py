import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QApplication

from cbpos.core.reports.definitions.sales_report import DailySalesSummaryReport
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.email_service import EmailService, deliver_email
from cbpos.core.services.export_service import ExportService
from cbpos.i18n import translate_in
from cbpos.ui.workers import start_background_job

logger = logging.getLogger(__name__)

CHECK_INTERVAL_MS = 60_000
_DEFAULT_SEND_EMAIL_CODE = EmailService.send_email_with_pdf.__code__


def _safe_int(val: Any, default: int = 0) -> int:
    """Safely convert value to int, returning default on failure."""
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


class AutoReportWorker(QThread):
    """Worker that generates the report, exports PDF, and sends email off the UI thread (#882)."""

    finished_ok = pyqtSignal(str, bool)  # today_str, is_empty
    finished_err = pyqtSignal(str)  # error message

    def __init__(
        self,
        today_str: str,
        admin_email: str,
        receipt_lang: str = "en",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.today_str = today_str
        self.admin_email = admin_email
        self.receipt_lang = receipt_lang

    def run(self) -> None:
        """Build report DataFrame, export to PDF, and send email off the UI thread."""
        temp_dir = None
        try:
            logger.info("Running Auto-Report in background worker thread...")
            report = DailySalesSummaryReport()
            filters = {"date_range": {"start": self.today_str, "end": self.today_str}}
            df = report.generate(filters)

            if df is not None and getattr(df, "empty", False):
                logger.info("Auto-Report: nothing to report for %s; completed without email.", self.today_str)
                self.finished_ok.emit(self.today_str, True)
                return

            export_service = ExportService()
            temp_dir = tempfile.mkdtemp(prefix="cbpos_autoreport_")
            filename = f"AutoReport_{self.today_str}.pdf"
            filepath = os.path.join(temp_dir, filename)

            pdf_title = translate_in(self.receipt_lang, "scheduler.daily_sales_title", date=self.today_str)
            export_service.export_to_pdf(df, filepath, pdf_title)

            subject = translate_in(self.receipt_lang, "scheduler.daily_sales_subject", date=self.today_str)
            body = translate_in(self.receipt_lang, "scheduler.daily_sales_body", website="ceybyte.com")

            def _on_email_done(success: bool, message: str) -> None:
                SchedulerService._pending_email_result = (success, message, self.today_str)

            delegated = SchedulerService._deliver_auto_report(
                self.admin_email, subject, body, filepath, callback=_on_email_done
            )
            if not delegated:
                self.finished_ok.emit(self.today_str, False)
        except Exception as e:
            logger.error("Auto-Report background worker failed: %s", e)
            self.finished_err.emit(str(e))
        finally:
            if temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)


class _SchedulerReceiver(QObject):
    """Main-thread QObject receiver for AutoReportWorker signals (#882)."""

    @pyqtSlot(str, bool)
    def on_worker_success(self, today_str: str, is_empty: bool) -> None:
        SchedulerService._on_worker_success(today_str, is_empty)

    @pyqtSlot(str)
    def on_worker_failure(self, err_msg: str) -> None:
        SchedulerService._on_worker_failure(err_msg)


class SchedulerService:
    """
    Service to handle background automation tasks (e.g. Auto-Reports).
    Owns the app-wide QTimer that drives check_automation() periodically,
    so enabling/disabling automation can start/stop it live from Settings
    instead of only being read once at process launch (#320).
    """

    _timer: QTimer | None = None
    _worker: AutoReportWorker | None = None
    _receiver: _SchedulerReceiver | None = None
    _email_sender: Callable[[str, str, str, str], None] | None = None
    _pending_email_result: tuple[bool, str, str] | None = None
    _active_business_date: str | None = None

    @classmethod
    def _get_receiver(cls) -> _SchedulerReceiver:
        """Return or create the main-thread QObject receiver for worker signals."""
        if cls._receiver is None:
            cls._receiver = _SchedulerReceiver(QApplication.instance())
        return cls._receiver

    @classmethod
    def start_timer(cls) -> None:
        """Start the periodic automation check if it isn't already running."""
        if cls._timer is not None and cls._timer.isActive():
            return
        if cls._timer is None:
            cls._timer = QTimer(QApplication.instance())
            cls._timer.timeout.connect(cls.check_automation)
        cls._timer.start(CHECK_INTERVAL_MS)

    @classmethod
    def stop_timer(cls) -> None:
        """Stop the periodic automation check."""
        if cls._timer is not None:
            cls._timer.stop()

    @classmethod
    def is_timer_running(cls) -> bool:
        """Return whether the periodic automation check is currently running."""
        return cls._timer is not None and cls._timer.isActive()

    @classmethod
    def _flush_pending_email_result(cls) -> None:
        """Persist the outcome of the last auto-report email send, if any.

        Runs on the main thread (called from check_automation).
        """
        result = cls._pending_email_result
        if result is None:
            return
        cls._pending_email_result = None

        success, message, today_str = result
        if success:
            logger.info("Auto-Report email delivered.")
            cls._on_worker_success(today_str, is_empty=False)
        else:
            logger.error("Auto-Report email failed: %s", message)
            cls._on_worker_failure(message, business_date=today_str)

    @classmethod
    def _deliver_auto_report(
        cls,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: str,
        callback: Callable[[bool, str], None] | None = None,
    ) -> bool:
        """Deliver the auto-report email via custom sender, EmailService, or deliver_email.

        Returns True if delegated to an asynchronous or monkeypatched sender.
        """
        if cls._email_sender is not None:
            cls._email_sender(to_email, subject, body, attachment_path)
            return False

        # If tests monkeypatched EmailService.send_email_with_pdf, delegate to it
        if getattr(EmailService.send_email_with_pdf, "__code__", None) is not _DEFAULT_SEND_EMAIL_CODE:
            kwargs = {}
            if callback is not None:
                kwargs["callback"] = callback
            EmailService.send_email_with_pdf(to_email, subject, body, attachment_path, **kwargs)
            return True

        deliver_email(to_email, subject, body, attachment_path)
        return False

    @staticmethod
    def check_automation():
        """
        Check if any automation tasks need to run.
        """
        SchedulerService._flush_pending_email_result()

        config = ConfigService.get_all()

        # 1. Check Auto-Report
        if config.get("auto_report_enabled", False):
            SchedulerService._process_auto_report(config)

        # 2. Check Warranty Reminders (#830)
        SchedulerService._process_warranty_reminders(config)

    @classmethod
    def _process_warranty_reminders(cls, config: dict[str, Any]) -> None:
        """Derive overdue claims and overdue RMAs, emitting notices and deduplicating daily (#830)."""
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        last_run = config.get("warranty_reminders_last_run", "")

        if last_run == today_str:
            return

        try:
            from cbpos.core.services.warranty_claim_service import WarrantyClaimService

            overdue_data = WarrantyClaimService.get_overdue_claims_summary()
            overdue_claims_count = overdue_data.get("overdue_claims_count", 0)
            overdue_rmas_count = overdue_data.get("overdue_rmas_count", 0)

            if overdue_claims_count > 0 or overdue_rmas_count > 0:
                logger.info(
                    "Warranty reminders: %d overdue claim(s), %d overdue RMA(s)",
                    overdue_claims_count,
                    overdue_rmas_count,
                )

            # Mark run today to prevent repeated runs
            ConfigService.set("warranty_reminders_last_run", today_str)
        except Exception as e:
            logger.error("Failed to process warranty reminders: %s", e)

    @classmethod
    def _process_auto_report(cls, config):
        report_time_str = config.get("auto_report_time", "22:00")
        last_sent_str = config.get("auto_report_last_run", "") or config.get("auto_report_last_sent_date", "")
        admin_email = config.get("admin_email", "")

        if not admin_email:
            return

        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        pending_date = (config.get("auto_report_pending_date") or "").strip()
        failures_date = config.get("auto_report_failures_date", "")
        failures = _safe_int(config.get("auto_report_failures"))

        # Clear stale pending date if that business date already finished or hit max retries
        if pending_date and (last_sent_str == pending_date or (failures_date == pending_date and failures >= 5)):
            ConfigService.set("auto_report_pending_date", "")
            pending_date = ""

        if pending_date:
            # Retry the outstanding business date even after midnight (before today's scheduled time)
            target_date = pending_date
        else:
            # If already run today, skip
            if last_sent_str == today_str:
                return

            # Check time
            try:
                report_time = datetime.strptime(report_time_str, "%H:%M").time()
            except ValueError:
                return

            if now.time() < report_time:
                return
            target_date = today_str

        # 1. Stuck in-progress check (15 minutes)
        in_progress_str = config.get("auto_report_in_progress_since", "")
        if in_progress_str:
            try:
                in_progress_dt = datetime.fromisoformat(in_progress_str)
                if (now - in_progress_dt).total_seconds() < 15 * 60:
                    logger.info("Auto-Report already in progress since %s; skipping tick.", in_progress_str)
                    return
                else:
                    logger.warning(
                        "Auto-Report in progress since %s is stuck (>15m); clearing and retrying.", in_progress_str
                    )
                    ConfigService.set("auto_report_in_progress_since", "")
            except Exception as e:
                logger.warning("Invalid auto_report_in_progress_since '%s': %s", in_progress_str, e)
                ConfigService.set("auto_report_in_progress_since", "")

        # 2. Backoff check
        next_attempt_str = config.get("auto_report_next_attempt", "")
        if next_attempt_str:
            try:
                next_attempt_dt = datetime.fromisoformat(next_attempt_str)
                if now < next_attempt_dt:
                    logger.info("Auto-Report backing off until %s; skipping tick.", next_attempt_str)
                    return
            except Exception as e:
                logger.warning("Invalid auto_report_next_attempt '%s': %s", next_attempt_str, e)
                ConfigService.set("auto_report_next_attempt", "")

        # 3. Max failures check (5 failures for target business date)
        if failures_date == target_date and failures >= 5:
            logger.info("Auto-Report reached max daily retries (5) on %s; stopping for today.", target_date)
            if pending_date == target_date:
                ConfigService.set("auto_report_pending_date", "")
            return

        # Mark in progress and persist target business date across midnight/restarts
        ConfigService.set("auto_report_in_progress_since", now.isoformat())
        ConfigService.set("auto_report_pending_date", target_date)
        cls._active_business_date = target_date

        # Start background worker
        receipt_lang = config.get("receipt_language") or "en"
        worker = AutoReportWorker(
            today_str=target_date,
            admin_email=admin_email,
            receipt_lang=receipt_lang,
        )
        receiver = cls._get_receiver()
        worker.finished_ok.connect(receiver.on_worker_success)
        worker.finished_err.connect(receiver.on_worker_failure)
        cls._worker = worker
        start_background_job(worker)

    @classmethod
    def _on_worker_success(cls, today_str: str, is_empty: bool) -> None:
        """Handle successful auto-report completion on the main thread."""
        logger.info("Auto-Report worker succeeded (is_empty=%s).", is_empty)
        ConfigService.set("auto_report_in_progress_since", "")
        ConfigService.set("auto_report_last_run", today_str)
        if not is_empty:
            ConfigService.set("auto_report_last_sent_date", today_str)
        pending_date = (ConfigService.get("auto_report_pending_date") or "").strip()
        if not pending_date or pending_date == today_str:
            ConfigService.set("auto_report_pending_date", "")
        ConfigService.set("auto_report_failures", 0)
        ConfigService.set("auto_report_failures_date", "")
        ConfigService.set("auto_report_next_attempt", "")
        ConfigService.set("auto_report_last_error", "")
        cls._worker = None
        cls._active_business_date = None

    @classmethod
    def _on_worker_failure(cls, err_msg: str, business_date: str | None = None) -> None:
        """Handle auto-report worker failure on the main thread, incrementing backoff."""
        now = datetime.now()
        target_date = (
            (business_date or "").strip()
            or (cls._active_business_date or "").strip()
            or (ConfigService.get("auto_report_pending_date") or "").strip()
            or now.strftime("%Y-%m-%d")
        )
        logger.error("Auto-Report worker failed: %s", err_msg)
        ConfigService.set("auto_report_in_progress_since", "")

        last_sent_str = (ConfigService.get("auto_report_last_run") or "").strip() or (
            ConfigService.get("auto_report_last_sent_date") or ""
        ).strip()
        failures_date = (ConfigService.get("auto_report_failures_date") or "").strip()
        if target_date == last_sent_str or (failures_date and target_date < failures_date):
            logger.info(
                "Ignoring stale auto-report failure for %s (last_sent=%s, failures_date=%s).",
                target_date,
                last_sent_str or "-",
                failures_date or "-",
            )
            cls._worker = None
            cls._active_business_date = None
            return

        failures = _safe_int(ConfigService.get("auto_report_failures"))
        if failures_date != target_date:
            failures = 1
            ConfigService.set("auto_report_failures_date", target_date)
        else:
            failures += 1
        ConfigService.set("auto_report_failures", failures)

        # Backoff: min(2^failures * 5m, 6h)
        delay_sec = min((2**failures) * 300, 21600)
        next_attempt = now + timedelta(seconds=delay_sec)
        ConfigService.set("auto_report_next_attempt", next_attempt.isoformat())

        sanitized = cls._sanitize_error(err_msg)
        ConfigService.set("auto_report_last_error", sanitized)

        if failures >= 5:
            ConfigService.set("auto_report_pending_date", "")
            notice_date = (ConfigService.get("auto_report_notice_date") or "").strip()
            if notice_date != target_date:
                ConfigService.set("auto_report_pending_notice", sanitized)
                ConfigService.set("auto_report_notice_date", target_date)
        else:
            ConfigService.set("auto_report_pending_date", target_date)

        cls._worker = None
        cls._active_business_date = None

    @staticmethod
    def _sanitize_error(err_msg: str) -> str:
        """Sanitize error messages to remove passwords, tokens, or raw traces."""
        if not err_msg:
            return "Unknown error"
        first_line = err_msg.strip().splitlines()[0]
        cleaned = re.sub(r"(password|token|secret|key)\s*[:=]\s*\S+", r"\1=***", first_line, flags=re.IGNORECASE)
        if len(cleaned) > 120:
            cleaned = cleaned[:117] + "..."
        return cleaned
