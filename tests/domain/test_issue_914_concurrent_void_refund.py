"""Tests for issue #914: Concurrency locking in network mode for void and refund operations."""

import os
import threading
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Database
from cbpos.core.models import Base, Permission, Product, Role, Sale, SaleItem, User
from cbpos.core.services.transaction_service import TransactionService


@contextmanager
def _bind_pg_database(pg_engine):
    """Temporarily bind the Database singleton to pg_engine so all services use PostgreSQL."""
    Session = sessionmaker(bind=pg_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    old_instance = Database._instance
    db = Database()
    old_engine = db.engine
    old_session_local = db.SessionLocal
    old_mode = db._db_mode
    db.engine = pg_engine
    db.SessionLocal = Session
    db._db_mode = "network"
    try:
        yield Session
    finally:
        db.engine = old_engine
        db.SessionLocal = old_session_local
        db._db_mode = old_mode
        Database._instance = old_instance


@pytest.fixture
def test_sale(db_session):
    """Fixture providing a committed test sale with one item."""
    from cbpos.core.constants.permissions import Permissions
    from cbpos.core.models import Permission

    refund_perm = db_session.query(Permission).filter_by(code=Permissions.SALES_REFUND).first()
    if not refund_perm:
        refund_perm = Permission(code=Permissions.SALES_REFUND, description="Refund", group="Sales")
        db_session.add(refund_perm)
        db_session.flush()
    role = Role(name="CashierRole_914", permissions=[refund_perm])
    db_session.add(role)
    db_session.flush()

    user = User(username="cashier_914", pin_hash="hash", role_id=role.id)
    product = Product(
        barcode="BAR914001",
        name_en="Test Item 914",
        price=Decimal("150.00"),
        cost=Decimal("100.00"),
        stock_qty=Decimal("10.00"),
    )
    db_session.add_all([user, product])
    db_session.flush()

    sale = Sale(
        document_number="SALE-914-001",
        date=datetime.now(),
        total_amount=Decimal("150.00"),
        status="COMPLETED",
        payment_method="CASH",
        user_id=user.id,
        terminal_id="TERM-01",
        origin_terminal_id="TERM-01",
    )
    db_session.add(sale)
    db_session.flush()

    item = SaleItem(
        sale_id=sale.id,
        product_id=product.id,
        qty=Decimal("1.00"),
        unit_price=Decimal("150.00"),
        original_price=Decimal("150.00"),
        subtotal=Decimal("150.00"),
    )
    db_session.add(item)
    db_session.commit()
    return sale


def test_issue_914_void_sale_requests_for_update(db_session, test_sale):
    """void_sale must load the Sale with with_for_update=True to serialize concurrent operations."""
    real_get = db_session.get
    requested_kwargs = []

    def mock_get(entity, ident, **kwargs):
        if entity is Sale:
            requested_kwargs.append(kwargs)
        return real_get(entity, ident, **kwargs)

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False

        with patch.object(db_session, "get", side_effect=mock_get):
            res = TransactionService.void_sale(test_sale.id, user_id=test_sale.user_id, reason="Mistake")
            assert res is True
            assert any(kw.get("with_for_update") is True for kw in requested_kwargs)


def test_issue_914_process_refund_requests_for_update(db_session, test_sale):
    """process_refund must load the Sale with with_for_update=True to serialize concurrent operations."""
    real_get = db_session.get
    requested_kwargs = []

    def mock_get(entity, ident, **kwargs):
        if entity is Sale:
            requested_kwargs.append(kwargs)
        return real_get(entity, ident, **kwargs)

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False

        with patch.object(db_session, "get", side_effect=mock_get):
            res = TransactionService.process_refund(test_sale.id, "Customer return", user_id=test_sale.user_id)
            assert res is True
            assert any(kw.get("with_for_update") is True for kw in requested_kwargs)


def test_issue_914_void_sale_refuses_refunded_sale(db_session, test_sale):
    """void_sale must refuse to void a sale that has already been refunded."""
    refund_sale = Sale(
        document_number="REF-914-001",
        date=datetime.now(),
        total_amount=Decimal("-150.00"),
        status="COMPLETED",
        payment_method="REFUND",
        user_id=test_sale.user_id,
        terminal_id="TERM-01",
        origin_terminal_id="TERM-01",
        refund_of_sale_id=test_sale.id,
    )
    db_session.add(refund_sale)
    db_session.commit()

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False

        with pytest.raises(ValueError, match="sale_has_refund"):
            TransactionService.void_sale(test_sale.id, user_id=test_sale.user_id, reason="Cannot void")

    db_session.refresh(test_sale)
    assert test_sale.status != "VOID"


def test_issue_914_refund_refuses_voided_sale(db_session, test_sale):
    """process_refund must refuse to refund a voided sale."""
    test_sale.status = "VOID"
    db_session.commit()

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False

        with pytest.raises(ValueError):
            TransactionService.process_refund(test_sale.id, "Return voided", user_id=test_sale.user_id)


def test_issue_914_refund_refuses_already_refunded_sale(db_session, test_sale):
    """process_refund must refuse when the sale has already been refunded."""
    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False

        # First refund succeeds
        assert TransactionService.process_refund(test_sale.id, "Return 1", user_id=test_sale.user_id) is True

        # Second refund fails
        with pytest.raises(ValueError):
            TransactionService.process_refund(test_sale.id, "Return 2", user_id=test_sale.user_id)


def test_issue_914_for_update_pg_sql_has_no_outer_join(db_session, test_sale):
    """Both void_sale and RefundService.refund must emit PostgreSQL-valid FOR UPDATE SQL."""
    real_get = db_session.get
    captured: list[tuple[str, dict]] = []
    current_label = {"name": ""}

    def mock_get(entity, ident, **kwargs):
        if entity is Sale and kwargs.get("with_for_update") is True:
            captured.append((current_label["name"], kwargs))
        return real_get(entity, ident, **kwargs)

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False

        with patch.object(db_session, "get", side_effect=mock_get):
            current_label["name"] = "refund"
            assert TransactionService.process_refund(test_sale.id, "PG SQL check", user_id=test_sale.user_id) is True

            # Reset sale to a fresh non-refunded sale for void_sale
            sale2 = Sale(
                document_number="SALE-914-PGSQL",
                date=datetime.now(),
                total_amount=Decimal("150.00"),
                status="COMPLETED",
                payment_method="CASH",
                user_id=test_sale.user_id,
                terminal_id="TERM-01",
                origin_terminal_id="TERM-01",
            )
            db_session.add(sale2)
            db_session.flush()
            current_label["name"] = "void"
            assert TransactionService.void_sale(sale2.id, user_id=test_sale.user_id, reason="PG SQL check") is True

    labels = {label for label, _ in captured}
    assert labels == {"refund", "void"}
    pg_dialect = postgresql.dialect()
    for label, kw in captured:
        stmt = select(Sale).where(Sale.id == 1).with_for_update()
        if kw.get("options"):
            stmt = stmt.options(*kw["options"])
        sql = str(stmt.compile(dialect=pg_dialect))
        assert "FOR UPDATE" in sql, f"{label}: missing FOR UPDATE in {sql}"
        assert "LEFT OUTER JOIN" not in sql, f"{label}: PG rejects FOR UPDATE on outer join: {sql}"


@pytest.mark.postgres
def test_issue_914_concurrent_full_refunds_one_wins(pg_engine):
    """Two concurrent threads attempt to refund the same sale in PostgreSQL.

    Row locking via with_for_update=True ensures they serialize, so exactly one
    refund is committed and the other is rejected.
    """
    pg_url = os.environ.get("CBPOS_TEST_PG_URL")
    assert pg_url

    with pg_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    Base.metadata.create_all(pg_engine)

    with _bind_pg_database(pg_engine) as Session:
        with Session() as s:
            refund_perm = Permission(code=Permissions.SALES_REFUND, description="Refund", group="Sales")
            role = Role(name="CashierRole_PG", permissions=[refund_perm])
            s.add_all([refund_perm, role])
            s.flush()
            user = User(username="cashier_pg", pin_hash="hash", role_id=role.id)
            prod = Product(
                barcode="BARPG001",
                name_en="PG Item",
                price=Decimal("200.00"),
                cost=Decimal("150.00"),
                stock_qty=Decimal("20.00"),
            )
            s.add_all([user, prod])
            s.flush()

            sale = Sale(
                document_number="SALE-PG-001",
                date=datetime.now(),
                total_amount=Decimal("200.00"),
                status="COMPLETED",
                payment_method="CASH",
                user_id=user.id,
                terminal_id="TERM-01",
                origin_terminal_id="TERM-01",
            )
            s.add(sale)
            s.flush()
            item = SaleItem(
                sale_id=sale.id,
                product_id=prod.id,
                qty=Decimal("1.00"),
                unit_price=Decimal("200.00"),
                original_price=Decimal("200.00"),
                subtotal=Decimal("200.00"),
            )
            s.add(item)
            s.commit()
            sale_id = sale.id
            user_id = user.id
            prod_id = prod.id

        barrier = threading.Barrier(2)
        results: list[tuple[bool, str | None]] = []
        unexpected_errors: list[BaseException] = []

        def run_refund():
            try:
                barrier.wait(timeout=10)
                res = TransactionService.process_refund(sale_id, "Race refund", user_id=user_id)
                results.append((res, None))
            except ValueError as exc:
                results.append((False, str(exc)))
            except BaseException as exc:
                unexpected_errors.append(exc)

        t1 = threading.Thread(target=run_refund)
        t2 = threading.Thread(target=run_refund)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)

        assert not unexpected_errors, f"Unexpected DB/runtime errors: {unexpected_errors}"
        winners = [r for r in results if r[0] is True]
        losers = [r for r in results if r[0] is False]
        assert len(winners) == 1, f"Expected 1 winner, got {results}"
        assert len(losers) == 1, f"Expected 1 loser, got {results}"
        loser_msg = (losers[0][1] or "").lower()
        assert loser_msg != "permission_denied"
        assert any(token in loser_msg for token in ("refunded", "qty_exceeds_remaining")), loser_msg

        # Exactly one refund document exists and stock was restored once
        with Session() as s:
            refund_count = s.query(Sale).filter(Sale.refund_of_sale_id == sale_id).count()
            assert refund_count == 1
            product = s.get(Product, prod_id)
            assert product.stock_qty == Decimal("21.000")


