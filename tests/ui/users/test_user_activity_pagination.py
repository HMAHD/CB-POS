"""UI regression tests for T22: UserView activity history pagination and stable ordering."""

from datetime import datetime, timedelta

import pytest

from cbpos.core.models import AuditLog, Permission, Role, User
from cbpos.core.services.user_service import UserService
from cbpos.ui.views.user_view import UserView

pytestmark = pytest.mark.usefixtures("qapp")


def test_t22_activity_pagination_reaches_records_beyond_first_page_with_tied_timestamps(db_session, qtbot):
    """Records beyond page 1 remain reachable with deterministic (timestamp DESC, id DESC) ordering."""
    perm = Permission(code="t22.view")
    role = Role(name="T22Role", permissions=[perm])
    user = User(username="t22_user", pin_hash="hash", role=role)
    db_session.add_all([perm, role, user])
    db_session.flush()

    same_ts = datetime.now() - timedelta(minutes=5)
    total_rows = 215
    for i in range(total_rows):
        db_session.add(
            AuditLog(
                user_id=user.id,
                action="LOGIN",
                event_type="LOGIN",
                timestamp=same_ts,
                details=f"seq={i}",
            )
        )
    db_session.commit()

    page1 = UserService.get_recent_activity(limit=200, offset=0)
    page2 = UserService.get_recent_activity(limit=200, offset=200)
    assert len(page1) == 200
    assert len(page2) == 15
    ids_p1 = [r.id for r in page1]
    ids_p2 = [r.id for r in page2]
    assert set(ids_p1).isdisjoint(set(ids_p2))
    assert ids_p1 + ids_p2 == sorted(ids_p1 + ids_p2, reverse=True)
    assert UserService.count_activity() >= total_rows

    view = UserView()
    qtbot.addWidget(view)
    view.tabs.setCurrentIndex(1)
    assert hasattr(view, "log_pagination")
    assert view.log_table.rowCount() == 200
    assert view.log_pagination.current_page == 0
    assert view.log_pagination.total_pages >= 2
    assert view.log_pagination._btn_next.isEnabled()

    view.log_pagination._btn_next.click()
    assert view.log_pagination.current_page == 1
    assert view.log_table.rowCount() >= 15
    page2_details = {view.log_table.item(r, 5).text() for r in range(view.log_table.rowCount())}
    assert any("seq=0" in d for d in page2_details)

    # Filter resets back to page 0
    view.log_filter_btn.click()
    assert view.log_pagination.current_page == 0
