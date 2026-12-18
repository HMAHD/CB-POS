import importlib.util
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import AuditLog, Permission, Role, Supplier, SupplierLedgerEntry, SupplierPayment, User
from cbpos.core.services.supplier_payable_service import SupplierPayableService

_counter = 0


@pytest.fixture
def test_user(db_session):
    global _counter
    _counter += 1
    permission = Permission(code=f"supp_test_perm_{_counter}")
    role = Role(name=f"SuppTestRole_{_counter}", permissions=[permission])
    user = User(username=f"supp_test_user_{_counter}", pin_hash="hash", role=role)
    db_session.add(user)
    db_session.commit()
    return user


def test_issue_920_adjustment_ledger_sum_equals_payable(db_session, test_user):
    """An adjustment reducing payable below 0 must not clamp to 0; ledger and balance must reconcile (#920)."""
    supplier = Supplier(
        company_name="Acme Overcredit Supplier",
        current_payable=Decimal("3720.00"),
    )
    db_session.add(supplier)
    db_session.commit()

    # Record opening ledger entry to match initial payable
    opening = SupplierLedgerEntry(
        supplier_id=supplier.id,
        entry_type="PURCHASE",
        amount=Decimal("3720.00"),
        balance_after=Decimal("3720.00"),
        user_id=test_user.id,
        note="Initial invoice",
    )
    db_session.add(opening)
    db_session.commit()

    # Apply adjustment of -5000.00 (e.g. large credit note / return)
    SupplierPayableService.record_adjustment(
        supplier_id=supplier.id,
        amount=Decimal("-5000.00"),
        note="Credit note return",
        user_id=test_user.id,
    )

    db_session.refresh(supplier)
    ledger_entries = db_session.query(SupplierLedgerEntry).filter(SupplierLedgerEntry.supplier_id == supplier.id).all()
    ledger_sum = sum(e.amount for e in ledger_entries)

    # Invariant: ledger sum must equal current_payable (-1280.00)
    assert supplier.current_payable == Decimal("-1280.00"), (
        f"Expected supplier.current_payable to be -1280.00, got {supplier.current_payable}"
    )
    assert ledger_sum == Decimal("-1280.00"), f"Expected ledger_sum to be -1280.00, got {ledger_sum}"
    assert supplier.current_payable == ledger_sum


def test_issue_897_old_unpaid_purchase_plus_new_purchase_still_overdue(db_session, test_user):
    """An old unpaid purchase plus a new purchase is still reported as overdue (#897)."""
    now = datetime.now()
    supplier = Supplier(
        company_name="Acme Overdue Wholesale",
        phone="0118970001",
        current_payable=Decimal("300000.00"),
        payment_terms=30,
        is_active=True,
    )
    db_session.add(supplier)
    db_session.commit()

    # Purchase 1: 90 days ago (Rs 200,000)
    p1 = SupplierLedgerEntry(
        supplier_id=supplier.id,
        entry_type="PURCHASE",
        amount=Decimal("200000.00"),
        balance_after=Decimal("200000.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=90),
        reference_doc="GRN-897-001",
    )
    # Purchase 2: yesterday (Rs 100,000)
    p2 = SupplierLedgerEntry(
        supplier_id=supplier.id,
        entry_type="PURCHASE",
        amount=Decimal("100000.00"),
        balance_after=Decimal("300000.00"),
        user_id=test_user.id,
        timestamp=now - timedelta(days=1),
        reference_doc="GRN-897-002",
    )
    db_session.add_all([p1, p2])
    db_session.commit()

    # Call oldest_unpaid_charge_date
    oldest_date = SupplierPayableService.oldest_unpaid_charge_date(supplier.id)
    assert oldest_date == (now - timedelta(days=90)).date()

    overdue = SupplierPayableService.get_overdue_suppliers()
    matching = [s for s in overdue if s["id"] == supplier.id]
    assert len(matching) == 1
    assert matching[0]["days_overdue"] >= 59  # 90 - 30 days


def _make_payment_user(db_session, suffix: str, *, can_pay: bool) -> User:
    perms = []
    if can_pay:
        perm = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_MAKE_PAYMENT).first()
        if perm is None:
            perm = Permission(code=Permissions.PURCHASE_MAKE_PAYMENT)
            db_session.add(perm)
            db_session.flush()
        perms.append(perm)
    role = Role(name=f"PayRole_{suffix}", permissions=perms)
    user = User(username=f"pay_user_{suffix}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.commit()
    return user


def test_issue_969_record_payment_persists_payment_date_and_audit_log(db_session):
    """Recording a supplier payment stores explicit payment_date and writes an AuditLog (#969)."""
    user = _make_payment_user(db_session, "date_audit", can_pay=True)
    supplier = Supplier(company_name="Lanka Spice Co", current_payable=Decimal("2500.00"))
    db_session.add(supplier)
    db_session.commit()

    chosen_date = date.today() - timedelta(days=3)
    payment = SupplierPayableService.record_payment(
        supplier_id=supplier.id,
        amount=Decimal("1000.00"),
        payment_method="Bank Transfer",
        user_id=user.id,
        reference="TRX-969",
        note="Part settlement",
        payment_date=chosen_date,
    )

    db_session.refresh(supplier)
    assert payment.payment_date == chosen_date
    assert supplier.current_payable == Decimal("1500.00")

    ledger = (
        db_session.query(SupplierLedgerEntry)
        .filter(
            SupplierLedgerEntry.supplier_id == supplier.id,
            SupplierLedgerEntry.entry_type == "PAYMENT",
        )
        .one()
    )
    assert ledger.amount == Decimal("-1000.00")
    assert ledger.balance_after == Decimal("1500.00")
    assert ledger.timestamp.date() == chosen_date

    audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.action == "SUPPLIER_PAYMENT", AuditLog.event_type == "PURCHASE")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None
    assert "TRX-969" in audit.details
    assert chosen_date.isoformat() in audit.details