@pytest.mark.postgres
def test_issue_914_concurrent_void_and_refund_one_wins(pg_engine):
    """Two concurrent threads attempt to void and refund the same sale in PostgreSQL.

    Row locking via with_for_update=True serializes them: either void wins and refund fails,
    or refund wins and void fails. Both never succeed together.
    """
    pg_url = os.environ.get("CBPOS_TEST_PG_URL")
    assert pg_url

    with pg_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    Base.metadata.create_all(pg_engine)

    with _bind_pg_database(pg_engine) as Session:
        with Session() as s:
            refund_perm = Permission(code=Permissions.SALES_REFUND, description="Refund", group="Sales")
            role = Role(name="CashierRole_PG2", permissions=[refund_perm])
            s.add_all([refund_perm, role])
            s.flush()
            user = User(username="cashier_pg2", pin_hash="hash", role_id=role.id)
            prod = Product(
                barcode="BARPG002",
                name_en="PG Item 2",
                price=Decimal("300.00"),
                cost=Decimal("200.00"),
                stock_qty=Decimal("15.00"),
            )
            s.add_all([user, prod])
            s.flush()

            sale = Sale(
                document_number="SALE-PG-002",
                date=datetime.now(),
                total_amount=Decimal("300.00"),
                status="COMPLETED",
                payment_method="CASH",
                user_id=user.id,
                terminal_id="TERM-01",
                origin_terminal_id="TERM-01",
            )
            s.add(sale)
            s.flush()
            item = SaleItem(
                sale_id=sale.id,
                product_id=prod.id,
                qty=Decimal("1.00"),
                unit_price=Decimal("300.00"),
                original_price=Decimal("300.00"),
                subtotal=Decimal("300.00"),
            )
            s.add(item)
            s.commit()
            sale_id = sale.id
            user_id = user.id
            prod_id = prod.id

        barrier = threading.Barrier(2)
        void_result: list[tuple[bool, str | None]] = []
        refund_result: list[tuple[bool, str | None]] = []
        unexpected_errors: list[BaseException] = []

        def run_void():
            try:
                barrier.wait(timeout=10)
                res = TransactionService.void_sale(sale_id, user_id=user_id, reason="Concurrent void")
                void_result.append((res, None))
            except ValueError as exc:
                void_result.append((False, str(exc)))
            except BaseException as exc:
                unexpected_errors.append(exc)

        def run_refund():
            try:
                barrier.wait(timeout=10)
                res = TransactionService.process_refund(sale_id, "Concurrent refund", user_id=user_id)
                refund_result.append((res, None))
            except ValueError as exc:
                refund_result.append((False, str(exc)))
            except BaseException as exc:
                unexpected_errors.append(exc)

        t1 = threading.Thread(target=run_void)
        t2 = threading.Thread(target=run_refund)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)

        assert not unexpected_errors, f"Unexpected DB/runtime errors: {unexpected_errors}"
        assert len(void_result) == 1 and len(refund_result) == 1

        with Session() as s:
            sale_after = s.get(Sale, sale_id)
            refund_count = s.query(Sale).filter(Sale.refund_of_sale_id == sale_id).count()
            product = s.get(Product, prod_id)

            if void_result[0][0] is True:
                assert refund_result[0][0] is False
                loser_msg = (refund_result[0][1] or "").lower()
                assert loser_msg != "permission_denied"
                assert any(token in loser_msg for token in ("void", "refunded", "qty_exceeds_remaining")), loser_msg
                assert sale_after.status == "VOID"
                assert refund_count == 0
                assert product.stock_qty == Decimal("16.000")
            else:
                assert refund_result[0][0] is True
                assert void_result[0][0] is False
                assert void_result[0][1] == "sale_has_refund"
                assert sale_after.status == "COMPLETED"
                assert refund_count == 1
                assert product.stock_qty == Decimal("16.000")
