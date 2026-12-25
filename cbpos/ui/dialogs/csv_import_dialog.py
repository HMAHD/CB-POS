"""Dialog for Excel/CSV template download, column mapping preview, import, and results (#1095)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.import_service import ImportError_, ImportService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.paths import ensure_writable_target
from cbpos.i18n import _t
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.table_helpers import batch_table_update
from cbpos.ui.widgets.wheel_guard import install_wheel_guard
from cbpos.ui.workers import CsvImportWorker, start_background_job

logger = logging.getLogger(__name__)

AVAILABLE_TARGET_FIELDS: list[tuple[str, str]] = [
    ("(ignore)", "import.ignore"),
    ("barcode", "import.field_barcode"),
    ("name_en", "import.field_name_en"),
    ("name_si", "import.field_name_si"),
    ("name_ta", "import.field_name_ta"),
    ("price", "import.field_price"),
    ("cost", "import.field_cost"),
    ("stock_qty", "import.field_stock_qty"),
    ("category", "import.field_category"),
    ("unit", "import.field_unit"),
    ("reorder_point", "import.field_reorder_point"),
    ("preferred_qty", "import.field_preferred_qty"),
    ("default_supplier", "import.field_default_supplier"),
    ("purchase_unit", "import.field_purchase_unit"),
    ("purchase_factor", "import.field_purchase_factor"),
    ("tracks_batches", "import.field_tracks_batches"),
    ("batch_no", "import.field_batch_no"),
    ("expiry_date", "import.field_expiry_date"),
    ("is_weighted", "import.field_is_weighted"),
    ("is_service", "import.field_is_service"),
    ("is_age_restricted", "import.field_is_age_restricted"),
    ("price_change_allowed", "import.field_price_change_allowed"),
    ("price_changes_often", "import.field_price_changes_often"),
    ("serial_mode", "import.field_serial_mode"),
    ("warranty_policy", "import.field_warranty_policy"),
]


class CsvImportDialog(QDialog):
    """3-step dialog: template/file selection, mapping & preview, and scrollable results."""

    def __init__(
        self,
        import_service: ImportService,
        parent=None,
        *,
        acting_user_id: int | None = None,
    ) -> None:
        """Initialize the dialog for CSV/Excel product import."""
        super().__init__(parent)
        self.setMinimumWidth(840)
        self.setMinimumHeight(640)
        self.setObjectName("CsvImportDialog")
        self.import_service = import_service
        self._acting_user_id = acting_user_id
        self._selected_file: str = ""
        self._csv_worker: CsvImportWorker | None = None
        self._import_running = False
        self._committed_changes = False
        self._column_combos: dict[str, QComboBox] = {}
        self._total_rows: int = 0
        self._last_failed_rows: list[dict[str, Any]] = []
        self._init_ui()
        install_wheel_guard(self)

    def _init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(18, 18, 18, 18)
        main_layout.setSpacing(12)

        self.stack = QStackedWidget()
        main_layout.addWidget(self.stack, 1)

        self.page_choose = QWidget()
        self.page_choose.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._init_choose_page()
        self.stack.addWidget(self.page_choose)
        self.page_choose.setFocus()

        self.page_preview = QWidget()
        self._init_preview_page()
        self.stack.addWidget(self.page_preview)

        self.page_results = QWidget()
        self._init_results_page()
        self.stack.addWidget(self.page_results)

        self.retranslate_ui()

    def _init_choose_page(self) -> None:
        layout = QVBoxLayout(self.page_choose)
        layout.setSpacing(14)

        # Step 1: Download Template
        self.step1_label = QLabel()
        self.step1_label.setProperty("class", "bold")
        layout.addWidget(self.step1_label)

        self.desc_label = QLabel()
        self.desc_label.setWordWrap(True)
        self.desc_label.setProperty("class", "muted")
        layout.addWidget(self.desc_label)

        tpl_row = QHBoxLayout()
        tpl_row.setSpacing(10)
        self.btn_download_excel = QPushButton()
        self.btn_download_excel.setProperty("class", "primary")
        self.btn_download_excel.setAutoDefault(False)
        self.btn_download_excel.setDefault(False)
        self.btn_download_excel.clicked.connect(self._download_excel_template)
        tpl_row.addWidget(self.btn_download_excel)

        self.btn_download = QPushButton()
        self.btn_download.setProperty("class", "secondary")
        self.btn_download.clicked.connect(self._download_csv_template)
        tpl_row.addWidget(self.btn_download)
        tpl_row.addStretch()
        layout.addLayout(tpl_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setObjectName("CsvImportSeparator")
        layout.addWidget(sep)

        # Step 2: Choose File
        self.step2_label = QLabel()
        self.step2_label.setProperty("class", "bold")
        layout.addWidget(self.step2_label)

        self.step2_desc = QLabel()
        self.step2_desc.setWordWrap(True)
        self.step2_desc.setProperty("class", "muted")
        layout.addWidget(self.step2_desc)

        file_layout = QHBoxLayout()
        file_layout.setSpacing(10)
        self.btn_choose = QPushButton()
        self.btn_choose.setProperty("class", "accent")
        self.btn_choose.clicked.connect(self._choose_file)
        file_layout.addWidget(self.btn_choose)

        self.file_label = QLabel()
        self.file_label.setProperty("class", "muted")
        self.file_label.setWordWrap(True)
        file_layout.addWidget(self.file_label, 1)
        layout.addLayout(file_layout)

        layout.addStretch()

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        self.btn_cancel_p0 = QPushButton()
        self.btn_cancel_p0.setObjectName("BtnCancel")
        self.btn_cancel_p0.setProperty("class", "secondary")
        self.btn_cancel_p0.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel_p0)
        layout.addLayout(btn_layout)

    def _init_preview_page(self) -> None:
        layout = QVBoxLayout(self.page_preview)
        layout.setSpacing(10)

        self.lbl_map_title = QLabel()
        self.lbl_map_title.setProperty("class", "bold")
        layout.addWidget(self.lbl_map_title)

        self.mapping_scroll = QScrollArea()
        self.mapping_scroll.setWidgetResizable(True)
        self.mapping_scroll.setMinimumHeight(240)
        self.mapping_scroll.setMaximumHeight(290)
        self.mapping_container = QWidget()
        self.mapping_layout = QVBoxLayout(self.mapping_container)
        self.mapping_layout.setContentsMargins(6, 6, 6, 6)
        self.mapping_layout.setSpacing(4)
        self.mapping_scroll.setWidget(self.mapping_container)
        layout.addWidget(self.mapping_scroll, 2)

        # Options stacked cleanly on 2 rows so SI/TA labels never clip (#1095)
        dup_row = QHBoxLayout()
        dup_row.setSpacing(10)
        self.lbl_dup_mode = QLabel()
        dup_row.addWidget(self.lbl_dup_mode)
        self.cmb_duplicate_mode = QComboBox()
        self.cmb_duplicate_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.cmb_duplicate_mode.setMinimumWidth(260)
        self.cmb_duplicate_mode.addItem("", "skip")
        self.cmb_duplicate_mode.addItem("", "update")
        dup_row.addWidget(self.cmb_duplicate_mode)
        dup_row.addStretch()
        layout.addLayout(dup_row)

        self.chk_create_categories = QCheckBox()
        layout.addWidget(self.chk_create_categories)

        self.preview_table = QTableWidget()
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.preview_table, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.btn_back = QPushButton()
        self.btn_back.setProperty("class", "secondary")
        self.btn_back.clicked.connect(self._go_back)

        footer, self.btn_import, self.btn_cancel_p1 = make_dialog_footer(
            primary_key="csv_import.btn_import",
            on_primary=self._start_import,
            cancel_key="common.cancel",
            on_cancel=self.reject,
            primary_object_name="BtnImport",
            cancel_object_name="BtnCancel",
            left_widget=self.btn_back,
        )
        layout.addLayout(footer)

    def _init_results_page(self) -> None:
        layout = QVBoxLayout(self.page_results)
        layout.setSpacing(14)

        self.lbl_results_title = QLabel()
        self.lbl_results_title.setProperty("class", "bold")
        layout.addWidget(self.lbl_results_title)

        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self._stat_labels: dict[str, tuple[QLabel, QLabel]] = {}
        for key in ("success", "updated", "skipped", "failed"):
            card = QFrame()
            card.setObjectName("StatCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(4)
            lbl_name = QLabel()
            lbl_name.setProperty("class", "muted")
            lbl_val = QLabel("0")
            lbl_val.setObjectName("CsvImportStatValue")
            lbl_val.setAlignment(Qt.AlignmentFlag.AlignLeft)
            cl.addWidget(lbl_name)
            cl.addWidget(lbl_val)
            self._stat_labels[key] = (lbl_name, lbl_val)
            stats_row.addWidget(card, 1)
        layout.addLayout(stats_row)

        self.result_label = QLabel()
        self.result_label.setWordWrap(True)
        self.result_label.setVisible(False)
        layout.addWidget(self.result_label)

        self.lbl_errors_heading = QLabel()
        self.lbl_errors_heading.setProperty("class", "bold")
        layout.addWidget(self.lbl_errors_heading)

        self.errors_view = QPlainTextEdit()
        self.errors_view.setReadOnly(True)
        self.errors_view.setObjectName("CsvImportErrorsView")
        layout.addWidget(self.errors_view, 1)

        self.btn_export_errors = QPushButton()
        self.btn_export_errors.setProperty("class", "secondary")
        self.btn_export_errors.clicked.connect(self._export_error_report)
        self.btn_export_errors.setVisible(False)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addWidget(self.btn_export_errors)
        footer.addStretch()
        self.btn_done = QPushButton()
        self.btn_done.setObjectName("BtnDone")
        self.btn_done.setProperty("class", "primary")
        self.btn_done.setDefault(True)
        self.btn_done.clicked.connect(self.accept)
        footer.addWidget(self.btn_done)
        layout.addLayout(footer)

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.setWindowTitle(_t("csv_import.title"))
        self.step1_label.setText(_t("csv_import.step1"))
        self.desc_label.setText(_t("csv_import.step1_description"))
        self.btn_download_excel.setText(_t("csv_import.btn_download_excel"))
        self.btn_download.setText(_t("csv_import.btn_download_csv"))
        self.step2_label.setText(_t("csv_import.step2"))
        self.step2_desc.setText(_t("csv_import.step2_description"))
        self.btn_choose.setText(_t("csv_import.btn_choose_file"))
        self.file_label.setText(
            _t("csv_import.no_file_selected") if not self._selected_file else Path(self._selected_file).name
        )
        self.btn_cancel_p0.setText(_t("common.cancel"))
        self.btn_cancel_p1.setText(_t("common.cancel"))
        self.btn_back.setText(_t("common.back"))
        self.lbl_map_title.setText(_t("import.map_title"))
        self.lbl_dup_mode.setText(_t("csv_import.duplicate_mode_label"))
        self.cmb_duplicate_mode.setItemText(0, _t("csv_import.duplicate_skip"))
        self.cmb_duplicate_mode.setItemText(1, _t("csv_import.duplicate_update"))
        self.chk_create_categories.setText(_t("csv_import.create_missing_categories"))
        if self._total_rows > 0:
            self.btn_import.setText(_t("import.import_n", count=self._total_rows))
        else:
            self.btn_import.setText(_t("csv_import.btn_import"))

        self.lbl_results_title.setText(_t("csv_import.import_complete_title"))
        self._stat_labels["success"][0].setText(_t("csv_import.stat_created"))
        self._stat_labels["updated"][0].setText(_t("csv_import.stat_updated"))
        self._stat_labels["skipped"][0].setText(_t("csv_import.stat_skipped"))
        self._stat_labels["failed"][0].setText(_t("csv_import.stat_failed"))
        self.lbl_errors_heading.setText(_t("csv_import.errors_heading"))
        self.btn_export_errors.setText(_t("csv_import.btn_export_errors"))
        self.btn_done.setText(_t("csv_import.btn_done"))

    def _download_excel_template(self) -> None:
        """Save the feature-aware Excel (.xlsx) template."""
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            _t("csv_import.save_excel_template_title"),
            str(Path.home() / "product_import_template.xlsx"),
            _t("csv_import.filter_excel"),
        )
        if not file_path:
            return
        if not file_path.lower().endswith(".xlsx"):
            file_path = f"{file_path}.xlsx"

        try:
            saved = ImportService.generate_excel_template(file_path)
            QMessageBox.information(self, _t("common.saved"), _t("csv_import.template_saved", path=str(saved)))
        except Exception as e:
            logger.error("Failed to save Excel template: %s", e)
            QMessageBox.critical(
                self, _t("common.error"), _t("csv_import.template_save_error", error=translate_error(str(e)))
            )

    def _download_csv_template(self) -> None:
        """Save the UTF-8 BOM CSV template to a user-chosen location."""
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            _t("csv_import.save_template_title"),
            str(Path.home() / "product_import_template.csv"),
            _t("csv_import.filter_csv"),
        )
        if not file_path:
            return
        if not file_path.lower().endswith(".csv"):
            file_path = f"{file_path}.csv"

        try:
            target = ensure_writable_target(file_path)
            content = ImportService.generate_template()
            with open(target, "w", encoding="utf-8-sig", newline="") as f:
                f.write(content)
            QMessageBox.information(self, _t("common.saved"), _t("csv_import.template_saved", path=str(target)))
        except Exception as e:
            logger.error("Failed to save template: %s", e)
            QMessageBox.critical(
                self, _t("common.error"), _t("csv_import.template_save_error", error=translate_error(str(e)))
            )

    def _download_template(self) -> None:
        """Backward-compatible alias for saving the CSV template."""
        self._download_csv_template()

    def _choose_file(self) -> None:
        """Open file picker for a CSV or Excel file and show preview."""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            _t("csv_import.select_csv_title"),
            "",
            _t("csv_import.filter_spreadsheets"),
        )
        if not file_path:
            return

        try:
            headers, default_mapping, preview_rows, total_rows = self.import_service.parse_preview(file_path)
        except ImportError_ as e:
            if e.code == "file_unreadable":
                msg = _t("import.error_unreadable")
            elif e.code == "empty":
                msg = _t("import.error_empty")
            elif e.code == "no_header":
                msg = _t("import.error_no_header")
            elif e.code == "encoding":
                msg = _t("import.error_encoding")
            else:
                msg = str(e)
            QMessageBox.critical(self, _t("common.error"), msg)
            return
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))
            return

        self._selected_file = file_path
        self.file_label.setText(Path(file_path).name)
        self._total_rows = total_rows
        self._populate_preview_page(headers, default_mapping, preview_rows)
        self.retranslate_ui()
        self.stack.setCurrentWidget(self.page_preview)

    def _populate_preview_page(
        self,
        headers: list[str],
        default_mapping: dict[str, str],
        preview_rows: list[dict[str, Any]],
    ) -> None:
        while self.mapping_layout.count():
            item = self.mapping_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        self._column_combos.clear()

        for header in headers:
            row_widget = QWidget()
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)

            lbl_header = QLabel(header)
            lbl_header.setMinimumWidth(140)
            lbl_header.setMaximumWidth(240)
            row_layout.addWidget(lbl_header)

            lbl_arrow = QLabel("→")
            row_layout.addWidget(lbl_arrow)

            combo = QComboBox()
            combo.setObjectName("CsvImportMapCombo")
            combo.setMinimumWidth(220)
            combo.setMaximumWidth(320)
            for field_key, translation_key in AVAILABLE_TARGET_FIELDS:
                combo.addItem(_t(translation_key), field_key)

            mapped_val = default_mapping.get(header, "(ignore)")
            idx = combo.findData(mapped_val)
            combo.setCurrentIndex(idx if idx >= 0 else 0)

            self._column_combos[header] = combo
            row_layout.addWidget(combo)
            row_layout.addStretch()

            self.mapping_layout.addWidget(row_widget)

        with batch_table_update(self.preview_table):
            self.preview_table.clear()
            self.preview_table.setColumnCount(len(headers))
            self.preview_table.setHorizontalHeaderLabels(headers)
            self.preview_table.setRowCount(len(preview_rows))

            for r_idx, row in enumerate(preview_rows):
                for c_idx, header in enumerate(headers):
                    self.preview_table.setItem(r_idx, c_idx, QTableWidgetItem(str(row.get(header, ""))))

    def _go_back(self) -> None:
        """Return to page 0."""
        self.stack.setCurrentWidget(self.page_choose)

    def _get_current_mapping(self) -> dict[str, str]:
        """Extract user-selected column mappings from combo boxes."""
        return {header: combo.currentData() for header, combo in self._column_combos.items()}

    def _start_import(self) -> None:
        """Validate mappings and run the import in a managed background thread."""
        if not self._selected_file or self._import_running:
            return

        mapping = self._get_current_mapping()

        # Check duplicate target mappings
        target_to_header: dict[str, str] = {}
        for header, target in mapping.items():
            if target and target not in ("(ignore)", "ignore"):
                if target in target_to_header:
                    field_label = target
                    for f_key, t_key in AVAILABLE_TARGET_FIELDS:
                        if f_key == target:
                            field_label = _t(t_key)
                            break
                    QMessageBox.warning(
                        self,
                        _t("common.validation_error"),
                        _t("import.duplicate_column", field=field_label),
                    )
                    return
                target_to_header[target] = header

        # Require Name (English) and Selling Price (and Barcode unless auto-generated)
        required = ["name_en", "price"]
        if not ConfigService.get("auto_generate_barcodes"):
            required.insert(0, "barcode")
        missing = [f for f in required if f not in target_to_header]
        if missing:
            missing_labels = []
            for f in missing:
                for f_key, t_key in AVAILABLE_TARGET_FIELDS:
                    if f_key == f:
                        missing_labels.append(_t(t_key))
                        break
            QMessageBox.warning(
                self,
                _t("common.validation_error"),
                _t("csv_import.missing_required_columns", fields=", ".join(missing_labels)),
            )
            return

        self._import_running = True
        self.btn_import.setEnabled(False)
        self.btn_back.setEnabled(False)
        self.btn_cancel_p1.setEnabled(False)
        self.btn_import.setText(_t("csv_import.importing"))
        self.progress_bar.setVisible(True)
        self.progress_bar.setMaximum(max(self._total_rows, 1))
        self.progress_bar.setValue(0)

        self._csv_worker = CsvImportWorker(
            self.import_service,
            self._selected_file,
            mapping=mapping,
            acting_user_id=self._acting_user_id,
            duplicate_mode=self.cmb_duplicate_mode.currentData() or "skip",
            create_missing_categories=self.chk_create_categories.isChecked(),
        )
        self._csv_worker.progress.connect(self._on_progress)
        self._csv_worker.result.connect(self._on_finished)
        self._csv_worker.error.connect(self._on_error)
        start_background_job(self._csv_worker)

    def _on_progress(self, current: int, total: int) -> None:
        if total > 0:
            self.progress_bar.setMaximum(total)
            self.progress_bar.setValue(current)
        else:
            self.progress_bar.setMaximum(0)

    def _on_finished(self, results: dict) -> None:
        self._import_running = False
        self._csv_worker = None
        self.progress_bar.setVisible(False)
        self.btn_back.setEnabled(True)
        self.btn_import.setEnabled(True)
        self.btn_cancel_p1.setEnabled(True)
        self.retranslate_ui()

        success = int(results.get("success", 0))
        updated = int(results.get("updated", 0))
        skipped = int(results.get("skipped", 0))
        failed = int(results.get("failed", 0))
        self._committed_changes = (success + updated) > 0
        errors = list(results.get("errors", []))
        warnings = list(results.get("warnings", []))
        self._last_failed_rows = list(results.get("failed_rows", []))

        self._stat_labels["success"][1].setText(str(success))
        self._stat_labels["updated"][1].setText(str(updated))
        self._stat_labels["skipped"][1].setText(str(skipped))
        self._stat_labels["failed"][1].setText(str(failed))

        self.result_label.setText(
            _t("csv_import.results_summary", success=success, updated=updated, skipped=skipped, failed=failed)
        )

        lines: list[str] = []
        if errors:
            lines.extend(errors)
        if warnings:
            if lines:
                lines.append("")
            lines.extend(warnings)
        if not lines:
            lines.append(_t("csv_import.no_errors"))
        self.errors_view.setPlainText("\n".join(lines))
        self.btn_export_errors.setVisible(bool(self._last_failed_rows))
        self.btn_export_errors.setEnabled(bool(self._last_failed_rows))

        self.stack.setCurrentWidget(self.page_results)

    def _on_error(self, error_msg: str) -> None:
        self._import_running = False
        self._csv_worker = None
        self.progress_bar.setVisible(False)
        self.btn_import.setEnabled(True)
        self.btn_back.setEnabled(True)
        self.btn_cancel_p1.setEnabled(True)
        self.retranslate_ui()
        QMessageBox.critical(
            self,
            _t("csv_import.import_failed_title"),
            _t("csv_import.import_failed_message", error=translate_error(error_msg)),
        )

    def _export_error_report(self) -> None:
        """Save failed rows with their error reasons as a UTF-8 BOM CSV."""
        if not self._last_failed_rows:
            return
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            _t("csv_import.save_error_report_title"),
            str(Path.home() / "import_failed_rows.csv"),
            _t("csv_import.filter_csv"),
        )
        if not file_path:
            return
        if not file_path.lower().endswith(".csv"):
            file_path = f"{file_path}.csv"
        try:
            saved = ImportService.export_failed_rows_csv(self._last_failed_rows, file_path)
            QMessageBox.information(self, _t("common.saved"), _t("csv_import.error_report_saved", path=str(saved)))
        except Exception as e:
            logger.error("Failed to save error report: %s", e)
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))

    def reject(self) -> None:
        """Prevent closing mid-import; refresh parent if rows already committed."""
        if self._import_running:
            return
        if self.stack.currentWidget() is self.page_results and self._committed_changes:
            super().accept()
            return
        super().reject()

    def closeEvent(self, event) -> None:
        """Ignore close mid-import; return Accepted if rows already committed."""
        if self._import_running:
            event.ignore()
            return
        if self.stack.currentWidget() is self.page_results and self._committed_changes:
            super().accept()
            event.accept()
            return
        super().closeEvent(event)
