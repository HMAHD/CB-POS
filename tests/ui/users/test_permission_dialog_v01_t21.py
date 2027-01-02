"""UI regression tests for V01 (separate-session permission ID compare) and T21 (atomic save & UI recovery)."""

from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cbpos.core.database import Base, Database
from cbpos.core.models import AuditLog, Permission, Role
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.permission_service import PermissionService
from cbpos.ui.dialogs.permission_dialog import PermissionDialog


def _make_independent_db(tmp_path):
    """Create a real file-backed SQLite Database instance using independent sessions per call."""
    db_path = tmp_path / "perm_v01.sqlite"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session_local = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    fake_db = object.__new__(Database)
    fake_db.engine = engine
    fake_db.SessionLocal = session_local
    fake_db._db_mode = "standalone"
    return fake_db, engine


def test_v01_save_unchanged_overlapping_roles_across_separate_sessions_preserves_all_grants(
    qtbot, tmp_path, monkeypatch
):
    """Opening and saving two overlapping roles loaded from separate sessions must preserve every grant."""
    fake_db, engine = _make_independent_db(tmp_path)
    monkeypatch.setattr("cbpos.core.database.Database.__new__", lambda cls: fake_db)
    monkeypatch.setattr(AuthService, "get_current_user", lambda: None)

    try:
        with fake_db.get_session() as session:
            p_shared = Permission(code="v01.shared", description="Shared", group="Sales")
            p_a = Permission(code="v01.only_a", description="Only A", group="Sales")
            p_b = Permission(code="v01.only_b", description="Only B", group="Inventory")
            role_a = Role(name="V01RoleA", permissions=[p_shared, p_a])
            role_b = Role(name="V01RoleB", permissions=[p_shared, p_b])
            session.add_all([p_shared, p_a, p_b, role_a, role_b])
            session.commit()
            role_a_id, role_b_id = role_a.id, role_b.id

        # Separate sessions in UserService.get_all_roles() and PermissionService.get_all_permissions()
        # return distinct Permission ORM instances (different Python object identities).
        dialog = PermissionDialog()
        qtbot.addWidget(dialog)

        with (
            patch("cbpos.ui.dialogs.permission_dialog.QMessageBox"),
            patch.object(dialog, "accept") as mock_accept,
            patch.object(
                PermissionService, "update_roles_permissions", wraps=PermissionService.update_roles_permissions
            ) as spy_bulk,
        ):
            dialog.save_changes()
            mock_accept.assert_called_once()
            # Unchanged roles should be skipped (no redundant write/audit row)
            if spy_bulk.called:
                assert spy_bulk.call_args.args[0] == {}

        with fake_db.get_session() as verify_session:
            assert {p.code for p in verify_session.get(Role, role_a_id).permissions} == {"v01.shared", "v01.only_a"}
            assert {p.code for p in verify_session.get(Role, role_b_id).permissions} == {"v01.shared", "v01.only_b"}
            assert verify_session.query(AuditLog).filter_by(action="UPDATE_PERMISSIONS").count() == 0
    finally:
        engine.dispose()


def test_t21_dialog_stays_open_and_preserves_db_when_bulk_save_fails(qtbot, tmp_path, monkeypatch):
    """When PermissionService fails midway during save, no role is changed and the dialog stays open."""
    fake_db, engine = _make_independent_db(tmp_path)
    monkeypatch.setattr("cbpos.core.database.Database.__new__", lambda cls: fake_db)
    monkeypatch.setattr(AuthService, "get_current_user", lambda: None)

    try:
        with fake_db.get_session() as session:
            p1 = Permission(code="t21ui.p1", description="P1", group="Sales")
            p2 = Permission(code="t21ui.p2", description="P2", group="Sales")
            role_a = Role(name="T21UIRoleA", permissions=[p1])
            role_b = Role(name="T21UIRoleB", permissions=[p2])
            session.add_all([p1, p2, role_a, role_b])
            session.commit()
            role_a_id, role_b_id, p2_id = role_a.id, role_b.id, p2.id

        dialog = PermissionDialog()
        qtbot.addWidget(dialog)

        # Tick p2 on role_a and untick p2 on role_b
        from PyQt6.QtCore import Qt

        col_a = 1 + next(i for i, r in enumerate(dialog.roles) if r.id == role_a_id)
        col_b = 1 + next(i for i, r in enumerate(dialog.roles) if r.id == role_b_id)
        root = dialog.tree.invisibleRootItem()
        for g in range(root.childCount()):
            group = root.child(g)
            for c in range(group.childCount()):
                item = group.child(c)
                if item.data(0, Qt.ItemDataRole.UserRole) == p2_id:
                    item.setCheckState(col_a, Qt.CheckState.Checked)
                    item.setCheckState(col_b, Qt.CheckState.Unchecked)

        orig_apply = PermissionService._apply_role_permissions
        calls = 0

        def fail_second(session, role_id, permission_ids, *args, **kwargs):
            nonlocal calls
            calls += 1
            res = orig_apply(session, role_id, permission_ids, *args, **kwargs)
            if calls == 2:
                raise RuntimeError("boom midway")
            return res

        with (
            patch.object(PermissionService, "_apply_role_permissions", side_effect=fail_second),
            patch("cbpos.ui.dialogs.permission_dialog.QMessageBox.critical") as mock_crit,
            patch.object(dialog, "accept") as mock_accept,
        ):
            dialog.save_changes()
            mock_crit.assert_called_once()
            mock_accept.assert_not_called()

        with fake_db.get_session() as verify_session:
            assert {p.code for p in verify_session.get(Role, role_a_id).permissions} == {"t21ui.p1"}
            assert {p.code for p in verify_session.get(Role, role_b_id).permissions} == {"t21ui.p2"}
    finally:
        engine.dispose()
