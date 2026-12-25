"""Regression tests for #1099 (Batch U2.10): GRN FormCard, PromotionDialog & IMKClient stalls."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QVBoxLayout

from cbpos.core.models import AuditLog, Customer, PaymentMethod, Promotion, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.promotion_service import PromotionService
from cbpos.core.utils.audit_format import format_audit_details
from cbpos.ui.dialogs.payment_dialog import PaymentDialog
from cbpos.ui.dialogs.promotion_dialog import PromotionDialog
from cbpos.ui.views import promotion_view as promotion_view_module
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
        "QDateEdit::drop-down,\nQDateTimeEdit::drop-down",
        "QDateEdit::down-arrow,\nQDateTimeEdit::down-arrow",
        "QTimeEdit::up-button,\nQTimeEdit::down-button",
        "QPushButton#PromoQuickDayBtn",
        "QFrame#PromotionOverlapBanner",
        "QFrame#StatementHeaderCard QLabel",
        "QFrame#StatementHeaderCard QLabel#StatementCustId",
        "QFrame#AdjustHeaderCard QLabel",
        "QFrame#LoyaltyOverviewCard QLabel",
        "QFrame#AutosaveRecoveryCard QLabel",
        "QFrame#FingerprintCard QLabel",
        "QFrame#PaymentLoyaltyFrame QLabel",
        "{{WARNING_TEXT}}",
    ]
    for name, qss in (("dark.qss", dark), ("light.qss", light)):
        for selector in required:
            assert selector in qss, f"Missing {selector!r} in {name}"
    assert "border: 1px solid {{WARNING_BG}};\n    border-radius: 6px;\n}\n\nQFrame#PromotionOverlapBanner" not in light


def test_issue_1099_grn_empty_copy_says_grn_not_purchase_order():
    en = json.loads((_ROOT / "cbpos" / "i18n" / "en.json").read_text(encoding="utf-8"))
    title = en["purchase"]["empty_grn_items_title"]
    assert "GRN" in title
    assert "purchase order" not in title.lower()


def test_issue_1099_promotion_dialog_layout_units_and_single_overlap_check(db_session, qtbot):
    with patch.object(PromotionService, "find_overlapping", return_value=[]) as mock_overlap:
        dlg = PromotionDialog()
        try:
            assert dlg.minimumWidth() >= 680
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
            assert not dlg.lbl_value_unit.isHidden()
            dlg.type_combo.setCurrentIndex(fix_idx)
            assert "%" not in dlg.lbl_value_unit.text()
            assert dlg.lbl_value_unit.text().strip() != ""

            # Trimmed name in get_data()
            dlg.name_input.setText("  Happy Hour  ")
            assert dlg.get_data()["name"] == "Happy Hour"

            # Clicking a day preset button arms the debounce timer and fires exactly 1 query
            mock_overlap.reset_mock()
            dlg._overlap_timer.setInterval(20)
            dlg.btn_weekdays.click()
            assert dlg._overlap_timer.isActive()
            qtbot.waitUntil(lambda: not dlg._overlap_timer.isActive(), timeout=1000)
            assert mock_overlap.call_count == 1

            # Closing the dialog stops any pending overlap timer
            dlg.btn_weekend.click()
            assert dlg._overlap_timer.isActive()
            dlg.reject()
            assert not dlg._overlap_timer.isActive()
        finally:
            dlg.deleteLater()


def test_issue_1099_promotion_dialog_bogo_hides_unit_and_refreshes_icon(db_session):
    now = datetime.now()
    legacy = Promotion(
        name="Legacy BOGO",
        type="BOGO",
        value=Decimal("0"),
        start_time=now,
        end_time=now + timedelta(days=1),
    )
    db_session.add(legacy)
    db_session.flush()

    dlg = PromotionDialog(promotion=legacy)
    try:
        assert dlg.lbl_value_unit.isHidden()
        dlg._refresh_theme_icons()
        pm = dlg.lbl_overlap_icon.pixmap()
        assert pm is not None and not pm.isNull()
    finally:
        dlg.deleteLater()


def test_issue_1099_promotion_audit_includes_daily_window_and_strips_name(db_session, monkeypatch):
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

    create_log = db_session.query(AuditLog).filter_by(action="PROMOTION_CREATE").order_by(AuditLog.id.desc()).first()
    assert create_log is not None
    formatted_create = format_audit_details("PROMOTION_CREATE", create_log.details)
    assert "14:00" in formatted_create
    assert "17:00" in formatted_create

    svc.update_promotion(promo.id, daily_start=None, daily_end=None)
    update_log = db_session.query(AuditLog).filter_by(action="PROMOTION_UPDATE").order_by(AuditLog.id.desc()).first()
    assert update_log is not None
    formatted_update = format_audit_details("PROMOTION_UPDATE", update_log.details)
    assert "14:00" in formatted_update
    assert "17:00" in formatted_update


def test_issue_1099_promotion_view_permission_denial_reverts_checkbox(db_session, monkeypatch):
    now = datetime.now()
    promo = Promotion(
        name="Guard Promo",
        type="PERCENTAGE",
        value=Decimal("10"),
        start_time=now - timedelta(days=1),
        end_time=now + timedelta(days=5),
        is_active=True,
    )
    db_session.add(promo)
    db_session.flush()

    promo_id = promo.id
    monkeypatch.setattr(promotion_view_module, "check_permission_with_override", lambda *_a, **_k: None)
    view = PromotionView()
    try:
        item = view.table.item(0, 7)
        assert item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked)
        QApplication.processEvents()
        assert item.checkState() == Qt.CheckState.Checked
        db_session.expire_all()
        assert db_session.get(Promotion, promo_id).is_active is True

        with patch.object(promotion_view_module, "PromotionDialog") as mock_dlg:
            view.add_promotion()
            view._edit_promotion_row(0)
            mock_dlg.assert_not_called()
        view._toggle_promotion_active(0)
        view._delete_promotion_row(0)
        assert db_session.get(Promotion, promo_id) is not None
    finally:
        view.deleteLater()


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


def test_issue_1099_credit_book_search_debounce_and_instant_clear(db_session, qtbot):
    with patch.object(CreditBookView, "filter_customers", MagicMock()) as mock_filter:
        cb = CreditBookView(load_on_init=False)
        try:
            cb._search_timer.setInterval(20)
            cb.search_input.setText("kam")
            assert cb._search_timer.isActive()
            mock_filter.assert_not_called()
            qtbot.waitUntil(lambda: not cb._search_timer.isActive(), timeout=1000)
            mock_filter.assert_called_once_with("kam")

            mock_filter.reset_mock()
            cb.search_input.setText("")
            assert not cb._search_timer.isActive()
            mock_filter.assert_called_once_with("")
        finally:
            cb.deleteLater()


def test_issue_1099_payment_dialog_lazy_loads_customers_on_credit_only(db_session):
    credit_method = PaymentMethod(name="CREDIT", kind="credit", is_active=True)
    with patch.object(CustomerService, "get_all_customers", return_value=[]) as mock_cust:
        dlg = PaymentDialog(Decimal("100.00"), customer=None)
        try:
            mock_cust.assert_not_called()
            dlg.select_method(credit_method)
            mock_cust.assert_called_once()
            dlg.ensure_customers_loaded()
            mock_cust.assert_called_once()
        finally:
            dlg.deleteLater()

    cust = Customer(name="Known Buyer", phone="0771234567")
    db_session.add(cust)
    db_session.flush()
    with patch.object(CustomerService, "get_all_customers", return_value=[]) as mock_cust2:
        dlg2 = PaymentDialog(Decimal("100.00"), customer=cust)
        try:
            dlg2.select_method(credit_method)
            mock_cust2.assert_not_called()
            assert dlg2.cmb_customer.currentData() == cust.id
        finally:
            dlg2.deleteLater()