def test_issue_969_record_payment_rejects_future_payment_date(db_session):
    """Future payment dates fail closed with no DB writes (#969)."""
    user = _make_payment_user(db_session, "future_date", can_pay=True)
    supplier = Supplier(company_name="Future Guard Supply", current_payable=Decimal("1000.00"))
    db_session.add(supplier)
    db_session.commit()

    with pytest.raises(ValueError, match="future"):
        SupplierPayableService.record_payment(
            supplier_id=supplier.id,
            amount=Decimal("200.00"),
            payment_method="Cash",
            user_id=user.id,
            payment_date=date.today() + timedelta(days=1),
        )

    db_session.refresh(supplier)
    assert supplier.current_payable == Decimal("1000.00")
    assert db_session.query(SupplierPayment).filter_by(supplier_id=supplier.id).count() == 0


def test_issue_969_record_payment_allows_overpayment_with_exact_ledger_parity(db_session):
    """Overpayment is permitted (#920 parity) and ledger sum equals negative current_payable (#969)."""
    user = _make_payment_user(db_session, "overpay", can_pay=True)
    supplier = Supplier(company_name="Overpay Wholesale", current_payable=Decimal("3720.00"))
    db_session.add(supplier)
    db_session.commit()
    db_session.add(
        SupplierLedgerEntry(
            supplier_id=supplier.id,
            entry_type="PURCHASE",
            amount=Decimal("3720.00"),
            balance_after=Decimal("3720.00"),
            user_id=user.id,
            reference_doc="GRN-969-1",
        )
    )
    db_session.commit()

    payment = SupplierPayableService.record_payment(
        supplier_id=supplier.id,
        amount=Decimal("5000.00"),
        payment_method="Cheque",
        user_id=user.id,
        reference="CHQ-441",
    )

    db_session.refresh(supplier)
    ledger_sum = sum(e.amount for e in db_session.query(SupplierLedgerEntry).filter_by(supplier_id=supplier.id).all())
    assert payment.amount == Decimal("5000.00")
    assert supplier.current_payable == Decimal("-1280.00")
    assert ledger_sum == Decimal("-1280.00")


def test_issue_969_record_payment_enforces_permission_and_allows_override(db_session):
    """Service rejects unpermitted callers unless a manager override approved_by is supplied (#969)."""
    cashier = _make_payment_user(db_session, "no_perm", can_pay=False)
    manager = _make_payment_user(db_session, "mgr_perm", can_pay=True)
    supplier = Supplier(company_name="Auth Guard Supply", current_payable=Decimal("900.00"))
    db_session.add(supplier)
    db_session.commit()

    with pytest.raises(PermissionError, match=Permissions.PURCHASE_MAKE_PAYMENT):
        SupplierPayableService.record_payment(
            supplier_id=supplier.id,
            amount=Decimal("100.00"),
            payment_method="Cash",
            user_id=cashier.id,
        )

    db_session.refresh(supplier)
    assert supplier.current_payable == Decimal("900.00")
    assert db_session.query(SupplierPayment).filter_by(supplier_id=supplier.id).count() == 0

    payment = SupplierPayableService.record_payment(
        supplier_id=supplier.id,
        amount=Decimal("300.00"),
        payment_method="Cash",
        user_id=cashier.id,
        approved_by=manager.id,
    )
    assert payment.id is not None
    db_session.refresh(supplier)
    assert supplier.current_payable == Decimal("600.00")

    audit = (
        db_session.query(AuditLog).filter(AuditLog.action == "SUPPLIER_PAYMENT").order_by(AuditLog.id.desc()).first()
    )
    assert audit is not None
    assert manager.username in audit.details


