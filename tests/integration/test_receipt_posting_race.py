"""Concurrency and locking tests for receipt posting (#1108) and supplier payables (T03)."""

from __future__ import annotations

import os
import threading
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Base, Database
from cbpos.core.models import (
    Permission,
    Product,
    Purchase,
    Role,
    StockMovement,
    Supplier,
    SupplierLedgerEntry,
    User,
)
from cbpos.core.services.purchase_service import DuplicateSupplierInvoice, GrnLine, GrnRequest, PurchaseService
from cbpos.core.services.supplier_payable_service import SupplierPayableService


@pytest.fixture
def isolated_file_db(tmp_path, monkeypatch):
    """Independent file-SQLite DB so worker threads use separate DBAPI connections."""
    db_path = tmp_path / "race.db"
    uri = f"sqlite:///{db_path}"
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "DB_URI", uri)

    engine = create_engine(uri, echo=False, connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    old_instance = Database._instance
    db = Database()
    old_engine = db.engine
    old_session_local = db.SessionLocal
    old_mode = db._db_mode
    db.engine = engine
    db.SessionLocal = SessionLocal
    db._db_mode = "standalone"

    try:
        with SessionLocal() as session:
            p_grn = Permission(code=Permissions.PURCHASE_CREATE_GRN, description="GRN", group="Purchase")
            p_pay = Permission(code=Permissions.PURCHASE_MAKE_PAYMENT, description="Pay", group="Purchase")
            role = Role(name="RaceRole", permissions=[p_grn, p_pay])
            user = User(username="race_user", pin_hash="hash", role=role)
            supplier = Supplier(company_name="Fruit vendor", current_payable=Decimal("0.00"))
            product = Product(
                name_en="Mango",
                barcode="M123",
                stock_qty=Decimal("0.000"),
                price=Decimal("60.00"),
                cost=Decimal("40.00"),
            )
            session.add_all([p_grn, p_pay, role, user, supplier, product])
            session.commit()
            seed = {"user_id": user.id, "supplier_id": supplier.id, "product_id": product.id}
        yield SessionLocal, seed
    finally:
        db.engine = old_engine
        db.SessionLocal = old_session_local
        db._db_mode = old_mode
        Database._instance = old_instance
        engine.dispose()


def test_concurrent_first_posts_same_submission_id_leave_one_receipt(isolated_file_db):
    SessionLocal, seed = isolated_file_db
    now = datetime.now()
    barrier = threading.Barrier(2)
    results: list[object] = []
    errors: list[BaseException] = []

    def worker():
        try:
            barrier.wait(timeout=5)
            p = PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=seed["supplier_id"],
                    date_received=now,
                    supplier_invoice_no="D-100",
                    input_vat=Decimal("0.00"),
                    lines=[GrnLine(seed["product_id"], Decimal("10"), Decimal("40"))],
                    user_id=seed["user_id"],
                    submission_id="same-sub-001",
                )
            )
            results.append(p)
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not errors, f"Unexpected errors: {errors}"
    assert len(results) == 2
    assert results[0].id == results[1].id

    with SessionLocal() as session:
        count = session.query(Purchase).filter_by(supplier_id=seed["supplier_id"]).count()
        product = session.get(Product, seed["product_id"])
        supplier = session.get(Supplier, seed["supplier_id"])
        movements = session.query(StockMovement).filter_by(product_id=seed["product_id"]).count()
        ledger = session.query(SupplierLedgerEntry).filter_by(supplier_id=seed["supplier_id"]).count()
        assert count == 1
        assert product.stock_qty == Decimal("10.000")
        assert supplier.current_payable == Decimal("400.00")
        assert movements == 1
        assert ledger == 1


def test_concurrent_first_posts_different_submissions_leave_one_receipt(isolated_file_db):
    SessionLocal, seed = isolated_file_db
    now = datetime.now()
    barrier = threading.Barrier(2)
    results: list[Purchase] = []
    conflicts: list[DuplicateSupplierInvoice] = []
    other_errors: list[BaseException] = []

    def worker(sub_id: str):
        try:
            barrier.wait(timeout=5)
            p = PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=seed["supplier_id"],
                    date_received=now,
                    supplier_invoice_no=" D-100 ",
                    input_vat=Decimal("0.00"),
                    lines=[GrnLine(seed["product_id"], Decimal("10"), Decimal("40"))],
                    user_id=seed["user_id"],
                    submission_id=sub_id,
                )
            )
            results.append(p)
        except DuplicateSupplierInvoice as exc:
            conflicts.append(exc)
        except BaseException as exc:
            other_errors.append(exc)

    t1 = threading.Thread(target=worker, args=("fresh-sub-1",))
    t2 = threading.Thread(target=worker, args=("fresh-sub-2",))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not other_errors, f"Unexpected errors: {other_errors}"
    assert len(results) == 1
    assert len(conflicts) == 1
    assert [m.id for m in conflicts[0].matches] == [results[0].id]

    with SessionLocal() as session:
        count = session.query(Purchase).filter_by(supplier_id=seed["supplier_id"]).count()
        product = session.get(Product, seed["product_id"])
        supplier = session.get(Supplier, seed["supplier_id"])
        assert count == 1
        assert product.stock_qty == Decimal("10.000")
        assert supplier.current_payable == Decimal("400.00")


