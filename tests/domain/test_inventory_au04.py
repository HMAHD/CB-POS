"""AU04 regression tests for InventoryService: Z06, Z07, Z08, D19, OPT-28, OPT-36, OPT-50."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.permissions import ADMIN_ROLE_NAME
from cbpos.core.models import CompositeItem, InventoryLog, Product, ProductBatch, Role, User
from cbpos.core.services.inventory_service import InventoryService


def _admin_user(db_session, username="inv_au04_admin"):
    role = db_session.query(Role).filter_by(name=ADMIN_ROLE_NAME).first()
    if not role:
        role = Role(name=ADMIN_ROLE_NAME, access_level=9)
        db_session.add(role)
        db_session.flush()
    user = User(username=username, pin_hash="hash", role_id=role.id)
    db_session.add(user)
    db_session.flush()
    return user


def _make_product(db_session, barcode, name="Item", price="100.00", stock="0", **kwargs):
    p = Product(
        barcode=barcode,
        name_en=name,
        price=Decimal(price),
        cost=Decimal("50.00"),
        stock_qty=Decimal(stock),
        **kwargs,
    )
    db_session.add(p)
    db_session.flush()
    return p


class TestZ06NestedBundlesAndCycles:
    def test_z06_reject_nested_bundle_on_create(self, db_session):
        svc = InventoryService()
        c = _make_product(db_session, "Z06-C1", "Sugar", stock="10")
        b = svc.create_product(
            {
                "barcode": "Z06-B1",
                "name_en": "Pack B",
                "price": Decimal("200.00"),
                "components": [{"child_product_id": c.id, "qty": Decimal("2")}],
            }
        )
        assert b.is_composite is True

        # A -> B (where B is already a bundle of 2x C) must be rejected
        with pytest.raises(ValueError, match=r"nested|bundle|cycle"):
            svc.create_product(
                {
                    "barcode": "Z06-A1",
                    "name_en": "Outer Pack A",
                    "price": Decimal("300.00"),
                    "components": [{"child_product_id": b.id, "qty": Decimal("1")}],
                }
            )

    def test_z06_reject_nested_bundle_on_edit(self, db_session):
        svc = InventoryService()
        c = _make_product(db_session, "Z06-C2", "Tea", stock="10")
        b = svc.create_product(
            {
                "barcode": "Z06-B2",
                "name_en": "Tea Pack",
                "price": Decimal("200.00"),
                "components": [{"child_product_id": c.id, "qty": Decimal("2")}],
            }
        )
        a = _make_product(db_session, "Z06-A2", "Gift Box")

        with pytest.raises(ValueError, match=r"nested|bundle|cycle"):
            svc.update_product(
                a.id,
                {"components": [{"child_product_id": b.id, "qty": Decimal("1")}]},
            )
        db_session.expire_all()
        assert svc.get_composite_items(a.id) == []

    def test_z06_reject_converting_existing_child_into_bundle(self, db_session):
        svc = InventoryService()
        c = _make_product(db_session, "Z06-C3", "Milk", stock="10")
        b = _make_product(db_session, "Z06-B3", "Base Item", stock="0")
        a = svc.create_product(
            {
                "barcode": "Z06-A3",
                "name_en": "Combo A",
                "price": Decimal("250.00"),
                "components": [{"child_product_id": b.id, "qty": Decimal("1")}],
            }
        )
        assert a.is_composite is True

        # Converting B (already a child of A) into a bundle containing C must fail
        with pytest.raises(ValueError, match=r"nested|bundle|component|cycle"):
            svc.update_product(
                b.id,
                {"components": [{"child_product_id": c.id, "qty": Decimal("2")}]},
            )
        db_session.expire_all()
        assert svc.get_composite_items(b.id) == []
        assert db_session.get(Product, b.id).is_composite is False

    def test_z06_reject_self_reference_cycle(self, db_session):
        svc = InventoryService()
        p = _make_product(db_session, "Z06-SELF", "Self Item")

        with pytest.raises(ValueError, match=r"cycle|itself|nested"):
            svc.update_product(
                p.id,
                {"components": [{"child_product_id": p.id, "qty": Decimal("1")}]},
            )


class TestZ07CompositeFlagSync:
    def test_z07_flag_syncs_on_first_added_and_last_removed(self, db_session):
        svc = InventoryService()
        child = _make_product(db_session, "Z07-CH", "Biscuit", stock="20")
        parent = svc.create_product(
            {
                "barcode": "Z07-PR",
                "name_en": "Hamper",
                "price": Decimal("300.00"),
                "is_composite": True,  # lied: no components yet
                "components": [],
            }
        )
        assert parent.is_composite is False

        # First component added -> is_composite becomes True
        updated = svc.update_product(
            parent.id,
            {"is_composite": False, "components": [{"child_product_id": child.id, "qty": Decimal("2")}]},
        )
        assert updated.is_composite is True

        # Last component removed -> is_composite becomes False
        cleared = svc.update_product(
            parent.id,
            {"is_composite": True, "components": []},
        )
        assert cleared.is_composite is False

    def test_z07_update_without_components_syncs_stale_flag(self, db_session):
        svc = InventoryService()
        parent = _make_product(db_session, "Z07-STALE", "Stale Flag", is_composite=True)
        # No CompositeItem rows exist; passing is_composite=True must sync to False
        updated = svc.update_product(parent.id, {"is_composite": True, "name_en": "Renamed"})
        assert updated.is_composite is False


class TestZ08ValidateComponentQuantities:
    @pytest.mark.parametrize("bad_qty", [Decimal("0"), Decimal("-1"), Decimal("-0.5"), None, ""])
    def test_z08_reject_nonpositive_qty_on_create(self, db_session, bad_qty):
        svc = InventoryService()
        child = _make_product(db_session, f"Z08-C-{bad_qty}", "Child")
        with pytest.raises(ValueError, match=r"quantity|greater than zero|positive"):
            svc.create_product(
                {
                    "barcode": f"Z08-P-{bad_qty}",
                    "name_en": "Bad Bundle",
                    "price": Decimal("100.00"),
                    "components": [{"child_product_id": child.id, "qty": bad_qty}],
                }
            )
        assert db_session.query(Product).filter_by(barcode=f"Z08-P-{bad_qty}").first() is None

    @pytest.mark.parametrize("bad_qty", [Decimal("0"), Decimal("-2"), None])
    def test_z08_failed_edit_leaves_original_recipe_intact(self, db_session, bad_qty):
        svc = InventoryService()
        c1 = _make_product(db_session, f"Z08-E1-{bad_qty}", "Good Child")
        c2 = _make_product(db_session, f"Z08-E2-{bad_qty}", "Bad Child")
        bundle = svc.create_product(
            {
                "barcode": f"Z08-EB-{bad_qty}",
                "name_en": "Valid Bundle",
                "price": Decimal("150.00"),
                "components": [{"child_product_id": c1.id, "qty": Decimal("3.000")}],
            }
        )

        with pytest.raises(ValueError, match=r"quantity|greater than zero|positive"):
            svc.update_product(
                bundle.id,
                {
                    "name_en": "Should Not Change",
                    "components": [
                        {"child_product_id": c1.id, "qty": Decimal("1.000")},
                        {"child_product_id": c2.id, "qty": bad_qty},
                    ],
                },
            )

        db_session.expire_all()
        reloaded = db_session.get(Product, bundle.id)
        assert reloaded.name_en == "Valid Bundle"
        assert reloaded.is_composite is True
        items = svc.get_composite_items(bundle.id)
        assert len(items) == 1
        assert items[0]["child_product_id"] == c1.id
        assert items[0]["qty"] == Decimal("3.000")

    def test_z08_reject_duplicate_child_product_id_on_create(self, db_session):
        svc = InventoryService()
        c1 = _make_product(db_session, "Z08-DUP-1", "Flour")

        with pytest.raises(ValueError, match=r"[Dd]uplicate"):
            svc.create_product(
                {
                    "barcode": "Z08-DUP-NEW",
                    "name_en": "Dup Bundle",
                    "price": Decimal("200.00"),
                    "components": [
                        {"child_product_id": c1.id, "qty": Decimal("1.000")},
                        {"child_product_id": c1.id, "qty": Decimal("2.000")},
                    ],
                }
            )
        assert db_session.query(Product).filter_by(barcode="Z08-DUP-NEW").first() is None

    def test_z08_reject_duplicate_child_product_id_on_edit(self, db_session):
        svc = InventoryService()
        c1 = _make_product(db_session, "Z08-DUP-E1", "Flour")
        c2 = _make_product(db_session, "Z08-DUP-E2", "Sugar")
        bundle = svc.create_product(
            {
                "barcode": "Z08-DUP-EDIT",
                "name_en": "Original",
                "price": Decimal("200.00"),
                "components": [{"child_product_id": c2.id, "qty": Decimal("1.000")}],
            }
        )
        with pytest.raises(ValueError, match=r"[Dd]uplicate"):
            svc.update_product(
                bundle.id,
                {
                    "name_en": "Should Not Change",
                    "components": [
                        {"child_product_id": c1.id, "qty": Decimal("1.000")},
                        {"child_product_id": c1.id, "qty": Decimal("2.000")},
                    ],
                },
            )
        db_session.expire_all()
        assert db_session.get(Product, bundle.id).name_en == "Original"
        items = svc.get_composite_items(bundle.id)
        assert [(i["child_product_id"], i["qty"]) for i in items] == [(c2.id, Decimal("1.000"))]

    @pytest.mark.parametrize("bad_child_id", [True, False])
    def test_z08_reject_bool_child_product_id(self, db_session, bad_child_id):
        svc = InventoryService()
        _make_product(db_session, f"Z08-BOOL-ITEM-{bad_child_id}", "Item")
        with pytest.raises(ValueError, match=r"Component product is required"):
            svc.create_product(
                {
                    "barcode": f"Z08-BOOL-B-{bad_child_id}",
                    "name_en": "Bool Child Bundle",
                    "price": Decimal("100.00"),
                    "components": [{"child_product_id": bad_child_id, "qty": Decimal("1.000")}],
                }
            )

    def test_z08_failed_edit_with_external_session_adds_no_audit_log(self, db_session):
        from cbpos.core.models import AuditLog

        svc = InventoryService()
        c1 = _make_product(db_session, "Z08-EXT-1", "Good")
        bundle = svc.create_product(
            {
                "barcode": "Z08-EXT-B",
                "name_en": "Ext Bundle",
                "price": Decimal("150.00"),
                "components": [{"child_product_id": c1.id, "qty": Decimal("1.000")}],
            }
        )
        db_session.commit()

        before_count = db_session.query(AuditLog).count()
        with pytest.raises(ValueError, match=r"quantity|greater than zero|positive"):
            svc.update_product(
                bundle.id,
                {
                    "price": Decimal("999.00"),
                    "components": [{"child_product_id": c1.id, "qty": Decimal("0")}],
                },
                session=db_session,
            )
        assert not any(isinstance(obj, AuditLog) for obj in db_session.new)
        assert db_session.query(AuditLog).count() == before_count


class TestD19ServiceConversionSettlement:
    def test_d19_blocks_converting_stocked_product_to_service(self, db_session):
        svc = InventoryService()
        p = _make_product(db_session, "D19-STK", "Stocked Item", stock="5.000", is_service=False)
        db_session.commit()
        pid = p.id

        with pytest.raises(ValueError, match=r"stock|settle|zero"):
            svc.update_product(pid, {"is_service": True})

        db_session.expire_all()
        assert db_session.get(Product, pid).is_service is False

    def test_d19_allows_converting_zero_stock_product_to_service(self, db_session):
        svc = InventoryService()
        p = _make_product(db_session, "D19-ZERO", "Settled Item", stock="0.000", is_service=False)

        updated = svc.update_product(p.id, {"is_service": True})
        assert updated.is_service is True

    def test_d19_blocks_converting_product_with_nonzero_batch_balance(self, db_session):
        svc = InventoryService()
        p = _make_product(db_session, "D19-BAT", "Batched Item", stock="0.000", tracks_batches=True, is_service=False)
        db_session.add(ProductBatch(product_id=p.id, batch_no="B1", qty_on_hand=Decimal("3.000"), is_active=True))
        db_session.commit()

        with pytest.raises(ValueError, match=r"stock|batch|settle|zero"):
            svc.update_product(p.id, {"is_service": True})

    def test_d19_blocks_legacy_nonzero_batch_when_tracks_batches_false(self, db_session):
        from cbpos.core.models import AuditLog

        svc = InventoryService()
        p = _make_product(
            db_session, "D19-LEG", "Legacy Batch Item", stock="0.000", tracks_batches=False, is_service=False
        )
        db_session.add(ProductBatch(product_id=p.id, batch_no="LEG-1", qty_on_hand=Decimal("2.000"), is_active=True))
        db_session.commit()

        before_count = db_session.query(AuditLog).count()
        with pytest.raises(ValueError, match=r"batch|zero"):
            svc.update_product(p.id, {"is_service": True, "price": Decimal("250.00")}, session=db_session)
        assert not any(isinstance(obj, AuditLog) for obj in db_session.new)
        assert db_session.query(AuditLog).count() == before_count

    def test_d19_flags_existing_service_balances_for_reconciliation(self, db_session):
        svc = InventoryService()
        bad_svc = _make_product(db_session, "D19-BAD", "Legacy Service", stock="4.000", is_service=True)
        good_svc = _make_product(db_session, "D19-OK", "Clean Service", stock="0.000", is_service=True)
        db_session.commit()

        flagged = svc.get_services_with_nonzero_stock()
        flagged_ids = {p.id for p in flagged}
        assert bad_svc.id in flagged_ids
        assert good_svc.id not in flagged_ids


class TestOPT28ListAdjustmentsSQLPushdown:
    def test_opt28_pushes_predicates_and_limit_in_sql_with_escape_and_unicode(self, db_session):
        user = _admin_user(db_session, "opt28_user")
        p_uni = _make_product(
            db_session,
            "OPT28-UNI",
            name="Red Rice",
            name_si="රතු සහල්",
            name_ta="சிவப்பு அரிசி",
            stock="20",
        )
        p_wild = _make_product(db_session, "OPT28-WILD", name="Item 100% Pure", stock="20")
        p_other = _make_product(db_session, "OPT28-OTH", name="Item 1000 Pure", stock="20")
        now = datetime.now()
        logs = [
            InventoryLog(
                product_id=p_uni.id,
                qty_change=Decimal("-1"),
                new_qty=Decimal("19"),
                reason="DAMAGED: cracked jar",
                user_id=user.id,
                timestamp=now,
            ),
            InventoryLog(
                product_id=p_wild.id,
                qty_change=Decimal("-1"),
                new_qty=Decimal("19"),
                reason="DAMAGED: 100% spill_test",
                user_id=user.id,
                timestamp=now,
            ),
            InventoryLog(
                product_id=p_other.id,
                qty_change=Decimal("-1"),
                new_qty=Decimal("19"),
                reason="DAMAGED: 1000 spillXtest",
                user_id=user.id,
                timestamp=now,
            ),
            InventoryLog(
                product_id=p_other.id,
                qty_change=Decimal("-1"),
                new_qty=Decimal("18"),
                reason="EXPIRED",
                user_id=user.id,
                timestamp=now + timedelta(seconds=1),
            ),
        ]
        db_session.add_all(logs)
        db_session.commit()

        svc = InventoryService()
        sqls = []
        bind = db_session.get_bind()

        def rec(conn, cursor, statement, params, ctx, em):
            if "FROM inventory_logs" in statement:
                sqls.append(statement)

        event.listen(bind, "before_cursor_execute", rec)
        try:
            # Escaped literal % and _ must NOT act as wildcards
            wild_rows = svc.list_adjustments(search="100% spill_test", reason="DAMAGED", limit=10)
            # Sinhala Unicode match
            si_rows = svc.list_adjustments(search="සහල්", reason="DAMAGED", limit=10)
            # Tamil Unicode match
            ta_rows = svc.list_adjustments(search="சிவப்பு", limit=10)
            # Stable tie-breaker order (id DESC for same timestamp)
            damaged_rows = svc.list_adjustments(reason="DAMAGED", limit=10)
        finally:
            event.remove(bind, "before_cursor_execute", rec)

        assert [r.id for r in wild_rows] == [logs[1].id]
        assert [r.id for r in si_rows] == [logs[0].id]
        assert [r.id for r in ta_rows] == [logs[0].id]
        assert [r.id for r in damaged_rows] == [logs[2].id, logs[1].id, logs[0].id]
        assert sqls
        for stmt in sqls:
            upper = stmt.upper()
            assert "LIMIT" in upper
            assert "ESCAPE" in upper


class TestOPT36CompositeItemsBulkFetch:
    @pytest.mark.parametrize("count", [1, 12])
    def test_opt36_constant_query_count_and_missing_child_fallback(self, db_session, count):
        svc = InventoryService()
        children = [_make_product(db_session, f"OPT36-{count}-{i}", f"Child {i}") for i in range(count)]
        bundle = _make_product(db_session, f"OPT36-B-{count}", f"Bundle {count}", is_composite=True)
        for i, ch in enumerate(children, start=1):
            db_session.add(CompositeItem(parent_product_id=bundle.id, child_product_id=ch.id, qty=Decimal(str(i))))
        db_session.commit()
        bundle_id = bundle.id

        queries = []
        bind = db_session.get_bind()

        def rec(conn, cursor, statement, params, ctx, em):
            if statement.lstrip().upper().startswith("SELECT"):
                queries.append(statement)

        event.listen(bind, "before_cursor_execute", rec)
        try:
            items = svc.get_composite_items(bundle_id)
        finally:
            event.remove(bind, "before_cursor_execute", rec)

        assert len(queries) == 1
        assert len(items) == count
        assert items[0]["child_name"] == "Child 0"
        assert items[0]["qty"] == Decimal("1.000")

    def test_opt36_missing_child_returns_unknown(self, tmp_path):
        import sqlite3

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from cbpos.core.models import Base

        db_path = tmp_path / "orphan.db"
        engine = create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(engine)
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

        with SessionLocal() as s:
            bundle = Product(
                barcode="OPT36-ORPHAN", name_en="Orphan Bundle", price=Decimal("100.00"), is_composite=True
            )
            s.add(bundle)
            s.commit()
            bundle_id = bundle.id

        # Insert a legacy orphaned row outside FK enforcement
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute(
                "INSERT INTO composite_items (parent_product_id, child_product_id, qty) VALUES (?, ?, ?)",
                (bundle_id, 999999, 2),
            )
            conn.commit()
        finally:
            conn.close()

        svc = InventoryService()
        old_engine, old_factory = svc.db.engine, svc.db.SessionLocal
        svc.db.engine, svc.db.SessionLocal = engine, SessionLocal
        try:
            items = svc.get_composite_items(bundle_id)
        finally:
            svc.db.engine, svc.db.SessionLocal = old_engine, old_factory
            engine.dispose()

        assert items == [{"child_product_id": 999999, "child_name": "Unknown", "qty": Decimal("2.000")}]


class TestOPT50SkipUnchangedRecipeWrites:
    def test_opt50_rename_skips_recipe_writes_and_qty_edit_persists(self, db_session):
        svc = InventoryService()
        c1 = _make_product(db_session, "OPT50-C1", "Comp 1")
        c2 = _make_product(db_session, "OPT50-C2", "Comp 2")
        bundle = svc.create_product(
            {
                "barcode": "OPT50-B",
                "name_en": "Original Bundle",
                "price": Decimal("200.00"),
                "components": [
                    {"child_product_id": c1.id, "qty": Decimal("1.000")},
                    {"child_product_id": c2.id, "qty": Decimal("2.000")},
                ],
            }
        )

        writes = []
        bind = db_session.get_bind()

        def rec(conn, cursor, statement, params, ctx, em):
            if "composite_items" in statement and statement.lstrip().upper().startswith(("DELETE", "INSERT", "UPDATE")):
                writes.append(statement)

        event.listen(bind, "before_cursor_execute", rec)
        try:
            # Same normalized pairs (reversed order, "2" vs Decimal("2.000")) on a rename -> 0 recipe writes
            svc.update_product(
                bundle.id,
                {
                    "name_en": "Renamed Bundle",
                    "components": [
                        {"child_product_id": c2.id, "qty": "2"},
                        {"child_product_id": c1.id, "qty": Decimal("1.0")},
                    ],
                },
            )
        finally:
            event.remove(bind, "before_cursor_execute", rec)

        assert writes == []
        db_session.expire_all()
        assert db_session.get(Product, bundle.id).name_en == "Renamed Bundle"

        # Actual quantity change MUST persist
        svc.update_product(
            bundle.id,
            {
                "components": [
                    {"child_product_id": c1.id, "qty": Decimal("3.000")},
                    {"child_product_id": c2.id, "qty": Decimal("2.000")},
                ],
            },
        )
        items = {i["child_product_id"]: i["qty"] for i in svc.get_composite_items(bundle.id)}
        assert items == {c1.id: Decimal("3.000"), c2.id: Decimal("2.000")}