def test_issue_969_record_payment_rollback_on_mid_transaction_failure(db_session):
    """Failure mid-transaction rolls back SupplierPayment, balance, ledger, and audit atomically (#969)."""
    user = _make_payment_user(db_session, "rollback", can_pay=True)
    supplier = Supplier(company_name="Rollback Supply", current_payable=Decimal("1500.00"))
    db_session.add(supplier)
    db_session.commit()

    with patch("cbpos.core.services.supplier_payable_service.AuditLog", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            SupplierPayableService.record_payment(
                supplier_id=supplier.id,
                amount=Decimal("500.00"),
                payment_method="Cash",
                user_id=user.id,
            )

    db_session.refresh(supplier)
    assert supplier.current_payable == Decimal("1500.00")
    assert db_session.query(SupplierPayment).filter_by(supplier_id=supplier.id).count() == 0
    assert db_session.query(SupplierLedgerEntry).filter_by(supplier_id=supplier.id).count() == 0


def test_issue_969_migration_upgrade_and_downgrade_sqlite():
    """Migration d5e6f7a8b9c0 backfills payment_date and downgrades/upgrades cleanly on SQLite."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE suppliers (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        conn.execute(
            sa.text(
                "CREATE TABLE supplier_payments ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "supplier_id INTEGER REFERENCES suppliers(id), "
                "amount NUMERIC(12, 2) NOT NULL, "
                "payment_method VARCHAR(20) NOT NULL, "
                "reference VARCHAR(100), "
                "note VARCHAR(200), "
                "user_id INTEGER REFERENCES users(id), "
                "timestamp DATETIME, "
                "synced BOOLEAN)"
            )
        )
        conn.execute(sa.text("INSERT INTO suppliers (id) VALUES (1)"))
        conn.execute(sa.text("INSERT INTO users (id) VALUES (1)"))
        conn.execute(
            sa.text(
                "INSERT INTO supplier_payments (supplier_id, amount, payment_method, user_id, timestamp, synced) "
                "VALUES (1, 250.00, 'Cash', 1, '2026-11-10 14:30:00', 0)"
            )
        )

        migration_path = Config.BASE_DIR / "alembic" / "versions" / "d5e6f7a8b9c0_add_supplier_payment_date.py"
        spec = importlib.util.spec_from_file_location("migration_969", migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        ctx = MigrationContext.configure(conn)
        migration.op = Operations(ctx)
        migration.upgrade()

        insp = sa.inspect(conn)
        assert "payment_date" in {c["name"] for c in insp.get_columns("supplier_payments")}
        assert "ix_supplier_payments_payment_date" in {i["name"] for i in insp.get_indexes("supplier_payments")}
        backfilled = conn.execute(sa.text("SELECT payment_date FROM supplier_payments")).scalar_one()
        assert str(backfilled) == "2026-11-10"

        migration.downgrade()
        insp_after = sa.inspect(conn)
        assert "payment_date" not in {c["name"] for c in insp_after.get_columns("supplier_payments")}
        assert "ix_supplier_payments_payment_date" not in {
            i["name"] for i in insp_after.get_indexes("supplier_payments")
        }

        migration.upgrade()
        insp_reup = sa.inspect(conn)
        assert "payment_date" in {c["name"] for c in insp_reup.get_columns("supplier_payments")}


def test_issue_970_supplier_summary_reports_overdue_days_only_when_past_terms(db_session):
    """get_supplier_summary returns overdue_days=0 when settled or on time, and >0 past terms (#970)."""
    user = _make_payment_user(db_session, "summary_overdue", can_pay=True)
    now = datetime.now()

    settled_sup = Supplier(
        company_name="Settled Supply",
        current_payable=Decimal("0.00"),
        payment_terms=30,
    )
    ontime_sup = Supplier(
        company_name="OnTime Supply",
        current_payable=Decimal("500.00"),
        payment_terms=30,
    )
    overdue_sup = Supplier(
        company_name="Overdue Supply",
        current_payable=Decimal("1200.00"),
        payment_terms=30,
    )
    db_session.add_all([settled_sup, ontime_sup, overdue_sup])
    db_session.commit()

    db_session.add_all(
        [
            SupplierLedgerEntry(
                supplier_id=ontime_sup.id,
                entry_type="PURCHASE",
                amount=Decimal("500.00"),
                balance_after=Decimal("500.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=10),
                reference_doc="GRN-ONTIME",
            ),
            SupplierLedgerEntry(
                supplier_id=overdue_sup.id,
                entry_type="PURCHASE",
                amount=Decimal("1200.00"),
                balance_after=Decimal("1200.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=45),
                reference_doc="GRN-OVERDUE",
            ),
        ]
    )
    db_session.commit()

    assert SupplierPayableService.get_supplier_summary(settled_sup.id)["overdue_days"] == 0
    assert SupplierPayableService.get_supplier_summary(ontime_sup.id)["overdue_days"] == 0
    assert SupplierPayableService.get_supplier_summary(overdue_sup.id)["overdue_days"] >= 14
