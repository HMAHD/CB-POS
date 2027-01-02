"""UI tests for Warranty Claims workflow dialogs and board (#826, #820)."""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QDialog

from cbpos.core.services.warranty_dto import WarrantyClaimDTO, WarrantyClaimEventDTO, WarrantyDTO
from cbpos.ui.dialogs.warranty_claim_intake_dialog import WarrantyClaimIntakeDialog
from cbpos.ui.dialogs.warranty_claim_resolve_dialog import WarrantyClaimResolveDialog
from cbpos.ui.dialogs.warranty_lookup_dialog import WarrantyLookupDialog
from cbpos.ui.dialogs.warranty_supplier_dialogs import (
    WarrantySupplierDispatchDialog,
    WarrantySupplierOutcomeDialog,
    WarrantySupplierReceiveDialog,
)
from cbpos.ui.views.warranty_claims_board_view import WarrantyClaimsBoardDialog, WarrantyClaimsBoardView


@pytest.fixture
def sample_warranty_dto():
    return WarrantyDTO(
        id=101,
        code="INV-2026-00010-01",
        serial_number="IMEI864209012345678",
        product_id=1,
        product_name="Smartphone A15",
        customer_id=1,
        customer_name="Sunil Perera",
        customer_phone="0771234567",
        sale_id=10,
        sale_document_number="INV-2026-00010",
        sold_date=datetime(2026, 1, 15, 10, 30),
        start_date=date(2026, 1, 15),
        end_date=date(2027, 1, 15),
        duration=12,
        duration_unit="MONTHS",
        warranty_type="SHOP",
        remedy="REPAIR_OR_REPLACE",
        terms_snapshot="Standard coverage terms",
        exclusions_snapshot="Liquid or physical damage",
        status="ACTIVE",
        effective_status="ACTIVE",
        days_remaining=240,
        has_active_claim=False,
        active_claim_id=None,
    )


@pytest.fixture
def sample_claim_dto():
    ev1 = WarrantyClaimEventDTO(
        id=1,
        claim_id=201,
        from_status=None,
        to_status="INTAKE",
        user_id=2,
        username="cashier1",
        event_time=datetime(2026, 2, 1, 10, 0),
        notes="Claim intake registered",
    )
    return WarrantyClaimDTO(
        id=201,
        document_number="WC-2026-00001",
        warranty_id=101,
        warranty_code="INV-2026-00010-01",
        product_id=1,
        product_name="Smartphone A15",
        customer_id=1,
        customer_name="Sunil Perera",
        customer_phone="0771234567",
        item_serial="IMEI864209012345678",
        claim_status="INTAKE",
        intake_date=datetime(2026, 2, 1, 10, 0),
        defect_description="Battery draining extremely fast and overheating",
        item_condition="Scratches on corners",
        accessories_received="Charger and cable",
        is_covered=True,
        resolution=None,
        resolution_notes=None,
        rejection_reason=None,
        replacement_warranty_id=None,
        replacement_serial=None,
        repair_cost=Decimal("0.00"),
        charge_customer=Decimal("0.00"),
        resolved_by_user_id=None,
        resolved_by_username=None,
        resolved_at=None,
        collected_by_name=None,
        collected_at=None,
        user_id=2,
        created_at=datetime(2026, 2, 1, 10, 0),
        events=(ev1,),
    )


