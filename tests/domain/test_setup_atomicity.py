import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError

from cbpos.core.models import Base, Supplier, User
from cbpos.core.services.database_setup_service import DatabaseNotEmptyError, DatabaseSetupService
from tests.domain.test_database_setup_service import _make_real_sqlite_db


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine, db = _make_real_sqlite_db(tmp_path / "setup.db")
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: db)
    monkeypatch.setattr("scripts.seed.Database", lambda: db)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.mark.parametrize(
    "create", [DatabaseSetupService.create_empty_database, DatabaseSetupService.create_demo_database]
)
def test_supplier_survives_setup(store, create):
    with store.begin() as conn:
        conn.execute(Supplier.__table__.insert().values(company_name="Existing"))
    with pytest.raises(DatabaseNotEmptyError):
        create(admin_pin="945732")
    with store.connect() as conn:
        assert conn.scalar(select(Supplier.company_name)) == "Existing"


def test_setup_holds_write_lock_and_rolls_back_on_stamp_failure(store, monkeypatch):
    from alembic.migration import MigrationContext

    competing = create_engine(store.url, connect_args={"timeout": 0})

    def interrupt(*args):
        with competing.begin() as conn, pytest.raises(OperationalError, match="locked"):
            conn.execute(Supplier.__table__.insert().values(company_name="Concurrent"))
        raise RuntimeError("stamp interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(MigrationContext, "stamp", interrupt)
        with pytest.raises(RuntimeError, match="stamp interrupted"):
            DatabaseSetupService.create_demo_database(admin_pin="945732")
    competing.dispose()
    with store.connect() as conn:
        assert conn.scalar(select(User.id)) is None
    DatabaseSetupService.create_empty_database(admin_pin="945732")


def test_demo_has_linked_history_and_balanced_accounts(store):
    DatabaseSetupService.create_demo_database(admin_pin="945732")
    with store.connect() as conn:
        query = conn.exec_driver_sql
        assert query("select count(distinct date(date)) from sales join documents using(id)").scalar() >= 31
        assert query("select count(*) from sales where payment_method='Credit'").scalar() > 0
        assert not query(
            "select id from sales where payment_method='Credit' and (customer_id is null or id not in (select reference_id from customer_ledger where entry_type='SALE'))"
        ).all()
        for table in (
            "proforma_items",
            "purchase_order_items",
            "customer_contacts",
            "customer_payments",
            "supplier_payments",
            "product_batches",
            "warranty_claim_events",
        ):
            assert query(f"select count(*) from {table}").scalar() >= 2
        for entity, balance in (("customer", "current_debt"), ("supplier", "current_payable")):
            assert not query(
                f"select id from {entity}s e where abs({balance}-coalesce((select sum(amount) from {entity}_ledger where {entity}_id=e.id),0))>0.001"
            ).all()
        assert not query(
            "select id from products p where tracks_batches and stock_qty != (select sum(qty_on_hand) from product_batches where product_id=p.id)"
        ).all()
        assert not query(
            "select id from products p where abs(stock_qty-coalesce((select sum(qty_change) from stock_movements where product_id=p.id),0))>0.001 and not is_service and not is_composite"
        ).all()
        assert not query("pragma foreign_key_check").all()
        assert not query(
            "select id from products where not coalesce(length(name_si),0) or not coalesce(length(name_ta),0)"
        ).all()
        assert not query(
            "select id from price_lists where id not in (select price_list_id from price_list_items)"
        ).all()


def test_demo_admin_pin_unique_even_on_staff_collision(store):
    import bcrypt

    DatabaseSetupService.create_demo_database(admin_pin="5678")
    with store.connect() as conn:
        pins = conn.execute(select(User.username, User.pin_hash))
        assert [name for name, value in pins if bcrypt.checkpw(b"5678", value.encode())] == ["admin"]


def test_config_preserves_literal_percent_escapes(tmp_path, monkeypatch):
    import platform
    import runpy
    import sys

    from sqlalchemy.engine import make_url

    profile = tmp_path / "user%20name%2F"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", str(profile))
    config = runpy.run_path("cbpos/config.py")["Config"]
    assert make_url(config.DB_URI).database == str(profile / "CB POS" / "cbpos.db")
