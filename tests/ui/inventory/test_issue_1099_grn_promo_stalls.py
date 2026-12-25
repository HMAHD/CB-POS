"""Regression tests for #1099 (Batch U2.10): GRN FormCard, PromotionDialog & IMKClient stalls."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QApplication, QVBoxLayout

from cbpos.core.models import AuditLog
from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.promotion_service import PromotionService
from cbpos.ui.dialogs.payment_dialog import PaymentDialog
from cbpos.ui.dialogs.promotion_dialog import PromotionDialog
from cbpos.ui.views.credit_book_view import CreditBookView
from cbpos.ui.views.promotion_view import PromotionView

pytestmark = pytest.mark.usefixtures("qapp")

_ROOT = Path(__file__).resolve().parents[3]


def test_issue_1099_qss_formcard_sibling_cards_and_datetime_rules():
    dark = (_ROOT / "cbpos" / "ui" / "styles" / "dark.qss").read_text(encoding="utf-8")
    light = (_ROOT / "cbpos" / "ui" / "styles" / "light.qss").read_text(encoding="utf-8")

    required = [
        "QFrame#FormCard QLabel",
        "QFrame#FormCard QStackedWidget",
        "QFrame#FormCard QWidget#GrnPoFieldContainer",
        "QFrame#FormCard QStackedWidget > QWidget",
        "QDateTimeEdit::drop-down",
        "QDateTimeEdit::down-arrow",
        "QPushButton#PromoQuickDayBtn",
        "QFrame#PromotionOverlapBanner",
        "QFrame#StatementHeaderCard QLabel",
        "QFrame#AdjustHeaderCard QLabel",
        "QFrame#LoyaltyOverviewCard QLabel",
        "QFrame#AutosaveRecoveryCard QLabel",
        "QFrame#FingerprintCard QLabel",
        "QFrame#PaymentLoyaltyFrame QLabel",
    ]
    for name, qss in (("dark.qss", dark), ("light.qss", light)):
        for selector in required:
            assert selector in qss, f"Missing {selector!r} in {name}"


def test_issue_1099_grn_empty_copy_says_grn_not_purchase_order():
    en = json.loads((_ROOT / "cbpos" / "i18n" / "en.json").read_text(encoding="utf-8"))
    title = en["purchase"]["empty_grn_items_title"]
    assert "GRN" in title
    assert "purchase order" not in title.lower()


def test_issue_1099_promotion_dialog_layout_units_and_single_overlap_check(db_session):
    with patch.object(PromotionService, "find_overlapping", return_value=[]) as mock_overlap:
        dlg = PromotionDialog()
        try:
            assert dlg.minimumWidth() >= 540
            for btn in (dlg.btn_all_days, dlg.btn_weekdays, dlg.btn_weekend):
                assert btn.objectName() == "PromoQuickDayBtn"
                assert btn.maximumHeight() > 26

            # Daily hours container is a 2-row QVBoxLayout so checkbox never collides into time edit
            assert isinstance(dlg.daily_box.layout(), QVBoxLayout)

            # Value unit cue updates between % and currency symbol
            pct_idx = dlg.type_combo.findData("PERCENTAGE")
            fix_idx = dlg.type_combo.findData("FIXED_AMOUNT")
            dlg.type_combo.setCurrentIndex(pct_idx)
            assert "%" in dlg.lbl_value_unit.text()
            dlg.type_combo.setCurrentIndex(fix_idx)
            assert "%" not in dlg.lbl_value_unit.text()
            assert dlg.lbl_value_unit.text().strip() != ""

            # Trimmed name in get_data()
            dlg.name_input.setText("  Happy Hour  ")
            assert dlg.get_data()["name"] == "Happy Hour"

            # Clicking a day preset button must NOT fire 7 back-to-back overlap queries
            mock_overlap.reset_mock()
            dlg.btn_weekdays.click()
            dlg._overlap_timer.stop()
            dlg.check_overlap()
            QApplication.processEvents()
            assert mock_overlap.call_count <= 1
        finally:
            dlg.deleteLater()


def test_issue_1099_promotion_audit_includes_daily_window_and_strips_name(db_session, monkeypatch):
    from cbpos.core.models import User
    from cbpos.core.services.auth_service import AuthService

    user = User(username="promo_audit_1099", pin_hash="x", is_active=True)
    db_session.add(user)
    db_session.flush()
    monkeypatch.setattr(AuthService, "get_current_user", staticmethod(lambda: user))
    svc = PromotionService()
    now = datetime.now()
    promo = svc.create_promotion(
        name="  Tea Promo  ",
        type="PERCENTAGE",
        value=Decimal("10"),
        start_time=now,
        end_time=now + timedelta(days=3),
        daily_start=time(14, 0),
        daily_end=time(17, 0),
    )
    assert promo.name == "Tea Promo"

    logs = db_session.query(AuditLog).filter_by(action="PROMOTION_CREATE").order_by(AuditLog.id.desc()).all()
    assert logs
    details = logs[0].details or ""
    assert "daily_start" in details
    assert "daily_end" in details


def test_issue_1099_management_views_support_load_on_init_false(db_session):
    with patch.object(CreditBookView, "load_customers", MagicMock()) as mock_cb:
        cb = CreditBookView(load_on_init=False)
        try:
            mock_cb.assert_not_called()
        finally:
            cb.deleteLater()

    with patch.object(PromotionView, "load_promotions", MagicMock()) as mock_pr:
        pr = PromotionView(load_on_init=False)
        try:
            mock_pr.assert_not_called()
        finally:
            pr.deleteLater()


def test_issue_1099_payment_dialog_lazy_loads_customers_on_credit_only(db_session):
    with patch.object(CustomerService, "get_all_customers", return_value=[]) as mock_cust:
        dlg = PaymentDialog(Decimal("100.00"), customer=None)
        try:
            mock_cust.assert_not_called()
            dlg.ensure_customers_loaded()
            mock_cust.assert_called_once()
            dlg.ensure_customers_loaded()
            mock_cust.assert_called_once()
        finally:
            dlg.deleteLater()
