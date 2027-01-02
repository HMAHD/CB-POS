"""
Background worker threads for long-running UI operations.

Keeps the main UI thread responsive during CSV imports, backups,
and report exports. All workers emit signals on completion or error
so the UI can react safely from the main thread.
"""

import base64
import dataclasses
import html
import io
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pandas as pd
from PyQt6 import sip
from PyQt6.QtCore import QObject, QThread, pyqtSignal
from PyQt6.QtGui import QTextDocument

from cbpos.core.utils.formatters import format_datetime

if TYPE_CHECKING:
    from PyQt6.QtPrintSupport import QPrinter

    from cbpos.core.services.export_service import ExportService

logger = logging.getLogger(__name__)

_RE_SAFE_FILENAME = re.compile(r"[^\w\-]+")


class _BackgroundJobs(QObject):
    """Holds running report workers so no view's lifetime decides theirs.

    A view used to own its worker through ``self._x_worker``. Destroying
    the view (logout, closing Management) while the job ran dropped that
    last reference, and Qt aborts the whole process when a running
    QThread is destroyed. Here each worker is held strongly until its
    ``finished`` signal arrives on the UI thread. The worker has no Qt
    parent, and its own ``finished -> deleteLater`` frees it afterwards.

    Results meant for a view that is gone are dropped by PyQt: a
    bound-method slot of a destroyed QObject receiver is disconnected.
    """

    def __init__(self) -> None:
        """Create the empty registry (on the UI thread, so its slot runs there)."""
        super().__init__()
        self._running: set[QThread] = set()

    def start(self, worker: QThread) -> None:
        """Keep *worker* alive until it finishes, then start it."""
        self._running.add(worker)
        worker.finished.connect(self._on_finished)
        worker.start()

    def _on_finished(self) -> None:
        """Drop the worker whose ``finished`` signal just arrived on the UI thread.

        Do not evict sibling workers via ``w.isFinished()``: a worker thread sets
        ``isFinished()`` before its queued result/finished signals have been
        dispatched on the UI thread.
        """
        self._running.discard(self.sender())
        self._running = {w for w in self._running if not sip.isdeleted(w)}

    def running(self) -> list[QThread]:
        """Workers still held (started and not yet seen to finish)."""
        return [w for w in self._running if not sip.isdeleted(w)]

    def wait_all(self, timeout_ms: int) -> None:
        """Wait up to *timeout_ms* in total for running workers, on app exit.

        A worker still running after that is handed to C++ ownership, so
        Python tearing down its wrapper at exit never destroys the running
        thread (the abort this registry exists to prevent).
        """
        deadline_ms = max(timeout_ms, 0)
        for worker in self.running():
            timer_start = time.monotonic()
            if not worker.wait(deadline_ms):
                logger.warning("Background job %s still running at exit; leaving it.", type(worker).__name__)
                sip.transferto(worker, None)
            deadline_ms = max(0, deadline_ms - int((time.monotonic() - timer_start) * 1000))
        self._running.clear()


_jobs: _BackgroundJobs | None = None


def _registry() -> _BackgroundJobs:
    global _jobs
    if _jobs is None:
        _jobs = _BackgroundJobs()
    return _jobs


def start_background_job(worker: QThread) -> None:
    """Start *worker*, kept alive independently of whoever started it.

    Use for a worker a view starts and might outlive -- never hold it only
    in ``self._worker`` and call ``start()`` directly. Call from the UI thread.
    """
    _registry().start(worker)


def running_background_jobs() -> list[QThread]:
    """Workers started with ``start_background_job`` that haven't finished yet."""
    return _jobs.running() if _jobs is not None else []


def wait_for_background_jobs(timeout_ms: int = 3000) -> None:
    """On app exit: give running background jobs a short time to finish."""
    if _jobs is not None:
        _jobs.wait_all(timeout_ms)


class CsvImportWorker(QThread):
    """Imports products from a CSV or Excel (.xlsx) file in a background thread (#1095)."""

    result = pyqtSignal(dict)
    error = pyqtSignal(str)
    progress = pyqtSignal(int, int)  # (current_row, total_rows)

    def __init__(
        self,
        import_service: object,
        file_path: str,
        mapping: dict[str, str] | None = None,
        *,
        acting_user_id: int | None = None,
        duplicate_mode: str = "skip",
        create_missing_categories: bool = False,
    ) -> None:
        """Set up the import job; QThread.finished deletes it once run() returns."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.import_service = import_service
        self.file_path = file_path
        self.mapping = mapping
        self.acting_user_id = acting_user_id
        self.duplicate_mode = duplicate_mode
        self.create_missing_categories = create_missing_categories

    def run(self) -> None:
        """Import products, emitting determinate progress/result/error."""
        try:
            results: dict = self.import_service.import_products_from_csv_with_progress(
                self.file_path,
                progress_callback=lambda current, total: self.progress.emit(current, total),
                mapping=self.mapping,
                acting_user_id=self.acting_user_id,
                duplicate_mode=self.duplicate_mode,
                create_missing_categories=self.create_missing_categories,
            )

            self.result.emit(results)
        except Exception as e:
            logger.error("Product import failed: %s", e)
            self.error.emit(str(e))


class BackupWorker(QThread):
    """Creates an encrypted database backup in a background thread."""

    result = pyqtSignal(str)  # backup_path
    error = pyqtSignal(str)

    def __init__(self, destination_dir: str, password: str) -> None:
        """Set up the backup job for the given destination directory and shop backup password."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.destination_dir = destination_dir
        self.password = password

    def run(self) -> None:
        """Create an encrypted backup and emit its path, or emit error on failure."""
        try:
            from cbpos.core.services.backup_service import BackupService

            backup_path = BackupService.create_backup(self.destination_dir, self.password)
            self.result.emit(backup_path)
        except Exception as e:
            logger.error("Backup failed: %s", e)
            self.error.emit(str(e))


class BackupCleanupWorker(QThread):
    """Verify keepers and remove old archives without blocking the event loop."""

    result = pyqtSignal(int)
    error = pyqtSignal(str)

    def __init__(self, backup_dir: str, keep: int, *, deferred_auto: bool = False) -> None:
        """Select manual cleanup or a pending automatic retention check."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.backup_dir = backup_dir
        self.keep = keep
        self.deferred_auto = deferred_auto

    def run(self) -> None:
        """Emit the number removed or a failure message."""
        from cbpos.core.services.backup_service import BackupService

        try:
            cleanup = BackupService.resume_auto_cleanup if self.deferred_auto else BackupService.cleanup_old_backups
            self.result.emit(cleanup(self.backup_dir, self.keep))
        except Exception as exc:
            logger.exception("Backup cleanup failed")
            self.error.emit(str(exc))


class BackupListWorker(QThread):
    """Scans the backup directory in a background thread.

    list_backups() globs and stats every file in the backup directory --
    on the main thread this could still freeze the UI with zero feedback
    on a slow or network-mounted backup folder, the exact "takes time to
    show" symptom reported (#339), even though this page already uses
    this same worker-thread/LoadingOverlay pattern for every other
    operation.
    """

    result = pyqtSignal(list)
    # {"date": str | None, "restorable": bool} for the newest manual/auto
    # backup -- emitted before ``result`` (#619).
    status = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, backup_dir: str) -> None:
        """Set up the scan job for the given backup directory."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.backup_dir = backup_dir

    def run(self) -> None:
        """List backups and check the newest opens with the shop password, emitting the results or an error."""
        try:
            from cbpos.core.services.backup_service import BackupService
            from cbpos.core.services.config_service import ConfigService

            backups = BackupService.list_backups(self.backup_dir)
            self.status.emit(BackupService.last_backup_status(backups, ConfigService.get_backup_password()))
            self.result.emit(backups)
        except Exception as e:
            logger.error("Listing backups failed: %s", e)
            self.error.emit(str(e))


