"""Regression tests for R22: MigrationService copies all tables, ledgers, associations, and resets sequences."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker

import cbpos.core.models  # noqa: F401
from cbpos.core.database import Base
from cbpos.core.models import (
    Category,
    Customer,
    CustomerLedgerEntry,
    CustomerPayment,
    Document,
    LoyaltyLedgerEntry,
    PaymentMethod,
    Permission,
    Product,
    Purchase,
    PurchaseItem,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    StockMovement,
    Supplier,
    SupplierLedgerEntry,
    SupplierPayment,
    User,
)
from cbpos.core.services.migration_service import MigrationService
from cbpos.core.services.schema_migration_service import SchemaMigrationService


def _enable_sqlite_fks(engine):
    @event.listens_for(engine, "connect")
    def _set_fk(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def _populate_source_db(sqlite_url: str) -> None:
    engine = create_engine(sqlite_url)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        perm_sale = Permission(id=10, code="sales.create", description="Create sales", group="Sales")
        perm_void = Permission(id=11, code="sales.void", description="Void sales", group="Sales")
        role_admin = Role(id=5, name="Admin", access_level=10)
        role_admin.permissions.extend([perm_sale, perm_void])
        user = User(id=7, username="owner", pin_hash="hashed", role_id=5, is_active=True)

        pm_cash = PaymentMethod(id=3, name="Cash", kind="CASH", is_cash=True, open_drawer=True, is_active=True)

        # Self-referential FK where lower ID (1) references higher ID (2)
        cat_parent = Category(id=2, name="Beverages", color="#112233", parent_id=None)
        cat_child = Category(id=1, name="Tea", color="#445566", parent_id=None)

        supplier = Supplier(
            id=4,
            company_name="Ceylon Traders",
            phone="0112223333",
            current_payable=Decimal("500.00"),
        )

        # Self-referential FK on products where lower ID (1) references higher ID (2)
        prod_parent = Product(
            id=2,
            barcode="PARENT-002",
            name_en="Tea Box",
            price=Decimal("250.00"),
            cost=Decimal("150.00"),
            stock_qty=Decimal("10.000"),
            category_id=2,
            default_supplier_id=4,
        )
        prod_child = Product(
            id=1,
            barcode="CHILD-001",
            name_en="Tea Pack",
            price=Decimal("100.00"),
            cost=Decimal("60.00"),
            stock_qty=Decimal("5.000"),
            category_id=1,
            default_supplier_id=4,
        )

        customer = Customer(
            id=6,
            name="Nimal Perera",
            phone="0771234567",
            current_debt=Decimal("120.50"),
            loyalty_points=45,
        )

        session.add_all(
            [
                perm_sale,
                perm_void,
                role_admin,
                user,
                pm_cash,
                cat_parent,
                cat_child,
                supplier,
                prod_parent,
                prod_child,
                customer,
            ]
        )
        session.flush()

        # Assign self-referential FKs (lower ID -> higher ID) and association rows
        cat_child.parent_id = cat_parent.id
        prod_child.parent_id = prod_parent.id
        prod_parent.suppliers.append(supplier)
        prod_child.suppliers.append(supplier)

        # Joined-table inheritance documents (sales + purchase) with explicit high IDs
        sale = Sale(
            id=20,
            document_number="SAL-0020",
            date=datetime(2026, 1, 15, 10, 0, 0),
            user_id=7,
            status="COMPLETED",
            customer_id=6,
            total_amount=Decimal("250.00"),
            payment_method="Cash",
            loyalty_points_earned=5,
            loyalty_points_balance=45,
        )
        refund_sale = Sale(
            id=15,
            document_number="REF-0015",
            date=datetime(2026, 1, 16, 11, 0, 0),
            user_id=7,
            status="COMPLETED",
            customer_id=6,
            total_amount=Decimal("-50.00"),
            payment_method="Cash",
        )
        purchase = Purchase(
            id=30,
            document_number="GRN-0030",
            date=datetime(2026, 1, 14, 9, 0, 0),
            user_id=7,
            status="COMPLETED",
            supplier_id=4,
            total_cost=Decimal("600.00"),
        )
        session.add_all([sale, refund_sale, purchase])
        session.flush()

        # Refund references a higher-ID sale
        refund_sale.refund_of_sale_id = sale.id

        session.add_all(
            [
                SaleItem(
                    id=101,
                    sale_id=20,
                    product_id=2,
                    qty=Decimal("1.000"),
                    unit_price=Decimal("250.00"),
                    original_price=Decimal("250.00"),
                    subtotal=Decimal("250.00"),
                ),
                SalePayment(id=201, sale_id=20, payment_method="Cash", method_kind="CASH", amount=Decimal("250.00")),
                PurchaseItem(
                    id=301,
                    purchase_id=30,
                    product_id=2,
                    qty_received=Decimal("4.000"),
                    unit_cost=Decimal("150.00"),
                ),
                CustomerPayment(
                    id=401,
                    customer_id=6,
                    amount=Decimal("100.00"),
                    payment_method="Cash",
                    user_id=7,
                ),
                CustomerLedgerEntry(
                    id=501,
                    customer_id=6,
                    entry_type="SALE",
                    amount=Decimal("220.50"),
                    balance_after=Decimal("220.50"),
                    reference_id=20,
                    reference_doc="SAL-0020",
                    user_id=7,
                ),
                CustomerLedgerEntry(
                    id=502,
                    customer_id=6,
                    entry_type="PAYMENT",
                    amount=Decimal("-100.00"),
                    balance_after=Decimal("120.50"),
                    reference_id=401,
                    reference_doc="CP-401",
                    user_id=7,
                ),
                LoyaltyLedgerEntry(
                    id=601,
                    customer_id=6,
                    entry_type="EARN",
                    points=50,
                    balance_after=50,
                    reference_id=20,
                ),
                LoyaltyLedgerEntry(
                    id=602,
                    customer_id=6,
                    entry_type="REDEEM",
                    points=-5,
                    balance_after=45,
                    reference_id=20,
                ),
                SupplierPayment(
                    id=701,
                    supplier_id=4,
                    amount=Decimal("100.00"),
                    payment_method="Cash",
                    user_id=7,
                ),
                SupplierLedgerEntry(
                    id=801,
                    supplier_id=4,
                    entry_type="PURCHASE",
                    amount=Decimal("600.00"),
                    balance_after=Decimal("600.00"),
                    reference_id=30,
                    reference_doc="GRN-0030",
                    user_id=7,
                ),
                SupplierLedgerEntry(
                    id=802,
                    supplier_id=4,
                    entry_type="PAYMENT",
                    amount=Decimal("-100.00"),
                    balance_after=Decimal("500.00"),
                    reference_id=701,
                    reference_doc="SP-701",
                    user_id=7,
                ),
                StockMovement(
                    id=901,
                    product_id=2,
                    user_id=7,
                    qty_change=Decimal("10.000"),
                    balance_after=Decimal("10.000"),
                    document_id=30,
                    type="PURCHASE",
                ),
                StockMovement(
                    id=902,
                    product_id=1,
                    user_id=7,
                    qty_change=Decimal("5.000"),
                    balance_after=Decimal("5.000"),
                    document_id=30,
                    type="ADJUSTMENT",
                ),
            ]
        )
        session.commit()
    finally:
        session.close()
        engine.dispose()


@pytest.mark.domain
def test_issue_1115_r22_migrates_all_tables_associations_ledgers_and_documents(tmp_path):
    """Populated SQLite -> SQLite migration preserves every table, association, ledger, self-FK, and sequence."""
    src_url = f"sqlite:///{tmp_path / 'source.db'}"
    tgt_url = f"sqlite:///{tmp_path / 'target.db'}"
    _populate_source_db(src_url)

    success, msg = MigrationService.migrate_sqlite_to_postgres(src_url, tgt_url)
    assert success is True, msg

    tgt_engine = create_engine(tgt_url)
    _enable_sqlite_fks(tgt_engine)
    try:
        with tgt_engine.connect() as conn:
            # Verify all physical metadata tables exist and have no FK violations
            assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []

            # Previously missing tables MUST be transferred
            assert conn.execute(text("SELECT COUNT(*) FROM payment_methods")).scalar() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM role_permissions")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM product_suppliers")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM customer_payments")).scalar() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM customer_ledger")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM loyalty_ledger")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM supplier_payments")).scalar() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM supplier_ledger")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM stock_movements")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM documents")).scalar() == 3
            assert conn.execute(text("SELECT COUNT(*) FROM sales")).scalar() == 2
            assert conn.execute(text("SELECT COUNT(*) FROM purchases")).scalar() == 1

            # Verify self-referential FKs preserved (including lower ID -> higher ID)
            assert conn.execute(text("SELECT parent_id FROM categories WHERE id = 1")).scalar() == 2
            assert conn.execute(text("SELECT parent_id FROM products WHERE id = 1")).scalar() == 2
            assert conn.execute(text("SELECT refund_of_sale_id FROM sales WHERE id = 15")).scalar() == 20

            # Verify balances preserved
            assert Decimal(
                str(conn.execute(text("SELECT current_debt FROM customers WHERE id = 6")).scalar())
            ) == Decimal("120.50")
            assert conn.execute(text("SELECT loyalty_points FROM customers WHERE id = 6")).scalar() == 45
            assert Decimal(
                str(conn.execute(text("SELECT current_payable FROM suppliers WHERE id = 4")).scalar())
            ) == Decimal("500.00")

        # Creating a brand-new Document/Sale after migration must get ID > 30 without collision
        Session = sessionmaker(bind=tgt_engine)
        session = Session()
        try:
            new_doc = Document(document_number="DOC-NEW-1", type="document", user_id=7, status="COMPLETED")
            session.add(new_doc)
            session.commit()
            assert new_doc.id is not None and new_doc.id > 30
        finally:
            session.close()

        # Stamped head matches current Alembic head
        assert SchemaMigrationService.current_revision(tgt_url) == SchemaMigrationService.head_revision(tgt_url)
    finally:
        tgt_engine.dispose()


@pytest.mark.domain
def test_issue_1115_r22_get_table_counts_includes_all_physical_tables(tmp_path):
    """get_table_counts reports all SQLAlchemy metadata tables including associations and ledgers."""
    src_url = f"sqlite:///{tmp_path / 'source.db'}"
    _populate_source_db(src_url)

    ok, counts = MigrationService.get_table_counts(src_url)
    assert ok is True
    expected_tables = set(Base.metadata.tables.keys())
    assert set(counts.keys()) == expected_tables
    assert counts["payment_methods"] == 1
    assert counts["role_permissions"] == 2
    assert counts["product_suppliers"] == 2
    assert counts["customer_ledger"] == 2
    assert counts["loyalty_ledger"] == 2
    assert counts["supplier_ledger"] == 2
    assert counts["documents"] == 3


@pytest.mark.domain
def test_issue_1115_r22_refuses_non_empty_target_including_non_core_table(tmp_path):
    """Target with rows in payment_methods (not just users/products/sales/customers) is refused."""
    src_url = f"sqlite:///{tmp_path / 'source.db'}"
    tgt_url = f"sqlite:///{tmp_path / 'target.db'}"
    _populate_source_db(src_url)

    tgt_engine = create_engine(tgt_url)
    Base.metadata.create_all(tgt_engine)
    with tgt_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO payment_methods (id, name, kind, is_cash, open_drawer, is_active, last_modified) "
                "VALUES (1, 'Existing', 'CASH', 1, 0, 1, '2026-01-01 00:00:00')"
            )
        )
    tgt_engine.dispose()

    success, msg = MigrationService.migrate_sqlite_to_postgres(src_url, tgt_url)
    assert success is False
    assert "payment_methods" in msg


@pytest.mark.domain
def test_issue_1115_r22_reconciliation_failure_leaves_no_partial_state(tmp_path):
    """If reconciliation fails after copying rows, transaction rolls back leaving target empty."""
    src_url = f"sqlite:///{tmp_path / 'source.db'}"
    tgt_url = f"sqlite:///{tmp_path / 'target.db'}"
    _populate_source_db(src_url)

    with patch.object(MigrationService, "_reconcile_migration", side_effect=RuntimeError("Injected mismatch")):
        success, msg = MigrationService.migrate_sqlite_to_postgres(src_url, tgt_url)

    assert success is False
    assert "Injected mismatch" in msg

    tgt_engine = create_engine(tgt_url)
    try:
        with tgt_engine.connect() as conn:
            for tbl in ("users", "products", "documents", "sales", "payment_methods", "role_permissions"):
                if tbl in inspect(tgt_engine).get_table_names():
                    assert conn.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar() == 0
    finally:
        tgt_engine.dispose()


@pytest.mark.domain
def test_issue_1115_r22_resets_sqlite_sequence_when_present(tmp_path):
    """When SQLite target maintains sqlite_sequence, sequence is advanced past max_id and source seq."""
    src_url = f"sqlite:///{tmp_path / 'src_seq.db'}"
    tgt_url = f"sqlite:///{tmp_path / 'tgt_seq.db'}"

    src_engine = create_engine(src_url)
    tgt_engine = create_engine(tgt_url)
    try:
        with src_engine.begin() as conn:
            conn.execute(text("CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT)"))
            conn.execute(text("INSERT INTO documents (id, code) VALUES (30, 'D-30')"))
            # Simulate deleted higher row so source sqlite_sequence > MAX(id)
            conn.execute(text("UPDATE sqlite_sequence SET seq = 42 WHERE name = 'documents'"))

        with tgt_engine.begin() as conn:
            conn.execute(text("CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT)"))
            conn.execute(text("INSERT INTO documents (id, code) VALUES (30, 'D-30')"))
            conn.execute(text("UPDATE sqlite_sequence SET seq = 5 WHERE name = 'documents'"))

        docs_table = Base.metadata.tables["documents"]
        with src_engine.connect() as src_conn, tgt_engine.begin() as tgt_conn:
            reset_count = MigrationService._reset_sequences(src_conn, tgt_conn, [docs_table])
            assert reset_count == 1
            seq = tgt_conn.execute(text("SELECT seq FROM sqlite_sequence WHERE name = 'documents'")).scalar()
            assert seq == 42

        with tgt_engine.begin() as conn:
            conn.execute(text("INSERT INTO documents (code) VALUES ('D-NEW')"))
            new_id = conn.execute(text("SELECT id FROM documents WHERE code = 'D-NEW'")).scalar()
            assert new_id == 43
    finally:
        src_engine.dispose()
        tgt_engine.dispose()


@pytest.mark.domain
def test_issue_1115_r22_reconcile_detects_balance_mismatch(tmp_path):
    """_reconcile_migration fails closed when a key Decimal balance differs between source and target."""
    src_url = f"sqlite:///{tmp_path / 'src_bal.db'}"
    tgt_url = f"sqlite:///{tmp_path / 'tgt_bal.db'}"
    _populate_source_db(src_url)
    _populate_source_db(tgt_url)

    tgt_engine = create_engine(tgt_url)
    src_engine = create_engine(src_url)
    try:
        with tgt_engine.begin() as conn:
            conn.execute(text("UPDATE customers SET current_debt = 999.99 WHERE id = 6"))

        tables = MigrationService.get_migration_tables()
        with src_engine.connect() as src_conn, tgt_engine.connect() as tgt_conn:
            with pytest.raises(RuntimeError, match="customers\\.current_debt"):
                MigrationService._reconcile_migration(src_conn, tgt_conn, tables)
    finally:
        src_engine.dispose()
        tgt_engine.dispose()
