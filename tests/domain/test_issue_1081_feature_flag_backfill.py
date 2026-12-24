"""Regression tests for Issue #1081: transactional feature-flag backfill and WarrantyService explicit-False handling."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from alembic import command
from cbpos.core.constants.features import Features
from cbpos.core.models import (
    Base,
    Customer,
    FeatureFlag,
    PaymentMethod,
    PaymentMethodKind,
    Product,
    ProductBatch,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    Unit,
    User,
    Warranty,
    WarrantyPolicy,
)
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.schema_migration_service import SchemaMigrationService
from cbpos.core.services.warranty_service import WarrantyService


def _stamp_at_e6(engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        conn.exec_driver_sql("DELETE FROM alembic_version")
        conn.exec_driver_sql("INSERT INTO alembic_version (version_num) VALUES ('e6f7a8b9c0d1')")


def _read_flags(db_uri: str) -> dict[str, bool]:
    engine = create_engine(db_uri)
    try:
        with Session(engine) as s:
            return dict(s.execute(select(FeatureFlag.name, FeatureFlag.enabled)).all())
    finally:
        engine.dispose()


@pytest.mark.domain
def test_issue_1081_backfill_uses_transactional_evidence_and_preserves_explicit_false(tmp_path):
    """Backfill must avoid false positives on seeded defaults, detect real usage, and never overwrite existing rows."""
    # Case 1: Clean DB with seeded defaults (active CHEQUE/CREDIT methods, 8 units, 5 inactive template policies)
    clean_db = tmp_path / "clean_seeded.db"
    clean_uri = f"sqlite:///{clean_db}"
    engine = create_engine(clean_uri)
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        role = Role(name="Admin")
        s.add(role)
        s.flush()
        s.add(User(username="owner", pin_hash="x", role_id=role.id, is_active=True))
        s.add_all(
            [
                PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, is_active=True),
                PaymentMethod(name="Cheque", kind=PaymentMethodKind.CHEQUE, is_cash=False, is_active=True),
                PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True),
            ]
        )
        for i in range(8):
            s.add(Unit(name=f"Unit {i}", abbreviation=f"u{i}", decimal_places=0, is_active=True))
        for i in range(5):
            s.add(
                WarrantyPolicy(
                    name=f"Template {i}",
                    warranty_type="SHOP",
                    duration=12,
                    duration_unit="MONTHS",
                    remedy="REPAIR_OR_REPLACE",
                    is_active=False,
                    is_template=True,
                )
            )
        s.commit()
    _stamp_at_e6(engine)
    engine.dispose()

    SchemaMigrationService.migrate_to_head(clean_uri)
    assert _read_flags(clean_uri) == {Features.POWER_CUT_AUTOSAVE: True}

    # Case 2: DB with real transactional usage + an explicit False row that must be preserved
    used_db = tmp_path / "used_shop.db"
    used_uri = f"sqlite:///{used_db}"
    engine = create_engine(used_uri)
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        role = Role(name="Admin")
        s.add(role)
        s.flush()
        user = User(username="owner", pin_hash="x", role_id=role.id, is_active=True)
        unit = Unit(name="Box", abbreviation="box", decimal_places=0, is_active=True)
        cust = Customer(name="Saman", current_debt=Decimal("500.00"), credit_limit=Decimal("0.00"))
        s.add_all([user, unit, cust])
        s.flush()

        # Explicit user choice: price_board=False must NEVER be overwritten
        s.add(FeatureFlag(name=Features.PRICE_BOARD, enabled=False, updated_by=user.id))

        prod = Product(
            barcode="P1081",
            name_en="Phone",
            price=Decimal("1000.00"),
            cost=Decimal("500.00"),
            stock_qty=Decimal("5.000"),
            price_changes_often=True,
            purchase_unit_id=unit.id,
        )
        s.add(prod)
        s.flush()

        s.add(
            ProductBatch(
                product_id=prod.id,
                batch_no="B-1081",
                expiry_date=date(2027, 1, 1),
                qty_on_hand=Decimal("5.000"),
            )
        )

        sale = Sale(
            document_number="INV-1081",
            user_id=user.id,
            customer_id=cust.id,
            total_amount=Decimal("100.00"),
            payment_method="Cheque",
        )
        s.add(sale)
        s.flush()

        item = SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            qty=Decimal("1.000"),
            unit_price=Decimal("100.00"),
            original_price=Decimal("100.00"),
            subtotal=Decimal("100.00"),
        )
        s.add(item)
        s.add(
            SalePayment(
                sale_id=sale.id,
                payment_method="Cheque",
                method_kind=PaymentMethodKind.CHEQUE,
                amount=Decimal("100.00"),
            )
        )
        s.flush()

        s.add(
            Warranty(
                code="WR-1081",
                unit_index=1,
                sale_id=sale.id,
                sale_item_id=item.id,
                product_id=prod.id,
                serial_number="SN-1081",
                warranty_type="SHOP",
                duration=12,
                duration_unit="MONTHS",
                remedy="REPAIR_OR_REPLACE",
                start_date=date(2026, 12, 1),
                end_date=date(2027, 11, 30),
                status="ACTIVE",
            )
        )
        s.commit()
    _stamp_at_e6(engine)
    engine.dispose()

    SchemaMigrationService.migrate_to_head(used_uri)
    flags = _read_flags(used_uri)
    assert flags == {
        Features.POWER_CUT_AUTOSAVE: True,
        Features.WARRANTY: True,
        Features.SERIAL_TRACKING: True,
        Features.CREDIT_BOOK: True,
        Features.CHEQUES: True,
        Features.BATCHES: True,
        Features.EXPIRY_DATES: True,
        Features.UNIT_CONVERSION: True,
        Features.PRICE_BOARD: False,
    }

    # Metadata clean, 2nd run idempotent, downgrade is a no-op
    engine = create_engine(used_uri)
    try:
        with engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    finally:
        engine.dispose()

    SchemaMigrationService.migrate_to_head(used_uri)
    assert _read_flags(used_uri) == flags

    cfg = SchemaMigrationService._get_alembic_config(used_uri)
    command.downgrade(cfg, "e6f7a8b9c0d1")
    assert _read_flags(used_uri) == flags


@pytest.mark.domain
def test_issue_1081_warranty_service_honors_explicit_false_feature_flag(db_session):
    """Explicit feature_flags.warranty = False must override legacy config and active policies (#1081)."""
    FeatureFlags.invalidate_cache()
    ConfigService.set("warranty_enabled", True)
    db_session.add(
        WarrantyPolicy(
            name="Active User Policy",
            warranty_type="SHOP",
            duration=6,
            duration_unit="MONTHS",
            remedy="REPAIR_OR_REPLACE",
            is_active=True,
            is_template=False,
        )
    )
    flag = FeatureFlag(name=Features.WARRANTY, enabled=False)
    db_session.add(flag)
    db_session.commit()
    FeatureFlags.invalidate_cache()

    try:
        assert WarrantyService.is_enabled(session=db_session) is False
        flag.enabled = True
        db_session.commit()
        FeatureFlags.invalidate_cache()
        assert WarrantyService.is_enabled(session=db_session) is True

        # DB failure during cache load must fail closed (False), never fall through to legacy config
        from unittest.mock import patch

        FeatureFlags.invalidate_cache()
        with patch.object(FeatureFlags, "_load_cache", side_effect=RuntimeError("db down")):
            assert WarrantyService.is_enabled() is False
    finally:
        FeatureFlags.invalidate_cache()
        ConfigService.set("warranty_enabled", False)


@pytest.mark.domain
def test_issue_1081_backfill_ignores_whitespace_and_detects_legacy_check_strings(tmp_path):
    """Whitespace-only serial/batch must not trigger flags, while legacy 'check' strings must enable cheques."""
    db_file = tmp_path / "legacy_check.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        role = Role(name="Admin")
        s.add(role)
        s.flush()
        user = User(username="owner", pin_hash="x", role_id=role.id, is_active=True)
        prod = Product(barcode="P-WS", name_en="Item", price=Decimal("50.00"), cost=Decimal("20.00"))
        s.add_all([user, prod])
        s.flush()
        # Whitespace-only batch_no with no expiry must NOT enable batches or expiry_dates
        s.add(ProductBatch(product_id=prod.id, batch_no="   ", expiry_date=None, qty_on_hand=Decimal("1.000")))
        sale = Sale(
            document_number="INV-CHK",
            user_id=user.id,
            total_amount=Decimal("50.00"),
            payment_method="Check",
        )
        s.add(sale)
        s.flush()
        # Legacy sale_payment whose method_kind remained OTHER but payment_method says " Check "
        s.add(
            SalePayment(
                sale_id=sale.id,
                payment_method=" Check ",
                method_kind=PaymentMethodKind.OTHER,
                amount=Decimal("50.00"),
            )
        )
        s.commit()
    _stamp_at_e6(engine)
    engine.dispose()

    SchemaMigrationService.migrate_to_head(db_uri)
    assert _read_flags(db_uri) == {
        Features.POWER_CUT_AUTOSAVE: True,
        Features.CHEQUES: True,
    }
