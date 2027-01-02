"""UI regression tests for T12: permission-aware reorder->purchase navigation and actual visible tab checks."""

from decimal import Decimal

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, Role, User
from cbpos.ui.views.management_view import ManagementView

pytestmark = pytest.mark.usefixtures("qapp")


def _make_user(db_session, name: str, perm_codes: list[str]) -> User:
    perms = []
    for code in perm_codes:
        p = db_session.query(Permission).filter_by(code=code).first()
        if p is None:
            p = Permission(code=code)
            db_session.add(p)
        perms.append(p)
    role = Role(name=f"Role_{name}", permissions=perms)
    user = User(username=name, pin_hash=f"hash_{name}", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def test_t12_reorder_navigation_updates_current_tab_index_and_blocks_unauthorized_user(db_session, qtbot):
    """Batch PO navigation updates stored tab index for authorized users and refuses Purchasing without access."""
    product = Product(
        name_en="T12 Product",
        barcode="T12-001",
        price=Decimal("100.00"),
        cost=Decimal("60.00"),
        stock_qty=Decimal("1.000"),
        reorder_point=Decimal("5.000"),
        preferred_qty=Decimal("10.000"),
    )
    db_session.add(product)
    db_session.flush()

    purchaser = _make_user(
        db_session,
        "t12_purchaser",
        [Permissions.STOCK_TAKE_VIEW, Permissions.PURCHASE_VIEW, Permissions.PURCHASE_CREATE_PO],
    )
    stock_only = _make_user(db_session, "t12_stock_only", [Permissions.STOCK_TAKE_VIEW])

    mgmt = ManagementView()
    qtbot.addWidget(mgmt)
    mgmt.set_user(purchaser)
    mgmt.switch_tab(9)  # Stock Control

    items = [
        {
            "product_id": product.id,
            "product_name": product.name_en,
            "barcode": product.barcode,
            "current_stock": product.stock_qty,
            "order_qty": Decimal("9.000"),
        }
    ]

    mgmt._handle_reorder_navigation(items, None)
    assert mgmt.stack.currentWidget() is mgmt.purchase_view
    assert mgmt._current_tab_index == 2
    assert mgmt.sidebar.nav_buttons[2].isChecked()

    # Now sign in as Stock Control ONLY: Purchasing must NOT stay visible in pane or sidebar
    mgmt.set_user(stock_only)
    assert mgmt.stack.currentWidget() is not mgmt.purchase_view
    assert mgmt.sidebar.nav_buttons[2].isHidden()
    assert mgmt._current_tab_index == 9
    assert mgmt.sidebar.nav_buttons[9].isChecked()

    # Attempting reorder navigation as Stock Control ONLY must not open Purchasing
    mgmt._handle_reorder_navigation(items, None)
    assert mgmt.stack.currentWidget() is not mgmt.purchase_view
    assert mgmt._current_tab_index == 9


def test_t12_refresh_tab_visibility_validates_actual_stack_widget_even_if_index_stale(db_session, qtbot):
    """If the stack shows Purchasing while _current_tab_index is stale at 9, set_user still kicks out of Purchasing."""
    stock_only = _make_user(db_session, "t12_stale_stock", [Permissions.STOCK_TAKE_VIEW])

    mgmt = ManagementView()
    qtbot.addWidget(mgmt)
    purchase_view = mgmt._get_or_create_view(2)
    # Simulate stale _current_tab_index=9 while PurchaseView is actually on top
    mgmt._current_tab_index = 9
    mgmt.stack.setCurrentWidget(purchase_view)

    mgmt.set_user(stock_only)

    assert mgmt.stack.currentWidget() is not purchase_view
    assert mgmt._current_tab_index == 9
    assert mgmt.sidebar.nav_buttons[9].isChecked()
    assert mgmt.sidebar.nav_buttons[2].isHidden()
