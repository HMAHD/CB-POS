"""#279 / #968: Focused New GRN header layout balancing and responsive 2-col/1-col grid."""

import pytest

from cbpos.ui.views.purchase_view import PurchaseView

pytestmark = pytest.mark.usefixtures("qapp")


class TestGrnHeaderRowStretchFactors:
    def test_two_column_grid_gives_both_field_columns_equal_stretch(self, db_session):
        view = PurchaseView()
        view._relayout_grn_header(1100, force=True)
        layout = view.grn_form_layout

        assert layout.columnStretch(1) > layout.columnStretch(0)
        assert layout.columnStretch(3) > layout.columnStretch(2)
        assert layout.columnStretch(1) == layout.columnStretch(3)

        assert layout.indexOf(view.supplier_combo) >= 0
        assert layout.indexOf(view.invoice_input) >= 0
        assert layout.indexOf(view.date_input) >= 0
        assert layout.indexOf(view._grn_po_field_widget) >= 0

    def test_narrow_width_reflows_to_single_column_with_field_stretch(self, db_session):
        view = PurchaseView()
        view._relayout_grn_header(700, force=True)
        layout = view.grn_form_layout

        assert view._grn_header_columns == 1
        assert layout.columnStretch(1) >= 1
        assert layout.columnStretch(3) == 0