class RestoreWorker(QThread):
    """Restores a backup in a background thread."""

    result = pyqtSignal(bool)  # success
    # BackupError code -- the restore was refused before anything changed (#628)
    refused = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, backup_path: str, password: str) -> None:
        """Set up the restore job with the backup file and its password."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.backup_path = backup_path
        self.password = password

    def run(self) -> None:
        """Restore the given encrypted backup, emitting success/failure."""
        from cbpos.core.services.backup_service import BackupError, BackupService

        try:
            result = BackupService.restore_backup(self.backup_path, self.password)
            self.result.emit(result)
        except BackupError as e:
            logger.warning("Restore refused: %s", e)
            self.refused.emit(e.code)
        except Exception as e:
            logger.error("Restore failed: %s", e)
            self.error.emit(str(e))


class VerifyBackupWorker(QThread):
    """Verifies a backup (decrypt, CRC, database checks) in a background thread.

    Verifying extracts and checks the whole database, which froze the
    window on large backups when it ran on the UI thread (#629).
    """

    result = pyqtSignal(dict)  # BackupService.verify_backup() result

    def __init__(self, backup_path: str, password: str) -> None:
        """Set up the verify job with the backup file and its password."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.backup_path = backup_path
        self.password = password

    def run(self) -> None:
        """Verify the backup and emit the result dict (never raises)."""
        from cbpos.core.services.backup_service import BackupService

        try:
            outcome = BackupService.verify_backup(self.backup_path, self.password)
        except Exception as e:
            logger.error("Verify failed: %s", e)
            outcome = {"valid": False, "files": [], "size": "", "error": str(e), "error_code": None}
        self.result.emit(outcome)


class VacuumWorker(QThread):
    """Runs database VACUUM in a background thread."""

    result = pyqtSignal(dict)  # {size_before, size_after, saved}
    error = pyqtSignal(str)

    def __init__(self) -> None:
        """Set up the VACUUM job."""
        super().__init__()
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        """Run database VACUUM and emit the before/after/saved size stats."""
        try:
            from cbpos.core.services.maintenance_service import MaintenanceService

            result = MaintenanceService.vacuum_database()
            self.result.emit(result)
        except Exception as e:
            logger.error("Vacuum failed: %s", e)
            self.error.emit(str(e))


class PrinterTestWorker(QThread):
    """Sends a test slip to the receipt printer in a background thread."""

    result = pyqtSignal(object)  # HardwareTestResult

    def __init__(self, printer_type: str | None = None, printer_path: str | None = None) -> None:
        """Set up the test print job.

        Args:
            printer_type: Unsaved on-screen `PrinterType` to test, or None for the saved one.
            printer_path: Unsaved printer name / IP / VID:PID, or None for the saved one.
        """
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.printer_type = printer_type
        self.printer_path = printer_path

    def run(self) -> None:
        """Run the test print and emit its HardwareTestResult."""
        from cbpos.core.constants.hardware import PrinterError
        from cbpos.core.services.hardware_test_service import HardwareTestResult, HardwareTestService

        try:
            outcome = HardwareTestService.test_receipt_printer(self.printer_type, self.printer_path)
        except Exception as e:
            logger.error("Printer test worker failed: %s", e)
            outcome = HardwareTestResult(False, PrinterError.FAILED, detail=str(e))
        self.result.emit(outcome)


class DrawerTestWorker(QThread):
    """Kicks the cash drawer through the receipt printer in a background thread."""

    result = pyqtSignal(object)  # HardwareTestResult

    def __init__(
        self,
        printer_type: str | None = None,
        printer_path: str | None = None,
        pin: int | None = None,
    ) -> None:
        """Set up the drawer kick test job.

        Args:
            printer_type: Unsaved on-screen `PrinterType` to test, or None for the saved one.
            printer_path: Unsaved printer name / IP / VID:PID, or None for the saved one.
            pin: Drawer kick pin (2 or 5), or None for the saved one.
        """
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.printer_type = printer_type
        self.printer_path = printer_path
        self.pin = pin

    def run(self) -> None:
        """Run the drawer kick test and emit its HardwareTestResult."""
        from cbpos.core.constants.hardware import PrinterError
        from cbpos.core.services.hardware_test_service import HardwareTestResult, HardwareTestService

        try:
            outcome = HardwareTestService.test_cash_drawer(self.printer_type, self.printer_path, self.pin)
        except Exception as e:
            logger.error("Drawer test worker failed: %s", e)
            outcome = HardwareTestResult(False, PrinterError.FAILED, detail=str(e))
        self.result.emit(outcome)


class IntegrityCheckWorker(QThread):
    """Runs database integrity check in a background thread."""

    result = pyqtSignal(bool, str)  # (ok, message)

    def __init__(self) -> None:
        """Set up the database integrity check job."""
        super().__init__()
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        """Run the database integrity check and emit (ok, message)."""
        try:
            from cbpos.core.services.maintenance_service import MaintenanceService

            ok, message = MaintenanceService.integrity_check()
            self.result.emit(ok, message)
        except Exception as e:
            logger.error("Integrity check failed: %s", e)
            self.result.emit(False, str(e))


class ExportWorker(QThread):
    """Exports report data to Excel or PDF in a background thread."""

    result = pyqtSignal(str)  # success message
    exported = pyqtSignal(object)  # the caller's ``context``, on success only
    error = pyqtSignal(str)

    def __init__(
        self,
        export_service: "ExportService",
        df: pd.DataFrame | None = None,
        filepath: str = "",
        report_name: str = "",
        fmt: str = "excel",
        context: object = None,
        data_key: str | None = None,
        date_range: tuple | None = None,
        *,
        context_meta: Any = None,
    ) -> None:
        """Set up the export job with the data, destination path, report name, and format.

        Args:
            context: Anything the caller needs back when the export succeeds;
                emitted unchanged through ``exported`` so the caller keeps no
                per-export state of its own.
            data_key: Optional export type key (e.g. 'products', 'customers', 'sales').
                When `df` is None, `ExportWorker` loads the data off the UI thread
                using `EXPORT_TYPES[data_key].fetch(*date_range)` (#748).
            date_range: Optional `(start, end)` tuple passed to `fetch` when `data_key` is used.
            context_meta: Optional ``ReportExportContext`` for styled Corporate Navy reports (D64).
        """
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.export_service = export_service
        self.df = df
        self.filepath = filepath
        self.report_name = report_name
        self.fmt = fmt
        self.context = context
        self.data_key = data_key
        self.date_range = date_range
        self.context_meta = context_meta

    def run(self) -> None:
        """Export the DataFrame to the requested format (excel/pdf/csv), emitting success or error."""
        try:
            if self.df is not None:
                df = self.df
            elif self.data_key:
                from cbpos.ui.views.data_safety.export_types import EXPORT_TYPES

                export_type = EXPORT_TYPES[self.data_key]
                start, end = self.date_range if self.date_range else (None, None)
                df = export_type.fetch(start, end)
            else:
                raise ValueError("ExportWorker requires either df or data_key")

            if self.fmt == "excel":
                if self.context_meta is not None:
                    self.export_service.export_to_excel(df, self.filepath, self.report_name, context=self.context_meta)
                else:
                    self.export_service.export_to_excel(df, self.filepath, self.report_name)
            elif self.fmt == "pdf":
                if self.context_meta is not None:
                    self.export_service.export_to_pdf(df, self.filepath, self.report_name, context=self.context_meta)
                else:
                    self.export_service.export_to_pdf(df, self.filepath, self.report_name)
            elif self.fmt == "csv":
                self.export_service.export_to_csv(df, self.filepath)

            context = self.context
            if dataclasses.is_dataclass(context) and hasattr(context, "row_count"):
                context = dataclasses.replace(context, row_count=len(df))

            from cbpos.i18n import _t

            self.result.emit(_t("report_viewer.export_success"))
            self.exported.emit(context)
        except Exception as e:
            logger.error("Export failed: %s", e)
            self.error.emit(str(e))


class AutocompleteLoadWorker(QThread):
    """Loads product names for the sales search box's autocomplete in a
    background thread. On a large inventory this DB query took 300-800ms
    run synchronously in SalesView.__init__, causing a visible freeze
    at startup and after every multi-user login switch."""

    result = pyqtSignal(list)  # list[str]

    def __init__(self, product_service, limit: int) -> None:
        """Set up the autocomplete-preload job for up to `limit` product names."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.product_service = product_service
        self.limit = limit

    def run(self) -> None:
        """Fetch top product names for autocomplete, emitting the list (or empty list on failure)."""
        try:
            names = self.product_service.get_top_products(self.limit)
            self.result.emit(names)
        except Exception as e:
            logger.error("Autocomplete load worker failed: %s", e)
            self.result.emit([])


class LabelProductLoaderWorker(QThread):
    """Loads active products for LabelPrintDialog in a background thread (#819)."""

    loaded = pyqtSignal(list)

    def __init__(self, product_service) -> None:
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.product_service = product_service

    def run(self) -> None:
        """Fetch all active products and emit the result list."""
        try:
            products = self.product_service.get_all_products()
            self.loaded.emit(products)
        except Exception as e:
            logger.debug("LabelProductLoaderWorker failed: %s", e)
            self.loaded.emit([])


def _inline_logo_data_uri(logo_path: str) -> str:
    """Return a white-flattened PNG data URI for report print HTML (empty if missing/corrupt)."""
    if not logo_path or not os.path.isfile(logo_path):
        return ""
    try:
        from PIL import Image as PILImage

        with PILImage.open(logo_path) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                rgba = raw.convert("RGBA")
                bg = PILImage.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            else:
                img = raw.convert("RGB")
            img.thumbnail((160, 56))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/png;base64,{encoded}"
    except Exception:
        return ""


def report_print_html(
    df: pd.DataFrame,
    title: str,
    generated_on_label: str,
    *,
    context: Any = None,
) -> str:
    """Render a Corporate Navy trilingual HTML report document for ``QTextDocument`` printing (D64).

    Keeps the legacy 3-arg signature backward-compatible while honoring
    ``ReportExportContext`` (shop letterhead/logo, KPI band, translated headers,
    pure-Decimal cell formatting, and pinned/built-in totals).
    """
    from cbpos.core.reports.export_context import format_export_cell, resolve_column_specs
    from cbpos.infrastructure.pdf_chrome import PDFPalette

    active_df = context.df if context is not None else df
    active_title = context.title if context is not None else title
    render_hints = context.render_hints if context is not None else {}
    columns = context.columns if context is not None else resolve_column_specs(active_df, render_hints)
    gen_str = format_datetime(context.generated_at if context is not None else pd.Timestamp.now().to_pydatetime())

    logo_html = ""
    shop_html = ""
    filter_html = ""
    if context is not None:
        logo_uri = _inline_logo_data_uri(context.shop.logo_path)
        if logo_uri:
            logo_html = f'<td style="width:58px; vertical-align:top; padding-right:10px;"><img src="{logo_uri}" /></td>'
        sub_parts = [p for p in (context.shop.address, context.shop.phone) if p]
        tax_parts = []
        if context.shop.tin:
            tax_parts.append(f"TIN: {context.shop.tin}")
        if context.shop.vat_no:
            tax_parts.append(f"VAT Reg: {context.shop.vat_no}")
        shop_html = (
            f'<div style="font-size:13pt; font-weight:bold; color:{PDFPalette.SLATE_DARK};">{html.escape(context.shop.name)}</div>'
            + (
                f'<div style="font-size:8pt; color:{PDFPalette.MUTED};">{html.escape(" · ".join(sub_parts))}</div>'
                if sub_parts
                else ""
            )
            + (
                f'<div style="font-size:7.5pt; color:{PDFPalette.LIGHT_MUTED};">{html.escape(" · ".join(tax_parts))}</div>'
                if tax_parts
                else ""
            )
        )
        if context.filter_summary:
            filter_html = (
                f'<div style="font-size:8pt; color:{PDFPalette.MUTED};">{html.escape(context.filter_summary)}</div>'
            )

    badge_html = ""
    if context is not None and context.category_label:
        badge_html = (
            f'<div style="font-size:7.5pt; font-weight:bold; color:{PDFPalette.NAVY};">'
            f"{html.escape(context.category_label.upper())}</div>"
        )

    header_block = f"""
    <table width="100%" cellspacing="0" cellpadding="0" style="border-bottom:2px solid {PDFPalette.NAVY}; padding-bottom:8px; margin-bottom:10px;">
      <tr>
        {logo_html}
        <td style="vertical-align:top;">{shop_html or f'<div style="font-size:12pt; font-weight:bold; color:{PDFPalette.NAVY_DARK};">CB POS</div>'}</td>
        <td align="right" style="vertical-align:top;">
          {badge_html}
          <div style="font-size:14pt; font-weight:bold; color:{PDFPalette.NAVY_DARK};">{html.escape(active_title)}</div>
          {filter_html}
          <div style="font-size:8pt; color:{PDFPalette.LIGHT_MUTED};">{html.escape(generated_on_label)} {html.escape(gen_str)}</div>
        </td>
      </tr>
    </table>
    """

    kpi_html = ""
    if context is not None and context.summary_cards:
        cards = list(context.summary_cards)[:6]
        kpi_cells = "".join(
            f'<td style="background-color:{PDFPalette.KPI_BG}; border:1px solid {PDFPalette.BORDER}; padding:6px 8px;">'
            f'<div style="font-size:7pt; font-weight:bold; color:{PDFPalette.MUTED};">{html.escape(str(c.get("title") or "").upper())}</div>'
            f'<div style="font-size:11pt; font-weight:bold; color:{PDFPalette.SLATE_DARK};">{html.escape(str(c.get("value") or ""))}</div>'
            f"</td>"
            for c in cards
        )
        kpi_html = f'<table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:10px; border-collapse:collapse;"><tr>{kpi_cells}</tr></table>'

    th_cells = "".join(
        f'<th align="{spec.align}" style="background-color:{PDFPalette.NAVY}; color:{PDFPalette.WHITE}; '
        f'padding:6px 7px; font-weight:bold; font-size:8.5pt; border-bottom:2px solid {PDFPalette.NAVY_DARK};">'
        f"{html.escape(spec.header_label)}</th>"
        for spec in columns
    )

    total_col = render_hints.get("total_row_column")
    total_vals = set(render_hints.get("total_row_values") or [])
    body_rows_html: list[str] = []
    for r_idx, row_dict in enumerate(active_df.to_dict(orient="records")):
        is_builtin = bool(total_col and total_vals and row_dict.get(total_col) in total_vals)
        bg = PDFPalette.TOTALS_BG if is_builtin else (PDFPalette.ZEBRA if r_idx % 2 == 1 else PDFPalette.WHITE)
        weight = "font-weight:bold;" if is_builtin else ""
        bdr = (
            f"border-top:1.5px solid {PDFPalette.NAVY}; border-bottom:2px solid {PDFPalette.NAVY};"
            if is_builtin
            else f"border-bottom:1px solid {PDFPalette.ROW_RULE};"
        )
        tds = "".join(
            f'<td align="{spec.align}" style="padding:5px 7px; font-size:8.5pt; color:{PDFPalette.BODY_TEXT}; {weight} {bdr}">'
            f"{html.escape(format_export_cell(row_dict.get(spec.raw_name), spec.col_type))}</td>"
            for spec in columns
        )
        body_rows_html.append(f'<tr style="background-color:{bg};">{tds}</tr>')

    if context is not None and context.totals_df is not None and not context.totals_df.empty:
        tot_dict = context.totals_df.iloc[0].to_dict()
        tds = "".join(
            f'<td align="{spec.align}" style="padding:5px 7px; font-size:8.5pt; font-weight:bold; '
            f"color:{PDFPalette.SLATE_DARK}; background-color:{PDFPalette.TOTALS_BG}; "
            f'border-top:1.5px solid {PDFPalette.NAVY}; border-bottom:2px solid {PDFPalette.NAVY};">'
            f"{html.escape(format_export_cell(tot_dict.get(spec.raw_name), spec.col_type) if tot_dict.get(spec.raw_name) != '' else '')}</td>"
            for spec in columns
        )
        body_rows_html.append(f"<tr>{tds}</tr>")

    return f"""
<html>
<head>
  <style>
    body {{
      font-family: "Noto Sans", "Noto Sans Sinhala", "Noto Sans Tamil", sans-serif;
      color: {PDFPalette.BODY_TEXT};
      font-size: 9pt;
    }}
    table.data-table {{
      width: 100%;
      border-collapse: collapse;
    }}
    p.branding {{
      text-align: center;
      color: {PDFPalette.LIGHT_MUTED};
      font-size: 7.5pt;
      margin-top: 12px;
    }}
  </style>
</head>
<body>
  {header_block}
  {kpi_html}
  <table class="data-table" cellspacing="0" cellpadding="0">
    <thead><tr>{th_cells}</tr></thead>
    <tbody>{"".join(body_rows_html)}</tbody>
  </table>
  <p class="branding">{html.escape(PDFPalette.BRANDING)}</p>
</body>
</html>
"""


def _parse_bool(val: Any) -> bool:
    """Safely parse boolean configuration values."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    return bool(val)


class ReportPrintWorker(QThread):
    """Lays out a report and prints it in a background thread (#643, #731, D64).

    When ``report_print_main_thread_final`` is enabled, layout and document
    preparation still happen in the background thread, but the final
    ``print()`` invocation is dispatched to the main thread via a queued
    signal (#731 defensive fallback).
    """

    result = pyqtSignal()
    error = pyqtSignal(str)
    _request_main_thread_print = pyqtSignal(object)

    def __init__(
        self,
        printer: "QPrinter",
        df: pd.DataFrame,
        title: str,
        generated_on_label: str,
        main_thread_final: bool | None = None,
        *,
        context: Any = None,
    ) -> None:
        """Set up the print job for a printer already chosen in the print dialog."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.printer = printer
        self.df = df
        self.title = title
        self.generated_on_label = generated_on_label
        self.context = context
        if main_thread_final is None:
            from cbpos.core.services.config_service import ConfigService

            self.main_thread_final = _parse_bool(ConfigService.get("report_print_main_thread_final"))
        else:
            self.main_thread_final = _parse_bool(main_thread_final)

        self._request_main_thread_print.connect(self._do_main_thread_print)
        self._main_thread_done = threading.Event()
        self._main_thread_failed = False
        self._main_thread_err: str | None = None
        self._doc: QTextDocument | None = None

    def run(self) -> None:
        """Build the HTML, print it, and emit result -- or error if anything failed."""
        from PyQt6.QtPrintSupport import QPrinter

        try:
            if hasattr(self.printer, "isValid") and not self.printer.isValid():
                raise RuntimeError("printer is invalid or offline")

            document = QTextDocument()
            document.setHtml(report_print_html(self.df, self.title, self.generated_on_label, context=self.context))

            if self.main_thread_final:
                self._doc = document
                document.moveToThread(self.thread())
                self._main_thread_failed = False
                self._main_thread_err = None
                self._main_thread_done.clear()
                self._request_main_thread_print.emit(document)
                if not self._main_thread_done.wait(timeout=30):
                    raise RuntimeError("Timed out waiting for main-thread report printing")
                if self._main_thread_failed:
                    raise RuntimeError(self._main_thread_err or "Main thread report printing failed")
            else:
                document.print(self.printer)
                if hasattr(self.printer, "printerState") and self.printer.printerState() in (
                    QPrinter.PrinterState.Error,
                    QPrinter.PrinterState.Aborted,
                ):
                    raise RuntimeError(f"printer state {self.printer.printerState().name}")

            self.result.emit()
        except Exception as e:
            logger.error("Report print failed: %s", e)
            self.error.emit(str(e))

    def _do_main_thread_print(self, document: QTextDocument) -> None:
        from PyQt6.QtPrintSupport import QPrinter

        try:
            if hasattr(self.printer, "isValid") and not self.printer.isValid():
                raise RuntimeError("printer is invalid or offline")
            document.print(self.printer)
            if hasattr(self.printer, "printerState") and self.printer.printerState() in (
                QPrinter.PrinterState.Error,
                QPrinter.PrinterState.Aborted,
            ):
                raise RuntimeError(f"printer state {self.printer.printerState().name}")
        except Exception as e:
            self._main_thread_failed = True
            self._main_thread_err = str(e) or type(e).__name__
        finally:
            self._main_thread_done.set()


class ReportEmailWorker(QThread):
    """Exports a report to PDF/Excel and emails it in a background thread (#643, D64).

    ``result`` fires only once the mail server accepted the message.
    """

    result = pyqtSignal(str)  # recipient
    error = pyqtSignal(str, str)

    STAGE_EXPORT = "export"
    STAGE_NOT_CONFIGURED = "not_configured"
    STAGE_SEND = "send"

    def __init__(
        self,
        export_service: "ExportService",
        df: pd.DataFrame,
        report_name: str,
        to_email: str,
        subject: str,
        body: str,
        *,
        attachment_format: str = "pdf",
        context: Any = None,
        report_id: str = "",
    ) -> None:
        """Set up the email job: report attachments and message metadata."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.export_service = export_service
        self.df = df
        self.report_name = report_name
        self.to_email = to_email
        self.subject = subject
        self.body = body
        self.attachment_format = (attachment_format or "pdf").lower()
        self.context = context
        self.report_id = report_id

    def run(self) -> None:
        """Export PDF/Excel attachment(s) to a private temp dir, send, audit, and clean up."""
        from cbpos.core.services.email_service import EmailNotConfiguredError, deliver_email

        temp_dir = tempfile.mkdtemp(prefix="cbpos_report_")
        try:
            safe_name = _RE_SAFE_FILENAME.sub("_", self.report_name).strip("_") or "report"
            attachments: list[str] = []
            try:
                if self.attachment_format in ("pdf", "both"):
                    pdf_path = os.path.join(temp_dir, f"{safe_name}.pdf")
                    if self.context is not None:
                        self.export_service.export_to_pdf(self.df, pdf_path, self.report_name, context=self.context)
                    else:
                        self.export_service.export_to_pdf(self.df, pdf_path, self.report_name)
                    attachments.append(pdf_path)

                if self.attachment_format in ("excel", "both"):
                    xlsx_path = os.path.join(temp_dir, f"{safe_name}.xlsx")
                    if self.context is not None:
                        self.export_service.export_to_excel(self.df, xlsx_path, self.report_name, context=self.context)
                    else:
                        self.export_service.export_to_excel(self.df, xlsx_path, self.report_name)
                    attachments.append(xlsx_path)
            except Exception as e:
                logger.error("Report email: export failed: %s", e)
                self.error.emit(self.STAGE_EXPORT, str(e))
                return

            try:
                if len(attachments) == 1:
                    # Keep strict 4-arg positional contract for legacy mocks/tests
                    deliver_email(self.to_email, self.subject, self.body, attachments[0])
                else:
                    deliver_email(self.to_email, self.subject, self.body, None, attachment_paths=attachments)
            except EmailNotConfiguredError as e:
                self.error.emit(self.STAGE_NOT_CONFIGURED, str(e))
                return
            except Exception as e:
                logger.error("Report email: sending failed: %s", e)
                self.error.emit(self.STAGE_SEND, str(e))
                return

            self._log_audit()
            self.result.emit(self.to_email)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _log_audit(self) -> None:
        try:
            from cbpos.core.services.email_service import record_report_delivery

            record_report_delivery(self.report_id or self.report_name, self.attachment_format, self.to_email)
        except Exception:
            logger.exception("Could not record REPORT_EMAILED audit event")


class SyncTestWorker(QThread):
    """Tests connection to sync server in a background thread."""

    # success: bool, outcome: str, info: dict
    finished_result = pyqtSignal(bool, str, dict)

    def __init__(self, address: str, secret: str) -> None:
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.address = address
        self.secret = secret

    def run(self) -> None:
        """Test the heartbeat endpoint of the sync server and emit result signals."""
        import json
        import ssl
        import urllib.error
        import urllib.request
        from urllib.parse import urlsplit

        from cbpos.core.services.config_service import ConfigService
        from cbpos.infrastructure.sync_tls import (
            build_client_ssl_context,
            cert_fingerprint,
            fetch_server_certificate,
        )

        address = self.address
        if address.startswith("http://"):
            address = "https://" + address[len("http://") :]
        elif not address.startswith("https://"):
            address = f"https://{address}"

        parsed = urlsplit(address)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 5555

        pinned_pem = ConfigService.get("sync_pinned_cert_pem")
        if not pinned_pem:
            # Not paired yet: test connection by zero-token fetching server certificate
            try:
                pem = fetch_server_certificate(host, port, timeout=5.0)
                fp = cert_fingerprint(pem)
                self.finished_result.emit(
                    True, "unpaired", {"fingerprint": fp, "address": address, "host": host, "port": port}
                )
                return
            except Exception as e:
                logger.debug("Sync test pre-fetch failed: %s", e)
                self.finished_result.emit(False, "failed", {"error": str(e), "address": address})
                return

        url = f"{address}/sync/heartbeat"
        try:
            client_ctx = build_client_ssl_context(pinned_pem)
            req = urllib.request.Request(url, method="GET", headers={"X-Sync-Token": self.secret})
            with urllib.request.urlopen(req, timeout=5, context=client_ctx) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            if data.get("status") == "ok":
                version = data.get("protocol_version", "?")
                terminals = data.get("terminals_connected", 0)
                self.finished_result.emit(True, "ok", {"version": version, "terminals": terminals})
            else:
                self.finished_result.emit(False, "unexpected", {})
        except urllib.error.HTTPError as e:
            if e.code == 401:
                self.finished_result.emit(False, "unauthorized", {})
            else:
                self.finished_result.emit(False, "failed", {"error": str(e), "address": address})
        except (urllib.error.URLError, ssl.SSLCertVerificationError) as e:
            err_str = str(e)
            if hasattr(e, "reason"):
                err_str += f" {e.reason}"
            if "CERTIFICATE_VERIFY_FAILED" in err_str or "certificate verify failed" in err_str.lower():
                self.finished_result.emit(
                    False, "cert_mismatch", {"error": err_str, "address": address, "host": host, "port": port}
                )
            else:
                self.finished_result.emit(False, "failed", {"error": str(e), "address": address})
        except Exception as e:
            err_str = str(e)
            if "CERTIFICATE_VERIFY_FAILED" in err_str or "certificate verify failed" in err_str.lower():
                self.finished_result.emit(
                    False, "cert_mismatch", {"error": err_str, "address": address, "host": host, "port": port}
                )
            else:
                logger.exception("Sync test error: %s", e)
                self.finished_result.emit(False, "error", {"error": str(e)})


class ReloadCatalogWorker(QThread):
    """Performs a full catalog pull/replacement from the Main PC in a background thread."""

    finished_result = pyqtSignal(bool, str)

    def __init__(self, terminal_id: str, server_address: str, shared_secret: str) -> None:
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.terminal_id = terminal_id
        self.server_address = server_address
        self.shared_secret = shared_secret

    def run(self) -> None:
        """Run full catalog reload in background."""
        from cbpos.infrastructure.sync_client import SyncClient

        try:
            client = SyncClient(
                terminal_id=self.terminal_id,
                server_address=self.server_address,
                shared_secret=self.shared_secret,
            )
            client.reload_ssl_context()
            res = client._pull_catalog(full_sync=True)
            if res >= 0:
                self.finished_result.emit(True, "")
            else:
                self.finished_result.emit(False, client.error_code or "catalog_apply_failed")
        except Exception as e:
            logger.error("ReloadCatalogWorker failed: %s", e)
            self.finished_result.emit(False, str(e))


class PinCheckWorker(QThread):
    """Background worker thread for asynchronous bcrypt PIN verification (#917).

    Executes CPU-intensive bcrypt hashing off the Qt UI thread for:
    - mode="login": calls AuthService.login(pin)
    - mode="authenticate": calls AuthService.authenticate_pin(pin)
    - mode="check_own": calls AuthService.check_own_pin(user_id, pin)

    Emits `result` with the outcome (User | None, or bool).
    """

    result = pyqtSignal(object)

    def __init__(
        self,
        mode: str,
        pin: str,
        user_id: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.mode = mode
        self.pin = pin
        self.user_id = user_id
        self.output: Any = None

    def run(self) -> None:
        """Run the PIN verification off the UI thread."""
        from cbpos.core.services.auth_service import AuthService

        try:
            if self.mode == "login":
                self.output = AuthService.login(self.pin)
            elif self.mode == "authenticate":
                self.output = AuthService.authenticate_pin(self.pin)
            elif self.mode == "check_own":
                if self.user_id is None:
                    raise ValueError("user_id required for check_own mode")
                self.output = AuthService.check_own_pin(self.user_id, self.pin)
            else:
                raise ValueError(f"Unknown PIN check mode: {self.mode}")
        except Exception as e:
            logger.exception("PinCheckWorker failed in mode %s: %s", self.mode, e)
            self.output = False if self.mode == "check_own" else None
        self.result.emit(self.output)


class AdminPinVerifyWorker(QThread):
    """Verify an admin PIN via ``AuthService.verify_admin_pin`` off the Qt UI thread (#1153)."""

    finished_result = pyqtSignal(object, str)  # user (User | None), error_message

    def __init__(self, pin: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.pin = pin

    def run(self) -> None:
        """Execute ``AuthService.verify_admin_pin`` off the Qt UI thread."""
        from cbpos.core.services.auth_service import AuthService

        try:
            user = AuthService.verify_admin_pin(self.pin)
            self.finished_result.emit(user, "")
        except Exception as e:
            safe_error = _sanitize_network_error(e, self.pin)
            logger.error("AdminPinVerifyWorker failed: %s", safe_error)
            self.finished_result.emit(None, safe_error)


class TaxInvoiceArtifactWorker(QThread):
    """Generates and finalizes a VAT Tax Invoice PDF artifact in a background thread."""

    result = pyqtSignal(object)  # TaxInvoiceArtifactResult
    error = pyqtSignal(str)

    def __init__(
        self,
        invoice_id: int,
        destination_path: str,
        user_id: int,
        channel: str = "pdf",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.invoice_id = invoice_id
        self.destination_path = destination_path
        self.user_id = user_id
        self.channel = channel

    def run(self) -> None:
        """Execute artifact issuance off the Qt UI thread."""
        try:
            from cbpos.core.services.tax_invoice_service import TaxInvoiceService

            artifact = TaxInvoiceService.issue_artifact(
                invoice_id=self.invoice_id,
                destination_path=self.destination_path,
                user_id=self.user_id,
                channel=self.channel,
            )
            self.result.emit(artifact)
        except Exception as e:
            logger.exception("Tax invoice artifact generation failed: %s", e)
            self.error.emit(str(e))


class WarrantyCardPdfWorker(QThread):
    """Generates a standalone warranty certificate PDF in a background thread (#824)."""

    result = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(
        self,
        warranties: list[Any],
        destination_path: str,
        lang: str = "en",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.warranties = list(warranties)
        self.destination_path = destination_path
        self.lang = lang

    def run(self) -> None:
        """Generate the warranty certificate PDF and emit its output path."""
        try:
            from cbpos.core.services.warranty_card_builder import WarrantyCardBuilder

            out = WarrantyCardBuilder.build_pdf(self.warranties, self.destination_path, lang=self.lang)
            self.result.emit(out)
        except Exception as e:
            logger.exception("Warranty card PDF generation failed: %s", e)
            self.error.emit(str(e))


class WarrantyReprintWorker(QThread):
    """Loads warranties and builds thermal print commands in a background thread (#824)."""

    result = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(
        self,
        sale_id: int,
        user_id: int,
        approver_id: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.sale_id = sale_id
        self.user_id = user_id
        self.approver_id = approver_id

    def run(self) -> None:
        """Generate reprint ESC/POS commands and emit them."""
        try:
            from cbpos.core.services.receipt_reprint_service import ReceiptReprintService

            commands = ReceiptReprintService.reprint_warranty_cards(
                self.sale_id,
                user_id=self.user_id,
                approver_id=self.approver_id,
            )
            self.result.emit(commands)
        except Exception as e:
            logger.exception("Warranty reprint failed: %s", e)
            self.error.emit(str(e))


class WarrantyExportPdfWorker(QThread):
    """Loads sale warranties from DB and exports PDF in a background thread (#824)."""

    result = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(
        self,
        sale_id: int,
        destination_path: str,
        user_id: int,
        lang: str = "en",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.sale_id = sale_id
        self.destination_path = destination_path
        self.user_id = user_id
        self.lang = lang

    def run(self) -> None:
        """Fetch sale warranties, generate the PDF, log audit entry, and emit path."""
        try:
            from cbpos.core.services.warranty_service import WarrantyService

            out = WarrantyService.export_warranty_pdf(
                self.sale_id,
                self.destination_path,
                self.user_id,
                lang=self.lang,
            )
            self.result.emit(out)
        except Exception as e:
            logger.exception("Warranty export PDF failed: %s", e)
            self.error.emit(str(e))


# Alias PrintWorker as ReceiptWorker for backwards/audit naming compatibility


class CartAutosaveWorker(QThread):
    """Background worker to persist cart snapshot without blocking the Qt UI thread (#932)."""

    finished_result = pyqtSignal(bool, str, int)  # success, terminal_id, generation

    def __init__(
        self,
        snapshot: dict,
        terminal_id: str,
        generation: int,
        parent: QObject | None = None,
        *,
        preserve_existing_id: int | None = None,
        preserve_existing_revision: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.snapshot = snapshot
        self.terminal_id = terminal_id
        self.generation = generation
        self.preserve_existing_id = preserve_existing_id
        self.preserve_existing_revision = preserve_existing_revision

    def run(self) -> None:
        """Persist open cart snapshot in background and emit outcome signal."""
        from cbpos.core.services.cart_autosave_service import CartAutosaveService

        ok = CartAutosaveService.save(
            self.snapshot,
            self.terminal_id,
            self.generation,
            preserve_existing_id=self.preserve_existing_id,
            preserve_existing_revision=self.preserve_existing_revision,
        )
        self.finished_result.emit(ok, self.terminal_id, self.generation)


@dataclasses.dataclass(frozen=True)
class NetworkSchemaInspectionResult:
    """Detached outcome of inspecting target PostgreSQL schema state (#1057)."""

    status: str  # "empty" | "ok" | "behind" | "newer" | "error"
    error_message: str = ""


def _sanitize_network_error(message: object, *secrets: str) -> str:
    """Return a credential-safe error string with URI passwords and secrets redacted."""
    from urllib.parse import quote, quote_plus

    text = str(message)
    for secret in secrets:
        if not secret or len(secret) < 3:
            continue
        for needle in {secret, quote(secret, safe=""), quote_plus(secret)}:
            if needle:
                text = text.replace(needle, "***")
    return re.sub(r"://([^:/\s]+):([^@/\s]+)@", r"://\1:***@", text)


def _inspect_pg_schema(pg_url: str, *secrets: str) -> NetworkSchemaInspectionResult:
    """Inspect target PostgreSQL schema state via SchemaMigrationService."""
    from cbpos.core.services.schema_migration_service import SchemaMigrationService

    try:
        state = SchemaMigrationService.inspect_schema_state(pg_url)
        return NetworkSchemaInspectionResult(status=state)
    except Exception as e:
        return NetworkSchemaInspectionResult(
            status="error",
            error_message=_sanitize_network_error(e, *secrets),
        )


def _build_pg_url(cfg: dict[str, Any], sslmode: str = "") -> str:
    """Render an unmasked SQLAlchemy PostgreSQL connection URI from config fields."""
    from sqlalchemy.engine import URL

    query = {"sslmode": sslmode} if sslmode and sslmode != "disable" else {}
    url_obj = URL.create(
        drivername="postgresql+psycopg2",
        username=cfg["user"],
        password=cfg["password"],
        host=cfg["host"],
        port=cfg["port"],
        database=cfg["dbname"],
        query=query,
    )
    return url_obj.render_as_string(hide_password=False)


class NetworkConnectionTestWorker(QThread):
    """Tests PostgreSQL connectivity and inspects schema state off the UI thread (#1057)."""

    finished_result = pyqtSignal(bool, str, str, object)

    def __init__(self, cfg: dict[str, Any], sslmode: str = "", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.cfg = dict(cfg)
        self.sslmode = sslmode

    def run(self) -> None:
        """Run connection test and follow-up schema inspection off the UI thread."""
        from cbpos.core.services.schema_migration_service import SchemaMigrationService

        secret = str(self.cfg.get("password", ""))
        try:
            success, message = SchemaMigrationService.test_network_connection(
                host=self.cfg["host"],
                port=self.cfg["port"],
                dbname=self.cfg["dbname"],
                user=self.cfg["user"],
                password=secret,
            )
            safe_message = _sanitize_network_error(message, secret)
            if not success:
                self.finished_result.emit(False, safe_message, "", None)
                return

            pg_url = _build_pg_url(self.cfg, self.sslmode)
            inspection = _inspect_pg_schema(pg_url, secret)
            self.finished_result.emit(True, safe_message, pg_url, inspection)
        except Exception as e:
            safe_error = _sanitize_network_error(e, secret)
            logger.error("NetworkConnectionTestWorker failed: %s", safe_error)
            self.finished_result.emit(False, safe_error, "", None)


class NetworkInitEmptyWorker(QThread):
    """Authenticates admin PIN, initializes empty schema, and re-inspects off UI thread (#1057)."""

    finished_result = pyqtSignal(str, str, object)

    def __init__(
        self,
        pg_url: str,
        pin: str,
        hostname: str,
        secret: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.pg_url = pg_url
        self.pin = pin
        self.hostname = hostname
        self.secret = secret

    def run(self) -> None:
        """Verify admin PIN and initialize empty PostgreSQL database off the UI thread."""
        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.schema_migration_service import SchemaMigrationService

        try:
            user = AuthService.verify_admin_pin(self.pin)
            if not user:
                self.finished_result.emit("auth_failed", "", None)
                return

            SchemaMigrationService.initialize_empty_network_database(self.pg_url, self.hostname)
            inspection = _inspect_pg_schema(self.pg_url, self.secret, self.pin)
            self.finished_result.emit("ok", "", inspection)
        except Exception as e:
            safe_error = _sanitize_network_error(e, self.secret, self.pin)
            logger.error("NetworkInitEmptyWorker failed: %s", safe_error)
            self.finished_result.emit("error", safe_error, None)


class NetworkUpgradeSchemaWorker(QThread):
    """Authenticates admin PIN, upgrades PostgreSQL schema under lock, and re-inspects (#1057)."""

    finished_result = pyqtSignal(str, str, object)

    def __init__(
        self,
        pg_url: str,
        pin: str,
        hostname: str,
        secret: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.pg_url = pg_url
        self.pin = pin
        self.hostname = hostname
        self.secret = secret

    def run(self) -> None:
        """Verify admin PIN and run locked schema upgrade off the UI thread."""
        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.schema_migration_service import SchemaMigrationService

        try:
            user = AuthService.verify_admin_pin(self.pin)
            if not user:
                self.finished_result.emit("auth_failed", "", None)
                return

            SchemaMigrationService.upgrade_and_set_owner_host(
                self.pg_url,
                self.hostname,
                user_id=user.id,
            )
            inspection = _inspect_pg_schema(self.pg_url, self.secret, self.pin)
            self.finished_result.emit("ok", "", inspection)
        except Exception as e:
            safe_error = _sanitize_network_error(e, self.secret, self.pin)
            logger.error("NetworkUpgradeSchemaWorker failed: %s", safe_error)
            self.finished_result.emit("error", safe_error, None)


class NetworkMigrationWorker(QThread):
    """Runs SQLite -> PostgreSQL data migration and optional schema re-inspection (#1057)."""

    finished_result = pyqtSignal(str, str, object)

    def __init__(
        self,
        sqlite_url: str,
        postgres_url: str,
        secret: str = "",
        inspect_pg_url: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.sqlite_url = sqlite_url
        self.postgres_url = postgres_url
        self.secret = secret
        self.inspect_pg_url = inspect_pg_url

    def run(self) -> None:
        """Execute SQLite-to-PostgreSQL data migration off the UI thread."""
        from cbpos.core.services.migration_service import MigrationService

        try:
            success, message = MigrationService.migrate_sqlite_to_postgres(
                self.sqlite_url,
                self.postgres_url,
            )
            safe_message = _sanitize_network_error(message, self.secret)
            if success:
                inspection = _inspect_pg_schema(self.inspect_pg_url, self.secret) if self.inspect_pg_url else None
                self.finished_result.emit("ok", safe_message, inspection)
            else:
                self.finished_result.emit("failed", safe_message, None)
        except Exception as e:
            safe_error = _sanitize_network_error(e, self.secret)
            logger.error("NetworkMigrationWorker failed: %s", safe_error)
            self.finished_result.emit("error", safe_error, None)


@dataclasses.dataclass(frozen=True)
class SaleCheckoutResult:
    """Detached outcome emitted by ``SaleCheckoutWorker`` (#1058)."""

    outcome: str  # "ok" | "empty" | "expired_batch" | "credit_limit_exceeded" | "insufficient_stock" | "value_error" | "operational_error" | "error"
    sale: Any = None
    error: BaseException | None = None
    proforma_converted: bool = False
    tax_invoice_serial: str | None = None


class SaleCheckoutWorker(QThread):
    """Persists a completed POS sale from an immutable cart snapshot off the UI thread (#1058)."""

    finished_result = pyqtSignal(object)  # SaleCheckoutResult

    def __init__(
        self,
        cart_snapshot: Any,
        payments: list[dict[str, Any]],
        customer_id: int | None,
        loyalty_points_redeemed: int = 0,
        tax_invoice_details: dict[str, Any] | None = None,
        proforma_id: int | None = None,
        credit_limit_override_by: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.cart_snapshot = cart_snapshot
        self.payments = [dict(p) for p in payments]
        self.customer_id = customer_id
        self.loyalty_points_redeemed = int(loyalty_points_redeemed or 0)
        self.tax_invoice_details = dict(tax_invoice_details) if isinstance(tax_invoice_details, dict) else None
        self.proforma_id = proforma_id
        self.credit_limit_override_by = credit_limit_override_by

    def run(self) -> None:
        """Execute ``TransactionService.process_sale`` atomically off the UI thread."""
        from sqlalchemy.exc import OperationalError

        from cbpos.core.services.batch_service import ExpiredBatchError, InsufficientStockError
        from cbpos.core.services.transaction_service import CreditLimitExceededError, TransactionService

        try:
            kwargs: dict[str, Any] = {}
            if self.loyalty_points_redeemed:
                kwargs["loyalty_points_redeemed"] = self.loyalty_points_redeemed
            if self.tax_invoice_details is not None:
                kwargs["tax_invoice_details"] = self.tax_invoice_details
            if self.proforma_id is not None:
                kwargs["proforma_id"] = self.proforma_id
            if self.credit_limit_override_by is not None:
                kwargs["credit_limit_override_by"] = self.credit_limit_override_by

            sale = TransactionService.process_sale(
                self.cart_snapshot,
                self.payments,
                self.customer_id,
                **kwargs,
            )
            if not sale:
                self.finished_result.emit(SaleCheckoutResult(outcome="empty"))
                return

            # Read metadata populated inside _execute_sale's transaction (#1100 P0 #8)
            proforma_converted = bool(self.proforma_id and getattr(sale, "_proforma_converted", False) is True)
            raw_serial = getattr(sale, "_tax_invoice_serial", None) if self.tax_invoice_details else None
            tax_invoice_serial = raw_serial if isinstance(raw_serial, str) and raw_serial else None

            self.finished_result.emit(
                SaleCheckoutResult(
                    outcome="ok",
                    sale=sale,
                    proforma_converted=proforma_converted,
                    tax_invoice_serial=tax_invoice_serial,
                )
            )
        except ExpiredBatchError as e:
            logger.warning("Checkout blocked by expired batch: %s", e)
            self.finished_result.emit(SaleCheckoutResult(outcome="expired_batch", error=e))
        except CreditLimitExceededError as e:
            logger.warning("Checkout blocked by credit limit: %s", e)
            self.finished_result.emit(SaleCheckoutResult(outcome="credit_limit_exceeded", error=e))
        except InsufficientStockError as e:
            logger.warning("Checkout blocked by insufficient stock: %s", e)
            self.finished_result.emit(SaleCheckoutResult(outcome="insufficient_stock", error=e))
        except ValueError as e:
            logger.warning("Payment validation failed: %s", e)
            self.finished_result.emit(SaleCheckoutResult(outcome="value_error", error=e))
        except OperationalError as e:
            logger.exception("Database operational error during sale: %s", e)
            self.finished_result.emit(SaleCheckoutResult(outcome="operational_error", error=e))
        except Exception as e:
            logger.exception("Transaction processing failed: %s", e)
            self.finished_result.emit(SaleCheckoutResult(outcome="error", error=e))


class PurchaseSuppliersLoadWorker(QThread):
    """Load active suppliers for Purchasing tabs off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch active suppliers off the UI thread."""
        from cbpos.core.services.supplier_service import SupplierService

        try:
            suppliers = SupplierService.get_all_suppliers()
            self.finished_result.emit(self.generation, suppliers, "")
        except Exception as e:
            logger.exception("PurchaseSuppliersLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseProductsLoadWorker(QThread):
    """Load active products for GRN completer off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch active products off the UI thread."""
        from cbpos.core.services.product_service import ProductService

        try:
            products = ProductService().get_all_products()
            self.finished_result.emit(self.generation, products, "")
        except Exception as e:
            logger.exception("PurchaseProductsLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseOpenOrdersLoadWorker(QThread):
    """Load open Purchase Orders for the GRN combo off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch open purchase orders off the UI thread."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        try:
            orders = PurchaseOrderService.get_open_orders()
            self.finished_result.emit(self.generation, orders, "")
        except Exception as e:
            logger.exception("PurchaseOpenOrdersLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseHistoryLoadWorker(QThread):
    """Load filtered GRN purchase history off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(
        self,
        generation: int,
        *,
        status: Any = None,
        supplier_id: int | None = None,
        date_from: Any = None,
        date_to: Any = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.status = status
        self.supplier_id = supplier_id
        self.date_from = date_from
        self.date_to = date_to

    def run(self) -> None:
        """Fetch purchase history off the UI thread."""
        from cbpos.core.services.purchase_service import PurchaseService

        try:
            purchases = PurchaseService.get_all_purchases(
                status=self.status,
                supplier_id=self.supplier_id,
                date_from=self.date_from,
                date_to=self.date_to,
            )
            self.finished_result.emit(self.generation, purchases, "")
        except Exception as e:
            logger.exception("PurchaseHistoryLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseGrnDiscrepancyWorker(QThread):
    """Check GRN-vs-PO receipt discrepancies off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(
        self,
        generation: int,
        order_id: int,
        items_data: list[dict[str, Any]],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.order_id = order_id
        self.items_data = [dict(item) for item in items_data]

    def run(self) -> None:
        """Run discrepancy comparison off the UI thread."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        try:
            discrepancies = PurchaseOrderService.check_receipt_discrepancies(
                self.order_id,
                self.items_data,
            )
            self.finished_result.emit(self.generation, discrepancies, "")
        except Exception as e:
            logger.exception("PurchaseGrnDiscrepancyWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseDuplicateInvoiceCheckWorker(QThread):
    """Look up completed receipts for ``(supplier_id, invoice_key)`` off the Qt UI thread (#1108)."""

    finished_result = pyqtSignal(int, int, str, object, str)

    def __init__(
        self,
        generation: int,
        supplier_id: int,
        reference: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.supplier_id = supplier_id
        self.reference = reference

    def run(self) -> None:
        """Query matching completed receipts off the UI thread."""
        from cbpos.core.services.purchase_service import PurchaseService, invoice_key

        key = invoice_key(self.reference)
        try:
            matches = PurchaseService.find_duplicate_invoices(self.supplier_id, self.reference)
            payload = [m.to_dict() for m in matches]
            self.finished_result.emit(self.generation, self.supplier_id, key, payload, "")
        except Exception as e:
            logger.exception("PurchaseDuplicateInvoiceCheckWorker failed: %s", e)
            self.finished_result.emit(self.generation, self.supplier_id, key, [], str(e))


class PurchaseGrnCommitWorker(QThread):
    """Execute ``PurchaseService.receive_goods`` from an immutable ``GrnRequest`` (#1059, #1108)."""

    finished_result = pyqtSignal(bool, object, str)
    conflict_detected = pyqtSignal(object)
    retryable_error = pyqtSignal(str, str)

    def __init__(self, request: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.request = request

    def run(self) -> None:
        """Commit GRN stock receipt, AVCO, and payable in background transaction."""
        from cbpos.core.services.purchase_service import DuplicateSupplierInvoice, PurchaseService

        try:
            purchase = PurchaseService.receive_goods(self.request)
            self.finished_result.emit(True, purchase, "")
        except DuplicateSupplierInvoice as dup:
            logger.info("PurchaseGrnCommitWorker duplicate conflict: %s", dup)
            self.conflict_detected.emit(dup.to_payload())
        except Exception as e:
            if getattr(e, "retryable", False):
                sub_id = getattr(e, "submission_id", None) or getattr(self.request, "submission_id", None) or ""
                logger.warning("PurchaseGrnCommitWorker retryable lock error (submission_id=%s): %s", sub_id, e)
                self.retryable_error.emit(str(sub_id), str(e))
                return
            logger.exception("PurchaseGrnCommitWorker failed: %s", e)
            self.finished_result.emit(False, None, str(e))


class PayableDetailLoadWorker(QThread):
    """Load supplier header summary and ledger entries off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(
        self,
        generation: int,
        supplier_id: int,
        date_from: Any = None,
        date_to: Any = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.supplier_id = supplier_id
        self.date_from = date_from
        self.date_to = date_to

    def run(self) -> None:
        """Fetch supplier details, payable summary, and ledger off the UI thread."""
        from cbpos.core.services.supplier_payable_service import SupplierPayableService
        from cbpos.core.services.supplier_service import SupplierService

        try:
            supplier = SupplierService.get_supplier_by_id(self.supplier_id)
            if supplier is None:
                self.finished_result.emit(self.generation, None, "")
                return
            summary = SupplierPayableService.get_supplier_summary(self.supplier_id)
            entries = SupplierPayableService.get_ledger(
                self.supplier_id,
                date_from=self.date_from,
                date_to=self.date_to,
            )
            self.finished_result.emit(
                self.generation,
                {"supplier": supplier, "summary": summary, "entries": entries},
                "",
            )
        except Exception as e:
            logger.exception("PayableDetailLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PayableAdjustmentWorker(QThread):
    """Record a supplier payable balance adjustment off the Qt UI thread (#1059)."""

    finished_result = pyqtSignal(str, str)

    def __init__(
        self,
        supplier_id: int,
        amount: Any,
        note: str,
        user_id: int,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.supplier_id = supplier_id
        self.amount = amount
        self.note = note
        self.user_id = user_id

    def run(self) -> None:
        """Persist supplier payable adjustment off the UI thread."""
        from cbpos.core.services.supplier_payable_service import SupplierPayableService

        try:
            SupplierPayableService.record_adjustment(
                supplier_id=self.supplier_id,
                amount=self.amount,
                note=self.note,
                user_id=self.user_id,
            )
            self.finished_result.emit("ok", "")
        except ValueError as e:
            logger.warning("Failed to record supplier balance adjustment: %s", e)
            self.finished_result.emit("value_error", str(e))
        except Exception as e:
            logger.exception("PayableAdjustmentWorker failed: %s", e)
            self.finished_result.emit("error", str(e))


class SupplierPaymentWorker(QThread):
    """Record a supplier payable payment off the Qt UI thread (#969)."""

    finished_result = pyqtSignal(str, object, str)

    def __init__(
        self,
        supplier_id: int,
        amount: Any,
        payment_method: str,
        user_id: int,
        *,
        reference: str | None = None,
        note: str | None = None,
        payment_date: Any = None,
        approved_by: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.supplier_id = supplier_id
        self.amount = amount
        self.payment_method = payment_method
        self.user_id = user_id
        self.reference = reference
        self.note = note
        self.payment_date = payment_date
        self.approved_by = approved_by

    def run(self) -> None:
        """Persist supplier payment off the UI thread."""
        from cbpos.core.services.supplier_payable_service import SupplierPayableService

        try:
            payment = SupplierPayableService.record_payment(
                supplier_id=self.supplier_id,
                amount=self.amount,
                payment_method=self.payment_method,
                user_id=self.user_id,
                reference=self.reference,
                note=self.note,
                payment_date=self.payment_date,
                approved_by=self.approved_by,
            )
            self.finished_result.emit("ok", payment, "")
        except PermissionError as e:
            logger.warning("Supplier payment permission denied: %s", e)
            self.finished_result.emit("permission_error", None, str(e))
        except ValueError as e:
            logger.warning("Supplier payment validation error: %s", e)
            self.finished_result.emit("value_error", None, str(e))
        except Exception as e:
            logger.exception("SupplierPaymentWorker failed: %s", e)
            self.finished_result.emit("error", None, str(e))


class PurchaseOrdersLoadWorker(QThread):
    """Load filtered Purchase Orders off the Qt UI thread (#967)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(
        self,
        generation: int,
        *,
        status: str | None = None,
        supplier_id: int | None = None,
        search: str | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.status = status
        self.supplier_id = supplier_id
        self.search = search

    def run(self) -> None:
        """Fetch Purchase Orders from PurchaseOrderService off the UI thread."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        try:
            orders = PurchaseOrderService.list_orders(
                status=self.status,
                supplier_id=self.supplier_id,
                search=self.search,
            )
            self.finished_result.emit(self.generation, orders, "")
        except Exception as e:
            logger.exception("PurchaseOrdersLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseOrderSaveWorker(QThread):
    """Create or update a Purchase Order off the Qt UI thread (#967)."""

    finished_result = pyqtSignal(bool, object, str)

    def __init__(
        self,
        *,
        order_id: int | None,
        supplier_id: int,
        items: list[dict[str, Any]],
        notes: str | None,
        mark_ordered: bool,
        user_id: int,
        approved_by: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.order_id = order_id
        self.supplier_id = supplier_id
        self.items = items
        self.notes = notes
        self.mark_ordered = mark_ordered
        self.user_id = user_id
        self.approved_by = approved_by

    def run(self) -> None:
        """Persist a new or edited draft PO (and optionally mark ordered)."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        try:
            if self.order_id is None:
                status = PurchaseOrderService.STATUS_ORDERED if self.mark_ordered else PurchaseOrderService.STATUS_DRAFT
                order = PurchaseOrderService.create_purchase_order(
                    self.supplier_id,
                    self.user_id,
                    self.items,
                    notes=self.notes,
                    status=status,
                    approved_by=self.approved_by,
                )
            else:
                order = PurchaseOrderService.update_draft(
                    self.order_id,
                    supplier_id=self.supplier_id,
                    items=self.items,
                    notes=self.notes,
                    user_id=self.user_id,
                    approved_by=self.approved_by,
                )
                if self.mark_ordered:
                    order = PurchaseOrderService.mark_ordered(
                        self.order_id,
                        user_id=self.user_id,
                        approved_by=self.approved_by,
                    )
            self.finished_result.emit(True, order, "")
        except Exception as e:
            logger.exception("PurchaseOrderSaveWorker failed: %s", e)
            self.finished_result.emit(False, None, str(e))


class PurchaseOrderStatusWorker(QThread):
    """Transition a Purchase Order status (mark ordered / cancel) off UI thread (#967)."""

    finished_result = pyqtSignal(bool, object, str)

    def __init__(
        self,
        *,
        order_id: int,
        action: str,
        user_id: int,
        approved_by: int | None = None,
        reason: str = "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.order_id = order_id
        self.action = action
        self.user_id = user_id
        self.approved_by = approved_by
        self.reason = reason

    def run(self) -> None:
        """Apply status transition atomically via PurchaseOrderService."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        try:
            if self.action == "mark_ordered":
                order = PurchaseOrderService.mark_ordered(
                    self.order_id,
                    user_id=self.user_id,
                    approved_by=self.approved_by,
                )
            elif self.action == "cancel":
                order = PurchaseOrderService.cancel(
                    self.order_id,
                    reason=self.reason,
                    user_id=self.user_id,
                    approved_by=self.approved_by,
                )
            else:
                raise ValueError(f"Unsupported purchase order action: {self.action!r}")
            self.finished_result.emit(True, order, "")
        except Exception as e:
            logger.exception("PurchaseOrderStatusWorker failed: %s", e)
            self.finished_result.emit(False, None, str(e))


class PurchaseOrderDetailLoadWorker(QThread):
    """Load a single Purchase Order with lines and supplier off UI thread (#967)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, order_id: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.order_id = order_id

    def run(self) -> None:
        """Fetch a single Purchase Order."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        try:
            order = PurchaseOrderService.get_order(self.order_id)
            self.finished_result.emit(self.generation, order, "")
        except Exception as e:
            logger.exception("PurchaseOrderDetailLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class PurchaseOrderPdfWorker(QThread):
    """Export a Purchase Order A4 PDF off the Qt UI thread (#967)."""

    finished_result = pyqtSignal(bool, str, str)

    def __init__(
        self,
        order_id: int,
        output_path: str,
        *,
        language: str | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.order_id = order_id
        self.output_path = output_path
        self.language = language

    def run(self) -> None:
        """Generate Purchase Order PDF via purchase_order_pdf_builder."""
        from cbpos.core.services.purchase_order_pdf_builder import build_purchase_order_pdf

        try:
            dest = build_purchase_order_pdf(self.order_id, self.output_path, language=self.language)
            self.finished_result.emit(True, str(dest), "")
        except Exception as e:
            logger.exception("PurchaseOrderPdfWorker failed: %s", e)
            self.finished_result.emit(False, "", str(e))


class ReorderLoadWorker(QThread):
    """Load low-stock reorder rows with resolved suppliers off the Qt UI thread (#971)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch reorder rows from StockService."""
        from cbpos.core.services.stock_service import StockService

        try:
            rows = StockService.get_reorder_rows()
            self.finished_result.emit(self.generation, rows, "")
        except Exception as e:
            logger.exception("ReorderLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class ReorderPoFormDataWorker(QThread):
    """Load suppliers and products needed by PurchaseOrderDialog off UI thread (#971)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch active suppliers and non-service products."""
        from cbpos.core.services.inventory_service import InventoryService
        from cbpos.core.services.supplier_service import SupplierService

        try:
            suppliers = SupplierService.get_all_suppliers()
            products, _total = InventoryService().list_products(page=0, page_size=5000)
            stock_products = [p for p in products if not getattr(p, "is_service", False)]
            self.finished_result.emit(
                self.generation,
                {"suppliers": suppliers, "products": stock_products},
                "",
            )
        except Exception as e:
            logger.exception("ReorderPoFormDataWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, str(e))


class ReorderBatchPoWorker(QThread):
    """Create one Purchase Order per supplier from Reorder selection off UI thread (#971)."""

    finished_result = pyqtSignal(object, object)

    def __init__(
        self,
        *,
        supplier_groups: list[dict[str, Any]],
        user_id: int,
        approved_by: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.supplier_groups = supplier_groups
        self.user_id = user_id
        self.approved_by = approved_by

    def run(self) -> None:
        """Persist one PO per supplier, capturing any per-supplier failure truthfully."""
        from cbpos.core.services.purchase_order_service import PurchaseOrderService

        created: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        for group in self.supplier_groups:
            supplier_id = group["supplier_id"]
            supplier_name = group.get("supplier_name") or str(supplier_id)
            items = group.get("items") or []
            try:
                po_items = [
                    {
                        "product_id": item["product_id"],
                        "qty_ordered": item["order_qty"] if item["order_qty"] > 0 else Decimal("1.000"),
                    }
                    for item in items
                ]
                order = PurchaseOrderService.create_purchase_order(
                    supplier_id=supplier_id,
                    user_id=self.user_id,
                    items=po_items,
                    approved_by=self.approved_by,
                )
                created.append(
                    {
                        "supplier_id": supplier_id,
                        "supplier_name": supplier_name,
                        "items": items,
                        "order": order,
                    }
                )
            except Exception as e:
                logger.exception("ReorderBatchPoWorker failed for supplier %s: %s", supplier_id, e)
                failed.append(
                    {
                        "supplier_id": supplier_id,
                        "supplier_name": supplier_name,
                        "error": str(e),
                    }
                )

        self.finished_result.emit(created, failed)


class StockAdjustmentsLoadWorker(QThread):
    """Load stock adjustment history rows off the Qt UI thread (#971)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(
        self,
        generation: int,
        *,
        search: str = "",
        reason: str | None = None,
        limit: int = 200,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.search = search
        self.reason = reason
        self.limit = limit

    def run(self) -> None:
        """Fetch recent InventoryLog adjustments."""
        from cbpos.core.services.inventory_service import InventoryService

        try:
            rows = InventoryService().list_adjustments(
                search=self.search,
                reason=self.reason,
                limit=self.limit,
            )
            self.finished_result.emit(self.generation, rows, "")
        except Exception as e:
            from cbpos.core.utils.error_messages import translate_error

            logger.exception("StockAdjustmentsLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, translate_error(e))


class AdjustmentProductsLoadWorker(QThread):
    """Load active non-service products for the stock adjustment picker off UI thread (#971)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch stock-tracked products for manual adjustment selection."""
        from cbpos.core.services.inventory_service import InventoryService

        try:
            products, _total = InventoryService().list_products(page=0, page_size=5000)
            stock_products = [p for p in products if not getattr(p, "is_service", False)]
            self.finished_result.emit(self.generation, stock_products, "")
        except Exception as e:
            from cbpos.core.utils.error_messages import translate_error

            logger.exception("AdjustmentProductsLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, None, translate_error(e))


class RefundExecuteWorker(QThread):
    """Execute ``RefundService.refund`` off the Qt UI thread (#1100 P1 #17)."""

    finished_result = pyqtSignal(bool, object, str, str)  # ok, result, error_kind, error_message

    def __init__(
        self,
        sale_id: int,
        lines: list[Any],
        reason: str,
        user_id: int,
        tender_override: str | None = None,
        override_reason: str | None = None,
        override_approver_id: int | None = None,
        expected_total: Decimal | None = None,
        expected_tenders: list[tuple[str, str, Decimal]] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.sale_id = sale_id
        self.lines = list(lines)
        self.reason = reason
        self.user_id = user_id
        self.tender_override = tender_override
        self.override_reason = override_reason
        self.override_approver_id = override_approver_id
        self.expected_total = expected_total
        self.expected_tenders = list(expected_tenders) if expected_tenders is not None else None

    def run(self) -> None:
        """Execute ``RefundService.refund`` off the UI thread."""
        from cbpos.core.services.refund_service import RefundService

        try:
            result = RefundService.refund(
                sale_id=self.sale_id,
                lines=self.lines,
                reason=self.reason,
                user_id=self.user_id,
                tender_override=self.tender_override,
                override_reason=self.override_reason,
                override_approver_id=self.override_approver_id,
                expected_total=self.expected_total,
                expected_tenders=self.expected_tenders,
            )
            self.finished_result.emit(True, result, "", "")
        except ValueError as e:
            self.finished_result.emit(False, None, "value_error", str(e))
        except Exception as e:
            logger.exception("RefundExecuteWorker failed: %s", e)
            self.finished_result.emit(False, None, "error", str(e))


class ReceiptPdfSaveWorker(QThread):
    """Generate a receipt/invoice PDF off the Qt UI thread (#1100 P1 #17)."""

    finished_result = pyqtSignal(bool, str, str)  # ok, filepath, error_message

    def __init__(
        self,
        sale: Any,
        filepath: str,
        generator: Any = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.sale = sale
        self.filepath = filepath
        self.generator = generator

    def run(self) -> None:
        """Generate the PDF file using the configured generator."""
        from cbpos.core.services.invoice_service import InvoiceService

        try:
            gen = self.generator if self.generator is not None else InvoiceService.generate_pdf
            gen(self.sale, self.filepath)
            self.finished_result.emit(True, self.filepath, "")
        except Exception as e:
            logger.exception("ReceiptPdfSaveWorker failed: %s", e)
            self.finished_result.emit(False, self.filepath, str(e))


class CartAutosaveDeleteWorker(QThread):
    """Tombstone and delete the terminal's autosave row off the Qt UI thread (#1100 P1 #17)."""

    finished_result = pyqtSignal(bool)

    def __init__(self, terminal_id: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.terminal_id = terminal_id

    def run(self) -> None:
        """Delete the terminal's autosaved cart row off the UI thread."""
        from cbpos.core.services.cart_autosave_service import CartAutosaveService

        try:
            CartAutosaveService.invalidate_and_delete(self.terminal_id)
            self.finished_result.emit(True)
        except Exception as e:
            logger.warning("CartAutosaveDeleteWorker failed: %s", e)
            self.finished_result.emit(False)


class OrderBarLoadWorker(QThread):
    """Load held bills for OrderBar off the Qt UI thread (#1100 P1 #17)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(self, generation: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation

    def run(self) -> None:
        """Fetch held bills off the UI thread."""
        from cbpos.core.services.suspended_transaction_service import SuspendedTransactionService

        try:
            bills = SuspendedTransactionService.get_held_bills()
            self.finished_result.emit(self.generation, bills, "")
        except Exception as e:
            logger.warning("OrderBarLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, [], str(e))


class SaleHistoryLoadWorker(QThread):
    """Load sales history and refund states off the Qt UI thread (#1100 P1 #17)."""

    finished_result = pyqtSignal(int, object, object, str)  # gen, sales, refund_states, error

    def __init__(
        self,
        generation: int,
        from_date: Any,
        to_date: Any,
        search_term: str | None = None,
        limit: int = 200,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.from_date = from_date
        self.to_date = to_date
        self.search_term = search_term
        self.limit = limit

    def run(self) -> None:
        """Fetch sales history and derived refund states off the UI thread."""
        from cbpos.core.services.refund_service import RefundService
        from cbpos.core.services.sale_query_service import SaleQueryService

        try:
            sales = SaleQueryService.get_sales_history(
                from_date=self.from_date,
                to_date=self.to_date,
                search_term=self.search_term,
                limit=self.limit,
            )
            states = RefundService.refund_states([s.id for s in sales]) if sales else {}
            self.finished_result.emit(self.generation, sales, states, "")
        except Exception as e:
            logger.exception("SaleHistoryLoadWorker failed: %s", e)
            self.finished_result.emit(self.generation, [], {}, str(e))


class AdvancedSearchWorker(QThread):
    """Run filtered SQL product search for AdvancedSearchDialog off the Qt UI thread (#1100 P1 #20)."""

    finished_result = pyqtSignal(int, object, str)

    def __init__(
        self,
        generation: int,
        query: str = "",
        category_id: int | None = None,
        supplier_id: int | None = None,
        min_price: Any = None,
        max_price: Any = None,
        limit: int = 100,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.query = query
        self.category_id = category_id
        self.supplier_id = supplier_id
        self.min_price = min_price
        self.max_price = max_price
        self.limit = limit

    def run(self) -> None:
        """Run SQL-filtered product search off the UI thread."""
        from cbpos.core.services.product_service import ProductService

        try:
            results = ProductService().search_products_filtered(
                query=self.query,
                category_id=self.category_id,
                supplier_id=self.supplier_id,
                min_price=self.min_price,
                max_price=self.max_price,
                limit=self.limit,
            )
            self.finished_result.emit(self.generation, results, "")
        except Exception as e:
            logger.exception("AdvancedSearchWorker failed: %s", e)
            self.finished_result.emit(self.generation, [], str(e))


def __getattr__(name: str):
    if name == "ReceiptWorker":
        from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

        return PrintWorker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
