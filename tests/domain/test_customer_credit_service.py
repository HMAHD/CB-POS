"""
Unit tests for CustomerCreditService — credit payments, adjustments, and ledger.
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from cbpos.core.models import Customer, CustomerLedgerEntry, Permission, Role, User
from cbpos.core.services.customer_credit_service import CustomerCreditService

# ── Shared Fixtures ──────────────────────────────────────────────────────

_counter = 0


def _next_suffix() -> str:
    global _counter
    _counter += 1
    return str(_counter)


@pytest.fixture
def test_user(db_session):
    """Create a test user."""
    suffix = _next_suffix()
    permission = Permission(code=f"credit_test_{suffix}")
    role = Role(name=f"CreditRole_{suffix}", permissions=[permission])
    user = User(username=f"credit_user_{suffix}", pin_hash="hash", role=role)
    db_session.add_all([permission, role, user])
    db_session.flush()
    return user


@pytest.fixture
def test_customer(db_session):
    """Create a test customer with credit limit and existing debt."""
    suffix = _next_suffix()
    customer = Customer(
        name=f"Test Customer {suffix}",
        credit_limit=Decimal("10000.00"),
        current_debt=Decimal("5000.00"),
        payment_terms=30,
    )
    db_session.add(customer)
    db_session.flush()
    return customer


@pytest.fixture
def zero_debt_customer(db_session):
    """Create a test customer with zero debt."""
    suffix = _next_suffix()
    customer = Customer(
        name=f"Zero Debt Customer {suffix}",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("0.00"),
    )
    db_session.add(customer)
    db_session.flush()
    return customer


# ── Test: record_payment ─────────────────────────────────────────────────


def test_record_payment_success(db_session, test_user, test_customer):
    """Payment reduces customer debt and creates ledger entry."""
    payment = CustomerCreditService.record_payment(
        customer_id=test_customer.id,
        amount=Decimal("1000.00"),
        payment_method="Cash",
        user_id=test_user.id,
        note="Monthly payment",
    )

    assert payment is not None
    assert payment.amount == Decimal("1000.00")

    db_session.refresh(test_customer)
    assert test_customer.current_debt == Decimal("4000.00")

    # Verify ledger entry was created
    entries = db_session.query(CustomerLedgerEntry).filter(CustomerLedgerEntry.customer_id == test_customer.id).all()
    assert len(entries) == 1
    assert entries[0].entry_type == "PAYMENT"
    assert entries[0].amount == Decimal("-1000.00")
    assert entries[0].balance_after == Decimal("4000.00")


def test_record_payment_exceeds_debt(db_session, test_user, test_customer):
    """Payment exceeding outstanding debt raises ValueError."""
    with pytest.raises(ValueError, match="exceeds outstanding debt"):
        CustomerCreditService.record_payment(
            customer_id=test_customer.id,
            amount=Decimal("6000.00"),
            payment_method="Cash",
            user_id=test_user.id,
        )


def test_record_payment_zero_amount(db_session, test_user, test_customer):
    """Zero payment amount raises ValueError."""
    with pytest.raises(ValueError, match="greater than zero"):
        CustomerCreditService.record_payment(
            customer_id=test_customer.id,
            amount=Decimal("0.00"),
            payment_method="Cash",
            user_id=test_user.id,
        )


# ── Test: record_credit_sale ─────────────────────────────────────────────


def test_record_credit_sale(db_session, test_user, test_customer):
    """Credit sale increases customer debt and creates SALE ledger entry."""
    CustomerCreditService.record_credit_sale(
        customer_id=test_customer.id,
        sale_id=999,
        amount=Decimal("2500.00"),
        doc_number="REC-TEST-001",
        user_id=test_user.id,
    )

    db_session.refresh(test_customer)
    assert test_customer.current_debt == Decimal("7500.00")

    entries = (
        db_session.query(CustomerLedgerEntry)
        .filter(
            CustomerLedgerEntry.customer_id == test_customer.id,
            CustomerLedgerEntry.entry_type == "SALE",
        )
        .all()
    )
    assert len(entries) == 1
    assert entries[0].amount == Decimal("2500.00")
    assert entries[0].balance_after == Decimal("7500.00")


# ── Test: record_adjustment ──────────────────────────────────────────────


def test_record_adjustment_positive(db_session, test_user, test_customer):
    """Positive adjustment increases debt."""
    result = CustomerCreditService.record_adjustment(
        customer_id=test_customer.id,
        amount=Decimal("500.00"),
        note="Correction: missed invoice",
        user_id=test_user.id,
    )

    assert result is True

    db_session.refresh(test_customer)
    assert test_customer.current_debt == Decimal("5500.00")

    entries = (
        db_session.query(CustomerLedgerEntry)
        .filter(
            CustomerLedgerEntry.customer_id == test_customer.id,
            CustomerLedgerEntry.entry_type == "ADJUSTMENT",
        )
        .all()
    )
    assert len(entries) == 1
    assert entries[0].amount == Decimal("500.00")


def test_record_adjustment_negative(db_session, test_user, test_customer):
    """Negative adjustment decreases debt without floor, creating valid store credit (#888)."""
    result = CustomerCreditService.record_adjustment(
        customer_id=test_customer.id,
        amount=Decimal("-9999.00"),
        note="Write-off",
        user_id=test_user.id,
    )

    assert result is True

    db_session.refresh(test_customer)
    assert test_customer.current_debt == Decimal("-4999.00")


# ── Test: get_ledger ─────────────────────────────────────────────────────


def test_get_ledger(db_session, test_user, test_customer):
    """get_ledger returns entries in chronological order."""
    # Create multiple ledger entries via service calls
    CustomerCreditService.record_credit_sale(
        customer_id=test_customer.id,
        sale_id=100,
        amount=Decimal("1000.00"),
        doc_number="REC-L-001",
        user_id=test_user.id,
    )
    CustomerCreditService.record_payment(
        customer_id=test_customer.id,
        amount=Decimal("500.00"),
        payment_method="Cash",
        user_id=test_user.id,
    )

    entries = CustomerCreditService.get_ledger(test_customer.id)

    assert len(entries) == 2
    assert entries[0].entry_type == "SALE"
    assert entries[1].entry_type == "PAYMENT"
    # Verify chronological order
    assert entries[0].timestamp <= entries[1].timestamp


def test_issue_849_refund_of_overcredited_sale_reverses_at_most_total(db_session, test_user):
    """Refunding an over-credited legacy sale reverses at most the sale's total amount."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Sale, SalePayment

    customer = Customer(
        name="Overcredit Customer",
        credit_limit=Decimal("10000.00"),
        current_debt=Decimal("2000.00"),
    )
    db_session.add(customer)
    db_session.flush()

    # Legacy sale directly inserted: total 1000.00, credit payment 1200.00
    sale = Sale(
        document_number="INV-LEGACY-001",
        total_amount=Decimal("1000.00"),
        payment_method="Credit",
        customer_id=customer.id,
        user_id=test_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    payment = SalePayment(
        sale_id=sale.id,
        payment_method="Credit",
        method_kind=PaymentMethodKind.CREDIT,
        amount=Decimal("1200.00"),
    )
    db_session.add(payment)
    db_session.commit()

    entry = CustomerCreditService.reverse_credit_sale_in_session(
        session=db_session,
        sale=sale,
        entry_type="REFUND",
        user_id=test_user.id,
        reference_doc="REF-LEGACY-001",
    )
    db_session.commit()

    assert entry is not None
    assert entry.amount == Decimal("-1000.00")
    db_session.refresh(customer)
    assert customer.current_debt == Decimal("1000.00")


def test_issue_888_adjustment_keeps_negative_balance(db_session, test_user):
    """Balance adjustment preserves negative debt (store credit) without clamping to 0 (#888)."""
    customer = Customer(
        name="Store Credit Customer",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("-1000.00"),
    )
    db_session.add(customer)
    db_session.commit()

    CustomerCreditService.record_adjustment(
        customer_id=customer.id,
        amount=Decimal("50.00"),
        note="Late fee",
        user_id=test_user.id,
    )

    db_session.refresh(customer)
    assert customer.current_debt == Decimal("-950.00")

    entries = CustomerCreditService.get_ledger(customer.id)
    assert len(entries) == 1
    assert entries[0].amount == Decimal("50.00")
    assert entries[0].balance_after == Decimal("-950.00")


def test_issue_883_old_debt_plus_new_sale_still_overdue(db_session, test_user):
    """A 60-day debt plus a new credit sale today is still overdue (#883)."""
    now = datetime.now()
    customer = Customer(
        name="Habitual Debtor",
        phone="0778830001",
        credit_limit=Decimal("10000.00"),
        current_debt=Decimal("1500.00"),
        payment_terms=30,
        is_active=True,
    )
    db_session.add(customer)
    db_session.commit()

    # Sale 1: 60 days ago (Rs 1,000)
    e1 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="SALE",
        amount=Decimal("1000.00"),
        balance_after=Decimal("1000.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=60),
        reference_doc="INV-883-001",
    )
    # Sale 2: today (Rs 500)
    e2 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="SALE",
        amount=Decimal("500.00"),
        balance_after=Decimal("1500.00"),
        user_id=test_user.id,
        timestamp=now,
        reference_doc="INV-883-002",
    )
    db_session.add_all([e1, e2])
    db_session.commit()

    overdue = CustomerCreditService.get_overdue_customers()
    matching = [c for c in overdue if c["id"] == customer.id]
    assert len(matching) == 1
    assert matching[0]["days_overdue"] >= 29  # 60 - 30 days overdue


def test_issue_883_paid_off_customer_not_overdue(db_session, test_user):
    """Paid off customer or customer without open charges is never overdue (#883)."""
    now = datetime.now()
    customer = Customer(
        name="Paid Off Customer",
        phone="0778830002",
        credit_limit=Decimal("10000.00"),
        current_debt=Decimal("0.00"),
        payment_terms=30,
        is_active=True,
    )
    db_session.add(customer)
    db_session.commit()

    e1 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="SALE",
        amount=Decimal("1000.00"),
        balance_after=Decimal("1000.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=60),
        reference_doc="INV-883-PAID-001",
    )
    e2 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="PAYMENT",
        amount=Decimal("-1000.00"),
        balance_after=Decimal("0.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=40),
        reference_doc="PAY-883-001",
    )
    db_session.add_all([e1, e2])
    db_session.commit()

    overdue = CustomerCreditService.get_overdue_customers()
    matching = [c for c in overdue if c["id"] == customer.id]
    assert len(matching) == 0


def test_issue_883_partial_payment_ages_remaining(db_session, test_user):
    """Partial payment clears part of the oldest debt; remaining balance keeps original age (#883)."""
    now = datetime.now()
    customer = Customer(
        name="Partial Payer",
        phone="0778830003",
        credit_limit=Decimal("10000.00"),
        current_debt=Decimal("1100.00"),
        payment_terms=30,
        is_active=True,
    )
    db_session.add(customer)
    db_session.commit()

    # Sale 1: 60 days ago for 1000
    e1 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="SALE",
        amount=Decimal("1000.00"),
        balance_after=Decimal("1000.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=60),
        reference_doc="INV-883-PART-001",
    )
    # Payment: 10 days ago for 400 (leaves 600 of the 60-day debt)
    e2 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="PAYMENT",
        amount=Decimal("-400.00"),
        balance_after=Decimal("600.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=10),
        reference_doc="PAY-883-PART-001",
    )
    # Sale 2: today for 500 (total debt 1100)
    e3 = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="SALE",
        amount=Decimal("500.00"),
        balance_after=Decimal("1100.00"),
        user_id=test_user.id,
        timestamp=now,
        reference_doc="INV-883-PART-002",
    )
    db_session.add_all([e1, e2, e3])
    db_session.commit()

    oldest_date = CustomerCreditService.oldest_unpaid_charge_date(customer.id)
    assert oldest_date == (now - timedelta(days=60)).date()

    overdue = CustomerCreditService.get_overdue_customers()
    matching = [c for c in overdue if c["id"] == customer.id]
    assert len(matching) == 1
    assert matching[0]["days_overdue"] >= 29


