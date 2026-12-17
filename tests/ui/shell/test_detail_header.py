"""Tests for the shared DetailHeader component and removal of ad-hoc Payables/Credit title QSS rules (#964)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QPushButton

from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.components.detail_header import ALLOWED_MEANINGS, DetailHeader, MetricSpec
from cbpos.ui.widgets.page_header import PageHeader

REPO_ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.usefixtures("qapp")


def _cleanup(widget, qapp) -> None:
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


class TestDetailHeader:
    def test_navigation_identity_and_back_signal_click_and_keyboard(self, qtbot, qapp):
        header = DetailHeader()
        header.set_back_text("Back to Suppliers")
        header.set_title("Ceylon Foods (Pvt) Ltd")
        header.set_subtitle("+94 77 123 4567")
        header.set_badge("SUPPLIER LEDGER")
        qtbot.addWidget(header)
        header.show()

        assert header.objectName() == "DetailHeader"
        assert header._back_btn.objectName() == "DetailHeaderBackBtn"
        assert header._title_label.text() == "Ceylon Foods (Pvt) Ltd"
        assert not header._subtitle_label.isHidden()
        assert not header._badge_label.isHidden()

        with qtbot.waitSignal(header.back_clicked, timeout=1000):
            qtbot.mouseClick(header._back_btn, Qt.MouseButton.LeftButton)

        header._back_btn.setFocus()
        with qtbot.waitSignal(header.back_clicked, timeout=1000):
            qtbot.keyClick(header._back_btn, Qt.Key.Key_Space)

        header.set_subtitle("")
        header.set_badge("")
        assert header._subtitle_label.isHidden()
        assert header._badge_label.isHidden()
        _cleanup(header, qapp)

    def test_metrics_drive_semantic_qss_properties_and_reject_invalid_meaning(self, qapp):
        header = DetailHeader()
        header.set_metrics(
            [
                MetricSpec(key="balance", label="Total Payable", value="Rs. 45,000.00", meaning="danger"),
                MetricSpec(key="credit", label="Advance Credit", value="Rs. 5,000.00", meaning="success"),
                MetricSpec(key="last", label="Last Payment", value="2026-12-10", meaning="neutral"),
            ]
        )

        val_labels = {lbl.property("metric_key"): lbl for lbl in header.findChildren(QLabel, "DetailHeaderMetricValue")}
        assert set(val_labels) == {"balance", "credit", "last"}
        assert val_labels["balance"].property("meaning") == "danger"
        assert val_labels["credit"].property("meaning") == "success"
        assert val_labels["last"].property("meaning") == "neutral"

        header.update_metric("balance", "Rs. 0.00", meaning="success")
        assert val_labels["balance"].text() == "Rs. 0.00"
        assert val_labels["balance"].property("meaning") == "success"

        with pytest.raises(ValueError, match="meaning"):
            MetricSpec(key="bad", label="Bad", value="0", meaning="magenta")
        with pytest.raises(ValueError, match="meaning"):
            header.update_metric("balance", "0", meaning="invalid")
        assert "neutral" in ALLOWED_MEANINGS
        _cleanup(header, qapp)

    def test_actions_and_focus_order_and_theme_refresh(self, qtbot, qapp):
        header = DetailHeader()
        header.set_back_text("Back")
        header.set_title("Detail")
        btn_pay = QPushButton("Record Payment")
        btn_adj = QPushButton("Adjust Balance")
        header.add_action(btn_pay)
        header.add_action(btn_adj)
        qtbot.addWidget(header)
        header.resize(1200, 140)
        header.show()
        qapp.processEvents()

        assert header.action_count() == 2
        assert header._back_btn.x() < btn_pay.x() < btn_adj.x()

        previous = ThemeService.current_theme
        try:
            ThemeService.apply_theme("Light")
            assert not header._back_btn.icon().isNull()
            ThemeService.apply_theme("Dark")
            assert not header._back_btn.icon().isNull()
        finally:
            ThemeService.apply_theme(previous)

        header.clear_actions()
        qapp.processEvents()
        assert header.action_count() == 0
        _cleanup(header, qapp)

    @pytest.mark.parametrize("lang", ["en", "si", "ta"])
    def test_trilingual_header_fits_1366x768_without_clipping(self, qapp, lang):
        prev = get_language()
        try:
            set_language(lang)
            header = DetailHeader()
            header.set_back_text(_t("purchase.payables_back"))
            header.set_title("Lanka Distributors & Logistics (Pvt) Ltd")
            header.set_subtitle("+94 11 234 5678")
            header.set_badge(_t("purchase.payables_title"))
            header.set_metrics(
                [
                    MetricSpec("balance", _t("purchase.payable_header_payable"), "Rs. 125,000.00", "danger"),
                    MetricSpec("last", _t("common.date"), "2026-12-17", "neutral"),
                ]
            )
            btn_pay = QPushButton(_t("purchase.btn_make_payment"))
            btn_adj = QPushButton(_t("purchase.btn_adjust_balance"))
            header.add_action(btn_pay)
            header.add_action(btn_adj)
            header.resize(1300, header.sizeHint().height())
            header.show()
            qapp.processEvents()

            assert header.sizeHint().width() <= 1366
            assert header._title_label.width() > 0
            assert btn_pay.width() >= btn_pay.sizeHint().width()
            assert btn_adj.width() >= btn_adj.sizeHint().width()
            _cleanup(header, qapp)
        finally:
            set_language(prev)

    def test_no_raw_hex_or_one_off_payable_credit_title_selectors(self, db_session, qapp):
        for rel in (
            "cbpos/ui/widgets/page_header.py",
            "cbpos/ui/components/detail_header.py",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            assert re.findall(r"#[0-9A-Fa-f]{6}\b", src) == [], f"Raw hex found in {rel}"

        for qss_rel in ("cbpos/ui/styles/dark.qss", "cbpos/ui/styles/light.qss"):
            qss_text = (REPO_ROOT / qss_rel).read_text(encoding="utf-8")
            assert "PayablePageTitle" not in qss_text
            assert "CreditPageTitle" not in qss_text
            assert "QFrame#DetailHeader" in qss_text
            assert 'QLabel#DetailHeaderMetricValue[meaning="danger"]' in qss_text

        purchase_src = (REPO_ROOT / "cbpos/ui/views/purchase_view.py").read_text(encoding="utf-8")
        assert "PayablePageTitle" not in purchase_src

        from cbpos.ui.views.purchase_view import PurchaseView

        view = PurchaseView()
        assert not hasattr(view, "_page_header")
        assert isinstance(view.payables_header, PageHeader)
        _cleanup(view, qapp)
