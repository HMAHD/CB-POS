"""Regression tests for #1085: CategoryManagerDialog and UnitManagerDialog 2-pane CRUD overhaul."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHeaderView, QScrollArea

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Role, Unit, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.services.unit_service import UnitService
from cbpos.core.utils.terminal_guard import CatalogReadOnlyError
from cbpos.i18n import _t
from cbpos.ui.dialogs.category_manager import CategoryManagerDialog
from cbpos.ui.dialogs.unit_manager import UnitManagerDialog
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.widgets.status_pill_delegate import StatusPillDelegate

DIALOGS_DIR = Path(__file__).resolve().parents[3] / "cbpos" / "ui" / "dialogs"


def _make_editor(db_session, username: str) -> User:
    perm = db_session.query(Permission).filter(Permission.code == Permissions.INVENTORY_EDIT).first()
    if perm is None:
        perm = Permission(code=Permissions.INVENTORY_EDIT, description="Edit inventory")
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"Role_{username}", permissions=[perm])
    db_session.add(role)
    db_session.flush()
    user = User(username=username, pin_hash=f"pin_{username}", role_id=role.id, is_active=True)
    db_session.add(user)
    db_session.flush()
    return user


def test_issue_1085_category_manager_search_inline_validation_and_readonly_guard(qtbot, db_session, monkeypatch):
    """CategoryManagerDialog must use 2-pane CRUD, search, inline errors, quiet saves, and read-only guard."""
    editor = _make_editor(db_session, "cat_ui_editor_1085")
    AuthService._current_user = editor

    src = (DIALOGS_DIR / "category_manager.py").read_text(encoding="utf-8")
    assert "#00BCEB" not in src, "Raw hex #00BCEB remains in category_manager.py"
    assert "#FFFFFF" not in src, "Raw hex #FFFFFF remains in category_manager.py"
    assert '" (inactive)"' not in src, "Hardcoded ' (inactive)' remains in category_manager.py"

    monkeypatch.setattr("cbpos.ui.dialogs.category_manager.catalog_is_read_only", lambda: False)
    dlg = CategoryManagerDialog()
    qtbot.addWidget(dlg)

    assert dlg.minimumWidth() >= 680
    assert dlg.minimumHeight() >= 480
    assert dlg.width() <= 840
    assert dlg.height() <= 600

    scroll = dlg.findChild(QScrollArea, "CrudDetailScroll")
    card = dlg.findChild(QFrame, "CrudDetailCard")
    assert scroll is not None and card is not None
    assert scroll.widget() is card or card.parent() is scroll.widget()

    assert dlg.btn_clear.property("class") == "secondary"
    assert dlg.btn_close.property("class") == "secondary"
    assert dlg.tree.header().sectionResizeMode(0) == QHeaderView.ResizeMode.Stretch
    assert dlg.tree.header().sectionResizeMode(1) == QHeaderView.ResizeMode.ResizeToContents
    assert dlg.tree.header().stretchLastSection() is False

    # Blank save shows inline error WITHOUT QMessageBox.warning
    with patch("cbpos.ui.dialogs.category_manager.QMessageBox.warning") as mock_warn:
        dlg.txt_name.clear()
        dlg._save_category()
        mock_warn.assert_not_called()
    assert not dlg.lbl_inline_error.isHidden()
    assert dlg.txt_name.property("error") is True

    # Valid save creates category quietly WITHOUT QMessageBox.information
    with patch("cbpos.ui.dialogs.category_manager.QMessageBox.information") as mock_info:
        dlg.txt_name.setText("Bakery_1085")
        dlg._save_category()
        mock_info.assert_not_called()
    assert not dlg.lbl_status_feedback.isHidden()
    assert dlg.lbl_mode_heading.text() == _t("category_manager.new_title")

    # Add subcategory and verify search keeps parent branch visible
    root_item = dlg.tree.topLevelItem(0)
    assert root_item is not None
    dlg.tree.setCurrentItem(root_item)
    dlg._clear_form()
    parent_idx = dlg.combo_parent.findText("Bakery_1085")
    assert parent_idx >= 0
    dlg.combo_parent.setCurrentIndex(parent_idx)
    dlg.txt_name.setText("Pastries_1085")
    dlg._save_category()

    dlg.txt_search.setText("Pastries_1085")
    matched_parents = [
        dlg.tree.topLevelItem(i) for i in range(dlg.tree.topLevelItemCount()) if not dlg.tree.topLevelItem(i).isHidden()
    ]
    assert len(matched_parents) == 1
    assert matched_parents[0].text(0) == "Bakery_1085"
    dlg.txt_search.clear()
    assert not matched_parents[0].isHidden()

    # Read-only till guard
    monkeypatch.setattr("cbpos.ui.dialogs.category_manager.catalog_is_read_only", lambda: True)
    monkeypatch.setattr("cbpos.ui.widgets.read_only_banner.catalog_is_read_only", lambda: True)
    ro_dlg = CategoryManagerDialog()
    qtbot.addWidget(ro_dlg)
    assert not ro_dlg.read_only_banner.isHidden()
    for w in (
        ro_dlg.txt_name,
        ro_dlg.combo_parent,
        ro_dlg.chk_vat_exempt,
        ro_dlg.chk_sscl_exempt,
        ro_dlg.btn_save,
        ro_dlg.btn_clear,
        ro_dlg.btn_delete,
        ro_dlg.btn_new,
        ro_dlg.btn_pick_color,
    ):
        assert not w.isEnabled()
        assert w.toolTip() == _t("catalog.read_only_tooltip")

    # Ctrl+N / _clear_form() must be a no-op on a read-only till
    ro_dlg.txt_name.setText("KeepMe")
    ro_dlg._clear_form()
    assert ro_dlg.txt_name.text() == "KeepMe"


def test_issue_1085_unit_manager_quiet_save_status_pill_reactivate_and_readonly_guard(qtbot, db_session, monkeypatch):
    """UnitManagerDialog must show 5 columns w/ status pill, quiet saves, inline errors, reactivate, and RO guard."""
    editor = _make_editor(db_session, "unit_ui_editor_1085")
    AuthService._current_user = editor

    inactive_unit = Unit(name="OldPack_1085", abbreviation="opk", decimal_places=0, is_active=False)
    db_session.add(inactive_unit)
    db_session.flush()

    monkeypatch.setattr("cbpos.ui.dialogs.unit_manager.catalog_is_read_only", lambda: False)
    dlg = UnitManagerDialog()
    qtbot.addWidget(dlg)

    assert dlg.minimumWidth() >= 680
    assert dlg.minimumHeight() >= 480
    scroll = dlg.findChild(QScrollArea, "CrudDetailScroll")
    card = dlg.findChild(QFrame, "CrudDetailCard")
    assert scroll is not None and card is not None
    assert dlg.table.verticalHeader().isVisible() is False

    assert dlg.table.columnCount() == 5
    assert dlg.table.isColumnHidden(0) is True
    assert dlg.table.horizontalHeader().sectionResizeMode(1) == QHeaderView.ResizeMode.Stretch
    assert isinstance(dlg.table.itemDelegateForColumn(4), StatusPillDelegate)

    # Blank validation uses inline error WITHOUT QMessageBox.warning
    with patch("cbpos.ui.dialogs.unit_manager.QMessageBox.warning") as mock_warn:
        dlg.txt_name.clear()
        dlg.txt_abbr.clear()
        dlg._save_unit()
        mock_warn.assert_not_called()
    assert not dlg.lbl_inline_error.isHidden()
    assert dlg.txt_name.property("error") is True

    # Valid save creates unit quietly WITHOUT QMessageBox.information
    with patch("cbpos.ui.dialogs.unit_manager.QMessageBox.information") as mock_info:
        dlg.txt_name.setText("Bundle_1085")
        dlg.txt_abbr.setText("bnd")
        dlg.spin_decimals.setValue(1)
        dlg._save_unit()
        mock_info.assert_not_called()
    assert not dlg.lbl_status_feedback.isHidden()
    assert dlg.lbl_mode_heading.text() == _t("unit_manager.new_title")

    # Search filters by abbreviation
    dlg.txt_search.setText("opk")
    visible_rows = [r for r in range(dlg.table.rowCount()) if not dlg.table.isRowHidden(r)]
    assert len(visible_rows) == 1
    assert dlg.table.item(visible_rows[0], 1).text() == "OldPack_1085"

    # Selecting inactive unit hides btn_delete and shows btn_reactivate
    dlg.table.selectRow(visible_rows[0])
    dlg.table.setCurrentCell(visible_rows[0], 1)
    assert dlg.btn_delete.isHidden()
    assert not dlg.btn_reactivate.isHidden()
    assert dlg.btn_reactivate.property("class") == "secondary"
    assert dlg.lbl_mode_heading.text() == _t("unit_manager.edit_title", name="OldPack_1085")

    # Right-aligned numeric decimal column
    dec_align = dlg.table.item(visible_rows[0], 3).textAlignment()
    assert bool(dec_align & Qt.AlignmentFlag.AlignRight)

    # Clicking Reactivate restores active status pill
    dlg.btn_reactivate.click()
    assert UnitService.get_by_id(inactive_unit.id).is_active is True

    # PermissionError & CatalogReadOnlyError caught cleanly via QMessageBox.warning
    dlg._clear_form()
    dlg.txt_name.setText("Blocked_1085")
    dlg.txt_abbr.setText("blk")
    for exc in (PermissionError("Permission denied: inventory.edit required"), CatalogReadOnlyError()):
        with (
            patch("cbpos.ui.dialogs.unit_manager.UnitService.create", side_effect=exc),
            patch("cbpos.ui.dialogs.unit_manager.QMessageBox.warning") as mock_warn,
        ):
            dlg._save_unit()
            mock_warn.assert_called_once()

    # Read-only till guard
    monkeypatch.setattr("cbpos.ui.dialogs.unit_manager.catalog_is_read_only", lambda: True)
    monkeypatch.setattr("cbpos.ui.widgets.read_only_banner.catalog_is_read_only", lambda: True)
    ro_dlg = UnitManagerDialog()
    qtbot.addWidget(ro_dlg)
    assert not ro_dlg.read_only_banner.isHidden()
    for w in (
        ro_dlg.txt_name,
        ro_dlg.txt_abbr,
        ro_dlg.spin_decimals,
        ro_dlg.btn_save,
        ro_dlg.btn_clear,
        ro_dlg.btn_delete,
        ro_dlg.btn_reactivate,
        ro_dlg.btn_new,
    ):
        assert not w.isEnabled()
        assert w.toolTip() == _t("catalog.read_only_tooltip")

    # Ctrl+N / _clear_form() must be a no-op on a read-only till
    ro_dlg.txt_name.setText("KeepUnit")
    ro_dlg._clear_form()
    assert ro_dlg.txt_name.text() == "KeepUnit"


def test_issue_1085_crud_dialog_qss_parity_in_both_themes(qapp):
    """Dark and Light QSS must style Category/Unit views with distinct alternating rows and CRUD card rules."""
    import re

    for theme in ("Dark", "Light"):
        qss = ThemeService.render_stylesheet(theme).lower()
        tokens = THEME_TOKENS[theme]
        m = re.search(
            r"qdialog#categorymanagerdialog qtreewidget,\s*qdialog#unitmanagerdialog qtablewidget\s*\{([^}]*)\}",
            qss,
        )
        assert m is not None, f"{theme} QSS missing combined Category/Unit list rule"
        body = m.group(1)
        assert f"background-color: {tokens['SURFACE_1'].lower()}" in body
        assert f"alternate-background-color: {tokens['SURFACE_2'].lower()}" in body
        for token in (
            "qframe#readonlycatalogbanner qlabel",
            "qscrollarea#cruddetailscroll",
            "qframe#cruddetailcard",
            "qframe#cruddivider",
            "qlabel#crudcountbadge",
            "qlabel#crudheadersubtitle",
            "qlabel#crudcolorhex",
            "qlabel#crudmodeheading",
            "qlabel#crudstatusfeedback",
            "qlabel#crudinlineerror",
            "qdialog#categorymanagerdialog qtreewidget::item:hover:!selected",
            "qdialog#unitmanagerdialog qtablewidget::item:hover:!selected",
            'qlineedit[error="true"]',
        ):
            assert token in qss, f"{theme} QSS missing {token}"