class TestWarrantyClaimIntakeDialog:
    def test_intake_dialog_prepopulates_from_warranty(self, qtbot, sample_warranty_dto):
        dialog = WarrantyClaimIntakeDialog(warranty=sample_warranty_dto)
        qtbot.addWidget(dialog)

        assert dialog.txt_customer_name.text() == "Sunil Perera"
        assert dialog.txt_customer_phone.text() == "0771234567"
        assert dialog.txt_serial.text() == "IMEI864209012345678"
        assert dialog.chk_covered.isChecked() is True
        assert dialog.chk_print_slip.isChecked() is True

    def test_intake_dialog_validation_defect_required(self, qtbot, sample_warranty_dto):
        dialog = WarrantyClaimIntakeDialog(warranty=sample_warranty_dto)
        qtbot.addWidget(dialog)

        dialog.txt_defect.setText("")
        with patch("cbpos.ui.dialogs.warranty_claim_intake_dialog.QMessageBox.warning") as mock_warn:
            dialog._on_save()
            assert mock_warn.called

        assert dialog.created_claim is None
        assert dialog.result() != QDialog.DialogCode.Accepted

    def test_intake_dialog_successful_submission(self, qtbot, sample_warranty_dto, sample_claim_dto):
        dialog = WarrantyClaimIntakeDialog(warranty=sample_warranty_dto, user_id=2)
        qtbot.addWidget(dialog)

        dialog.txt_defect.setText("Speaker crackling")
        dialog.chk_print_slip.setChecked(False)

        with (
            patch(
                "cbpos.core.services.warranty_claim_service.WarrantyClaimService.create_claim",
                return_value=sample_claim_dto,
            ),
            patch("cbpos.ui.dialogs.warranty_claim_intake_dialog.QMessageBox.information"),
        ):
            dialog._on_save()

        assert dialog.created_claim is not None
        assert dialog.created_claim.document_number == "WC-2026-00001"


class TestWarrantyClaimResolveDialog:
    def test_resolve_dialog_replacement_toggle(self, qtbot, sample_claim_dto):
        dialog = WarrantyClaimResolveDialog(claim=sample_claim_dto)
        qtbot.addWidget(dialog)

        # Initially REPAIRED (default 0 index) -> replacement serial disabled
        assert dialog.txt_replacement_serial.isEnabled() is False
        assert dialog.cmb_replacement_product.isHidden() is True

        # Select REPLACED_SAME
        idx = dialog.cmb_resolution.findData("REPLACED_SAME")
        dialog.cmb_resolution.setCurrentIndex(idx)
        assert dialog.txt_replacement_serial.isEnabled() is True
        assert dialog.cmb_replacement_product.isHidden() is True

        # Select REPLACED_DIFFERENT
        with patch("cbpos.ui.dialogs.warranty_claim_resolve_dialog.ProductService.get_all_products", return_value=[]):
            idx_diff = dialog.cmb_resolution.findData("REPLACED_DIFFERENT")
            dialog.cmb_resolution.setCurrentIndex(idx_diff)
            assert dialog.txt_replacement_serial.isEnabled() is True
            assert dialog.cmb_replacement_product.isHidden() is False
            assert dialog.cmb_replacement_product.isEnabled() is True

        # Switch back to REPAIRED
        idx_rep = dialog.cmb_resolution.findData("REPAIRED")
        dialog.cmb_resolution.setCurrentIndex(idx_rep)
        assert dialog.txt_replacement_serial.isEnabled() is False
        assert dialog.cmb_replacement_product.isHidden() is True

    def test_resolve_dialog_wires_replace_from_stock_on_save(self, qtbot, sample_claim_dto):
        dialog = WarrantyClaimResolveDialog(claim=sample_claim_dto, user_id=2)
        qtbot.addWidget(dialog)

        idx = dialog.cmb_resolution.findData("REPLACED_SAME")
        dialog.cmb_resolution.setCurrentIndex(idx)
        dialog.txt_replacement_serial.setText("NEW-SN-123")

        with (
            patch(
                "cbpos.core.services.warranty_claim_service.WarrantyClaimService.replace_from_stock",
                return_value=sample_claim_dto,
            ) as mock_replace,
            patch("cbpos.ui.dialogs.warranty_claim_resolve_dialog.QMessageBox.information"),
        ):
            dialog._on_save()
            assert mock_replace.called
            assert mock_replace.call_args.kwargs["new_serial"] == "NEW-SN-123"
            assert mock_replace.call_args.kwargs["replacement_product_id"] == sample_claim_dto.product_id

    def test_resolve_dialog_wires_refund_claim_on_save(self, qtbot, sample_claim_dto):
        from cbpos.core.services.refund_service import RefundResult

        mock_refund_res = RefundResult(
            refund_sale_id=99,
            refund_document_number="CN-2026-0001",
            total_refund_amount=Decimal("45000.00"),
            refund_sale=None,
            tenders=[],
        )

        dialog = WarrantyClaimResolveDialog(claim=sample_claim_dto, user_id=2)
        qtbot.addWidget(dialog)

        idx = dialog.cmb_resolution.findData("REFUNDED")
        dialog.cmb_resolution.setCurrentIndex(idx)
        dialog.txt_notes.setText("Unrepairable defect")

        with (
            patch(
                "cbpos.core.services.warranty_claim_service.WarrantyClaimService.refund_claim",
                return_value=(sample_claim_dto, mock_refund_res),
            ) as mock_refund,
            patch("cbpos.ui.dialogs.warranty_claim_resolve_dialog.QMessageBox.information"),
        ):
            dialog._on_save()
            assert mock_refund.called
            assert mock_refund.call_args.kwargs["reason"] == "Unrepairable defect"


