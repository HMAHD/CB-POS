"""
#522/#523: Add Supplier crashed the app on blank fields (no UI-level
validation before the crashing service call), and Suppliers only ever
supported Create -- SupplierDialog already accepted an existing supplier
for editing and SupplierService.update_supplier already supported
is_active, but nothing in purchase_view.py ever wired Edit or Deactivate
to the supplier table.
"""

import pytest
from PyQt6.QtCore import QModelIndex

from cbpos.core.models import Role, Supplier, User
from cbpos.core.services.auth_service import AuthService
from cbpos.ui.views.purchase_view import PurchaseView, SupplierDialog

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture
def view(qapp, db_session):
    role = Role(name="Admin")
    admin = User(username="admin_supplier_test", pin_hash="hash", role=role)
    db_session.add_all([role, admin])
    db_session.commit()
    AuthService._current_user = admin
    v = PurchaseView()
    v.set_user(admin)
    yield v
    v.close()
    v.deleteLater()
    qapp.processEvents()
    AuthService._current_user = None


class TestAddSupplierValidation:
    def test_blank_company_name_is_blocked_before_it_reaches_the_service(self, view, monkeypatch):
        dialog = SupplierDialog(view)
        dialog.company_input.setText("   ")

        warned = []
        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.QMessageBox.warning",
            lambda *a, **k: warned.append(True),
        )

        dialog.save()

        assert warned == [True]
        assert dialog.result() != dialog.DialogCode.Accepted

    def test_valid_name_accepts_the_dialog(self, view):
        dialog = SupplierDialog(view)
        dialog.company_input.setText("New Supplier Co")

        dialog.save()

        assert dialog.result() == dialog.DialogCode.Accepted

    def test_add_supplier_shows_a_warning_instead_of_crashing_on_duplicate(self, view, db_session, monkeypatch):
        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(company_name="Existing Supplier")

        fake_dialog = SupplierDialog(view)
        fake_dialog.company_input.setText("Existing Supplier")
        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.SupplierDialog",
            lambda *a, **k: fake_dialog,
        )
        fake_dialog.exec = lambda: True

        warned = []
        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.QMessageBox.warning",
            lambda *a, **k: warned.append(True),
        )

        view.add_supplier()

        assert warned == [True]


class TestEditSupplier:
    def test_double_click_opens_edit_dialog_prefilled(self, view, db_session, monkeypatch):
        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(company_name="Editable Supplier", phone="0711111111")
        view.refresh_suppliers()
        view.supplier_table.selectRow(0)

        captured = {}

        def fake_dialog_cls(parent, supplier=None):
            captured["supplier"] = supplier
            dlg = SupplierDialog(parent, supplier=supplier)
            dlg.exec = lambda: False
            return dlg

        monkeypatch.setattr("cbpos.ui.views.purchase_view.SupplierDialog", fake_dialog_cls)

        view.edit_supplier()

        assert captured["supplier"].company_name == "Editable Supplier"

    def test_edit_persists_changes_via_update_supplier(self, view, db_session, monkeypatch):
        from cbpos.core.services.supplier_service import SupplierService

        supplier = SupplierService.create_supplier(company_name="Old Name")
        view.refresh_suppliers()
        view.supplier_table.selectRow(0)

        fake_dialog = SupplierDialog(view, supplier=supplier)
        fake_dialog.company_input.setText("New Name")
        fake_dialog.exec = lambda: True
        monkeypatch.setattr("cbpos.ui.views.purchase_view.SupplierDialog", lambda *a, **k: fake_dialog)

        view.edit_supplier()

        db_session.expire_all()
        assert db_session.get(Supplier, supplier.id).company_name == "New Name"

    def test_no_selection_is_a_silent_no_op(self, view, db_session):
        view.supplier_table.setCurrentIndex(QModelIndex())
        view.edit_supplier()  # must not raise


class TestDeactivateSupplier:
    def test_confirming_deactivates_the_supplier(self, view, db_session, monkeypatch):
        from PyQt6.QtWidgets import QMessageBox

        from cbpos.core.services.supplier_service import SupplierService

        supplier = SupplierService.create_supplier(company_name="To Be Deactivated")
        view.refresh_suppliers()
        view.supplier_table.selectRow(0)

        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.QMessageBox.question",
            lambda *a, **k: QMessageBox.StandardButton.Yes,
        )

        view.deactivate_supplier()

        db_session.expire_all()
        assert db_session.get(Supplier, supplier.id).is_active is False

    def test_declining_leaves_the_supplier_active(self, view, db_session, monkeypatch):
        from PyQt6.QtWidgets import QMessageBox

        from cbpos.core.services.supplier_service import SupplierService

        supplier = SupplierService.create_supplier(company_name="Stays Active")
        view.refresh_suppliers()
        view.supplier_table.selectRow(0)

        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.QMessageBox.question",
            lambda *a, **k: QMessageBox.StandardButton.No,
        )

        view.deactivate_supplier()

        db_session.expire_all()
        assert db_session.get(Supplier, supplier.id).is_active is True

    def test_deactivated_supplier_disappears_from_the_default_list(self, view, db_session, monkeypatch):
        from PyQt6.QtWidgets import QMessageBox

        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(company_name="Also Deactivated")
        view.refresh_suppliers()
        view.supplier_table.selectRow(0)

        monkeypatch.setattr(
            "cbpos.ui.views.purchase_view.QMessageBox.question",
            lambda *a, **k: QMessageBox.StandardButton.Yes,
        )

        view.deactivate_supplier()

        assert "Also Deactivated" not in [s.company_name for s in view.suppliers]