def test_sqlite_locked_writer_is_retryable_with_original_submission_id(isolated_file_db, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from cbpos.core.services import purchase_service as ps_mod

    SessionLocal, seed = isolated_file_db
    now = datetime.now()
    attempts = [0]

    orig_receive = PurchaseService.receive_goods

    # Simulate a transient SQLite locked writer on first call before committing
    def flaky_check(*args, **kwargs):
        attempts[0] += 1
        if attempts[0] == 1:
            raise OperationalError("INSERT", {}, Exception("database is locked"))
        return orig_check(*args, **kwargs)

    orig_check = ps_mod.SupplierPayableService.record_purchase_in_session
    monkeypatch.setattr(ps_mod.SupplierPayableService, "record_purchase_in_session", flaky_check)

    req = GrnRequest(
        supplier_id=seed["supplier_id"],
        date_received=now,
        supplier_invoice_no="D-LOCK-1",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(seed["product_id"], Decimal("10"), Decimal("40"))],
        user_id=seed["user_id"],
        submission_id="lock-retry-sub-1",
    )

    with pytest.raises(OperationalError, match="locked") as exc_info:
        orig_receive(req)
    assert getattr(exc_info.value, "retryable", False) is True
    assert getattr(exc_info.value, "submission_id", None) == "lock-retry-sub-1"

    # Retrying with the exact same submission_id succeeds once with no duplicates
    purchase = orig_receive(req)
    assert purchase.submission_id == "lock-retry-sub-1"

    with SessionLocal() as session:
        assert session.query(Purchase).filter_by(supplier_id=seed["supplier_id"]).count() == 1
        assert session.get(Product, seed["product_id"]).stock_qty == Decimal("10.000")
        assert session.get(Supplier, seed["supplier_id"]).current_payable == Decimal("400.00")


def test_t03_concurrent_purchase_and_payment_preserve_payable_balance(isolated_file_db):
    SessionLocal, seed = isolated_file_db
    with SessionLocal() as session:
        supplier = session.get(Supplier, seed["supplier_id"])
        supplier.current_payable = Decimal("100.00")
        session.commit()

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []
    now = datetime.now()

    def post_purchase():
        try:
            barrier.wait(timeout=5)
            PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=seed["supplier_id"],
                    date_received=now,
                    supplier_invoice_no="T03-INV-1",
                    input_vat=Decimal("0.00"),
                    lines=[GrnLine(seed["product_id"], Decimal("1"), Decimal("20.00"))],
                    user_id=seed["user_id"],
                    submission_id="t03-purch-1",
                )
            )
        except BaseException as exc:
            errors.append(exc)

    def post_payment():
        try:
            barrier.wait(timeout=5)
            SupplierPayableService.record_payment(
                supplier_id=seed["supplier_id"],
                amount=Decimal("30.00"),
                payment_method="Cash",
                user_id=seed["user_id"],
            )
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=post_purchase)
    t2 = threading.Thread(target=post_payment)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not errors, f"Unexpected errors: {errors}"

    with SessionLocal() as session:
        supplier = session.get(Supplier, seed["supplier_id"])
        entries = (
            session.query(SupplierLedgerEntry)
            .filter_by(supplier_id=seed["supplier_id"])
            .order_by(SupplierLedgerEntry.id.asc())
            .all()
        )
        assert supplier.current_payable == Decimal("90.00")
        assert len(entries) == 2
        assert sum((e.amount for e in entries), Decimal("100.00")) == Decimal("90.00")
        assert entries[-1].balance_after == Decimal("90.00")