class TestWarrantyClaimsBoardView:
    def test_board_view_layout_and_selection(self, qtbot, sample_claim_dto):
        with patch(
            "cbpos.core.services.warranty_claim_service.WarrantyClaimService.list_claims",
            return_value=[sample_claim_dto],
        ):
            view = WarrantyClaimsBoardView()
            qtbot.addWidget(view)

            assert view.table.rowCount() == 1
            assert view.table.item(0, 0).text() == "WC-2026-00001"
            assert view.table.item(0, 5).text() == "Smartphone A15"

            # Select row and verify detail pane
            view.table.selectRow(0)
            assert not view.detail_content.isHidden()
            assert view.lbl_detail_doc.text() == "WC-2026-00001"
            assert "Battery draining" in view.lbl_defect_val.text()

    def test_board_dialog_wrapper(self, qtbot):
        with patch("cbpos.core.services.warranty_claim_service.WarrantyClaimService.list_claims", return_value=[]):
            dialog = WarrantyClaimsBoardDialog()
            qtbot.addWidget(dialog)
            assert dialog.board_view is not None


class TestWarrantyLookupClaimIntegration:
    def test_lookup_dialog_claim_button_enabled_when_no_active_claim(self, qtbot, sample_warranty_dto):
        dialog = WarrantyLookupDialog()
        qtbot.addWidget(dialog)

        with patch("cbpos.core.services.warranty_service.WarrantyService.search", return_value=[sample_warranty_dto]):
            dialog.search_input.setText("Smartphone")
            dialog._do_search()

        assert dialog.btn_start_claim.isEnabled() is True
        assert dialog.btn_start_claim.toolTip() == ""

    def test_lookup_dialog_claim_button_disabled_when_active_claim_exists(self, qtbot, sample_warranty_dto):
        claim_warranty = WarrantyDTO(
            **{**sample_warranty_dto.__dict__, "has_active_claim": True, "active_claim_id": 99}
        )
        dialog = WarrantyLookupDialog()
        qtbot.addWidget(dialog)

        with patch("cbpos.core.services.warranty_service.WarrantyService.search", return_value=[claim_warranty]):
            dialog.search_input.setText("Smartphone")
            dialog._do_search()

        assert dialog.btn_start_claim.isEnabled() is False
        assert dialog.btn_start_claim.toolTip() != ""


