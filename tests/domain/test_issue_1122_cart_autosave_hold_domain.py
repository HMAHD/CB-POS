"""Domain regression tests for #1122 (AU08: active baskets, autosave, hold, recall)."""

import json
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import text

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import ADMIN_ROLE_NAME
from cbpos.core.database import Database
from cbpos.core.models import Product, Role, SuspendedTransaction, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.cart_autosave_service import CartAutosaveService
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.suspended_transaction_service import SuspendedTransactionService


@pytest.fixture
def admin_user(db_session):
    """Create and authenticate an admin user."""
    role = db_session.query(Role).filter_by(name=ADMIN_ROLE_NAME).first()
    if not role:
        role = Role(name=ADMIN_ROLE_NAME)
        db_session.add(role)
        db_session.commit()

    user = db_session.query(User).filter_by(username="admin_1122_dom").first()
    if not user:
        user = User(username="admin_1122_dom", pin_hash="hash", role_id=role.id, is_active=True)
        db_session.add(user)
        db_session.commit()

    AuthService._current_user = user
    FeatureFlags.set(Features.POWER_CUT_AUTOSAVE, True, acting_user_id=user.id)
    yield user
    AuthService._current_user = None


@pytest.fixture
def clean_suspended(db_session, admin_user):
    """Ensure clean suspended_transactions table and autosave registry."""
    db = Database()
    with db.get_session() as session:
        session.execute(text("DELETE FROM suspended_transactions"))
        session.commit()
    CartAutosaveService.reset_registry()
    yield db
    with db.get_session() as session:
        session.execute(text("DELETE FROM suspended_transactions"))
        session.commit()
    CartAutosaveService.reset_registry()


@pytest.fixture
def products(clean_suspended):
    """Create two active products."""
    db = clean_suspended
    with db.get_session() as session:
        p1 = Product(
            name_en="Item Alpha 1122",
            barcode="1122-DOM-A",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("50.000"),
            is_active=True,
        )
        p2 = Product(
            name_en="Item Beta 1122",
            barcode="1122-DOM-B",
            price=Decimal("250.00"),
            cost=Decimal("120.00"),
            stock_qty=Decimal("50.000"),
            is_active=True,
        )
        session.add_all([p1, p2])
        session.commit()
        session.refresh(p1)
        session.refresh(p2)
        return p1, p2


@pytest.mark.domain
def test_issue_1122_w02_hold_autosave_moves_draft_to_held_bill_atomically(clean_suspended, products):
    """W02: hold_autosave moves draft to a held bill and tombstones the autosave atomically."""
    p1, _ = products
    term_id = "TERM-1122-W02-HOLD"
    cart_a = CartService()
    cart_a.add_item(p1, Decimal("2.000"))
    snap_a = CartAutosaveService.snapshot_cart(cart_a)
    assert CartAutosaveService.save(snap_a, term_id, 1) is True

    held_id = CartAutosaveService.hold_autosave(term_id, note="Held from recovery")
    assert held_id is not None
    assert CartAutosaveService.has_autosave(term_id) is False

    held_bills = SuspendedTransactionService.get_held_bills()
    assert [b.id for b in held_bills] == [held_id]

    recalled = CartService()
    res = SuspendedTransactionService.recall_bill(held_id, recalled)
    assert res.ok is True
    assert len(recalled.items) == 1
    assert recalled.items[0]["product"].id == p1.id
    assert recalled.items[0]["qty"] == Decimal("2.000")
    assert SuspendedTransactionService.get_held_bill_count() == 0


