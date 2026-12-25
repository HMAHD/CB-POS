"""UI tests for Warranty W1 (#821): WarrantyPolicyDialog, WarrantyPoliciesView,
ProductEditor warranty tab, and CategoryDialog default warranty policy combo.
"""

from datetime import date
from unittest.mock import patch

import pytest

from cbpos.core.models import Category, Product, Role, User, WarrantyPolicy
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.warranty_service import WarrantyService
from cbpos.ui.dialogs.category_dialog import CategoryDialog
from cbpos.ui.dialogs.product_editor import ProductEditor
from cbpos.ui.dialogs.warranty_policy_dialog import WarrantyPolicyDialog
from cbpos.ui.views.warranty_policies_view import WarrantyPoliciesView

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture
def admin_user(db_session):
    role = db_session.query(Role).filter_by(name="Admin").first()
    if not role:
        role = Role(name="Admin", access_level=9)
        db_session.add(role)
        db_session.flush()

    user = User(
        username="admin_warranty_ui",
        pin_hash=AuthService.hash_pin("1234"),
        role_id=role.id,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture
def sample_policy(db_session):
    policy = WarrantyPolicy(
        name="1 Year Comprehensive",
        name_si="වසර 1ක සම්පූර්ණ වගකීම",
        name_ta="1 வருட விரிவான உத்தரவாதம்",
        warranty_type="SHOP",
        duration=1,
        duration_unit="YEARS",
        remedy="REPAIR_OR_REPLACE",
        provider_name="Shop Provider",
        terms_text="Proof of purchase required.",
        exclusions_text="No liquid damage.",
        is_active=True,
    )
    db_session.add(policy)
    db_session.commit()
    return policy


class TestWarrantyPolicyDialog:
    """Test policy creation, editing, and client-side validation."""

    def test_issue_821_dialog_prefills_existing_policy(self, sample_policy):
        dialog = WarrantyPolicyDialog(policy=sample_policy)
        assert dialog.name_en_input.text() == "1 Year Comprehensive"
        assert dialog.name_si_input.text() == "වසර 1ක සම්පූර්ණ වගකීම"
        assert dialog.name_ta_input.text() == "1 வருட விரிவான உத்தரவாதம்"
        assert dialog.type_combo.currentData() == "SHOP"
        assert dialog.duration_spin.value() == 1
        assert dialog.unit_combo.currentData() == "YEARS"
        assert dialog.remedy_combo.currentData() == "REPAIR_OR_REPLACE"
        assert dialog.provider_input.text() == "Shop Provider"
        assert dialog.terms_en_edit.toPlainText() == "Proof of purchase required."
        assert dialog.excl_en_edit.toPlainText() == "No liquid damage."
        assert dialog.active_check.isChecked() is True

    def test_issue_821_dialog_validation_name_required(self, qtbot):
        dialog = WarrantyPolicyDialog()
        dialog.name_en_input.setText("")
        with patch("cbpos.ui.dialogs.warranty_policy_dialog.QMessageBox.warning") as mock_warn:
            with patch.object(dialog, "accept") as mock_accept:
                dialog.save()
                mock_warn.assert_called_once()
                mock_accept.assert_not_called()

    def test_issue_821_dialog_validation_terms_translation_requires_en(self, qtbot):
        dialog = WarrantyPolicyDialog()
        dialog.name_en_input.setText("Test Policy")
        dialog.terms_en_edit.setPlainText("")
        dialog.terms_si_edit.setPlainText("සිංහල කොන්දේසි")
        with patch("cbpos.ui.dialogs.warranty_policy_dialog.QMessageBox.warning") as mock_warn:
            with patch.object(dialog, "accept") as mock_accept:
                dialog.save()
                mock_warn.assert_called_once()
                mock_accept.assert_not_called()

    def test_issue_821_dialog_validation_exclusions_translation_requires_en(self, qtbot):
        dialog = WarrantyPolicyDialog()
        dialog.name_en_input.setText("Test Policy")
        dialog.excl_en_edit.setPlainText("")
        dialog.excl_ta_edit.setPlainText("தமிழ் விலக்குகள்")
        with patch("cbpos.ui.dialogs.warranty_policy_dialog.QMessageBox.warning") as mock_warn:
            with patch.object(dialog, "accept") as mock_accept:
                dialog.save()
                mock_warn.assert_called_once()
                mock_accept.assert_not_called()


class TestWarrantyPoliciesView:
    """Test policy view table population, search filter, and permission gating."""

    def test_issue_821_view_renders_policies(self, sample_policy):
        view = WarrantyPoliciesView()
        assert view.table.rowCount() >= 1
        # Check first column contains the policy name
        row_names = [view.table.item(r, 0).text() for r in range(view.table.rowCount())]
        assert "1 Year Comprehensive" in row_names

    def test_issue_821_view_search_filters_rows(self, sample_policy):
        view = WarrantyPoliciesView()
        view.search_input.setText("Comprehensive")
        assert view.table.rowCount() == 1

        view.search_input.setText("NonExistentString12345")
        assert view.table.rowCount() == 0

    def test_issue_821_view_load_failure_preserves_rows_and_shows_retry(self, sample_policy, admin_user):
        AuthService._current_user = admin_user
        view = WarrantyPoliciesView()
        view.show()
        initial_count = view.table.rowCount()
        assert initial_count >= 1
        assert view.btn_new.isEnabled() is True

        # Simulate transient error during reload
        with patch.object(WarrantyService, "list_policies", side_effect=RuntimeError("DB disconnected")):
            view.load_data()

        # Rows preserved
        assert view.table.rowCount() == initial_count
        # Error banner visible
        assert hasattr(view, "error_banner")
        assert not view.error_banner.isHidden()
        assert view.btn_new.isEnabled() is False

        # Clicking retry recovers
        view.load_data()
        assert view.error_banner.isHidden()
        assert view.btn_new.isEnabled() is True

    def test_issue_821_view_deactivate_shows_confirmation_dialog(self, sample_policy):
        view = WarrantyPoliciesView()
        # Mock QMessageBox.question returning Cancel / No
        from PyQt6.QtWidgets import QMessageBox

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as mock_q:
            view._deactivate_policy(sample_policy)
            mock_q.assert_called_once()
            # Policy remains active
            assert sample_policy.is_active is True

    def test_issue_821_view_double_click_obeys_permissions_and_readonly(self, sample_policy):
        view = WarrantyPoliciesView()
        with patch("cbpos.ui.views.warranty_policies_view.WarrantyPolicyDialog") as mock_dlg:
            # When catalog is read-only
            view.read_only = True
            view._on_row_double_clicked(0, 0)
            mock_dlg.assert_not_called()

            # When user lacks permission
            view.read_only = False
            with patch("cbpos.core.utils.permission_helper.check_permission_with_override", return_value=None):
                view._on_row_double_clicked(0, 0)
                mock_dlg.assert_not_called()


class TestProductEditorWarrantyTab:
    """Test product editor warranty tab display, live preview, and weighted item behavior."""

    def test_issue_821_tab_shown_when_enabled(self, sample_policy):
        ConfigService.set("warranty_enabled", True)
        editor = ProductEditor()
        tab_titles = [editor.tabs.tabText(i) for i in range(editor.tabs.count())]
        assert any("Warranty" in title or "වගකීම" in title or "உத்தரவாதம்" in title for title in tab_titles)

    def test_issue_821_weighted_product_disables_warranty(self, sample_policy):
        ConfigService.set("warranty_enabled", True)
        editor = ProductEditor()
        editor.weighted_check.setChecked(True)
        assert editor.warranty_override_combo.isEnabled() is False
        assert (
            "Weighted" in editor.lbl_warranty_preview.text()
            or "බර" in editor.lbl_warranty_preview.text()
            or "எடை" in editor.lbl_warranty_preview.text()
        )

    def test_issue_821_warranty_preview_shows_calculated_date(self, sample_policy):
        ConfigService.set("warranty_enabled", True)
        editor = ProductEditor()
        editor.weighted_check.setChecked(False)

        # Switch to POLICY mode
        idx = editor.warranty_override_combo.findData("POLICY")
        editor.warranty_override_combo.setCurrentIndex(idx)

        pol_idx = editor.warranty_policy_combo.findData(sample_policy.id)
        editor.warranty_policy_combo.setCurrentIndex(pol_idx)

        # Compute expected end date
        end_date = WarrantyService.compute_end_date(date.today(), sample_policy.duration, sample_policy.duration_unit)
        preview_text = editor.lbl_warranty_preview.text()
        assert str(end_date.year) in preview_text
        assert sample_policy.name in preview_text

    def test_issue_821_product_editor_preserves_inactive_policy(self, db_session):
        ConfigService.set("warranty_enabled", True)
        inactive = WarrantyPolicy(
            name="Archived Phone Warranty",
            warranty_type="SHOP",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            is_active=False,
        )
        db_session.add(inactive)
        db_session.flush()

        prod = Product(
            barcode="INACT-PROD-UI",
            name_en="Phone With Inactive Warranty",
            price=100.0,
            stock_qty=1.0,
            warranty_override="POLICY",
            warranty_policy_id=inactive.id,
        )
        db_session.add(prod)
        db_session.commit()

        editor = ProductEditor(product=prod)
        idx = editor.warranty_policy_combo.findData(inactive.id)
        assert idx >= 0
        assert "(inactive)" in editor.warranty_policy_combo.itemText(idx).lower()
        assert editor.warranty_policy_combo.currentIndex() == idx

    def test_product_editor_warranty_preview_unclipped_and_translated(self, qapp, db_session, sample_policy):
        """Warranty preview uses translated label inside dedicated card, progressive disclosure, and disables serial_mode."""
        from PyQt6.QtWidgets import QFormLayout

        from cbpos.i18n import _t

        ConfigService.set("warranty_enabled", True)
        assert _t("common.preview") != "common.preview"

        ext_pol = WarrantyPolicy(
            name="Extended 2Y Care",
            warranty_type="EXTENDED",
            duration=2,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            extended_starts="AFTER_BASE",
            is_active=True,
        )
        db_session.add(ext_pol)
        db_session.flush()

        editor = ProductEditor()
        editor.show()
        qapp.processEvents()
        try:
            # Preview sits inside dedicated card (not QFormLayout) and never clips
            assert hasattr(editor, "warranty_preview_card")
            assert not isinstance(editor.lbl_warranty_preview.parentWidget().layout(), QFormLayout)
            editor.tabs.setCurrentWidget(editor.tab_warranty)
            qapp.processEvents()
            assert editor.lbl_warranty_preview.height() >= editor.lbl_warranty_preview.fontMetrics().height()

            # Progressive disclosure: unchecked plan hides plan_policy_combo row
            assert editor.plan_policy_combo.isHidden() is True
            assert editor.warranty_override_combo.isHidden() is False
            assert editor.warranty_policy_combo.isHidden() is True

            # Selecting POLICY reveals warranty_policy_combo
            editor.warranty_override_combo.setCurrentIndex(editor.warranty_override_combo.findData("POLICY"))
            assert editor.warranty_policy_combo.isHidden() is False

            # Checking extended warranty plan hides standard controls and translates preview
            editor.is_warranty_plan_check.setChecked(True)
            assert editor.plan_policy_combo.isHidden() is False
            assert editor.warranty_override_combo.isHidden() is True
            assert editor.warranty_policy_combo.isHidden() is True
            editor.plan_policy_combo.setCurrentIndex(editor.plan_policy_combo.findData(ext_pol.id))
            preview_txt = editor.lbl_warranty_preview.text()
            assert "warranty.unit_" not in preview_txt
            assert "2" in preview_txt

            # Toggling weighted off while plan is checked must NOT re-enable warranty_override_combo
            editor.weighted_check.setChecked(True)
            editor.weighted_check.setChecked(False)
            assert editor.warranty_override_combo.isEnabled() is False
        finally:
            editor.close()
            editor.deleteLater()

    def test_product_editor_composition_table_and_validators(self, qapp, db_session):
        """Composition table is read-only with wrapped Remove button; non-primary buttons have autoDefault=False."""
        from decimal import Decimal

        from PyQt6.QtGui import QValidator
        from PyQt6.QtWidgets import QAbstractItemView

        comp = Product(barcode="CMP-TEST-1", name_en="Adapter", price=Decimal("100.00"), stock_qty=Decimal("5.000"))
        db_session.add(comp)
        db_session.flush()

        editor = ProductEditor()
        editor.show()
        try:
            assert editor.comp_table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
            assert editor.comp_table.verticalHeader().isHidden() is True
            assert editor.btn_add_component.autoDefault() is False
            assert editor.btn_upload.autoDefault() is False
            assert editor.btn_clear_img.autoDefault() is False

            # Validator rejects scientific notation
            state, _, _ = editor.price_input.validator().validate("1e5", 3)
            assert state != QValidator.State.Acceptable

            editor.comp_barcode_input.setText("CMP-TEST-1")
            editor.add_component()
            qapp.processEvents()
            assert editor.comp_table.rowCount() == 1
            assert editor.comp_table.rowHeight(0) >= 48
            assert editor.comp_table.columnWidth(3) >= 110
        finally:
            editor.close()
            editor.deleteLater()


class TestCategoryDialogWarranty:
    """Test category dialog default warranty assignment."""

    def test_issue_821_category_dialog_has_warranty_combo(self, sample_policy):
        ConfigService.set("warranty_enabled", True)
        dialog = CategoryDialog()
        assert hasattr(dialog, "warranty_combo")
        # Ensure sample policy is listed
        idx = dialog.warranty_combo.findData(sample_policy.id)
        assert idx >= 0

    def test_issue_821_category_dialog_preserves_inactive_policy(self, db_session):
        ConfigService.set("warranty_enabled", True)
        inactive = WarrantyPolicy(
            name="Archived Category Warranty",
            warranty_type="SHOP",
            duration=6,
            duration_unit="MONTHS",
            remedy="REPAIR_OR_REPLACE",
            is_active=False,
        )
        db_session.add(inactive)
        db_session.flush()

        cat = Category(
            name="Electronics Inactive Cat",
            default_warranty_policy_id=inactive.id,
        )
        db_session.add(cat)
        db_session.commit()

        dialog = CategoryDialog(category=cat)
        assert hasattr(dialog, "warranty_combo")
        idx = dialog.warranty_combo.findData(inactive.id)
        assert idx >= 0
        assert "(inactive)" in dialog.warranty_combo.itemText(idx).lower()
        assert dialog.warranty_combo.currentIndex() == idx