class TestWarrantySupplierDialogs:
    def test_supplier_dispatch_dialog_submit(self, qtbot, sample_claim_dto):
        from unittest.mock import MagicMock

        mock_supp = MagicMock()
        mock_supp.id = 1
        mock_supp.company_name = "Supplier Lanka"

        with patch("cbpos.core.services.supplier_service.SupplierService.get_all_suppliers", return_value=[mock_supp]):
            dialog = WarrantySupplierDispatchDialog(claim=sample_claim_dto, user_id=2)
            qtbot.addWidget(dialog)

            assert dialog.cmb_supplier.count() == 1
            dialog.txt_rma_ref.setText("RMA-12345")
            dialog.txt_notes.setText("Sent by courier")
            dialog.chk_print.setChecked(False)

            with (
                patch(
                    "cbpos.core.services.warranty_claim_service.WarrantyClaimService.send_to_supplier",
                    return_value=sample_claim_dto,
                ) as mock_send,
                patch("cbpos.ui.dialogs.warranty_supplier_dialogs.QMessageBox.information"),
            ):
                dialog._on_save()
                assert mock_send.called
                assert mock_send.call_args.kwargs["supplier_id"] == 1
                assert mock_send.call_args.kwargs["supplier_rma_ref"] == "RMA-12345"

    def test_supplier_receive_dialog_submit(self, qtbot, sample_claim_dto):
        dialog = WarrantySupplierReceiveDialog(claim=sample_claim_dto, user_id=2)
        qtbot.addWidget(dialog)

        dialog.txt_notes.setText("Received via Prompt Express")

        with (
            patch(
                "cbpos.core.services.warranty_claim_service.WarrantyClaimService.receive_from_supplier",
                return_value=sample_claim_dto,
            ) as mock_recv,
            patch("cbpos.ui.dialogs.warranty_supplier_dialogs.QMessageBox.information"),
        ):
            dialog._on_save()
            assert mock_recv.called
            assert mock_recv.call_args.kwargs["to_status"] == "SUPPLIER_RETURNED"

    def test_supplier_outcome_dialog_toggle_and_save(self, qtbot, sample_claim_dto):
        dialog = WarrantySupplierOutcomeDialog(claim=sample_claim_dto, user_id=2)
        qtbot.addWidget(dialog)

        # REPAIRED (default) -> serial and credit hidden
        assert dialog.lbl_replacement_serial.isHidden() is True
        assert dialog.lbl_credit_amount.isHidden() is True

        # REPLACED -> serial visible, credit hidden
        idx_rep = dialog.cmb_outcome.findData("REPLACED")
        dialog.cmb_outcome.setCurrentIndex(idx_rep)
        assert dialog.lbl_replacement_serial.isHidden() is False
        assert dialog.lbl_credit_amount.isHidden() is True
        dialog.txt_replacement_serial.setText("NEW-SN-888")

        # CREDIT_NOTE -> serial hidden, credit visible
        idx_cn = dialog.cmb_outcome.findData("CREDIT_NOTE")
        dialog.cmb_outcome.setCurrentIndex(idx_cn)
        assert dialog.lbl_replacement_serial.isHidden() is True
        assert dialog.lbl_credit_amount.isHidden() is False
        dialog.spn_credit_amount.setValue(12500.00)

        with (
            patch(
                "cbpos.core.services.warranty_claim_service.WarrantyClaimService.record_supplier_outcome",
                return_value=sample_claim_dto,
            ) as mock_outcome,
            patch("cbpos.ui.dialogs.warranty_supplier_dialogs.QMessageBox.information"),
        ):
            dialog._on_save()
            assert mock_outcome.called
            assert mock_outcome.call_args.kwargs["outcome"] == "CREDIT_NOTE"
            assert mock_outcome.call_args.kwargs["credit_amount"] == Decimal("12500.00")


