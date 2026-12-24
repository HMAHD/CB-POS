"""Unit tests for dialog alternating row colors enforcement and D55 no-scrim contract (#538, #1079)."""

import pytest
from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QTableWidget,
    QTreeWidget,
    QWidget,
)

from cbpos.ui.dialogs.advanced_search_dialog import AdvancedSearchDialog
from cbpos.ui.dialogs.customer_editor import CustomerEditor
from cbpos.ui.dialogs.permission_dialog import PermissionDialog
from cbpos.ui.dialogs.proforma_dialog import ProformaDialog
from cbpos.ui.dialogs.stock_history_dialog import StockHistoryDialog
from cbpos.ui.dialogs.valuation_dialog import ValuationDialog
from cbpos.ui.widgets.modal_dimmer import (
    ModalDimmerManager,
    install_modal_dimmer_filter,
    uninstall_modal_dimmer_filter,
)

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def _cleanup_modal_dimmer():
    """Ensure ModalDimmerManager filter and state never leak across tests."""
    yield
    uninstall_modal_dimmer_filter()
    if ModalDimmerManager._instance is not None:
        ModalDimmerManager._instance.reset()


class TestNoModalBackdropScrimD55:
    """Verifies Decision D55 (#1079): no backdrop scrim is created or left behind by modal dialogs."""

    def test_issue_1079_modal_dialogs_and_static_message_boxes_never_create_backdrop_scrim(self):
        install_modal_dimmer_filter()
        win = QMainWindow()
        win.resize(800, 600)
        win.show()
        try:
            dlg = QDialog(win)
            dlg.setModal(True)
            dlg.resize(300, 200)
            dlg.show()
            assert win.findChildren(QWidget, "ModalDimmer") == []
            dlg.hide()

            # Static C++-owned QMessageBox with transient SIP wrapper churn while open
            keep = []

            def _close_box():
                for _ in range(5):
                    keep.append(QObject())
                    keep.append(QLabel())
                active = QApplication.activeModalWidget()
                if active is not None:
                    active.accept()

            QTimer.singleShot(15, _close_box)
            QMessageBox.information(win, "Saved", "Done")

            assert win.findChildren(QWidget, "ModalDimmer") == []
        finally:
            win.close()
            win.deleteLater()


class TestAlternatingRowColorsInDialogs:
    """Verifies that dialog tables and trees have alternating row colors enabled."""

    def test_manager_enables_alternating_colors_on_unconfigured_dialog(self):
        install_modal_dimmer_filter()
        win = QMainWindow()
        win.show()

        dlg = QDialog(win)
        dlg.setModal(True)
        tbl = QTableWidget(dlg)
        tree = QTreeWidget(dlg)

        assert tbl.alternatingRowColors() is False
        assert tree.alternatingRowColors() is False

        dlg.show()
        assert tbl.alternatingRowColors() is True
        assert tree.alternatingRowColors() is True
        dlg.hide()

    def test_dialog_instances_have_alternating_row_colors_explicitly_set(self, db_session):
        from cbpos.core.models import Product

        # ValuationDialog table
        vd = ValuationDialog()
        assert vd.table.alternatingRowColors() is True

        # StockHistoryDialog table
        prod = Product(name_en="Test Product", barcode="999001", cost=10, price=20, stock_qty=5)
        sh = StockHistoryDialog(product=prod)
        assert sh.table.alternatingRowColors() is True

        # CustomerEditor tables
        ce = CustomerEditor()
        assert ce.contact_table.alternatingRowColors() is True
        assert ce.points_history_table.alternatingRowColors() is True
        _history_tab = ce.create_history_tab()
        assert ce.history_table.alternatingRowColors() is True

        # PermissionDialog tree
        pd = PermissionDialog()
        assert pd.tree.alternatingRowColors() is True

        # AdvancedSearchDialog table
        asd = AdvancedSearchDialog()
        assert asd.table.alternatingRowColors() is True

        # ProformaDialog items table
        pfd = ProformaDialog()
        assert pfd.items_table.alternatingRowColors() is True
