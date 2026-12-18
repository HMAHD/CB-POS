"""Regression tests for Issue #968: focused responsive New GRN form & 10-col layout."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QDate, QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, Role, Supplier, Unit, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.purchase_view import PurchaseView

pytestmark = [pytest.mark.usefixtures("qapp"), pytest.mark.ui]


def _seed_po_and_catalog(db_session):
    perm = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_CREATE_PO).first()
    if perm is None:
        perm = Permission(code=Permissions.PURCHASE_CREATE_PO)
        db_session.add(perm)
        db_session.flush()
    role = Role(name="GrnFocusRole", permissions=[perm])
    user = User(username="grn_focus_user", pin_hash="hash", role=role)
    sup = Supplier(company_name="Focused GRN Supplier")
    box = Unit(name="box", abbreviation="box", decimal_places=0)
    pcs = Unit(name="pcs", abbreviation="pcs", decimal_places=0)
    db_session.add_all([role, user, sup, box, pcs])
    db_session.flush()

    prod = Product(
        name_en="Ceylon Cinnamon Quills 500g",
        barcode="CIN500",
        price=Decimal("1200.00"),
        cost=Decimal("850.00"),
        stock_qty=Decimal("10.000"),
        unit_id=pcs.id,
        purchase_unit_id=box.id,
        purchase_factor=Decimal("12.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.commit()

    po = PurchaseOrderService.create_purchase_order(
        sup.id,
        user.id,
        [{"product_id": prod.id, "qty_ordered": Decimal("24"), "expected_cost": Decimal("820.00")}],
        status="ORDERED",
    )
    return user, sup, prod, po


def test_issue_968_responsive_header_reflows_2col_and_1col(db_session, qtbot):
    """GRN header card reflows cleanly via real resize between 2 columns (>=820px) and 1 column (<820px)."""
    view = PurchaseView()
    qtbot.addWidget(view)
    view.show_new_grn_form()
    view.resize(1120, 700)
    view.show()
    qtbot.waitExposed(view)

    assert view.minimumSizeHint().width() < 820
    qtbot.waitUntil(lambda: view._grn_header_columns == 2, timeout=2000)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view.supplier_combo))[:2] == (0, 1)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view.invoice_input))[:2] == (0, 3)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view.date_input))[:2] == (1, 1)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view._grn_po_field_widget))[:2] == (1, 3)

    view.resize(700, 768)
    qtbot.waitUntil(lambda: view.width() == 700 and view._grn_header_columns == 1, timeout=2000)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view.supplier_combo))[:2] == (0, 1)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view.invoice_input))[:2] == (1, 1)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view.date_input))[:2] == (2, 1)
    assert view.grn_form_layout.getItemPosition(view.grn_form_layout.indexOf(view._grn_po_field_widget))[:2] == (3, 1)

    view.resize(1120, 700)
    qtbot.waitUntil(lambda: view.width() == 1120 and view._grn_header_columns == 2, timeout=2000)


def test_issue_968_linked_po_is_read_only_when_started_from_po(db_session):
    """Starting GRN via PO Receive Goods locks the PO indicator read-only until Change is clicked."""
    user, _sup, _prod, po = _seed_po_and_catalog(db_session)
    AuthService._current_user = user
    view = PurchaseView()
    view.set_user(user)
    view.tabs.setCurrentIndex(view.TAB_PURCHASE_ORDERS)
    view.po_table.selectRow(0)
    view.receive_selected_po()

    assert view.tabs.currentWidget() is view.goods_received_tab
    assert view.goods_received_stack.currentWidget() is view.grn_tab
    assert view._grn_po_locked is True
    assert view._grn_po_stack.currentIndex() == 1
    assert view.lbl_linked_po_value.isReadOnly() is True
    assert view.lbl_linked_po_value.text() == po.document_number
    assert po.document_number in view.lbl_grn_form_title.text()
    assert not view.open_po_combo.isEnabled()

    view.btn_unlink_po.click()
    assert view._grn_po_locked is False
    assert view._grn_po_stack.currentIndex() == 0
    assert view.current_purchase_order_id is None
    assert view.open_po_combo.isEnabled()
    assert view.lbl_grn_form_title.text() == _t("purchase.grn_form_title")


def test_issue_968_cancel_grn_prompts_when_dirty_and_resets(db_session, monkeypatch):
    """Cancel on an empty form exits immediately; Cancel with rows confirms discard and resets."""
    _user, _sup, prod, _po = _seed_po_and_catalog(db_session)
    view = PurchaseView()
    view.show_new_grn_form()
    assert view.goods_received_stack.currentWidget() is view.grn_tab

    # Empty form returns straight to Goods Received list
    view.btn_grn_cancel.click()
    assert view.goods_received_stack.currentWidget() is view.history_tab

    # Dirty form prompts before discarding
    view.show_new_grn_form()
    view._add_grn_row(prod, Decimal("2"), Decimal("850.00"))
    view.invoice_input.setText("INV-CANCEL-968")

    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.No,
    )
    view.btn_grn_cancel.click()
    assert view.goods_received_stack.currentWidget() is view.grn_tab
    assert view.grn_model.rowCount() == 1

    monkeypatch.setattr(
        "cbpos.ui.views.purchase_view.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
    )
    view.btn_grn_cancel.click()
    assert view.goods_received_stack.currentWidget() is view.history_tab
    assert view.grn_model.rowCount() == 0
    assert view.invoice_input.text() == ""


def test_issue_968_ten_column_grn_fits_1366x768_in_en_si_ta_without_overflow(db_session, qtbot):
    """10-column GRN table hides internal ID col 0 and has zero horizontal overflow in EN/SI/TA."""
    _user, _sup, prod, _po = _seed_po_and_catalog(db_session)
    prev_lang = get_language()
    try:
        with patch(
            "cbpos.ui.views.purchase_view.feature_visible",
            side_effect=lambda feat: feat in (Features.UNIT_CONVERSION, Features.BATCHES, Features.EXPIRY_DATES),
        ):
            view = PurchaseView()
            qtbot.addWidget(view)
            # 1120px models a 1366x768 main window minus ManagementView's 240px sidebar
            view.resize(1120, 700)
            view.show_new_grn_form()
            view.show()
            qtbot.waitExposed(view)

            assert view.grn_model.columnCount() == 10
            assert view.grn_table.isColumnHidden(0) is True
            view._add_grn_row(prod, Decimal("2"), Decimal("10200.00"), mode="PURCHASE")

            for lang in ("en", "si", "ta"):
                set_language(lang)
                qtbot.waitUntil(
                    lambda: (
                        view.grn_table.horizontalScrollBar().maximum() == 0
                        and view.btn_commit.width() >= view.btn_commit.sizeHint().width()
                        and view.grn_subtotal_label.width() >= view.grn_subtotal_label.sizeHint().width()
                    ),
                    timeout=2000,
                )
                assert view.grn_table.isColumnHidden(0) is True
    finally:
        set_language(prev_lang)


def test_issue_968_calendar_popup_and_wheel_guard_installed(db_session, qtbot):
    """Date edit keeps grid calendar popup <= today and ignores un-focused wheel events."""
    view = PurchaseView()
    qtbot.addWidget(view)
    view.show_new_grn_form()
    view.show()
    qtbot.waitExposed(view)

    assert view.date_input.maximumDate() == QDate.currentDate()
    assert view.date_input.calendarPopup() is True
    assert view.date_input.calendarWidget().isGridVisible() is True

    original_date = date(2025, 6, 15)
    view.date_input.setDate(QDate(2025, 6, 15))
    wheel_event = QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, -120),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    from PyQt6.QtWidgets import QApplication

    QApplication.sendEvent(view.date_input, wheel_event)
    assert view.date_input.date().toPyDate() == original_date