class TestWarrantyClaimsBoardSupplierRMA:
    def test_board_view_supplier_columns_and_filter(self, qtbot, sample_claim_dto):
        rma_claim = WarrantyClaimDTO(
            **{
                **sample_claim_dto.__dict__,
                "supplier_name": "Singer PLC",
                "defective_unit_status": "SENT_TO_SUPPLIER",
                "sent_to_supplier_at": datetime(2026, 2, 1, 10, 0),
            }
        )
        with patch(
            "cbpos.core.services.warranty_claim_service.WarrantyClaimService.list_claims",
            return_value=[rma_claim],
        ):
            view = WarrantyClaimsBoardView()
            qtbot.addWidget(view)

            assert view.table.columnCount() == 9
            assert view.table.item(0, 7).text() == "Singer PLC"
            # Days out should be a number > 0
            assert view.table.item(0, 8).text() != "-"

            # Verify overdue status combo option exists
            overdue_idx = view.cmb_status.findData("OVERDUE_SUPPLIER")
            assert overdue_idx >= 0

    def test_issue_974_board_toolbar_and_print_icons_update_on_theme_change(self, qtbot, qapp):
        from cbpos.core.services.theme_service import ThemeService

        original_theme = ThemeService.current_theme
        try:
            with patch(
                "cbpos.core.services.warranty_claim_service.WarrantyClaimService.list_claims",
                return_value=[],
            ):
                view = WarrantyClaimsBoardView()
                qtbot.addWidget(view)

                ThemeService.apply_theme("Dark")
                qapp.processEvents()
                dark_refresh = view.btn_refresh.icon().pixmap(16, 16).toImage()
                dark_new = view.btn_new_claim.icon().pixmap(16, 16).toImage()

                ThemeService.apply_theme("Light")
                qapp.processEvents()
                light_refresh = view.btn_refresh.icon().pixmap(16, 16).toImage()
                light_new = view.btn_new_claim.icon().pixmap(16, 16).toImage()

                assert not dark_refresh.isNull()
                assert not light_refresh.isNull()
                assert dark_refresh != light_refresh
                # Primary emerald button uses ON_PRIMARY (#FFFFFF) in both themes (D57 / #1082)
                assert dark_new == light_new
        finally:
            ThemeService.apply_theme(original_theme)
            qapp.processEvents()

    def test_issue_t17_board_customer_first_and_supplier_first_actions(self, qtbot, sample_claim_dto):
        with patch(
            "cbpos.core.services.warranty_claim_service.WarrantyClaimService.list_claims",
            return_value=[],
        ):
            view = WarrantyClaimsBoardView()
            qtbot.addWidget(view)

        def _make(**overrides):
            return WarrantyClaimDTO(**{**sample_claim_dto.__dict__, **overrides})

        # Customer-first: RESOLVED + HELD (replacement/refund, no outcome) allows dispatch & collect
        view._update_action_buttons(
            _make(claim_status="RESOLVED", defective_unit_status="HELD", resolution="REPLACED_SAME")
        )
        assert view.btn_dispatch_supplier.isHidden() is False
        assert view.btn_collect.isHidden() is False
        assert view.btn_supplier_returned.isHidden() is True
        assert view.btn_supplier_outcome.isHidden() is True

        # Customer-first: COLLECTED + HELD (replacement/refund, no outcome) allows dispatch
        view._update_action_buttons(
            _make(claim_status="COLLECTED", defective_unit_status="HELD", resolution="REFUNDED")
        )
        assert view.btn_dispatch_supplier.isHidden() is False
        assert view.btn_supplier_returned.isHidden() is True
        assert view.btn_supplier_outcome.isHidden() is True

        # Customer-first: COLLECTED + HELD resolved as REPAIRED hides dispatch (customer took unit back)
        view._update_action_buttons(
            _make(claim_status="COLLECTED", defective_unit_status="HELD", resolution="REPAIRED")
        )
        assert view.btn_dispatch_supplier.isHidden() is True

        # Customer-first: COLLECTED + HELD after REPAIRED outcome hides dispatch
        view._update_action_buttons(
            _make(
                claim_status="COLLECTED",
                defective_unit_status="HELD",
                resolution="REPLACED_SAME",
                supplier_outcome="REPAIRED",
            )
        )
        assert view.btn_dispatch_supplier.isHidden() is True

        # Customer-first: COLLECTED + SENT_TO_SUPPLIER allows receive & outcome
        view._update_action_buttons(
            _make(claim_status="COLLECTED", defective_unit_status="SENT_TO_SUPPLIER", supplier_id=5)
        )
        assert view.btn_dispatch_supplier.isHidden() is True
        assert view.btn_supplier_returned.isHidden() is False
        assert view.btn_supplier_outcome.isHidden() is False

        # Customer-first: COLLECTED + RETURNED_FROM_SUPPLIER allows outcome only
        view._update_action_buttons(
            _make(claim_status="COLLECTED", defective_unit_status="RETURNED_FROM_SUPPLIER", supplier_id=5)
        )
        assert view.btn_supplier_returned.isHidden() is True
        assert view.btn_supplier_outcome.isHidden() is False

        # Supplier-first: SUPPLIER_DISPATCHED + SENT_TO_SUPPLIER allows return, outcome, AND advance resolve
        view._update_action_buttons(
            _make(claim_status="SUPPLIER_DISPATCHED", defective_unit_status="SENT_TO_SUPPLIER", supplier_id=5)
        )
        assert view.btn_supplier_returned.isHidden() is False
        assert view.btn_supplier_outcome.isHidden() is False
        assert view.btn_resolve.isHidden() is False

        # Inconsistent state: IN_INSPECTION + HELD with supplier_id set hides outcome
        view._update_action_buttons(_make(claim_status="IN_INSPECTION", defective_unit_status="HELD", supplier_id=5))
        assert view.btn_dispatch_supplier.isHidden() is False
        assert view.btn_supplier_outcome.isHidden() is True

        # SUPPLIER_DISPATCHED + HELD hides return & outcome (service requires SENT_TO_SUPPLIER)
        view._update_action_buttons(
            _make(claim_status="SUPPLIER_DISPATCHED", defective_unit_status="HELD", supplier_id=5)
        )
        assert view.btn_supplier_returned.isHidden() is True
        assert view.btn_supplier_outcome.isHidden() is True

        # SUPPLIER_RETURNED + RETURNED_FROM_SUPPLIER allows inspect, outcome, resolve
        view._update_action_buttons(
            _make(claim_status="SUPPLIER_RETURNED", defective_unit_status="RETURNED_FROM_SUPPLIER", supplier_id=5)
        )
        assert view.btn_inspect.isHidden() is False
        assert view.btn_supplier_returned.isHidden() is True
        assert view.btn_supplier_outcome.isHidden() is False
        assert view.btn_resolve.isHidden() is False

    def test_issue_t15_resolve_dialog_excludes_same_product_for_different_model(self, qtbot, sample_claim_dto):
        from unittest.mock import MagicMock

        same_prod = MagicMock(
            id=sample_claim_dto.product_id, name_en="Same Model A", stock_qty=Decimal("5.000"), is_active=True
        )
        other_prod = MagicMock(id=999, name_en="Different Model B", stock_qty=Decimal("3.000"), is_active=True)
        inactive_prod = MagicMock(id=1000, name_en="Inactive Model C", stock_qty=Decimal("2.000"), is_active=False)

        dialog = WarrantyClaimResolveDialog(claim=sample_claim_dto, user_id=2)
        qtbot.addWidget(dialog)

        with patch(
            "cbpos.ui.dialogs.warranty_claim_resolve_dialog.ProductService.get_all_products",
            return_value=[same_prod, other_prod, inactive_prod],
        ):
            dialog.cmb_resolution.setCurrentIndex(dialog.cmb_resolution.findData("REPLACED_DIFFERENT"))

        data_ids = [dialog.cmb_replacement_product.itemData(i) for i in range(dialog.cmb_replacement_product.count())]
        assert data_ids == [999]

    def test_issue_t17_resolve_dialog_supplier_dispatched_disables_direct_repair_and_rejection(
        self, qtbot, sample_claim_dto
    ):
        dispatched_claim = WarrantyClaimDTO(**{**sample_claim_dto.__dict__, "claim_status": "SUPPLIER_DISPATCHED"})
        dialog = WarrantyClaimResolveDialog(claim=dispatched_claim, user_id=2)
        qtbot.addWidget(dialog)

        model = dialog.cmb_resolution.model()
        repaired_idx = dialog.cmb_resolution.findData("REPAIRED")
        rejected_idx = dialog.cmb_resolution.findData("REJECTED_UNCOVERED")
        rep_same_idx = dialog.cmb_resolution.findData("REPLACED_SAME")
        rep_diff_idx = dialog.cmb_resolution.findData("REPLACED_DIFFERENT")
        refund_idx = dialog.cmb_resolution.findData("REFUNDED")

        assert model.item(repaired_idx).isEnabled() is False
        assert model.item(rejected_idx).isEnabled() is False
        assert model.item(rep_same_idx).isEnabled() is True
        assert model.item(rep_diff_idx).isEnabled() is True
        assert model.item(refund_idx).isEnabled() is True
        assert dialog.cmb_resolution.currentData() == "REPLACED_SAME"