@pytest.mark.domain
def test_issue_1122_w02_save_preserves_deferred_autosave_before_overwriting(clean_suspended, products):
    """W02: Saving draft B with preserve_existing_id preserves deferred draft A as a held bill."""
    p1, p2 = products
    term_id = "TERM-1122-W02-SAVE"

    cart_a = CartService()
    cart_a.add_item(p1, Decimal("1.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True
    summary_a = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_a is not None

    cart_b = CartService()
    cart_b.add_item(p2, Decimal("3.000"))
    assert (
        CartAutosaveService.save(
            CartAutosaveService.snapshot_cart(cart_b),
            term_id,
            2,
            preserve_existing_id=summary_a["id"],
        )
        is True
    )

    # Draft B is recoverable from autosave
    summary_b = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_b is not None
    assert summary_b["total"] == Decimal("750.00")

    # Draft A is recoverable as a held bill exactly once
    held_bills = SuspendedTransactionService.get_held_bills()
    assert len(held_bills) == 1
    recalled_a = CartService()
    assert SuspendedTransactionService.recall_bill(held_bills[0].id, recalled_a).ok is True
    assert recalled_a.items[0]["product"].id == p1.id
    assert SuspendedTransactionService.get_held_bill_count() == 0


@pytest.mark.domain
def test_issue_1122_w02_hold_bill_and_consume_autosave_preserves_deferred_draft(clean_suspended, products):
    """W02: Holding cart B while draft A is deferred keeps both A and B as separate held bills."""
    p1, p2 = products
    term_id = "TERM-1122-W02-BOTH"

    cart_a = CartService()
    cart_a.add_item(p1, Decimal("2.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True
    summary_a = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_a is not None

    cart_b = CartService()
    cart_b.add_item(p2, Decimal("4.000"))
    held_b_id = SuspendedTransactionService.hold_bill_and_consume_autosave(
        cart_b,
        term_id,
        note="Bill B",
        preserve_existing_id=summary_a["id"],
    )
    assert held_b_id is not None
    assert CartAutosaveService.has_autosave(term_id) is False

    held_bills = SuspendedTransactionService.get_held_bills()
    assert len(held_bills) == 2
    product_ids = set()
    for bill in held_bills:
        c = CartService()
        assert SuspendedTransactionService.recall_bill(bill.id, c).ok is True
        product_ids.add(c.items[0]["product"].id)
    assert product_ids == {p1.id, p2.id}


@pytest.mark.domain
def test_issue_1122_w04_recall_bill_replay_failure_preserves_cart_and_held_bill(clean_suspended, products):
    """W04: Failing replay on 2nd item leaves caller's cart unchanged and held bill intact."""
    p1, p2 = products

    # Caller's active cart A
    active_cart = CartService()
    active_cart.add_item(p1, Decimal("2.000"))
    active_cart.apply_cart_discount("FIXED", Decimal("25.00"))

    # Held bill B with 2 items
    held_cart = CartService()
    held_cart.add_item(p1, Decimal("1.000"))
    held_cart.add_item(p2, Decimal("3.000"))
    held_id = SuspendedTransactionService.hold_bill(held_cart, note="Bill B")
    assert held_id is not None

    orig_add_item = CartService.add_item
    call_count = 0

    def fail_second_item(self, *args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise RuntimeError("Simulated replay failure on 2nd item")
        return orig_add_item(self, *args, **kwargs)

    with patch.object(CartService, "add_item", fail_second_item):
        res = SuspendedTransactionService.recall_bill(held_id, active_cart)

    assert res.ok is False
    # Caller's cart A must be completely unchanged
    assert len(active_cart.items) == 1
    assert active_cart.items[0]["product"].id == p1.id
    assert active_cart.items[0]["qty"] == Decimal("2.000")
    assert active_cart.cart_discount_type == "FIXED"
    assert active_cart.cart_discount_value == Decimal("25.00")
    # Held bill B must still exist in DB
    assert SuspendedTransactionService.get_held_bill_count() == 1


@pytest.mark.domain
def test_issue_1122_w04_recall_bill_commit_failure_preserves_cart_and_held_bill(clean_suspended, products):
    """W04: Failing DB commit during recall leaves caller's cart unchanged and held bill intact."""
    p1, p2 = products

    active_cart = CartService()
    active_cart.add_item(p1, Decimal("5.000"))

    held_cart = CartService()
    held_cart.add_item(p2, Decimal("1.000"))
    held_id = SuspendedTransactionService.hold_bill(held_cart, note="Bill B")
    assert held_id is not None

    with patch("sqlalchemy.orm.session.Session.commit", side_effect=RuntimeError("Simulated commit failure")):
        res = SuspendedTransactionService.recall_bill(held_id, active_cart)

    assert res.ok is False
    assert len(active_cart.items) == 1
    assert active_cart.items[0]["product"].id == p1.id
    assert active_cart.items[0]["qty"] == Decimal("5.000")
    assert SuspendedTransactionService.get_held_bill_count() == 1


@pytest.mark.domain
def test_issue_1122_w04_restore_and_consume_commit_failure_preserves_cart_and_autosave(clean_suspended, products):
    """W04: Failing DB commit during autosave restore leaves caller's cart and autosave intact."""
    p1, p2 = products
    term_id = "TERM-1122-W04-AUTO"

    active_cart = CartService()
    active_cart.add_item(p1, Decimal("4.000"))

    draft_cart = CartService()
    draft_cart.add_item(p2, Decimal("2.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(draft_cart), term_id, 1) is True

    db = clean_suspended
    with patch("sqlalchemy.orm.session.Session.commit", side_effect=RuntimeError("Simulated commit failure")):
        res = CartAutosaveService.restore_and_consume(term_id, active_cart)

    assert res.ok is False
    assert len(active_cart.items) == 1
    assert active_cart.items[0]["product"].id == p1.id
    assert active_cart.items[0]["qty"] == Decimal("4.000")
    assert CartAutosaveService.has_autosave(term_id) is True

    # Ensure DB still holds draft payload
    with db.get_session() as session:
        row = (
            session.query(SuspendedTransaction)
            .filter(SuspendedTransaction.is_autosave.is_(True), SuspendedTransaction.terminal_id == term_id)
            .first()
        )
        assert row is not None
        payload = json.loads(row.data)
        assert payload["lines"][0]["product_id"] == p2.id


@pytest.mark.domain
def test_issue_1122_x13_disable_flag_without_clearing_keeps_drafts_recoverable(clean_suspended, admin_user, products):
    """X13: Turning off power_cut_autosave with clear_autosaves=False stops future saves while keeping drafts."""
    p1, p2 = products
    cart1 = CartService()
    cart1.add_item(p1, Decimal("1.000"))
    cart2 = CartService()
    cart2.add_item(p2, Decimal("2.000"))

    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart1), "TERM-X13-1", 1) is True
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart2), "TERM-X13-2", 1) is True

    draft_count, terminal_count = CartAutosaveService.get_all_autosave_scope()
    assert (draft_count, terminal_count) == (2, 2)

    FeatureFlags.set(
        Features.POWER_CUT_AUTOSAVE,
        False,
        acting_user_id=admin_user.id,
        clear_autosaves=False,
    )
    assert FeatureFlags.is_on(Features.POWER_CUT_AUTOSAVE) is False

    # Future saves must stop immediately
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart2), "TERM-X13-3", 1) is False

    # Existing drafts remain intact and recoverable
    assert CartAutosaveService.has_autosave("TERM-X13-1") is True
    assert CartAutosaveService.has_autosave("TERM-X13-2") is True


@pytest.mark.domain
def test_issue_1122_w02_stale_deferred_revision_does_not_duplicate_new_draft(clean_suspended, products):
    """W02: Stale (id, revision) pointer must NOT duplicate draft B written in place to the same PK."""
    p1, p2 = products
    term_id = "TERM-1122-W02-REV"

    cart_a = CartService()
    cart_a.add_item(p1, Decimal("1.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True
    summary_a = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_a is not None
    assert "revision" in summary_a

    # Worker saves B in place (same row PK, higher revision) and promotes A to held bill
    cart_b = CartService()
    cart_b.add_item(p2, Decimal("3.000"))
    assert (
        CartAutosaveService.save(
            CartAutosaveService.snapshot_cart(cart_b),
            term_id,
            2,
            preserve_existing_id=summary_a["id"],
            preserve_existing_revision=summary_a["revision"],
        )
        is True
    )
    assert SuspendedTransactionService.get_held_bill_count() == 1

    # Before queued finished_result arrives, UI calls hold_bill_and_consume_autosave with STALE (id, rev_a).
    # Draft B shares the same PK but has a newer revision, so B must NOT be promoted twice!
    held_b = SuspendedTransactionService.hold_bill_and_consume_autosave(
        cart_b,
        term_id,
        note="Manual hold B",
        preserve_existing_id=summary_a["id"],
        preserve_existing_revision=summary_a["revision"],
    )
    assert held_b is not None
    held_bills = SuspendedTransactionService.get_held_bills()
    assert len(held_bills) == 2, f"Expected exactly 2 held bills (A and B), got {len(held_bills)}"
    product_ids = set()
    for bill in held_bills:
        c = CartService()
        assert SuspendedTransactionService.recall_bill(bill.id, c).ok is True
        product_ids.add(c.items[0]["product"].id)
    assert product_ids == {p1.id, p2.id}


@pytest.mark.domain
def test_issue_1122_w02_save_integrity_error_retry_preserves_deferred_draft(clean_suspended, products):
    """W02: On IntegrityError during save insert, retry path must re-preserve deferred draft A."""
    from sqlalchemy.exc import IntegrityError

    p1, p2 = products
    term_id = "TERM-1122-W02-INT"

    cart_a = CartService()
    cart_a.add_item(p1, Decimal("2.000"))
    assert CartAutosaveService.save(CartAutosaveService.snapshot_cart(cart_a), term_id, 1) is True
    summary_a = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_a is not None

    cart_b = CartService()
    cart_b.add_item(p2, Decimal("4.000"))
    snap_b = CartAutosaveService.snapshot_cart(cart_b)

    from sqlalchemy.orm.session import Session as _Session

    orig_execute = _Session.execute
    orig_commit = _Session.commit
    state = {"first_cas_zero": True, "raise_integrity_once": True}

    def _patched_execute(self, statement, *args, **kwargs):
        res = orig_execute(self, statement, *args, **kwargs)
        # Force the initial CAS UPDATE to miss (rowcount=0) so save() enters the insert + IntegrityError path.
        if state["first_cas_zero"] and "UPDATE suspended_transactions" in str(statement):
            state["first_cas_zero"] = False
            from unittest.mock import MagicMock

            fake_res = MagicMock()
            fake_res.rowcount = 0
            return fake_res
        return res

    def _patched_commit(self, *args, **kwargs):
        if state["raise_integrity_once"]:
            state["raise_integrity_once"] = False
            raise IntegrityError("INSERT", {}, Exception("simulated unique conflict"))
        return orig_commit(self, *args, **kwargs)

    # Mock existing_count=0 so save attempts insert and hits IntegrityError retry
    orig_query = _Session.query

    class _ZeroCountQuery:
        def __init__(self, q):
            self._q = q

        def filter(self, *args, **kwargs):
            return _ZeroCountQuery(self._q.filter(*args, **kwargs))

        def count(self):
            return 0

        def __getattr__(self, name):
            return getattr(self._q, name)

    count_hook_used = {"used": False}

    def _patched_query(self, *entities, **kwargs):
        q = orig_query(self, *entities, **kwargs)
        if not count_hook_used["used"] and len(entities) == 1 and str(entities[0]) == "SuspendedTransaction.id":
            count_hook_used["used"] = True
            return _ZeroCountQuery(q)
        return q

    with (
        patch.object(_Session, "execute", _patched_execute),
        patch.object(_Session, "query", _patched_query),
        patch.object(_Session, "commit", _patched_commit),
    ):
        saved = CartAutosaveService.save(
            snap_b,
            term_id,
            2,
            preserve_existing_id=summary_a["id"],
            preserve_existing_revision=summary_a["revision"],
        )

    assert saved is True
    # Draft B is in autosave
    summary_b = CartAutosaveService.get_autosave_summary(term_id)
    assert summary_b is not None
    assert summary_b["total"] == Decimal("1000.00")
    # Draft A was re-preserved on IntegrityError retry as a held bill
    held_bills = SuspendedTransactionService.get_held_bills()
    assert len(held_bills) == 1
    recalled_a = CartService()
    assert SuspendedTransactionService.recall_bill(held_bills[0].id, recalled_a).ok is True
    assert recalled_a.items[0]["product"].id == p1.id


@pytest.mark.domain
def test_issue_1122_x13_audit_log_records_clear_autosaves_flag(clean_suspended, admin_user, products):
    """X13: AuditLog.details includes clear_autosaves when disabling power_cut_autosave."""
    import json

    from cbpos.core.models import AuditLog

    FeatureFlags.set(
        Features.POWER_CUT_AUTOSAVE,
        False,
        acting_user_id=admin_user.id,
        clear_autosaves=False,
    )
    with clean_suspended.get_session() as session:
        log = (
            session.query(AuditLog)
            .filter_by(action="SET_FEATURE_FLAG", user_id=admin_user.id)
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert log is not None
        details = json.loads(log.details)
        assert details["flag"] == Features.POWER_CUT_AUTOSAVE
        assert details["new_enabled"] is False
        assert details["clear_autosaves"] is False
