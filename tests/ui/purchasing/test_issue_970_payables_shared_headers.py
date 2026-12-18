"""Qt UI regression tests for Issue #970 (UM-4 Payables PageHeader, DetailHeader, neutral totals)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QHeaderView

from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Role, Supplier, SupplierLedgerEntry, User
from cbpos.core.services.supplier_payable_service import SupplierPayableService
from cbpos.core.utils.error_messages import translate_error
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.components.detail_header import DetailHeader
from cbpos.ui.views.purchase_view import PurchaseView
from cbpos.ui.widgets.page_header import PageHeader
from cbpos.ui.widgets.table_helpers import NUMERIC_ALIGNMENT
from cbpos.ui.workers import PurchaseSuppliersLoadWorker

pytestmark = [pytest.mark.usefixtures("qapp"), pytest.mark.ui]


def test_issue_970_payables_list_uses_page_header_and_error_retry_state(db_session, qtbot, monkeypatch):
    """Payables list uses PageHeader and surfaces inline load errors with Retry without blocking (#970)."""
    view = PurchaseView()
    qtbot.addWidget(view)

    assert isinstance(view.payables_header, PageHeader)
    assert view.payables_header._title_label.text() == _t("purchase.payables_title")
    assert view.payables_header._subtitle_label.text() == _t("purchase.payables_subtitle")

    # Simulate failed background load
    view._on_payable_suppliers_loaded(view._payable_suppliers_gen, None, "connection refused")
    assert view.payable_list_error_banner.isHidden() is False
    assert view.lbl_payable_list_error.text() == _t(
        "purchase.payables_load_error",
        error=translate_error("connection refused"),
    )

    # Clicking Retry recovers cleanly when service returns data
    supplier = Supplier(company_name="Recovered Supplier", phone="0771112233", current_payable=Decimal("500.00"))
    db_session.add(supplier)
    db_session.commit()
    monkeypatch.setattr(PurchaseSuppliersLoadWorker, "start", PurchaseSuppliersLoadWorker.run)
    view.btn_payable_list_retry.click()
    assert view.lbl_payable_list_loading.isHidden() is True
    assert view.payable_list_error_banner.isHidden() is True
    assert view.payable_supplier_table.rowCount() >= 1


def test_issue_970_detail_header_semantic_meanings_and_neutral_footer_totals(db_session, qtbot):
    """DetailHeader shows danger Payable only when >0, neutral footer totals (C4), and stretched C3 ledger (#970)."""
    perm_view = Permission(code=Permissions.PURCHASE_VIEW)
    role = Role(name="PayableViewRole970", permissions=[perm_view])
    user = User(username="payable_view_user_970", pin_hash="h", role=role)
    overdue_sup = Supplier(
        company_name="Overdue Vendor Co",
        phone="0775551111",
        current_payable=Decimal("4200.00"),
        payment_terms=15,
    )
    zero_sup = Supplier(
        company_name="Settled Vendor Co",
        phone="0775552222",
        current_payable=Decimal("0.00"),
        payment_terms=15,
    )
    credit_sup = Supplier(
        company_name="Overpaid Vendor Co",
        phone="0775553333",
        current_payable=Decimal("-300.00"),
        payment_terms=15,
    )
    db_session.add_all([perm_view, role, user, overdue_sup, zero_sup, credit_sup])
    db_session.flush()

    now = datetime.now()
    db_session.add(
        SupplierLedgerEntry(
            supplier_id=overdue_sup.id,
            entry_type="PURCHASE",
            amount=Decimal("4200.00"),
            balance_after=Decimal("4200.00"),
            reference_doc="GRN-970-1",
            user_id=user.id,
            timestamp=now - timedelta(days=30),
        )
    )
    db_session.commit()

    view = PurchaseView()
    qtbot.addWidget(view)

    assert isinstance(view.payable_detail_header, DetailHeader)
    assert not hasattr(view, "payable_header")

    # C3 preserved: Description col 2 stretches; footer uses neutral PayableLedgerTotal (C4)
    assert view.payable_ledger_table.horizontalHeader().sectionResizeMode(2) == QHeaderView.ResizeMode.Stretch
    assert view.lbl_total_purchases.objectName() == "PayableLedgerTotal"
    assert view.lbl_total_payments.objectName() == "PayableLedgerTotal"
    assert view.lbl_closing.objectName() == "PayableLedgerClosing"

    # Both QSS files drop forced debit/credit total selectors and legacy hand-built header selectors
    for qss_name in ("dark.qss", "light.qss"):
        qss_text = (Config.BASE_DIR / "cbpos" / "ui" / "styles" / qss_name).read_text(encoding="utf-8")
        assert "#PayableLedgerDebit" not in qss_text
        assert "#PayableLedgerCredit" not in qss_text
        assert "#PayableHeaderCard" not in qss_text
        assert "#PayableBackBtn" not in qss_text

    # 1. Supplier with balance > 0 and overdue_days > 0 -> danger on both
    view.selected_payable_supplier = overdue_sup
    view._update_payable_header(overdue_sup)
    payable_lbl = view.payable_detail_header._metric_widgets["payable"][1]
    overdue_lbl = view.payable_detail_header._metric_widgets["overdue"][1]
    last_lbl = view.payable_detail_header._metric_widgets["last_payment"][1]
    assert payable_lbl.property("meaning") == "danger"
    assert overdue_lbl.property("meaning") == "danger"
    assert last_lbl.property("meaning") == "neutral"

    # Ledger C3 right alignment on numeric debit cell
    entries = SupplierPayableService.get_ledger(overdue_sup.id)
    view._populate_payable_ledger(entries, summary=SupplierPayableService.get_supplier_summary(overdue_sup.id))
    assert view.payable_ledger_table.item(0, 3).textAlignment() == int(NUMERIC_ALIGNMENT)

    # 2. Settled supplier (0.00) -> neutral payable and On time
    view.selected_payable_supplier = zero_sup
    view._update_payable_header(zero_sup)
    assert payable_lbl.property("meaning") == "neutral"
    assert overdue_lbl.property("meaning") == "neutral"
    assert overdue_lbl.text() == _t("purchase.overdue_none")

    # 3. Overpaid supplier (< 0) -> success payable ("Supplier owes you") and neutral overdue
    view.selected_payable_supplier = credit_sup
    view._update_payable_header(credit_sup)
    assert payable_lbl.property("meaning") == "success"
    assert "Supplier owes you" in payable_lbl.text()
    assert overdue_lbl.property("meaning") == "neutral"


def test_issue_970_permission_denied_and_reentry_clears_stale_detail_errors(db_session, qtbot, monkeypatch):
    """Permission-denied blocks mutation dialogs; detail error/re-entry resets cleanly (#970)."""
    sup_a = Supplier(company_name="Supplier Alpha 970", current_payable=Decimal("500.00"))
    sup_b = Supplier(company_name="Supplier Beta 970", current_payable=Decimal("0.00"))
    db_session.add_all([sup_a, sup_b])
    db_session.commit()

    view = PurchaseView()
    qtbot.addWidget(view)

    # Simulate failed detail load while switching to detail for Supplier A
    view._payable_detail_gen += 1
    view._payable_detail_switch_gen = view._payable_detail_gen
    view._last_requested_payable_supplier_id = sup_a.id
    view._on_payable_detail_loaded(view._payable_detail_gen, None, "db offline")
    assert view.payable_stack.currentIndex() == 1
    assert view.payable_detail_error_banner.isHidden() is False
    assert view.payable_detail_header._title_label.text() == "---"

    # Navigating back clears error banner and returns to list
    view.btn_payable_back.click()
    assert view.payable_stack.currentIndex() == 0
    assert view.payable_detail_error_banner.isHidden() is True

    # Re-entering for Supplier B succeeds and clears stale banners
    summary_b = SupplierPayableService.get_supplier_summary(sup_b.id)
    view._payable_detail_gen += 1
    view._payable_detail_switch_gen = view._payable_detail_gen
    view._on_payable_detail_loaded(
        view._payable_detail_gen,
        {"supplier": sup_b, "summary": summary_b, "entries": []},
        "",
    )
    assert view.payable_stack.currentIndex() == 1
    assert view.payable_detail_error_banner.isHidden() is True
    assert view.payable_detail_header._title_label.text() == "Supplier Beta 970"

    # Permission denied blocks make_payment and adjust_payable cleanly
    monkeypatch.setattr("cbpos.ui.views.purchase_view.check_permission_with_override", lambda _p, _w: None)
    with (
        patch("cbpos.ui.dialogs.supplier_payment_dialog.SupplierPaymentDialog") as pay_dlg,
        patch("cbpos.ui.views.purchase_view.QInputDialog.getText") as adj_prompt,
    ):
        view.btn_make_payment.click()
        view.btn_adjust_payable.click()
        pay_dlg.assert_not_called()
        adj_prompt.assert_not_called()


def test_issue_970_retranslate_updates_ledger_footer_and_expands_metric_cards(db_session, qtbot):
    """Switching EN->SI->TA re-translates ledger dates/footer and resizes DetailHeader metric cards (#970)."""
    perm_view = Permission(code=Permissions.PURCHASE_VIEW)
    role = Role(name="PayableRetranslateRole970", permissions=[perm_view])
    user = User(username="payable_retrans_user_970", pin_hash="h", role=role)
    supplier = Supplier(
        company_name="Lanka Spice Traders",
        phone="0779998877",
        current_payable=Decimal("42500.00"),
        payment_terms=30,
    )
    db_session.add_all([perm_view, role, user, supplier])
    db_session.flush()
    now = datetime.now()
    db_session.add(
        SupplierLedgerEntry(
            supplier_id=supplier.id,
            entry_type="PURCHASE",
            amount=Decimal("42500.00"),
            balance_after=Decimal("42500.00"),
            reference_doc="GRN-970-RETRANS",
            user_id=user.id,
            timestamp=now - timedelta(days=45),
        )
    )
    db_session.commit()

    prev_lang = get_language()
    try:
        view = PurchaseView()
        qtbot.addWidget(view)
        view.resize(1366, 768)
        view.tabs.setCurrentIndex(view.TAB_PAYABLES)
        view.show()
        qtbot.waitExposed(view)

        entries = SupplierPayableService.get_ledger(supplier.id)
        summary = SupplierPayableService.get_supplier_summary(supplier.id)
        db_session.refresh(supplier)
        db_session.expunge(supplier)
        view._payable_detail_gen += 1
        view._payable_detail_switch_gen = view._payable_detail_gen
        view._on_payable_detail_loaded(
            view._payable_detail_gen,
            {"supplier": supplier, "summary": summary, "entries": entries},
            "",
        )

        for lang in ("en", "si", "ta"):
            set_language(lang)
            qtbot.waitUntil(
                lambda: (
                    view.lbl_total_purchases.text().startswith(_t("purchase.purchases_label"))
                    and all(
                        title_lbl.parentWidget().width() >= title_lbl.parentWidget().sizeHint().width()
                        and val_lbl.width() >= val_lbl.sizeHint().width()
                        and val_lbl.height() >= val_lbl.sizeHint().height()
                        for title_lbl, val_lbl in view.payable_detail_header._metric_widgets.values()
                    )
                ),
                timeout=2000,
            )
            assert view.lbl_total_payments.text().startswith(_t("purchase.payments_label"))
            assert view.lbl_closing.text().startswith(_t("purchase.closing_label"))
    finally:
        set_language(prev_lang)