def test_issue_1116_d03_inactive_debtor_visible_in_overdue_and_settleable(db_session, test_user):
    """D03: Inactive customer with overdue debt stays visible in overdue list and can settle without reactivation."""
    now = datetime.now()
    customer = Customer(
        name="Inactive Debtor",
        phone="0771116003",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("100.00"),
        payment_terms=7,
        is_active=False,
    )
    db_session.add(customer)
    db_session.flush()
    db_session.add(
        CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("100.00"),
            balance_after=Decimal("100.00"),
            user_id=test_user.id,
            timestamp=now - timedelta(days=20),
            reference_doc="INV-D03-1",
        )
    )
    db_session.commit()

    overdue = CustomerCreditService.get_overdue_customers()
    matching = [c for c in overdue if c["id"] == customer.id]
    assert len(matching) == 1
    assert matching[0]["outstanding"] == Decimal("100.00")

    # Can settle without reactivating
    CustomerCreditService.record_payment(
        customer_id=customer.id,
        amount=Decimal("100.00"),
        payment_method="Cash",
        user_id=test_user.id,
    )
    db_session.refresh(customer)
    assert customer.current_debt == Decimal("0.00")
    assert customer.is_active is False


def test_issue_1116_d04_ledger_and_balance_at_break_timestamp_ties_by_id(db_session, test_user):
    """D04: Shared timestamp entries break ties deterministically by posting ID in both directions."""
    yesterday = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    today_start = (yesterday + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    customer = Customer(
        name="Tie Break Customer",
        phone="0771116004",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("75.00"),
    )
    db_session.add(customer)
    db_session.flush()

    e_sale = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="SALE",
        amount=Decimal("100.00"),
        balance_after=Decimal("100.00"),
        user_id=test_user.id,
        timestamp=yesterday,
        reference_doc="SALE-TIE-1",
    )
    db_session.add(e_sale)
    db_session.flush()

    e_pmt = CustomerLedgerEntry(
        customer_id=customer.id,
        entry_type="PAYMENT",
        amount=Decimal("-25.00"),
        balance_after=Decimal("75.00"),
        user_id=test_user.id,
        timestamp=yesterday,
        reference_doc="PMT-TIE-1",
    )
    db_session.add(e_pmt)
    db_session.commit()

    ledger = CustomerCreditService.get_ledger(customer.id)
    assert [e.id for e in ledger] == [e_sale.id, e_pmt.id]
    assert ledger[-1].balance_after == Decimal("75.00")
    assert CustomerCreditService.balance_at(customer.id, today_start) == Decimal("75.00")


