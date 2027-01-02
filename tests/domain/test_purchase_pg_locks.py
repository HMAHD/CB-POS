"""PostgreSQL FOR UPDATE SQL regression tests and GRN posting parity tests for purchase_service."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.models import (
    AuditLog,
    Permission,
    Product,
    ProductBatch,
    Purchase,
    PurchaseItem,
    Role,
    StockMovement,
    Supplier,
    SupplierLedgerEntry,
    User,
)
from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService
from cbpos.core.services.supplier_payable_service import SupplierPayableService


@pytest.fixture
def grn_env(db_session):
    perm = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_CREATE_GRN).first()
    if perm is None:
        perm = Permission(code=Permissions.PURCHASE_CREATE_GRN, description="Create GRN", group="Purchase")
        db_session.add(perm)
        db_session.flush()
    role = Role(name="PgGrnLockRole", permissions=[perm])
    user = User(username="pg_grn_lock_user", pin_hash="hash", role=role)
    supplier = Supplier(company_name="PG Lock Supplier", current_payable=Decimal("0.00"))
    product = Product(
        name_en="Batched Widget",
        barcode="PG-BAT-001",
        price=Decimal("150.00"),
        cost=Decimal("100.00"),
        stock_qty=Decimal("0.000"),
        tracks_batches=True,
    )
    db_session.add_all([role, user, supplier, product])
    db_session.commit()
    return user, supplier, product


@pytest.mark.domain
def test_purchase_for_update_pg_sql_has_no_outer_join(db_session, grn_env):
    """All with_for_update sites in receive_goods and commit_purchase emit PG-safe FOR UPDATE SQL."""
    user, supplier, product = grn_env
    pg_dialect = postgresql.dialect()
    real_get = db_session.get
    real_query = db_session.query
    captured: list[tuple[str, str, str]] = []
    phase = {"name": ""}

    def mock_get(entity, ident, **kwargs):
        if kwargs.get("with_for_update"):
            stmt = select(entity).where(entity.id == ident).with_for_update()
            if kwargs.get("options"):
                stmt = stmt.options(*kwargs["options"])
            captured.append((phase["name"], entity.__name__, str(stmt.compile(dialect=pg_dialect))))
        return real_get(entity, ident, **kwargs)

    class _QueryProxy:
        def __init__(self, q, entity_name: str):
            self._q = q
            self._entity_name = entity_name

        def __getattr__(self, name):
            attr = getattr(self._q, name)
            if not callable(attr):
                return attr

            def _wrapped(*args, **kwargs):
                res = attr(*args, **kwargs)
                if name == "with_for_update":
                    captured.append((phase["name"], self._entity_name, str(res.statement.compile(dialect=pg_dialect))))
                if hasattr(res, "statement"):
                    return _QueryProxy(res, self._entity_name)
                return res

            return _wrapped

    def mock_query(*entities, **kwargs):
        q = real_query(*entities, **kwargs)
        if len(entities) == 1 and any(entities[0] is cls for cls in (Supplier, Product, ProductBatch, Purchase)):
            return _QueryProxy(q, entities[0].__name__)
        return q

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False
        with (
            patch.object(db_session, "get", side_effect=mock_get),
            patch.object(db_session, "query", side_effect=mock_query),
        ):
            phase["name"] = "direct"
            PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=supplier.id,
                    date_received=datetime.now(),
                    supplier_invoice_no="PG-DIRECT-001",
                    input_vat=Decimal("0.00"),
                    lines=[
                        GrnLine(
                            product_id=product.id,
                            qty=Decimal("4.000"),
                            unit_cost=Decimal("90.00"),
                            batch_no="LOT-D1",
                            expiry_date=date(2028, 6, 30),
                            mrp=Decimal("150.00"),
                        )
                    ],
                    user_id=user.id,
                )
            )

            phase["name"] = "draft"
            draft = PurchaseService.create_purchase(
                supplier_id=supplier.id,
                reference_external="PG-DRAFT-001",
                user_id=user.id,
            )
            PurchaseService.commit_purchase(
                draft.id,
                [
                    {
                        "product_id": product.id,
                        "qty": Decimal("6.000"),
                        "cost": Decimal("110.00"),
                        "batch_no": "LOT-C1",
                        "expiry_date": date(2028, 9, 30),
                        "mrp": Decimal("150.00"),
                    }
                ],
                approved_by_user_id=user.id,
            )

    seen = {(p, entity) for p, entity, _ in captured}
    for path in ("direct", "draft"):
        assert (path, "Supplier") in seen, f"missing Supplier lock in {path}"
        assert (path, "Product") in seen, f"missing Product lock in {path}"
        assert (path, "ProductBatch") in seen, f"missing ProductBatch lock in {path}"

    for path, entity, sql in captured:
        assert "FOR UPDATE" in sql, f"{path}/{entity}: missing FOR UPDATE in {sql}"
        assert "LEFT OUTER JOIN" not in sql, f"{path}/{entity}: PG rejects FOR UPDATE on outer join: {sql}"


@pytest.mark.domain
def test_direct_and_draft_grn_batch_posting_parity_and_existing_batch_update(db_session, grn_env):
    """Both receive_goods and commit_purchase create/update batches, AVCO, payable, and audit identically."""
    user, supplier, product = grn_env
    expiry = date(2028, 12, 31)

    direct = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no="PARITY-D1",
            input_vat=Decimal("10.00"),
            lines=[
                GrnLine(
                    product_id=product.id,
                    qty=Decimal("5.000"),
                    unit_cost=Decimal("100.00"),
                    batch_no="SAME-LOT",
                    expiry_date=expiry,
                    mrp=Decimal("150.00"),
                )
            ],
            user_id=user.id,
        )
    )

    sentinel_received_at = datetime(2020, 1, 1, 0, 0, 0)
    direct_batch = db_session.query(ProductBatch).filter_by(product_id=product.id, batch_no="SAME-LOT").one()
    direct_batch.received_at = sentinel_received_at
    db_session.commit()

    draft = PurchaseService.create_purchase(
        supplier_id=supplier.id,
        reference_external="PARITY-C1",
        user_id=user.id,
    )
    committed = PurchaseService.commit_purchase(
        draft.id,
        [
            {
                "product_id": product.id,
                "qty": Decimal("5.000"),
                "cost": Decimal("120.00"),
                "batch_no": "SAME-LOT",
                "expiry_date": expiry,
                "mrp": Decimal("150.00"),
            }
        ],
        input_vat=Decimal("12.00"),
        approved_by_user_id=user.id,
    )

    db_session.expire_all()
    assert direct.status == DocumentStatus.COMPLETED
    assert committed.status == DocumentStatus.COMPLETED
    assert direct.total_cost == Decimal("500.00")
    assert direct.input_vat == Decimal("10.00")
    assert committed.total_cost == Decimal("600.00")
    assert committed.input_vat == Decimal("12.00")

    refreshed_product = db_session.get(Product, product.id)
    assert refreshed_product.stock_qty == Decimal("10.000")
    assert refreshed_product.cost == Decimal("110.00")

    batches = db_session.query(ProductBatch).filter_by(product_id=product.id).all()
    assert len(batches) == 1
    assert batches[0].qty_on_hand == Decimal("10.000")
    assert batches[0].received_at > sentinel_received_at

    refreshed_supplier = db_session.get(Supplier, supplier.id)
    assert refreshed_supplier.current_payable == Decimal("1100.00")

    ledger_entries = db_session.query(SupplierLedgerEntry).filter_by(supplier_id=supplier.id).all()
    assert len(ledger_entries) == 2

    audits = db_session.query(AuditLog).filter_by(action="COMMIT_PURCHASE").all()
    assert len(audits) == 2
    assert all(f"operator_user_id={user.id}" in a.details for a in audits)
    assert all(f"approver_user_id={user.id}" in a.details for a in audits)


@pytest.mark.domain
def test_direct_and_draft_grn_rollback_on_posting_failure(db_session, grn_env):
    """A failure during supplier ledger write rolls back all stock, batch, item, payable, and audit state."""
    user, supplier, product = grn_env

    with patch.object(
        SupplierPayableService,
        "record_purchase_in_session",
        side_effect=RuntimeError("boom"),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            PurchaseService.receive_goods(
                GrnRequest(
                    supplier_id=supplier.id,
                    date_received=datetime.now(),
                    supplier_invoice_no="RB-DIRECT-001",
                    input_vat=Decimal("0.00"),
                    lines=[
                        GrnLine(
                            product_id=product.id,
                            qty=Decimal("3.000"),
                            unit_cost=Decimal("80.00"),
                            batch_no="RB-LOT-1",
                            expiry_date=date(2028, 1, 1),
                            mrp=Decimal("150.00"),
                        )
                    ],
                    user_id=user.id,
                )
            )

    draft = PurchaseService.create_purchase(
        supplier_id=supplier.id,
        reference_external="RB-DRAFT-001",
        user_id=user.id,
    )
    with patch.object(
        SupplierPayableService,
        "record_purchase_in_session",
        side_effect=RuntimeError("boom"),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            PurchaseService.commit_purchase(
                draft.id,
                [
                    {
                        "product_id": product.id,
                        "qty": Decimal("3.000"),
                        "cost": Decimal("80.00"),
                        "batch_no": "RB-LOT-2",
                        "expiry_date": date(2028, 1, 1),
                        "mrp": Decimal("150.00"),
                    }
                ],
                approved_by_user_id=user.id,
            )

    db_session.expire_all()
    assert db_session.get(Product, product.id).stock_qty == Decimal("0.000")
    assert db_session.get(Product, product.id).cost == Decimal("100.00")
    assert db_session.query(ProductBatch).filter_by(product_id=product.id).count() == 0
    assert db_session.query(PurchaseItem).count() == 0
    assert db_session.query(StockMovement).count() == 0
    assert db_session.query(SupplierLedgerEntry).count() == 0
    assert db_session.query(AuditLog).filter_by(action="COMMIT_PURCHASE").count() == 0
    assert db_session.get(Supplier, supplier.id).current_payable == Decimal("0.00")

    purchases = db_session.query(Purchase).all()
    assert len(purchases) == 1
    assert purchases[0].id == draft.id
    assert purchases[0].status == "DRAFT"