@pytest.fixture
def isolated_pg_db(pg_engine, monkeypatch):
    """Independent PostgreSQL pool so worker threads use separate DBAPI connections."""
    pg_url = os.environ.get("CBPOS_TEST_PG_URL")
    assert pg_url

    with pg_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

    monkeypatch.setattr(Config, "DB_URI", pg_url)
    engine = create_engine(pg_url, pool_size=4, max_overflow=2, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    old_instance = Database._instance
    db = Database()
    old_engine = db.engine
    old_session_local = db.SessionLocal
    old_mode = db._db_mode
    db.engine = engine
    db.SessionLocal = SessionLocal
    db._db_mode = "network"

    try:
        with SessionLocal() as session:
            p_grn = Permission(code=Permissions.PURCHASE_CREATE_GRN, description="GRN", group="Purchase")
            p_pay = Permission(code=Permissions.PURCHASE_MAKE_PAYMENT, description="Pay", group="Purchase")
            role = Role(name="PgRaceRole", permissions=[p_grn, p_pay])
            user = User(username="pg_race_user", pin_hash="hash", role=role, is_active=True)
            supplier = Supplier(company_name="PG Fruit vendor", current_payable=Decimal("0.00"))
            product = Product(
                name_en="PG Mango",
                barcode="PGM123",
                stock_qty=Decimal("0.000"),
                price=Decimal("60.00"),
                cost=Decimal("40.00"),
            )
            session.add_all([p_grn, p_pay, role, user, supplier, product])
            session.commit()
            seed = {"user_id": user.id, "supplier_id": supplier.id, "product_id": product.id}
        yield SessionLocal, seed
    finally:
        db.engine = old_engine
        db.SessionLocal = old_session_local
        db._db_mode = old_mode
        Database._instance = old_instance
        engine.dispose()


@pytest.mark.postgres
@pytest.mark.integration
def test_pg_concurrent_first_posts_different_submissions_leave_one_receipt(isolated_pg_db):
    """Two concurrent PostgreSQL connections posting the same invoice yield one receipt and one duplicate error."""
    SessionLocal, seed = isolated_pg_db
    now = datetime.now()
    barrier = threading.Barrier(2)
    results: list[Purchase] = []
    conflicts: list[DuplicateSupplierInvoice] = []
    other_errors: list[BaseException] = []

    def worker(sub_id: str):
        try:
            barrier.wait(timeout=5)
            p = PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=seed["supplier_id"],
                    date_received=now,
                    supplier_invoice_no=" D-100 ",
                    input_vat=Decimal("0.00"),
                    lines=[GrnLine(seed["product_id"], Decimal("10"), Decimal("40"))],
                    user_id=seed["user_id"],
                    submission_id=sub_id,
                )
            )
            results.append(p)
        except DuplicateSupplierInvoice as exc:
            conflicts.append(exc)
        except BaseException as exc:
            other_errors.append(exc)

    t1 = threading.Thread(target=worker, args=("pg-fresh-sub-1",))
    t2 = threading.Thread(target=worker, args=("pg-fresh-sub-2",))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not other_errors, f"Unexpected errors: {other_errors}"
    assert len(results) == 1
    assert len(conflicts) == 1
    assert [m.id for m in conflicts[0].matches] == [results[0].id]

    with SessionLocal() as session:
        count = session.query(Purchase).filter_by(supplier_id=seed["supplier_id"]).count()
        product = session.get(Product, seed["product_id"])
        supplier = session.get(Supplier, seed["supplier_id"])
        movements = session.query(StockMovement).filter_by(product_id=seed["product_id"]).count()
        ledger = session.query(SupplierLedgerEntry).filter_by(supplier_id=seed["supplier_id"]).count()
        assert count == 1
        assert product.stock_qty == Decimal("10.000")
        assert supplier.current_payable == Decimal("400.00")
        assert movements == 1
        assert ledger == 1


@pytest.mark.postgres
@pytest.mark.integration
def test_pg_concurrent_split_delivery_rejects_stale_approval(isolated_pg_db):
    """Two concurrent PostgreSQL split approvals against the same reviewed set allow only one to commit."""
    SessionLocal, seed = isolated_pg_db
    now = datetime.now()
    first = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=seed["supplier_id"],
            date_received=now,
            supplier_invoice_no="PG-SPLIT-100",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(seed["product_id"], Decimal("10"), Decimal("40"))],
            user_id=seed["user_id"],
            submission_id="pg-split-base",
        )
    )

    barrier = threading.Barrier(2)
    results: list[Purchase] = []
    conflicts: list[DuplicateSupplierInvoice] = []
    other_errors: list[BaseException] = []

    def worker(sub_id: str, reason: str):
        try:
            barrier.wait(timeout=5)
            p = PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=seed["supplier_id"],
                    date_received=now,
                    supplier_invoice_no=" pg-split-100 ",
                    input_vat=Decimal("0.00"),
                    lines=[GrnLine(seed["product_id"], Decimal("5"), Decimal("40"))],
                    user_id=seed["user_id"],
                    submission_id=sub_id,
                    reviewed_purchase_ids=(first.id,),
                    split_reason=reason,
                    approved_by_user_id=seed["user_id"],
                )
            )
            results.append(p)
        except DuplicateSupplierInvoice as exc:
            conflicts.append(exc)
        except BaseException as exc:
            other_errors.append(exc)

    t1 = threading.Thread(target=worker, args=("pg-split-try-1", "Truck A"))
    t2 = threading.Thread(target=worker, args=("pg-split-try-2", "Truck B"))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not other_errors, f"Unexpected errors: {other_errors}"
    assert len(results) == 1
    assert len(conflicts) == 1
    assert results[0].delivery_ordinal == 2
    assert [m.id for m in conflicts[0].matches] == [first.id, results[0].id]

    with SessionLocal() as session:
        rows = (
            session.query(Purchase)
            .filter_by(supplier_id=seed["supplier_id"])
            .order_by(Purchase.delivery_ordinal.asc())
            .all()
        )
        assert [r.delivery_ordinal for r in rows] == [1, 2]
        assert session.get(Product, seed["product_id"]).stock_qty == Decimal("15.000")
        assert session.get(Supplier, seed["supplier_id"]).current_payable == Decimal("600.00")