def test_issue_1116_y05_record_adjustment_expected_balance_conflict_and_target_balance(db_session, test_user):
    """Y05: record_adjustment verifies expected_balance against locked row and computes target delta from it."""
    customer = Customer(
        name="Y05 Customer",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("120.00"),  # intervening +20 happened after dialog opened at 100
    )
    db_session.add(customer)
    db_session.commit()

    # Stale expected_balance must be rejected with typed BalanceChangedError and zero mutation
    from cbpos.core.services.customer_credit_service import BalanceChangedError

    with pytest.raises(BalanceChangedError, match="changed"):
        CustomerCreditService.record_adjustment(
            customer_id=customer.id,
            amount=Decimal("-50.00"),
            note="Set balance to 50",
            user_id=test_user.id,
            expected_balance=Decimal("100.00"),
            target_balance=Decimal("50.00"),
        )
    db_session.refresh(customer)
    assert customer.current_debt == Decimal("120.00")
    assert db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).count() == 0

    # Once reviewed and confirmed with current expected_balance=120, target=50 posts -70 and ends at 50
    CustomerCreditService.record_adjustment(
        customer_id=customer.id,
        amount=Decimal("0.00"),
        note="  Set balance to 50 after review  ",
        user_id=test_user.id,
        expected_balance=Decimal("120.00"),
        target_balance=Decimal("50.00"),
    )
    db_session.refresh(customer)
    assert customer.current_debt == Decimal("50.00")
    entry = db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.amount == Decimal("-70.00")
    assert entry.balance_after == Decimal("50.00")
    assert entry.note == "Set balance to 50 after review"


