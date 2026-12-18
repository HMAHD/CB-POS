"""Management views reload when shown again (view lifecycle contract, D16).

Views are created once and cached. Before the contract, data added while a
view was hidden (a supplier added from another till, a GRN, a sale) stayed
invisible until the user pressed Refresh.
"""

import pytest

from cbpos.core.services.supplier_service import SupplierService
from cbpos.ui.components.activation import Activatable
from cbpos.ui.views.dashboard_view import DashboardView
from cbpos.ui.views.management_view import ManagementView

pytestmark = pytest.mark.usefixtures("qapp")

PURCHASING, INVENTORY = 2, 1


def _supplier_names(view: ManagementView) -> list[str]:
    model = view.purchase_view.supplier_table.model()
    return (
        [s.company_name for s in model._suppliers]
        if hasattr(model, "_suppliers")
        else [model.index(r, 1).data() for r in range(model.rowCount())]
    )


def test_supplier_added_while_hidden_shows_when_purchasing_is_reopened(db_session):
    view = ManagementView()
    view.switch_tab(PURCHASING)
    view.switch_tab(INVENTORY)

    SupplierService.create_supplier("Lanka Activation Traders")
    view.switch_tab(PURCHASING)

    assert "Lanka Activation Traders" in _supplier_names(view)


def test_every_cached_management_view_takes_part_in_the_lifecycle(db_session):
    view = ManagementView()
    for index in view._view_attr_names:
        widget = view._get_or_create_view(index)
        # The dashboard reloads in its own showEvent; reports load on demand.
        if isinstance(widget, DashboardView) or view._view_attr_names[index] == "reports_view":
            continue
        assert isinstance(widget, Activatable), f"{type(widget).__name__} must mix in Activatable"


def test_issue_1052_clicking_current_destination_skips_duplicate_activation(db_session, monkeypatch):
    from sqlalchemy import event

    view = ManagementView()
    try:
        view.switch_tab(INVENTORY)
        inv = view._view_widgets[INVENTORY]

        activations: list[int] = []
        orig_on_activated = inv.on_activated

        def wrapped_on_activated():
            activations.append(1)
            return orig_on_activated()

        monkeypatch.setattr(inv, "on_activated", wrapped_on_activated)

        sql_statements: list[str] = []
        engine = db_session.get_bind()

        def _count_sql(conn, cursor, statement, parameters, context, executemany):
            sql_statements.append(statement)

        event.listen(engine, "before_cursor_execute", _count_sql)
        try:
            # Clicking or re-activating the already-selected Inventory destination is a no-op
            view.btn_inventory.click()
            view.switch_tab(INVENTORY)
            assert activations == []
            assert sql_statements == []

            # Switching away and returning activates once to refresh stale data
            view.btn_purchasing.click()
            assert activations == []
            view.btn_inventory.click()
            assert len(activations) == 1
        finally:
            event.remove(engine, "before_cursor_execute", _count_sql)
    finally:
        view.deleteLater()
