"""Regression tests for #1093 (Batch U2.6): Settings pages UI/UX overhaul."""

from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t, set_language
from cbpos.ui.views.data_safety.maintenance_tab import MaintenanceTabWidget
from cbpos.ui.views.settings_pages.hardware import HardwarePage
from cbpos.ui.views.settings_pages.network import NetworkPage
from cbpos.ui.views.settings_pages.receipt import ReceiptPage
from cbpos.ui.views.settings_pages.sales_tax import SalesTaxPage
from cbpos.ui.views.settings_pages.shop_info import ShopInfoPage
from cbpos.ui.views.settings_pages.system import SystemPage
from cbpos.ui.views.settings_view import SettingsView
from cbpos.ui.widgets.loading_overlay import LoadingOverlay
from cbpos.ui.widgets.receipt_preview_widget import ReceiptPreviewWidget
from cbpos.ui.workers import NetworkSchemaInspectionResult

pytestmark = pytest.mark.usefixtures("qapp")


def test_issue_1093_receipt_preview_not_clipped_and_no_duplicate_title(qapp, db_session):
    prev_handler = ThemeService._set_stylesheet
    prev_theme = ThemeService.current_theme
    prev_stylesheet = qapp.styleSheet()
    ThemeService.set_stylesheet_handler(lambda css: qapp.setStyleSheet(css))
    sv = SettingsView()
    try:
        sv.switch_page(4)
        page: ReceiptPage = sv.pages[4]
        for theme in ("Dark", "Light"):
            ThemeService.apply_theme(theme)
            sv.resize(1366, 768)
            sv.show()
            QApplication.processEvents()
            QApplication.processEvents()
            browser = page._preview._browser
            assert browser.height() >= 350, f"Receipt preview collapsed to {browser.height()}px in {theme}"
            assert browser.verticalScrollBar().maximum() == 0, (
                f"Receipt preview internally clipped ({browser.verticalScrollBar().maximum()}px) in {theme}"
            )
        assert page._preview._lbl_title.isHidden()
        page.input_logo_path.setText("")
        assert not page.btn_clear_logo.isEnabled()
        page.input_logo_path.setText("/tmp/logo.png")
        assert page.btn_clear_logo.isEnabled()
    finally:
        sv.close()
        sv.deleteLater()
        ThemeService.set_stylesheet_handler(prev_handler)
        ThemeService.current_theme = prev_theme
        qapp.setStyleSheet(prev_stylesheet)

    standalone = ReceiptPreviewWidget()
    try:
        assert not standalone._lbl_title.isHidden()
        set_language("si")
        assert "Receipt Preview" not in standalone._lbl_title.text()
    finally:
        set_language("en")
        standalone.deleteLater()


def test_issue_1093_network_progressive_stepper_and_invalidation(db_session, monkeypatch):
    monkeypatch.setattr(
        "cbpos.ui.views.settings_pages.network.QMessageBox.information",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "cbpos.ui.views.settings_pages.network.QMessageBox.critical",
        lambda *args, **kwargs: None,
    )
    page = NetworkPage()
    try:
        assert page.database_card.isHidden()
        assert page.confirm_card.isHidden()
        assert not page.database_card.isEnabled()
        assert not page.confirm_card.isEnabled()

        # Step 1 passes with empty schema -> show Step 2 only, keep Step 3 hidden
        empty_res = NetworkSchemaInspectionResult(status="empty", error_message=None)
        page._on_connection_test_finished(True, "ok", "postgresql+psycopg2://u:p@h/d", empty_res)
        assert not page.database_card.isHidden()
        assert page.database_card.isEnabled()
        assert page.confirm_card.isHidden()
        assert not page.confirm_card.isEnabled()

        # Editing any Step 1 field resets state & re-hides Steps 2 and 3
        page.input_host.setText("10.0.0.9")
        assert page.connection_tested is False
        assert not page.btn_migrate.isEnabled()
        assert page.database_card.isHidden()
        assert page.confirm_card.isHidden()

        # Step 1 passes with ok schema -> show both Step 2 and Step 3
        ok_res = NetworkSchemaInspectionResult(status="ok", error_message=None)
        page._on_connection_test_finished(True, "ok", "postgresql+psycopg2://u:p@h/d", ok_res)
        assert not page.database_card.isHidden()
        assert not page.confirm_card.isHidden()
        assert page.confirm_card.isEnabled()

        # Schema inspection error hides prior buttons, disables migrate, sets error badge
        err_res = NetworkSchemaInspectionResult(status="error", error_message="boom")
        page._on_connection_test_finished(True, "ok", "postgresql+psycopg2://u:p@h/d", err_res)
        assert page.lbl_step2_badge.property("stepState") == "error"
        assert not page.btn_migrate.isEnabled()
        assert page.btn_copy_data.isHidden()
        assert page.btn_start_empty.isHidden()
        assert page.btn_make_main_update.isHidden()
        assert page.confirm_card.isHidden()

        # Stale in-flight worker completion is ignored after Step 1 edit
        stale_seq = page._connection_test_seq
        page.input_dbname.setText("other_db")
        page._on_connection_test_finished(True, "ok", "postgresql+psycopg2://u:p@h/old", ok_res, _seq=stale_seq)
        assert not page.connection_tested
        assert page.database_card.isHidden()

        # load() resets prior connection_tested state and hides Steps 2 & 3
        page._on_connection_test_finished(True, "ok", "postgresql+psycopg2://u:p@h/d", ok_res)
        assert page.connection_tested is True
        page.load({"db_mode": "standalone", "terminal_mode": "standalone"})
        assert page.connection_tested is False
        assert page.database_card.isHidden()
        assert page.confirm_card.isHidden()
    finally:
        page.deleteLater()