def test_issue_1116_y07_record_adjustment_target_zero_leaves_zero_residue(db_session, test_user):
    """Y07: Setting target balance to exact 0.00 leaves zero residue."""
    customer = Customer(
        name="Y07 Balance Customer",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("87.50"),
    )
    db_session.add(customer)
    db_session.commit()

    CustomerCreditService.record_adjustment(
        customer_id=customer.id,
        amount=Decimal("0.00"),
        note="Write off to zero",
        user_id=test_user.id,
        expected_balance=Decimal("87.50"),
        target_balance=Decimal("0.00"),
    )
    db_session.refresh(customer)
    assert customer.current_debt == Decimal("0.00")
    entry = db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).one()
    assert entry.amount == Decimal("-87.50")
    assert entry.balance_after == Decimal("0.00")


def test_issue_1116_y15_customer_search_escapes_percent_underscore_backslash(db_session):
    """Y15: Customer search treats %, _, and \\ literally using SQL LIKE ESCAPE."""
    from cbpos.core.services.customer_service import CustomerService

    literal = Customer(name=r"Demo_100%\Shop", phone="0771116015", is_active=True)
    similar = Customer(name="DemoX100999Shop", phone="0771116016", is_active=True)
    db_session.add_all([literal, similar])
    db_session.commit()

    svc = CustomerService()
    for term in ("100%", "Demo_", "Demo_100%", r"%\Shop", "\\"):
        results = svc.search_customers(term)
        assert [c.id for c in results] == [literal.id], f"Failed literal search for {term!r}"


def test_issue_1116_y05_record_adjustment_rejects_zero_delta(db_session, test_user):
    """Y05: record_adjustment rejects no-op zero delta in both delta and target modes."""
    customer = Customer(
        name="Y05 Zero Delta",
        credit_limit=Decimal("5000.00"),
        current_debt=Decimal("100.00"),
    )
    db_session.add(customer)
    db_session.commit()

    with pytest.raises(ValueError, match="zero"):
        CustomerCreditService.record_adjustment(
            customer_id=customer.id,
            amount=Decimal("0.00"),
            note="No-op delta",
            user_id=test_user.id,
        )

    with pytest.raises(ValueError, match="zero"):
        CustomerCreditService.record_adjustment(
            customer_id=customer.id,
            amount=Decimal("0.00"),
            note="No-op target",
            user_id=test_user.id,
            expected_balance=Decimal("100.00"),
            target_balance=Decimal("100.00"),
        )

    assert db_session.query(CustomerLedgerEntry).filter_by(customer_id=customer.id).count() == 0
