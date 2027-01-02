import logging
from datetime import datetime, timedelta

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.receipt_builder import ReceiptBuilder
from cbpos.core.services.sale_query_service import SaleQueryService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_currency, format_datetime
from cbpos.i18n import _t
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.resources.icons import Icons
from cbpos.ui.widgets.receipt_preview_widget import ReceiptPreviewWidget
from cbpos.ui.widgets.status_pill_delegate import StatusPillDelegate, set_status_pill
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class ReceiptReprintDialog(QDialog):
    """Dialog to search past sales and reprint receipts with live thermal preview."""

    def __init__(self, parent=None):
        """Build the dialog with quick filter chips, results table, and live receipt preview."""
        super().__init__(parent)
        self.setWindowTitle(_t("receipt_reprint.title"))
        self.setMinimumSize(1050, 600)
        self.setObjectName("ReceiptReprintDialog")
        self.results = []
        self._refund_states: dict[int, str] = {}
        self._selected_sale = None
        self._active_filter = "today"
        self._search_limit = 100
        self._reprint_job_id: str | None = None
        self._warranty_reprint_job_id: str | None = None
        self._pending_reprint_jobs: dict[str, tuple[str, str]] = {}
        self._pending_reprint_meta: dict[str, tuple[int | None, int | None]] = {}
        PrintWorker.instance().job_result.connect(self._on_reprint_job_result)
        call_on_destroyed(self, self._disconnect_print_worker)
        self._init_ui()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)
        self.perform_search()

    def _disconnect_print_worker(self) -> None:
        try:
            PrintWorker.instance().job_result.disconnect(self._on_reprint_job_result)
        except Exception:
            pass

    def done(self, result: int) -> None:
        """Disconnect PrintWorker signal before closing the dialog."""
        self._disconnect_print_worker()
        super().done(result)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # Horizontal splitter between table and live preview
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # ── Left Pane: Search & Results Table ───────────────────────
        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        # Filter buttons and Search bar
        top_filter_layout = QHBoxLayout()
        top_filter_layout.setSpacing(8)

        # Quick date filters
        self._filter_buttons = {}
        for key, i18n_key in (
            ("today", "receipt_reprint.filter_today"),
            ("yesterday", "receipt_reprint.filter_yesterday"),
            ("this_week", "receipt_reprint.filter_this_week"),
            ("this_month", "receipt_reprint.filter_this_month"),
        ):
            btn = QPushButton(_t(i18n_key))
            btn.setObjectName("FilterChip")
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, k=key: self._on_filter_clicked(k))
            top_filter_layout.addWidget(btn)
            self._filter_buttons[key] = btn

        self._filter_buttons["today"].setChecked(True)
        top_filter_layout.addStretch()

        # Search bar
        self.search_input = QLineEdit()
        self.search_input.setObjectName("SaleSearchInput")
        self.search_input.setPlaceholderText(_t("receipt_reprint.search_placeholder"))
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.returnPressed.connect(self.perform_search)
        top_filter_layout.addWidget(self.search_input, 1)

        # Search debounce timer
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.perform_search)

        left_layout.addLayout(top_filter_layout)

        # All-dates search scope indicator (B02)
        self.lbl_search_scope = QLabel(_t("receipt_reprint.all_dates_scope"))
        self.lbl_search_scope.setObjectName("SearchScopeBanner")
        self.lbl_search_scope.setProperty("class", "secondary")
        self.lbl_search_scope.setVisible(False)
        left_layout.addWidget(self.lbl_search_scope)

        # Inline error banner with Retry action (B05)
        self.error_banner = QFrame()
        self.error_banner.setObjectName("ReceiptSearchErrorBanner")
        err_layout = QHBoxLayout(self.error_banner)
        err_layout.setContentsMargins(8, 6, 8, 6)
        err_layout.setSpacing(8)
        self.lbl_error_message = QLabel()
        self.lbl_error_message.setProperty("class", "danger")
        self.lbl_error_message.setWordWrap(True)
        err_layout.addWidget(self.lbl_error_message, 1)
        self.btn_retry = QPushButton(_t("receipt_reprint.btn_retry"))
        self.btn_retry.setProperty("class", "secondary")
        self.btn_retry.clicked.connect(lambda: self.perform_search(preserve_limit=True))
        err_layout.addWidget(self.btn_retry)
        self.error_banner.setVisible(False)
        left_layout.addWidget(self.error_banner)

        # Retained compatibility widgets for external tests
        self.date_from = QDateEdit()
        self.date_from.setVisible(False)
        self.date_to = QDateEdit()
        self.date_to.setVisible(False)

        # Results table
        self.results_table = QTableWidget()
        self.results_table.setColumnCount(6)
        self.results_table.setHorizontalHeaderLabels(
            [
                _t("common.id"),
                _t("receipt_reprint.col_receipt"),
                _t("common.date"),
                _t("receipt_reprint.col_customer"),
                _t("common.total"),
                _t("common.status"),
            ]
        )
        self.results_table.setColumnHidden(0, True)
        configure_table_columns(
            self.results_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Interactive,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.Stretch,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.results_table.setColumnWidth(1, 140)
        align_numeric_headers(self.results_table, (4,))
        self.results_table.setItemDelegateForColumn(5, StatusPillDelegate(self.results_table))
        attach_table_empty_state(self.results_table, Icons.PRINT, "common.no_items")
        self.results_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.results_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.doubleClicked.connect(self.reprint_selected)
        self.results_table.currentItemChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.results_table)

        # Truncation notice + Load More pagination bar (B03)
        trunc_layout = QHBoxLayout()
        trunc_layout.setSpacing(8)
        self.lbl_truncation = QLabel()
        self.lbl_truncation.setProperty("class", "secondary")
        self.lbl_truncation.setVisible(False)
        trunc_layout.addWidget(self.lbl_truncation, 1)
        self.btn_load_more = QPushButton(_t("receipt_reprint.load_more"))
        self.btn_load_more.setProperty("class", "secondary")
        self.btn_load_more.setVisible(False)
        self.btn_load_more.clicked.connect(self._on_load_more_clicked)
        trunc_layout.addWidget(self.btn_load_more)
        left_layout.addLayout(trunc_layout)

        self.splitter.addWidget(left_pane)

        # ── Right Pane: Authentic Thermal Receipt Preview ────────────
        self.preview_container = QFrame()
        self.preview_container.setObjectName("ReceiptReprintPreviewContainer")
        preview_layout = QVBoxLayout(self.preview_container)
        preview_layout.setContentsMargins(10, 10, 10, 10)
        preview_layout.setSpacing(6)

        self.lbl_preview_title = QLabel(_t("receipt_reprint.preview_title"))
        self.lbl_preview_title.setProperty("class", "bold")
        preview_layout.addWidget(self.lbl_preview_title)

        self.lbl_preview_prompt = QLabel(_t("receipt_reprint.select_to_preview"))
        self.lbl_preview_prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview_prompt.setProperty("class", "transparent")
        preview_layout.addWidget(self.lbl_preview_prompt, 1)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setObjectName("SaleReceiptScroll")
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.preview_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self.receipt_preview = ReceiptPreviewWidget()
        self.preview_scroll.setWidget(self.receipt_preview)
        preview_layout.addWidget(self.preview_scroll, 1)

        self.splitter.addWidget(self.preview_container)
        self.splitter.setSizes([600, 400])
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)
        layout.addWidget(self.splitter, 1)

        # ── Action Bar ──────────────────────────────────────────────
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.btn_reprint = QPushButton(_t("receipt_reprint.btn_reprint"))
        self.btn_reprint.setProperty("class", "primary")
        self.btn_reprint.setEnabled(False)
        self.btn_reprint.clicked.connect(self.reprint_selected)
        btn_layout.addWidget(self.btn_reprint)

        self.btn_reprint_warranty = QPushButton(_t("receipt_reprint.btn_reprint_warranty", default="Reprint Warranty"))
        self.btn_reprint_warranty.setObjectName("BtnReprintWarranty")
        self.btn_reprint_warranty.setProperty("class", "secondary")
        self.btn_reprint_warranty.setEnabled(False)
        self.btn_reprint_warranty.clicked.connect(self.reprint_warranty_selected)
        btn_layout.addWidget(self.btn_reprint_warranty)

        self.btn_export_warranty_pdf = QPushButton(
            _t("receipt_reprint.btn_export_warranty_pdf", default="Export Warranty PDF")
        )
        self.btn_export_warranty_pdf.setObjectName("BtnExportWarrantyPdf")
        self.btn_export_warranty_pdf.setProperty("class", "secondary")
        self.btn_export_warranty_pdf.setEnabled(False)
        self.btn_export_warranty_pdf.clicked.connect(self.export_warranty_pdf_selected)
        btn_layout.addWidget(self.btn_export_warranty_pdf)

        self.btn_close = QPushButton(_t("common.close"))
        self.btn_close.setObjectName("BtnCancel")
        self.btn_close.setProperty("class", "secondary")
        self.btn_close.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_close)

        layout.addLayout(btn_layout)

        # Initial state
        self.lbl_preview_prompt.setVisible(True)
        self.preview_scroll.setVisible(False)

    def _clear_preview_and_actions(self) -> None:
        """Clear selection preview and disable output actions."""
        self._selected_sale = None
        self.lbl_preview_prompt.setVisible(True)
        self.preview_scroll.setVisible(False)
        self.btn_reprint.setEnabled(False)
        self.btn_reprint_warranty.setEnabled(False)
        if hasattr(self, "btn_export_warranty_pdf"):
            self.btn_export_warranty_pdf.setEnabled(False)

    def _selected_sale_has_warranties(self) -> bool:
        """Return True when the currently selected sale is non-VOID and has warranties."""
        sale = self._selected_sale
        if sale is None or getattr(sale, "status", "") == "VOID":
            return False
        try:
            return bool(getattr(sale, "warranties", None))
        except Exception:
            return False

    def _on_selection_changed(
        self,
        current: QTableWidgetItem | None = None,
        previous: QTableWidgetItem | None = None,
    ) -> None:
        """Update thermal receipt preview when a transaction row is selected."""
        if not current:
            self._clear_preview_and_actions()
            return

        row = current.row()
        if row < 0 or row >= len(self.results):
            return

        if (
            previous is not None
            and row == previous.row()
            and self._selected_sale is not None
            and getattr(self._selected_sale, "id", None) == getattr(self.results[row], "id", None)
        ):
            return

        sale = self.results[row]
        self._selected_sale = sale
        if getattr(sale, "status", "") == "VOID":
            self.lbl_preview_prompt.setVisible(True)
            self.preview_scroll.setVisible(False)
            self.btn_reprint.setEnabled(False)
            self.btn_reprint_warranty.setEnabled(False)
            if hasattr(self, "btn_export_warranty_pdf"):
                self.btn_export_warranty_pdf.setEnabled(False)
            self.btn_reprint.setToolTip(_t("reprint.void_blocked"))
            return

        self.btn_reprint.setToolTip("")
        try:
            paper_width = ConfigService.get("paper_width") or "80mm"
            self.receipt_preview.set_paper_width(paper_width)
            is_refund = SaleQueryService.is_refund_document(sale)
            if is_refund:
                commands = ReceiptBuilder.build_refund_receipt(
                    sale=sale,
                    refund_amount=abs(sale.total_amount),
                    authorized_by=sale.user.username if getattr(sale, "user", None) else "",
                    refund_timestamp=sale.date,
                    is_reprint=True,
                )
            else:
                raw_note = getattr(sale, "part_refunded_note", None)
                if isinstance(raw_note, str):
                    part_refunded_note = raw_note
                else:
                    sale_id = getattr(sale, "id", None)
                    cached_state = self._refund_states.get(sale_id) if isinstance(sale_id, int) else None
                    if cached_state in ("NONE", "FULL"):
                        part_refunded_note = None
                    else:
                        try:
                            from cbpos.core.services.receipt_reprint_service import ReceiptReprintService

                            part_refunded_note = ReceiptReprintService.get_part_refunded_note(sale_id)
                        except Exception as e:
                            logger.debug("Could not load partial-refund note for preview: %s", e)
                            part_refunded_note = None
                commands = ReceiptBuilder.build_receipt(
                    sale,
                    is_reprint=True,
                    part_refunded_note=part_refunded_note,
                )
            self.receipt_preview.set_commands(commands)
            self.lbl_preview_prompt.setVisible(False)
            self.preview_scroll.setVisible(True)
            self.btn_reprint.setEnabled(True)
            has_w = False
            try:
                has_w = bool(getattr(sale, "warranties", None))
            except Exception:
                has_w = False
            self.btn_reprint_warranty.setEnabled(has_w)
            if hasattr(self, "btn_export_warranty_pdf"):
                self.btn_export_warranty_pdf.setEnabled(has_w)
        except Exception as e:
            logger.error("Failed to build reprint preview for sale %s: %s", getattr(sale, "id", None), e)
            self.lbl_preview_prompt.setVisible(True)
            self.preview_scroll.setVisible(False)
            self.btn_reprint.setEnabled(False)
            self.btn_reprint_warranty.setEnabled(False)
            if hasattr(self, "btn_export_warranty_pdf"):
                self.btn_export_warranty_pdf.setEnabled(False)

    def _on_filter_clicked(self, key: str) -> None:
        """Handle quick filter button click."""
        self._active_filter = key
        self._search_limit = 100
        self.perform_search()

    def _on_load_more_clicked(self) -> None:
        """Fetch an additional page of matching receipts (B03)."""
        self._search_limit += 100
        self.perform_search(preserve_limit=True)

    def _on_search_changed(self, text: str) -> None:
        """Restart debounce timer on search text change."""
        self._search_limit = 100
        self._search_timer.start()

    def _get_date_range(self) -> tuple[datetime, datetime]:
        """Return (from_date, to_date) based on active filter."""
        now = datetime.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        if self._active_filter == "today":
            return today_start, now
        elif self._active_filter == "yesterday":
            yesterday = today_start - timedelta(days=1)
            return yesterday, today_start
        elif self._active_filter == "this_week":
            week_start = today_start - timedelta(days=today_start.weekday())
            return week_start, now
        elif self._active_filter == "this_month":
            month_start = today_start.replace(day=1)
            return month_start, now
        return today_start, now

    def perform_search(self, preserve_limit: bool = False) -> None:
        """Search for past sales by receipt number, customer, phone, or active date filter."""
        # Stop any pending debounced reload so explicit submission runs once (B04)
        self._search_timer.stop()
        if not preserve_limit:
            self._search_limit = 100

        search_term = self.search_input.text().strip() or None
        from_dt, to_dt = self._get_date_range()

        # Make all-date scope explicit and reflect chip state (B02)
        if search_term:
            self.lbl_search_scope.setVisible(True)
            for btn in self._filter_buttons.values():
                btn.setChecked(False)
        else:
            self.lbl_search_scope.setVisible(False)
            for k, btn in self._filter_buttons.items():
                btn.setChecked(k == self._active_filter)

        # Invalidate previous selection before querying so failures never leave stale state (B01)
        self.results = []
        self._clear_preview_and_actions()

        query_from = None if search_term else from_dt
        query_to = None if search_term else to_dt

        try:
            fetched = SaleQueryService.get_sales_history(
                from_date=query_from,
                to_date=query_to,
                search_term=search_term,
                limit=self._search_limit + 1,
            )
            sorted_rows = sorted(
                fetched or [],
                key=lambda s: (getattr(s, "date", None) or datetime.min, int(getattr(s, "id", 0) or 0)),
                reverse=True,
            )
            has_more = len(sorted_rows) > self._search_limit
            self.results = sorted_rows[: self._search_limit]
            sale_ids = [s.id for s in self.results if isinstance(getattr(s, "id", None), int)]
            self._refund_states = SaleQueryService.get_refund_states(sale_ids) if sale_ids else {}
            self.error_banner.setVisible(False)
            self._populate_table()
            if has_more:
                self.lbl_truncation.setText(_t("receipt_reprint.results_truncated", count=len(self.results)))
                self.lbl_truncation.setVisible(True)
                self.btn_load_more.setVisible(True)
            else:
                self.lbl_truncation.setVisible(False)
                self.btn_load_more.setVisible(False)
        except Exception as e:
            logger.error(f"Receipt search failed: {e}")
            self.results = []
            self._refund_states = {}
            self._populate_table()
            self._clear_preview_and_actions()
            self.lbl_truncation.setVisible(False)
            self.btn_load_more.setVisible(False)
            self.lbl_error_message.setText(_t("receipt_reprint.error_banner_msg", error=str(e)))
            self.error_banner.setVisible(True)

    def _populate_table(self) -> None:
        """Fill results table with sales data."""
        with batch_table_update(self.results_table):
            self.results_table.setRowCount(0)
            TableItem = QTableWidgetItem
            fmt_curr = format_currency
            fmt_dt = format_datetime
            num_align = NUMERIC_ALIGNMENT
            set_item = self.results_table.setItem
            insert_row = self.results_table.insertRow
            walk_in_text = _t("receipt_reprint.walk_in")

            for sale in self.results:
                row = self.results_table.rowCount()
                insert_row(row)

                status = getattr(sale, "status", None) or "COMPLETED"
                is_void = status == "VOID"
                doc_number = sale.document_number or f"#{sale.id}"
                rstate = self._refund_states.get(sale.id, "NONE")

                set_item(row, 0, TableItem(str(sale.id)))
                set_item(row, 1, TableItem(doc_number))

                date_str = fmt_dt(sale.date) if sale.date else "N/A"
                set_item(row, 2, TableItem(date_str))

                customer_name = sale.customer.name if sale.customer else walk_in_text
                set_item(row, 3, TableItem(customer_name))

                total_item = TableItem(fmt_curr(sale.total_amount))
                total_item.setTextAlignment(num_align)
                set_item(row, 4, total_item)

                status_item = TableItem()
                label_key, meaning = SaleQueryService.resolve_display_status(sale, rstate)
                set_status_pill(status_item, _t(label_key, default=label_key), meaning)
                status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                set_item(row, 5, status_item)

                if is_void:
                    gray = Qt.GlobalColor.gray
                    for col in range(5):
                        it = self.results_table.item(row, col)
                        if it:
                            it.setForeground(gray)

    def reprint_selected(self) -> None:
        """Reprint receipt for the selected sale."""
        row = self.results_table.currentRow()
        if row < 0 or row >= len(self.results):
            return

        sale = self.results[row]
        if getattr(sale, "status", "") == "VOID":
            QMessageBox.warning(self, _t("common.warning"), _t("reprint.void_blocked"))
            return

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.receipt_reprint_service import ReceiptReprintService
        from cbpos.core.utils.permission_helper import check_permission_with_override

        authorized_user = check_permission_with_override(Permissions.SALES_REPRINT, self)
        if not authorized_user:
            return

        current_user = AuthService.get_current_user()
        if not current_user and hasattr(self, "user"):
            current_user = self.user

        def _get_id(u):
            if not u:
                return None
            try:
                val = getattr(u, "__dict__", {}).get("id")
                if val is not None:
                    return val
            except Exception:
                pass
            try:
                from sqlalchemy import inspect

                insp = inspect(u)
                if insp and insp.identity:
                    return insp.identity[0]
            except Exception:
                pass
            try:
                return u.id
            except Exception:
                return None

        curr_id = _get_id(current_user)
        auth_id = _get_id(authorized_user)
        user_id = curr_id or auth_id
        approver_id = auth_id if (auth_id and curr_id and auth_id != curr_id) else None

        try:
            job = ReceiptReprintService.reprint(
                sale.id,
                user_id=user_id,
                approver_id=approver_id,
            )
            doc_number = getattr(sale, "document_number", "") or str(sale.id)
            worker = PrintWorker.instance()
            try:
                job_id = worker.add_job("print_receipt", job.commands)
                if not job_id:
                    raise RuntimeError("print_queue_rejected")
            except Exception as queue_err:
                logger.error("Reprint queue rejected for %s: %s", doc_number, queue_err)
                try:
                    ReceiptReprintService.record_print_outcome(
                        sale_id=sale.id,
                        document_number=doc_number,
                        outcome="REJECTED",
                        user_id=auth_id or user_id,
                        error=str(queue_err),
                    )
                except Exception as audit_err:
                    logger.warning("Could not record reprint rejection audit: %s", audit_err)
                msg = (
                    _t("receipt_reprint.reprint_failed_doc", document=doc_number, error=translate_error(str(queue_err)))
                    if doc_number
                    else _t("receipt_reprint.reprint_failed")
                )
                QMessageBox.critical(self, _t("common.error"), msg)
                return
            self._pending_reprint_jobs[job_id] = ("receipt", doc_number)
            self._pending_reprint_meta[job_id] = (sale.id, auth_id or user_id)
            self._reprint_job_id = job_id
        except ValueError as e:
            if str(e) == "reprint_void":
                QMessageBox.warning(self, _t("common.warning"), _t("reprint.void_blocked"))
            else:
                QMessageBox.critical(self, _t("common.error"), _t("receipt_reprint.reprint_failed"))
        except Exception as e:
            logger.error(f"Reprint failed: {e}")
            QMessageBox.critical(self, _t("common.error"), _t("receipt_reprint.reprint_failed"))

    def reprint_warranty_selected(self) -> None:
        """Reprint warranty cards for the selected sale (#824)."""
        row = self.results_table.currentRow()
        if row < 0 or row >= len(self.results):
            QMessageBox.warning(self, _t("receipt_reprint.no_selection"), _t("receipt_reprint.select_sale"))
            return

        sale = self.results[row]
        if getattr(sale, "status", "") == "VOID":
            QMessageBox.warning(self, _t("common.warning"), _t("reprint.void_blocked"))
            return

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.utils.permission_helper import check_permission_with_override

        authorized_user = check_permission_with_override(Permissions.SALES_REPRINT, self)
        if not authorized_user:
            return

        current_user = AuthService.get_current_user()
        if not current_user and hasattr(self, "user"):
            current_user = self.user

        def _get_id(u):
            try:
                return u.id
            except Exception:
                return None

        curr_id = _get_id(current_user)
        auth_id = _get_id(authorized_user)
        user_id = curr_id or auth_id
        approver_id = auth_id if (auth_id and curr_id and auth_id != curr_id) else None

        self.btn_reprint_warranty.setEnabled(False)

        from cbpos.ui.workers import WarrantyReprintWorker, start_background_job

        worker = WarrantyReprintWorker(sale.id, user_id=user_id, approver_id=approver_id, parent=None)

        def _on_result(commands: list) -> None:
            if sip.isdeleted(self):
                return
            doc_number = getattr(sale, "document_number", "") or str(sale.id)
            worker_inst = PrintWorker.instance()
            job_id = worker_inst.add_job("print_commands", commands)
            self._pending_reprint_jobs[job_id] = ("warranty", doc_number)
            self._warranty_reprint_job_id = job_id

        def _on_error(err_str: str) -> None:
            if sip.isdeleted(self):
                return
            self.btn_reprint_warranty.setEnabled(True)
            if err_str == "reprint_void":
                QMessageBox.warning(self, _t("common.warning"), _t("reprint.void_blocked"))
            elif err_str == "no_warranties":
                QMessageBox.warning(
                    self,
                    _t("common.warning"),
                    _t("receipt_reprint.no_warranties"),
                )
            else:
                logger.error("Reprint warranty failed: %s", err_str)
                QMessageBox.critical(self, _t("common.error"), _t("receipt_reprint.reprint_failed"))

        worker.result.connect(_on_result)
        worker.error.connect(_on_error)
        start_background_job(worker)

    def export_warranty_pdf_selected(self) -> None:
        """Export standalone warranty certificate PDF for the selected sale (#824)."""
        row = self.results_table.currentRow()
        if row < 0 or row >= len(self.results):
            QMessageBox.warning(self, _t("receipt_reprint.no_selection"), _t("receipt_reprint.select_sale"))
            return

        sale = self.results[row]
        if getattr(sale, "status", "") == "VOID":
            QMessageBox.warning(self, _t("common.warning"), _t("reprint.void_blocked"))
            return

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.i18n import get_language

        authorized_user = check_permission_with_override(Permissions.SALES_REPRINT, self)
        if not authorized_user:
            return

        doc_num = getattr(sale, "document_number", "warranty")
        default_name = f"warranty_{doc_num}.pdf"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            _t("receipt_reprint.btn_export_warranty_pdf"),
            default_name,
            _t("receipt_options.pdf_filter"),
        )
        if not file_path:
            return

        self.btn_export_warranty_pdf.setEnabled(False)
        user_id = authorized_user.id

        from cbpos.ui.workers import WarrantyExportPdfWorker, start_background_job

        worker = WarrantyExportPdfWorker(
            sale_id=sale.id,
            destination_path=file_path,
            user_id=user_id,
            lang=get_language(),
            parent=None,
        )

        def _on_export_done(out: str) -> None:
            if sip.isdeleted(self):
                return
            self.btn_export_warranty_pdf.setEnabled(True)
            QMessageBox.information(
                self,
                _t("common.success"),
                _t("receipt_reprint.warranty_pdf_exported", path=out),
            )

        def _on_export_error(err_str: str) -> None:
            if sip.isdeleted(self):
                return
            self.btn_export_warranty_pdf.setEnabled(True)
            if err_str == "no_warranties":
                QMessageBox.warning(
                    self,
                    _t("common.warning"),
                    _t("receipt_reprint.no_warranties"),
                )
            else:
                logger.error("Failed to export warranty PDF: %s", err_str)
                QMessageBox.critical(
                    self,
                    _t("common.error"),
                    _t("receipt_options.pdf_error_message", error=translate_error(err_str)),
                )

        worker.result.connect(_on_export_done)
        worker.error.connect(_on_export_error)
        start_background_job(worker)

    def _on_reprint_job_result(self, job_id: str, ok: bool, message: str) -> None:
        """Called when a print job completes. Tracks every queued job by ID and document (B09, #842)."""
        entry = self._pending_reprint_jobs.pop(job_id, None)
        if entry is None:
            if self._warranty_reprint_job_id and job_id == self._warranty_reprint_job_id:
                entry = ("warranty", "")
            elif self._reprint_job_id and job_id == self._reprint_job_id:
                entry = ("receipt", "")
            else:
                return

        kind, doc_number = entry
        if kind == "warranty":
            if self._warranty_reprint_job_id == job_id:
                self._warranty_reprint_job_id = next(
                    (jid for jid, (k, _) in self._pending_reprint_jobs.items() if k == "warranty"),
                    None,
                )
            if self._warranty_reprint_job_id is None:
                self.btn_reprint_warranty.setEnabled(self._selected_sale_has_warranties())
            if ok:
                QMessageBox.information(self, _t("receipt_reprint.title"), _t("receipt_options.warranty_print_success"))
            else:
                logger.error("Reprint warranty failed: %s", message)
                QMessageBox.critical(
                    self, _t("common.error"), _t("receipt_options.print_error_message", error=translate_error(message))
                )
            return

        meta = self._pending_reprint_meta.pop(job_id, None)
        if self._reprint_job_id == job_id:
            self._reprint_job_id = next(
                (jid for jid, (k, _) in self._pending_reprint_jobs.items() if k == "receipt"),
                None,
            )
        if meta is not None:
            meta_sale_id, meta_user_id = meta
            try:
                from cbpos.core.services.receipt_reprint_service import ReceiptReprintService

                ReceiptReprintService.record_print_outcome(
                    sale_id=meta_sale_id,
                    document_number=doc_number,
                    outcome="COMPLETED" if ok else "FAILED",
                    user_id=meta_user_id,
                    error=None if ok else message,
                    job_id=job_id,
                )
            except Exception as audit_err:
                logger.warning("Could not record reprint outcome audit: %s", audit_err)
        if ok:
            msg = (
                _t("receipt_reprint.reprint_success_doc", document=doc_number)
                if doc_number
                else _t("receipt_reprint.reprint_success")
            )
            QMessageBox.information(self, _t("receipt_reprint.title"), msg)
        else:
            logger.error("Reprint failed for %s: %s", doc_number or job_id, message)
            msg = (
                _t("receipt_reprint.reprint_failed_doc", document=doc_number, error=translate_error(message))
                if doc_number
                else _t("receipt_reprint.reprint_failed")
            )
            QMessageBox.critical(self, _t("common.error"), msg)