@pytest.mark.parametrize("lang", ["si", "ta"])
def test_issue_1093_network_mode_switch_works_in_si_and_ta(db_session, lang):
    set_language(lang)
    page = NetworkPage()
    try:
        page.load({"db_mode": "standalone", "terminal_mode": "standalone"})
        assert page.lbl_warning.isHidden()
        assert page.lbl_sync_port_hint.isHidden()
        net_idx = page.cmb_db_mode.findData("Network")
        assert net_idx >= 0
        page.cmb_db_mode.setCurrentIndex(net_idx)
        assert page.lbl_status_title.text() == _t("settings.network.network_mode_title")
        assert not page.lbl_warning.isHidden()
    finally:
        set_language("en")
        page.deleteLater()


def test_issue_1093_terminal_id_syncs_between_documents_and_network(db_session):
    sv = SettingsView()
    try:
        doc_page = sv.pages[sv.DOCUMENTS_PAGE]
        net_page = sv.pages[sv.NETWORK_PAGE]
        doc_page.input_terminal_id.setText("till-09")
        assert net_page.input_terminal_id.text() == "till-09"
        assert doc_page.save()["terminal_id"] == "TILL-09"
        assert net_page.save()["terminal_id"] == "TILL-09"
        doc_page.input_fmt_sale.setText("INV-{terminal}-{seq:05d}")
        net_page.input_terminal_id.setText("MAIN-01")
        assert doc_page.input_terminal_id.text() == "MAIN-01"
        assert "MAIN01" in doc_page._fmt_fields[0][2].text()
    finally:
        sv.deleteLater()


def test_issue_1093_qss_receipt_preview_transparency_and_contrast():
    root = Path(__file__).resolve().parents[3]
    dark = (root / "cbpos" / "ui" / "styles" / "dark.qss").read_text(encoding="utf-8")
    light = (root / "cbpos" / "ui" / "styles" / "light.qss").read_text(encoding="utf-8")

    for name, qss in (("dark.qss", dark), ("light.qss", light)):
        assert "QWidget#SettingsContent QTextBrowser#ReceiptPreviewBrowser" in qss, name
        assert "QRadioButton {" in qss, name
        assert "QFrame#NetworkCard QLabel" in qss, name

    assert (
        "QTabBar::tab:selected {\n    background: {{ACCENT}};\n    border-color: {{ACCENT}};\n    color: {{ON_ACCENT}};"
        in dark
    )
    assert "color: {{ON_ACCENT}};" in dark.split("QPushButton#BtnMigrate {")[1].split("\n}")[0]


def test_issue_1093_sibling_settings_dependent_fields_and_focus(db_session):
    st = SalesTaxPage()
    try:
        st.chk_enable_loyalty.setChecked(False)
        st.spin_points_ratio.setValue(0)
        st.spin_point_value.setValue(0)
        st.spin_min_redeem.setValue(0)
        st.validate()
        assert not st._lbl_points_ratio.isEnabled()
    finally:
        st.deleteLater()

    hw = HardwarePage()
    try:
        hw.chk_auto_cut.setChecked(False)
        assert not hw.combo_cut_type.isEnabled()
        assert not hw.spin_feed_lines.isEnabled()
        assert hw.spin_feed_lines.maximumWidth() == 200
    finally:
        hw.deleteLater()

    si = ShopInfoPage()
    try:
        si.chk_auto_report.setChecked(False)
        assert not si.time_auto_report.isEnabled()
        assert not si.input_admin_email.isEnabled()
    finally:
        si.deleteLater()

    sy = SystemPage()
    try:
        sy.chk_auto_backup.setChecked(False)
        assert not sy.spin_retention.isEnabled()
        assert sy.spin_retention.maximumWidth() == 200
    finally:
        sy.deleteLater()

    set_language("si")
    try:
        mt = MaintenanceTabWidget(LoadingOverlay(None))
        try:
            mt.retranslate_ui()
            texts = " ".join(lbl.text() for lbl in mt.findChildren(type(mt.lbl_db_size_label)))
            assert "SQLite Storage" not in texts
            assert "Catalog Items" not in texts
        finally:
            mt.deleteLater()
    finally:
        set_language("en")
