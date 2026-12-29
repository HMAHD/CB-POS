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
