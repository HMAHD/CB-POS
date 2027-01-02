"""Live PostgreSQL regression tests for AU10 (#1124): migration e9f0a1b2c3d4, FOR UPDATE, and serialization."""

import threading
import time
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import joinedload, sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from alembic import command
from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import PaymentMethodKind, ShiftStatus
from cbpos.core.database import Base, Database
from cbpos.core.models import PaymentMethod, Permission, Product, Role, Shift, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.shift_service import ShiftExpectedCashChangedError, ShiftService
from cbpos.core.services.transaction_service import TransactionService


def _wait_for_lock_waiter(engine, timeout: float = 5.0) -> bool:
    """Poll pg_stat_activity until another backend in this DB waits on a Lock."""
    deadline = time.monotonic() + timeout
    query = text(
        "SELECT 1 FROM pg_stat_activity "
        "WHERE datname = current_database() "
        "AND pid <> pg_backend_pid() "
        "AND wait_event_type = 'Lock' "
        "AND state = 'active' "
        "LIMIT 1"
    )
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            if conn.execute(query).first() is not None:
                return True
        time.sleep(0.02)
    return False


@pytest.mark.postgres
def test_shift_and_payment_method_postgres_migration_and_locks(pg_engine):
    """Verify migration e9f0a1b2c3d4, close_shift, force_close_shift, and writer serialization on PG 16."""
    schema = "test_au10_" + uuid4().hex
    with pg_engine.begin() as conn:
        conn.execute(CreateSchema(schema))
    url = pg_engine.url.update_query_dict({"options": f"-csearch_path={schema}"})
    shop_engine = create_engine(url)
    Session = sessionmaker(bind=shop_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    old_db = Database()
    old_engine, old_session_local, old_mode = old_db.engine, old_db.SessionLocal, old_db._db_mode
    try:
        cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
        cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
        cfg.attributes["configure_logger"] = False

        Base.metadata.create_all(shop_engine)
        command.stamp(cfg, "head")
        command.downgrade(cfg, "d8e9f0a1b2c3")
        assert "is_builtin" not in {c["name"] for c in inspect(shop_engine).get_columns("payment_methods")}

        with shop_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO payment_methods (id, name, kind, is_cash, open_drawer, is_active, last_modified) "
                    "VALUES (2, 'Renamed Builtin', 'CARD', false, false, true, NOW()), "
                    "(20, 'Card', 'CARD', false, false, true, NOW()), "
                    "(21, 'Custom Wallet', 'OTHER', false, false, true, NOW())"
                )
            )

        command.upgrade(cfg, "head")
        assert "is_builtin" in {c["name"] for c in inspect(shop_engine).get_columns("payment_methods")}
        with shop_engine.connect() as conn:
            rows = dict(conn.execute(text("SELECT id, is_builtin FROM payment_methods")).all())
        assert rows[2] is True
        assert rows[20] is True
        assert rows[21] is False

        command.downgrade(cfg, "d8e9f0a1b2c3")
        assert "is_builtin" not in {c["name"] for c in inspect(shop_engine).get_columns("payment_methods")}
        command.upgrade(cfg, "head")
        assert "is_builtin" in {c["name"] for c in inspect(shop_engine).get_columns("payment_methods")}

        old_db.engine = shop_engine
        old_db.SessionLocal = Session
        old_db._db_mode = "network"

        with Session() as s:
            perm = Permission(code=Permissions.SHIFT_FORCE_CLOSE, description="Force Close", group="Cash")
            s.add(perm)
            s.flush()
            role = Role(name="PGManager", permissions=[perm])
            cashier = User(username="pg_cashier", pin_hash="hash", role=role, is_active=True)
            s.add_all([role, cashier])
            s.add(
                PaymentMethod(
                    name="Cash",
                    kind=PaymentMethodKind.CASH,
                    is_cash=True,
                    is_builtin=True,
                    is_active=True,
                )
            )
            prod = Product(name_en="PG Milk", price=Decimal("30.00"), stock_qty=Decimal("10.000"), barcode="pg-au10-1")
            s.add(prod)
            s.commit()
            cashier_id = cashier.id

        svc = ShiftService()

        # 1. Ordinary close_shift on PG (must NOT fail with outer-join FOR UPDATE error)
        s1 = svc.start_shift(cashier_id, Decimal("100.00"), terminal_id="PG-TERM-1")
        svc.record_cash_movement(s1.id, "IN", Decimal("25.00"), "Float", cashier_id)
        closed1 = svc.close_shift(s1.id, counted_cash=Decimal("125.00"), expected_cash=Decimal("125.00"))
        assert closed1["expected_cash"] == Decimal("125.00")
        assert closed1["variance"] == Decimal("0.00")

        # 2. force_close_shift on PG preserving NULL vs 0.00
        s2 = svc.start_shift(cashier_id, Decimal("200.00"), terminal_id="PG-TERM-2")
        s3 = svc.start_shift(cashier_id, Decimal("200.00"), terminal_id="PG-TERM-3")
        svc.force_close_shift(s2.id, counted_cash=None, reason="Locked drawer", closed_by_user_id=cashier_id)
        svc.force_close_shift(s3.id, counted_cash=Decimal("0.00"), reason="Empty drawer", closed_by_user_id=cashier_id)
        with Session() as s:
            assert s.get(Shift, s2.id).actual_cash is None
            assert s.get(Shift, s3.id).actual_cash == Decimal("0.00")

        # 3. Serialization: hold Shift row lock, start record_cash_movement in thread, commit close, verify rejection
        s4 = svc.start_shift(cashier_id, Decimal("50.00"), terminal_id="PG-TERM-4")
        outcome: dict[str, Exception | str | None] = {"result": None}
        lock_acquired = threading.Event()

        with Session() as lock_session:
            locked = lock_session.get(Shift, s4.id, with_for_update=True, populate_existing=True)
            lock_acquired.set()

            def _worker():
                try:
                    svc.record_cash_movement(s4.id, "IN", Decimal("10.00"), "Late cash-in", cashier_id)
                    outcome["result"] = "inserted"
                except Exception as exc:
                    outcome["result"] = exc

            t = threading.Thread(target=_worker)
            t.start()
            lock_acquired.wait(timeout=5)
            assert _wait_for_lock_waiter(shop_engine), "record_cash_movement did not wait on Shift FOR UPDATE lock"
            assert t.is_alive(), "record_cash_movement did not block on Shift FOR UPDATE lock"
            locked.status = ShiftStatus.CLOSED
            lock_session.commit()
            t.join(timeout=5)

        assert isinstance(outcome["result"], ValueError)

        # 4. Serialization: sale posting blocks on Shift FOR UPDATE lock and sees closed shift
        real_cfg_get = ConfigService.get

        def _cfg_get(key):
            if key == "terminal_id":
                return "TERM-01"
            return real_cfg_get(key)

        s5 = svc.start_shift(cashier_id, Decimal("80.00"), terminal_id="TERM-01")
        with Session() as s:
            cashier_obj = s.get(User, cashier_id, options=[joinedload(User.role).joinedload(Role.permissions)])
            prod_obj = s.query(Product).filter_by(barcode="pg-au10-1").one()
            s.expunge(cashier_obj)
            s.expunge(prod_obj)
        cart = CartService()
        cart.add_item(prod_obj, qty=Decimal("1"))
        with (
            patch.object(ConfigService, "get", side_effect=_cfg_get),
            patch.object(AuthService, "get_current_user", return_value=cashier_obj),
        ):
            sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("30.00")}])
        assert sale.shift_id == s5.id
        with pytest.raises(ShiftExpectedCashChangedError):
            svc.close_shift(s5.id, counted_cash=Decimal("80.00"), expected_cash=Decimal("80.00"))

        sale_outcome: dict[str, int | Exception | None] = {"shift_id": None, "error": None}
        sale_lock_acquired = threading.Event()
        with Session() as lock_session:
            locked5 = lock_session.get(Shift, s5.id, with_for_update=True, populate_existing=True)
            sale_lock_acquired.set()

            def _sale_worker():
                try:
                    c2 = CartService()
                    c2.add_item(prod_obj, qty=Decimal("1"))
                    with (
                        patch.object(ConfigService, "get", side_effect=_cfg_get),
                        patch.object(AuthService, "get_current_user", return_value=cashier_obj),
                    ):
                        posted = TransactionService.process_sale(c2, [{"method": "Cash", "amount": Decimal("30.00")}])
                    sale_outcome["shift_id"] = posted.shift_id
                except Exception as exc:
                    sale_outcome["error"] = exc

            st = threading.Thread(target=_sale_worker)
            st.start()
            sale_lock_acquired.wait(timeout=5)
            assert _wait_for_lock_waiter(shop_engine), (
                "TransactionService.process_sale did not wait on Shift FOR UPDATE lock"
            )
            assert st.is_alive(), "TransactionService.process_sale did not block on Shift FOR UPDATE lock"
            locked5.status = ShiftStatus.CLOSED
            lock_session.commit()
            st.join(timeout=5)

        assert sale_outcome["error"] is None, f"Unexpected sale error: {sale_outcome['error']}"
        assert sale_outcome["shift_id"] is None, "Sale attached to shift closed while waiting for lock"
    finally:
        old_db.engine = old_engine
        old_db.SessionLocal = old_session_local
        old_db._db_mode = old_mode
        shop_engine.dispose()
        with pg_engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