class TestSupplierSearchAndSelectionState:
    """#963: in-memory supplier search and selection-aware toolbar actions."""

    def test_issue_963_edit_and_deactivate_follow_row_selection(self, view, db_session):
        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(company_name="Alpha Supplies")
        view.refresh_suppliers()

        assert view.btn_add_supplier.isEnabled() is True
        assert view.btn_edit_supplier.isEnabled() is False
        assert view.btn_deactivate_supplier.isEnabled() is False

        view.supplier_table.selectRow(0)
        assert view.btn_edit_supplier.isEnabled() is True
        assert view.btn_deactivate_supplier.isEnabled() is True

        view.supplier_table.clearSelection()
        view.supplier_table.setCurrentIndex(QModelIndex())
        assert view.btn_edit_supplier.isEnabled() is False
        assert view.btn_deactivate_supplier.isEnabled() is False

    def test_issue_963_search_filters_in_memory_without_extra_db_queries(self, view, db_session, monkeypatch):
        from PyQt6.QtWidgets import QHeaderView

        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(
            company_name="Ceylon Tea Co",
            contact_person="Kamal Perera",
            phone="0771234567",
            tax_number="TIN-101",
        )
        SupplierService.create_supplier(
            company_name="Lanka Hardware",
            contact_person="Nimal Silva",
            phone="0719876543",
            tax_number="TIN-202",
        )
        view.refresh_suppliers()

        fetch_calls = []
        monkeypatch.setattr(
            SupplierService,
            "get_all_suppliers",
            lambda *a, **k: fetch_calls.append(1) or [],
        )

        # Match on company, contact, phone, and tax number without querying DB
        view.supplier_search_input.setText("kamal")
        assert view.supplier_table.model().rowCount() == 1
        assert view.supplier_table.model().index(0, 1).data() == "Ceylon Tea Co"
        assert view.supplier_table.isColumnHidden(0) is True
        assert view.supplier_table.horizontalHeader().sectionResizeMode(1) == QHeaderView.ResizeMode.Stretch
        assert fetch_calls == []

        view.supplier_search_input.setText("071987")
        assert view.supplier_table.model().rowCount() == 1
        assert view.supplier_table.model().index(0, 1).data() == "Lanka Hardware"

        view.supplier_search_input.setText("TIN-101")
        assert view.supplier_table.model().rowCount() == 1
        assert view.supplier_table.model().index(0, 1).data() == "Ceylon Tea Co"

        view.supplier_search_input.setText("no-such-supplier")
        assert view.supplier_table.model().rowCount() == 0
        assert view.empty_supplier_label.isHidden() is False
        assert view.btn_edit_supplier.isEnabled() is False
        assert view.btn_deactivate_supplier.isEnabled() is False

        view.supplier_search_input.clear()
        assert view.supplier_table.model().rowCount() == 2
        assert view.empty_supplier_label.isHidden() is True
        assert fetch_calls == []

    def test_issue_963_edit_and_deactivate_target_filtered_row(self, view, db_session, monkeypatch):
        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(company_name="AAA First")
        second = SupplierService.create_supplier(company_name="ZZZ Filtered Target")
        view.refresh_suppliers()

        view.supplier_search_input.setText("filtered target")
        assert view.supplier_table.model().rowCount() == 1
        view.supplier_table.selectRow(0)

        captured = {}

        def fake_dialog_cls(parent, supplier=None):
            captured["supplier"] = supplier
            dlg = SupplierDialog(parent, supplier=supplier)
            dlg.exec = lambda: False
            return dlg

        monkeypatch.setattr("cbpos.ui.views.purchase_view.SupplierDialog", fake_dialog_cls)
        view.edit_supplier()

        assert captured["supplier"] is not None
        assert captured["supplier"].id == second.id

    def test_issue_1050_supplier_context_menu_has_icons_and_triggers_actions(self, view, db_session, monkeypatch):
        from PyQt6.QtWidgets import QMenu

        from cbpos.core.services.supplier_service import SupplierService

        SupplierService.create_supplier(company_name="Context Target")
        view.refresh_suppliers()
        pos = view.supplier_table.visualRect(view.supplier_table.model().index(0, 1)).center()

        captured = {}

        def fake_exec(menu_self, *args, **kwargs):
            captured["menu"] = menu_self
            return None

        monkeypatch.setattr(QMenu, "exec", fake_exec)
        view._show_supplier_context_menu(pos)

        actions = captured["menu"].actions()
        assert len(actions) == 2
        assert all(not act.icon().isNull() for act in actions)
        assert actions[0].text() == view.btn_edit_supplier.text()
        assert actions[1].text() == view.btn_deactivate_supplier.text()


def test_issue_974_grn_remove_line_button_uses_danger_theme_icon_and_updates_on_theme_change(view, qapp):
    from cbpos.core.services.theme_service import ThemeService

    original_theme = ThemeService.current_theme
    try:
        ThemeService.apply_theme("Dark")
        qapp.processEvents()
        dark_icon = view.btn_remove_line.icon()
        assert not dark_icon.isNull()
        dark_img = dark_icon.pixmap(16, 16).toImage()

        ThemeService.apply_theme("Light")
        qapp.processEvents()
        light_icon = view.btn_remove_line.icon()
        assert not light_icon.isNull()
        light_img = light_icon.pixmap(16, 16).toImage()

        assert dark_img != light_img
    finally:
        ThemeService.apply_theme(original_theme)
        qapp.processEvents()
