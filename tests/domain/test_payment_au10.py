"""Regression tests for AU10 (#1124) — PaymentService (X06, X07, X08 service side)."""

import pytest

from cbpos.core.constants.status import PaymentMethodKind
from cbpos.core.models import PaymentMethod
from cbpos.core.services.payment_service import (
    AmbiguousPaymentMethodError,
    InactivePaymentMethodError,
    PaymentService,
)

# ── X06: built-in type enforced in service ──────────────────────────────


@pytest.mark.domain
def test_x06_builtin_card_cannot_be_changed_to_cash(db_session):
    card = db_session.query(PaymentMethod).filter_by(name="Card").first()
    if not card:
        card = PaymentMethod(name="Card", kind=PaymentMethodKind.CARD, is_cash=False, is_active=True)
        db_session.add(card)
        db_session.commit()
    else:
        card.kind = PaymentMethodKind.CARD
        card.is_cash = False
        db_session.commit()

    with pytest.raises(ValueError, match="built-in"):
        PaymentService.update_method(card.id, kind=PaymentMethodKind.CASH, is_cash=True)

    with pytest.raises(ValueError, match="built-in"):
        PaymentService.update_method(card.id, is_cash=True)

    db_session.expire_all()
    reloaded = db_session.get(PaymentMethod, card.id)
    assert reloaded.kind == PaymentMethodKind.CARD
    assert reloaded.is_cash is False


@pytest.mark.domain
def test_x06_builtin_cash_cannot_be_changed_to_other(db_session):
    cash = db_session.query(PaymentMethod).filter_by(name="Cash").first()
    if not cash:
        cash = PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, is_active=True)
        db_session.add(cash)
        db_session.commit()
    else:
        cash.kind = PaymentMethodKind.CASH
        cash.is_cash = True
        db_session.commit()

    with pytest.raises(ValueError, match="built-in"):
        PaymentService.update_method(cash.id, kind=PaymentMethodKind.CARD, is_cash=False)

    with pytest.raises(ValueError, match="built-in"):
        PaymentService.update_method(cash.id, is_cash=False)

    # Non-type edits on built-in methods remain allowed
    updated = PaymentService.update_method(cash.id, open_drawer=False)
    assert updated.kind == PaymentMethodKind.CASH
    assert updated.is_cash is True
    assert updated.open_drawer is False


# ── X07: normalized uniqueness & ambiguous match refusal ────────────────


@pytest.mark.domain
@pytest.mark.parametrize(
    "first_name, second_name", [("WalletX07", "WALLETX07"), ("WALLETX07", "WalletX07"), ("Bank  X07", "bank x07")]
)
def test_x07_create_rejects_normalized_duplicate_both_orders(db_session, first_name, second_name):
    PaymentService.create_method(name=first_name, kind=PaymentMethodKind.CARD)
    with pytest.raises(ValueError, match="already exists"):
        PaymentService.create_method(name=second_name, kind=PaymentMethodKind.CASH, is_cash=True)


@pytest.mark.domain
def test_x07_rename_rejects_normalized_duplicate(db_session):
    PaymentService.create_method(name="AlphaX07", kind=PaymentMethodKind.CARD)
    m2 = PaymentService.create_method(name="BetaX07", kind=PaymentMethodKind.OTHER)

    with pytest.raises(ValueError, match="already exists"):
        PaymentService.update_method(m2.id, name="  alphaX07  ")

    db_session.expire_all()
    assert db_session.get(PaymentMethod, m2.id).name == "BetaX07"


@pytest.mark.domain
def test_x07_previously_saved_duplicates_refused_by_name_and_resolved_by_id(db_session):
    # Simulate legacy SQLite DB containing two rows differing only by case
    m1 = PaymentMethod(name="DupX07", kind=PaymentMethodKind.CARD, is_cash=False, is_active=True)
    m2 = PaymentMethod(name="DUPX07", kind=PaymentMethodKind.CASH, is_cash=True, is_active=True)
    db_session.add_all([m1, m2])
    db_session.commit()

    with pytest.raises(AmbiguousPaymentMethodError):
        PaymentService.get_kind_for("DupX07", session=db_session)

    with pytest.raises(AmbiguousPaymentMethodError):
        PaymentService.resolve_method("dupx07", session=db_session)

    # Stable method IDs resolve unambiguously
    assert PaymentService.get_kind_for("DupX07", session=db_session, method_id=m1.id) == PaymentMethodKind.CARD
    assert PaymentService.get_kind_for("DupX07", session=db_session, method_id=m2.id) == PaymentMethodKind.CASH
    assert PaymentService.resolve_method(method_id=m1.id, session=db_session).id == m1.id
    assert PaymentService.resolve_method(method_id=m2.id, session=db_session).id == m2.id


# ── X08: inactive method preserved for reporting, rejected for checkout ─


@pytest.mark.domain
def test_x08_inactive_method_preserved_in_history_and_rejected_for_checkout(db_session):
    m = PaymentService.create_method(name="GiftX08", kind=PaymentMethodKind.OTHER)
    PaymentService.update_method(m.id, is_active=False)

    all_ids = {row.id for row in PaymentService.get_all_methods()}
    active_ids = {row.id for row in PaymentService.get_active_methods()}
    assert m.id in all_ids
    assert m.id not in active_ids

    fetched = PaymentService.get_method_by_id(m.id)
    assert fetched is not None and fetched.is_active is False

    with pytest.raises(InactivePaymentMethodError):
        PaymentService.resolve_method("GiftX08", session=db_session, require_active=True)

    with pytest.raises(InactivePaymentMethodError):
        PaymentService.resolve_method(method_id=m.id, session=db_session, require_active=True)


# ── Standards #2 / Review #1: durable built-in identity across renames ───


@pytest.mark.domain
def test_builtin_rename_and_retype_simultaneous(db_session):
    """Converted from test_review_gemini.py.txt: simultaneous rename + retype must fail."""
    card = db_session.query(PaymentMethod).filter_by(name="Card").one()
    card.id = 777
    db_session.add(card)
    db_session.commit()

    assert PaymentService.is_builtin_method(card)
    with pytest.raises(ValueError, match="built-in"):
        PaymentService.update_method(card.id, name="New Card", kind=PaymentMethodKind.CASH, is_cash=True)

    db_session.expire_all()
    reloaded = db_session.get(PaymentMethod, card.id)
    assert reloaded.name == "Card"
    assert reloaded.kind == PaymentMethodKind.CARD
    assert reloaded.is_cash is False
    assert reloaded.is_builtin is True


@pytest.mark.domain
def test_builtin_rename_then_separate_retype(db_session):
    """Durable is_builtin prevents retype even after a prior standalone rename."""
    card = db_session.query(PaymentMethod).filter_by(name="Card").one()
    card.id = 778
    db_session.add(card)
    db_session.commit()

    assert PaymentService.is_builtin_method(card)
    renamed = PaymentService.update_method(card.id, name="Shop Card")
    assert renamed.name == "Shop Card"
    assert renamed.is_builtin is True

    with pytest.raises(ValueError, match="built-in"):
        PaymentService.update_method(card.id, kind=PaymentMethodKind.CASH, is_cash=True)

    db_session.expire_all()
    reloaded = db_session.get(PaymentMethod, card.id)
    assert reloaded.name == "Shop Card"
    assert reloaded.kind == PaymentMethodKind.CARD
    assert reloaded.is_cash is False
    assert reloaded.is_builtin is True
