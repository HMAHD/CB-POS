"""Regression tests for #1054: Delete-to-Void from empty search focus and Light wordmark."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.models import Customer, Product, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.theme_service import ThemeService
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.views.sales_view import SalesView

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _shutdown_print_worker():
    yield
    PrintWorker.shutdown()


@pytest.fixture
def sales_with_item(qapp, db_session):
    role = Role(name="Admin_1054")
    admin = User(username="admin_1054", pin_hash="hash_1054", role=role, is_active=True)
    cust = Customer(name="Cash Customer 1054", phone="0771054000")
    prod = Product(
        barcode="890105400001",
        name_en="Test Tea Pack",
        name_si="තේ පැකට්",
        name_ta="தேநீர்",
        price=Decimal("450.00"),
        cost=Decimal("320.00"),
        stock_qty=Decimal("10"),
        is_active=True,
    )
    db_session.add_all([role, admin, cust, prod])
    db_session.commit()
    AuthService._current_user = admin

    view = SalesView()
    view.cart_service.add_item(prod, Decimal("1"))
    view.set_customer(cust)
    view.update_cart_display()
    view.show()
    view.activateWindow()
    QTest.qWaitForWindowActive(view)
    view.barcode_input.setFocus()
    qapp.processEvents()
    yield view, admin
    view.hide()
    view.deleteLater()
    qapp.processEvents()
    AuthService._current_user = None


def test_issue_1054_delete_on_empty_search_opens_void_confirm_and_cancel_preserves_cart(sales_with_item, monkeypatch):
    view, admin = sales_with_item
    assert view.barcode_input.text() == ""
    assert len(view.cart_service.items) == 1
    before_gen = view._autosave_generation

    prompts: list[tuple] = []

    def fake_question(*args, **kwargs):
        prompts.append(args)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda *a, **k: admin)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(fake_question))

    QTest.keyClick(view.barcode_input, Qt.Key.Key_Delete)

    assert len(prompts) == 1
    assert len(view.cart_service.items) == 1
    assert view.customer is not None
    assert view._autosave_generation == before_gen


def test_issue_1054_delete_edits_text_normally_when_search_is_non_empty(sales_with_item, monkeypatch):
    view, _admin = sales_with_item
    view.barcode_input.setText("ABC")
    view.barcode_input.setCursorPosition(0)

    called = []
    monkeypatch.setattr(view, "void_bill", lambda: called.append(True))

    QTest.keyClick(view.barcode_input, Qt.Key.Key_Delete)

    assert called == []
    assert view.barcode_input.text() == "BC"


def test_issue_1054_delete_on_empty_cart_does_nothing(qapp, db_session, monkeypatch):
    view = SalesView()
    try:
        view.show()
        view.barcode_input.setFocus()
        qapp.processEvents()
        with patch.object(QMessageBox, "question") as mock_q:
            QTest.keyClick(view.barcode_input, Qt.Key.Key_Delete)
            mock_q.assert_not_called()
    finally:
        view.hide()
        view.deleteLater()
        qapp.processEvents()


def test_issue_1054_confirm_yes_checks_permission_and_clears_cart(sales_with_item, monkeypatch):
    view, admin = sales_with_item
    checked: list[str] = []

    def fake_perm(code, parent):
        checked.append(code)
        return admin

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", fake_perm)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))

    QTest.keyClick(view.barcode_input, Qt.Key.Key_Delete)

    assert len(checked) == 1
    assert len(view.cart_service.items) == 0


def test_issue_1054_live_theme_switch_updates_sales_wordmark(qapp, db_session):
    orig = ThemeService.current_theme
    view = SalesView()
    try:
        ThemeService.apply_theme("Dark")
        qapp.processEvents()
        dark_img = view.lbl_logo.pixmap().toImage()

        ThemeService.apply_theme("Light")
        qapp.processEvents()
        light_img = view.lbl_logo.pixmap().toImage()

        assert not dark_img.isNull()
        assert not light_img.isNull()
        assert dark_img != light_img
    finally:
        ThemeService.apply_theme(orig)
        qapp.processEvents()
        view.deleteLater()
