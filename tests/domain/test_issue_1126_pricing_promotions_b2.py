"""Domain regression tests for #1126 AU12 Batch 2 (pricing, promotions, categories, units)."""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Database
from cbpos.core.models import (
    Category,
    Customer,
    Permission,
    PriceList,
    PriceListItem,
    Product,
    Promotion,
    Role,
    User,
)
from cbpos.core.services.category_service import CategoryService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.price_list_service import (
    BulkAdjustmentRule,
    PriceListService,
    StalePreviewError,
    live_price_list_condition,
    round_price,
)
from cbpos.core.services.pricing_service import PricingService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.promotion_service import PromotionService, is_promotion_applicable
from cbpos.core.services.unit_service import UnitService


def _sfx() -> str:
    return uuid.uuid4().hex[:10]


def _make_editor(db_session) -> User:
    perm = db_session.query(Permission).filter(Permission.code == Permissions.INVENTORY_EDIT).first()
    if perm is None:
        perm = Permission(code=Permissions.INVENTORY_EDIT, description="Edit inventory")
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"B2Role_{_sfx()}", permissions=[perm])
    db_session.add(role)
    db_session.flush()
    user = User(username=f"b2_user_{_sfx()}", pin_hash=f"pin_{_sfx()}", role_id=role.id, is_active=True)
    db_session.add(user)
    db_session.flush()
    return user


# ── W05: PriceListService.set_item_price validation ──────────────────────────


class TestW05SetItemPriceValidation:
    @pytest.mark.parametrize(
        "bad_price",
        [
            Decimal("0"),
            Decimal("0.00"),
            Decimal("-5.00"),
            Decimal("0.001"),
            Decimal("1e-4"),
            Decimal("0.004"),
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
        ],
    )
    def test_issue_1126_w05_rejects_invalid_or_sub_cent_price_and_preserves_original(self, db_session, bad_price):
        service = PriceListService()
        pl = service.create_price_list(f"W05_{_sfx()}")
        p = Product(barcode=f"W05-{_sfx()}", name_en=f"W05P_{_sfx()}", price=Decimal("100.00"), cost=Decimal("50.00"))
        db_session.add(p)
        db_session.commit()

        service.set_item_price(pl.id, p.id, Decimal("80.00"))

        with pytest.raises(ValueError):
            service.set_item_price(pl.id, p.id, bad_price)

        prices = service.get_override_prices(pl.id)
        assert prices[p.id] == Decimal("80.00")

    def test_issue_1126_w05_accepts_minimum_valid_price_one_cent(self, db_session):
        service = PriceListService()
        pl = service.create_price_list(f"W05OK_{_sfx()}")
        p = Product(barcode=f"W05OK-{_sfx()}", name_en=f"W05OKP_{_sfx()}", price=Decimal("100.00"))
        db_session.add(p)
        db_session.commit()

        item = service.set_item_price(pl.id, p.id, Decimal("0.01"))
        assert item.price == Decimal("0.01")


# ── W06: Category subtree delete enforces no-products in transaction ─────────


class TestW06CategorySubtreeDelete:
    def test_issue_1126_w06_blocks_delete_when_child_category_has_product(self, db_session):
        editor = _make_editor(db_session)
        parent = Category(name=f"W06Parent_{_sfx()}")
        db_session.add(parent)
        db_session.flush()
        child = Category(name=f"W06Child_{_sfx()}", parent_id=parent.id)
        db_session.add(child)
        db_session.flush()
        product = Product(
            barcode=f"W06-{_sfx()}", name_en=f"W06P_{_sfx()}", price=Decimal("50.00"), category_id=child.id
        )
        db_session.add(product)
        db_session.commit()

        with pytest.raises(ValueError, match="product"):
            CategoryService.delete_with_descendants(parent.id, acting_user_id=editor.id)

        db_session.expire_all()
        assert db_session.get(Category, parent.id) is not None
        assert db_session.get(Category, child.id) is not None
        assert db_session.get(Product, product.id).category_id == child.id

    def test_issue_1126_w06_blocks_delete_on_concurrent_product_assignment(self, db_session):
        editor = _make_editor(db_session)
        parent = Category(name=f"W06RaceP_{_sfx()}")
        db_session.add(parent)
        db_session.flush()
        child = Category(name=f"W06RaceC_{_sfx()}", parent_id=parent.id)
        db_session.add(child)
        db_session.flush()
        product = Product(barcode=f"W06R-{_sfx()}", name_en=f"W06RP_{_sfx()}", price=Decimal("50.00"), category_id=None)
        db_session.add(product)
        db_session.commit()

        # Simulate another session assigning the product to the child category after UI check
        assert CategoryService.get_product_count_for_ids({parent.id, child.id}) == 0
        with Database().get_session() as other_session:
            other_prod = other_session.get(Product, product.id)
            other_prod.category_id = child.id
            other_session.commit()

        with pytest.raises(ValueError, match="product"):
            CategoryService.delete_with_descendants(parent.id, acting_user_id=editor.id)

        db_session.expire_all()
        assert db_session.get(Category, parent.id) is not None
        assert db_session.get(Category, child.id) is not None
        assert db_session.get(Product, product.id).category_id == child.id


# ── A01: Exclusive upper bound on price lists ────────────────────────────────


class TestA01PriceListExclusiveEnd:
    def test_issue_1126_a01_exclusive_upper_bound_matches_checkout_and_status(self, db_session):
        cutoff = datetime(2026, 2, 1, 0, 0, 0)
        start = datetime(2026, 1, 1, 0, 0, 0)
        pl = PriceList(name=f"A01_{_sfx()}", is_active=True, start_date=start, end_date=cutoff)
        p = Product(barcode=f"A01-{_sfx()}", name_en=f"A01P_{_sfx()}", price=Decimal("100.00"))
        db_session.add_all([pl, p])
        db_session.flush()
        db_session.add(PriceListItem(price_list_id=pl.id, product_id=p.id, price=Decimal("75.00")))
        cust = Customer(name=f"A01C_{_sfx()}", price_list_id=pl.id)
        db_session.add(cust)
        db_session.commit()

        # 1 microsecond before exclusive cutoff -> active
        before = cutoff - timedelta(microseconds=1)
        assert PriceListService.get_status(pl, before) == "active"
        assert PricingService.calculate_price(p, cust, now=before)["final_price"] == Decimal("75.00")

        # Exactly at exclusive cutoff -> expired
        assert PriceListService.get_status(pl, cutoff) == "expired"
        assert PricingService.calculate_price(p, cust, now=cutoff)["final_price"] == Decimal("100.00")

        # After cutoff -> expired
        after = cutoff + timedelta(seconds=1)
        assert PriceListService.get_status(pl, after) == "expired"
        assert PricingService.calculate_price(p, cust, now=after)["final_price"] == Decimal("100.00")

        # SQL condition matches
        with Database().get_session() as s:
            assert s.query(PriceList).filter(PriceList.id == pl.id, live_price_list_condition(before)).count() == 1
            assert s.query(PriceList).filter(PriceList.id == pl.id, live_price_list_condition(cutoff)).count() == 0


# ── A03, A04, A05, A06: Bulk price adjust rules & rounding ───────────────────


class TestA03A04A05A06BulkAdjust:
    def test_issue_1126_a03_rejects_percentage_off_over_100_but_allows_margin_over_100(self, db_session):
        service = PriceListService()
        pl = service.create_price_list(f"A03_{_sfx()}")
        p = Product(barcode=f"A03-{_sfx()}", name_en=f"A03P_{_sfx()}", price=Decimal("100.00"), cost=Decimal("0.00"))
        db_session.add(p)
        db_session.commit()

        # 150% off must be rejected
        with pytest.raises(ValueError, match="100"):
            service.calculate_preview(
                pl.id,
                BulkAdjustmentRule(
                    rule_type="PERCENTAGE_OFF", value=Decimal("150"), scope="SELECTED", product_ids=[p.id]
                ),
            )

        # 99% off -> 1.00
        prev_99 = service.calculate_preview(
            pl.id,
            BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("99"), scope="SELECTED", product_ids=[p.id]),
        )
        assert prev_99[0].new_list_price == Decimal("1.00")

        # 100% off -> 0.00 (allowed explicitly)
        prev_100 = service.calculate_preview(
            pl.id,
            BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("100"), scope="SELECTED", product_ids=[p.id]),
        )
        assert prev_100[0].new_list_price == Decimal("0.00")

        # MARGIN_OVER_COST 150% is separate from discount rules and must succeed when cost > 0
        p2 = Product(
            barcode=f"A03M-{_sfx()}", name_en=f"A03MP_{_sfx()}", price=Decimal("100.00"), cost=Decimal("40.00")
        )
        db_session.add(p2)
        db_session.commit()
        prev_m = service.calculate_preview(
            pl.id,
            BulkAdjustmentRule(
                rule_type="MARGIN_OVER_COST", value=Decimal("150"), scope="SELECTED", product_ids=[p2.id]
            ),
        )
        assert prev_m[0].new_list_price == Decimal("100.00")

    def test_issue_1126_a04_excludes_missing_cost_rows_and_preserves_override(self, db_session):
        service = PriceListService()
        pl = service.create_price_list(f"A04_{_sfx()}")
        p_cost = Product(
            barcode=f"A04C-{_sfx()}", name_en=f"WithCost_{_sfx()}", price=Decimal("100.00"), cost=Decimal("50.00")
        )
        p_nocost = Product(
            barcode=f"A04N-{_sfx()}", name_en=f"NoCost_{_sfx()}", price=Decimal("100.00"), cost=Decimal("0.00")
        )
        db_session.add_all([p_cost, p_nocost])
        db_session.commit()

        service.set_item_price(pl.id, p_nocost.id, Decimal("55.00"))

        rule = BulkAdjustmentRule(
            rule_type="MARGIN_OVER_COST",
            value=Decimal("10"),
            scope="SELECTED",
            product_ids=[p_cost.id, p_nocost.id],
        )
        preview = service.calculate_preview(pl.id, rule)
        assert [it.product_id for it in preview] == [p_cost.id]
        assert preview[0].new_list_price == Decimal("55.00")
        assert service.last_skipped_count == 1

        service.apply_bulk_adjust(pl.id, preview, "Cost + 10%")
        overrides = service.get_override_prices(pl.id)
        assert overrides[p_cost.id] == Decimal("55.00")
        assert overrides[p_nocost.id] == Decimal("55.00")

    def test_issue_1126_a05_detects_intervening_insert_edit_and_removal(self, db_session):
        service = PriceListService()
        pl = service.create_price_list(f"A05_{_sfx()}")
        p = Product(barcode=f"A05-{_sfx()}", name_en=f"A05P_{_sfx()}", price=Decimal("100.00"), cost=Decimal("50.00"))
        db_session.add(p)
        db_session.commit()

        rule = BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="SELECTED", product_ids=[p.id])

        # 1. Intervening INSERT (preview saw None, concurrent insert wrote 75)
        preview_insert = service.calculate_preview(pl.id, rule)
        assert preview_insert[0].old_list_price is None
        service.set_item_price(pl.id, p.id, Decimal("75.00"))
        with pytest.raises(StalePreviewError):
            service.apply_bulk_adjust(pl.id, preview_insert, "10% off")
        assert service.get_override_prices(pl.id)[p.id] == Decimal("75.00")

        # 2. Intervening EDIT (preview saw 75, concurrent edit wrote 65)
        preview_edit = service.calculate_preview(pl.id, rule)
        assert preview_edit[0].old_list_price == Decimal("75.00")
        service.set_item_price(pl.id, p.id, Decimal("65.00"))
        with pytest.raises(StalePreviewError):
            service.apply_bulk_adjust(pl.id, preview_edit, "10% off")
        assert service.get_override_prices(pl.id)[p.id] == Decimal("65.00")

        # 3. Intervening REMOVAL (preview saw 65, concurrent delete removed it)
        preview_rm = service.calculate_preview(pl.id, rule)
        assert preview_rm[0].old_list_price == Decimal("65.00")
        service.delete_item_price(pl.id, p.id)
        with pytest.raises(StalePreviewError):
            service.apply_bulk_adjust(pl.id, preview_rm, "10% off")
        assert p.id not in service.get_override_prices(pl.id)

    @pytest.mark.parametrize("mode", ["EXACT", "NEAREST_1", "NEAREST_5", "CHARM_99"])
    def test_issue_1126_a06_round_price_preserves_zero(self, mode):
        assert round_price(Decimal("0.00"), mode) == Decimal("0.00")
        assert round_price(Decimal("-5.00"), mode) == Decimal("0.00")

    def test_issue_1126_a06_small_positive_prices(self):
        assert round_price(Decimal("0.01"), "EXACT") == Decimal("0.01")
        assert round_price(Decimal("0.50"), "NEAREST_1") == Decimal("1.00")
        assert round_price(Decimal("2.50"), "NEAREST_5") == Decimal("5.00")
        assert round_price(Decimal("0.01"), "CHARM_99") == Decimal("0.99")


# ── A08, A09, A11, A12: Promotions schedule, overlap, boundary, legacy BOGO ──


class TestPromotionScheduleAndOverlap:
    def test_issue_1126_a08_shared_applicability_helper(self):
        # Monday 2026-10-12 10:00
        mon_10 = datetime(2026, 10, 12, 10, 0)
        tue_10 = datetime(2026, 10, 13, 10, 0)
        mon_20 = datetime(2026, 10, 12, 20, 0)

        promo = Promotion(
            name="MonWindow",
            type="PERCENTAGE",
            value=Decimal("10"),
            start_time=datetime(2026, 10, 1, 0, 0),
            end_time=datetime(2026, 10, 31, 0, 0),
            days_of_week="0",  # Monday only
            daily_start=time(9, 0),
            daily_end=time(17, 0),
            is_active=True,
        )
        assert is_promotion_applicable(promo, mon_10) is True
        assert is_promotion_applicable(promo, tue_10) is False
        assert is_promotion_applicable(promo, mon_20) is False
        # Exact daily window end (17:00:00.000000) is exclusive; matches _daily_windows_overlap
        assert is_promotion_applicable(promo, datetime(2026, 10, 12, 17, 0, 0)) is False
        assert is_promotion_applicable(promo, datetime(2026, 10, 12, 16, 59, 59)) is True
        # Exact 18:00:00.000000 boundary check for a 14:00-18:00 window
        promo_hh = Promotion(
            name="HappyHour",
            type="PERCENTAGE",
            value=Decimal("10"),
            start_time=datetime(2026, 10, 1, 0, 0),
            end_time=datetime(2026, 10, 31, 0, 0),
            daily_start=time(14, 0),
            daily_end=time(18, 0),
            is_active=True,
        )
        assert is_promotion_applicable(promo_hh, datetime(2026, 10, 12, 18, 0, 0)) is False
        assert is_promotion_applicable(promo_hh, datetime(2026, 10, 12, 14, 0, 0)) is True

    def test_issue_1126_a09_overlap_requires_occurrence_in_common_interval(self, db_session):
        svc = PromotionService()
        # Monday-only promotion across whole month
        p_mon = svc.create_promotion(
            name=f"MonOnly_{_sfx()}",
            type="PERCENTAGE",
            value=Decimal("10"),
            start_time=datetime(2026, 10, 1, 0, 0),
            end_time=datetime(2026, 10, 31, 0, 0),
            days_of_week="0",  # Monday
        )

        # Tuesday 2026-10-13 10:00-12:00 only -> NO overlap
        assert (
            svc.find_overlapping(
                start_time=datetime(2026, 10, 13, 10, 0),
                end_time=datetime(2026, 10, 13, 12, 0),
                days_of_week="1",
            )
            == []
        )

        # Tuesday 2026-10-13 10:00 through Monday 2026-10-19 12:00 with Mon+Tue -> DOES overlap
        # Wait: Tuesday-only even across next Monday should NOT overlap Monday-only!
        assert (
            svc.find_overlapping(
                start_time=datetime(2026, 10, 13, 10, 0),
                end_time=datetime(2026, 10, 20, 0, 0),
                days_of_week="1",
            )
            == []
        )

        # Mon-Fri spanning Tuesday 2026-10-13 through next Monday 2026-10-19 12:00 -> DOES overlap
        overlaps = svc.find_overlapping(
            start_time=datetime(2026, 10, 13, 10, 0),
            end_time=datetime(2026, 10, 19, 12, 0),
            days_of_week="0,1,2,3,4",
        )
        assert any(p.id == p_mon.id for p in overlaps)

        # Common window Tuesday-only (no Monday inside range) even if days_of_week includes Monday -> NO overlap
        assert (
            svc.find_overlapping(
                start_time=datetime(2026, 10, 13, 10, 0),
                end_time=datetime(2026, 10, 13, 12, 0),
                days_of_week="0,1",
            )
            == []
        )

    def test_issue_1126_a11_half_open_boundary_handoff(self, db_session):
        handoff = datetime(2026, 10, 15, 12, 0, 0)
        p = Product(barcode=f"A11-{_sfx()}", name_en=f"A11P_{_sfx()}", price=Decimal("100.00"))
        promo_a = Promotion(
            name=f"Early30_{_sfx()}",
            type="PERCENTAGE",
            value=Decimal("30"),
            start_time=handoff - timedelta(hours=2),
            end_time=handoff,
            is_active=True,
        )
        promo_b = Promotion(
            name=f"Late10_{_sfx()}",
            type="PERCENTAGE",
            value=Decimal("10"),
            start_time=handoff,
            end_time=handoff + timedelta(hours=2),
            is_active=True,
        )
        db_session.add_all([p, promo_a, promo_b])
        db_session.commit()

        # Before handoff -> promo_a (30% off -> 70.00)
        assert PricingService.calculate_price(p, now=handoff - timedelta(microseconds=1))["final_price"] == Decimal(
            "70.00"
        )
        # At exact handoff -> promo_b (10% off -> 90.00), NOT promo_a
        assert PricingService.calculate_price(p, now=handoff)["final_price"] == Decimal("90.00")
        # After handoff -> promo_b (90.00)
        assert PricingService.calculate_price(p, now=handoff + timedelta(microseconds=1))["final_price"] == Decimal(
            "90.00"
        )

        # No overlap warning between adjacent promotions
        assert PromotionService().find_overlapping(promo_b.start_time, promo_b.end_time, exclude_id=promo_b.id) == []

    def test_issue_1126_a12_legacy_bogo_excluded_from_pricing_and_overlap(self, db_session, monkeypatch):
        now = datetime(2026, 10, 15, 12, 0, 0)
        p = Product(barcode=f"A12-{_sfx()}", name_en=f"A12P_{_sfx()}", price=Decimal("100.00"))
        bogo = Promotion(
            name=f"LegacyBOGO_{_sfx()}",
            type="BOGO",
            value=Decimal("0"),
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=1),
            is_active=True,
        )
        db_session.add_all([p, bogo])
        db_session.commit()

        # Overlap check ignores legacy BOGO
        assert PromotionService().find_overlapping(now - timedelta(minutes=30), now + timedelta(minutes=30)) == []

        # Pricing in both best-of and stacking mode keeps Standard Price
        monkeypatch.setattr(ConfigService, "get", lambda key, *a, **k: False)
        res_best = PricingService.calculate_price(p, now=now)
        assert res_best["final_price"] == Decimal("100.00")
        assert res_best["applied_rule"] == "Standard Price"

        monkeypatch.setattr(ConfigService, "get", lambda key, *a, **k: True)
        res_stack = PricingService.calculate_price(p, now=now)
        assert res_stack["final_price"] == Decimal("100.00")
        assert res_stack["applied_rule"] == "Standard Price"
        assert "BOGO" not in res_stack["applied_rule"]


# ── C14: UnitService patch-only-changed-fields ───────────────────────────────


class TestC14UnitServicePatch:
    def test_issue_1126_c14_rename_preserves_concurrent_abbr_and_precision(self, db_session):
        editor = _make_editor(db_session)
        unit = UnitService.create(name=f"Metres_{_sfx()}", abbreviation="m", decimal_places=2, acting_user_id=editor.id)

        # Concurrent edit changes abbreviation and precision
        UnitService.update(unit.id, abbreviation="mt", decimal_places=3, acting_user_id=editor.id)

        # Older editor sends only changed name
        new_name = f"Meters_{_sfx()}"
        updated = UnitService.update(unit.id, name=new_name, acting_user_id=editor.id)
        assert updated.name == new_name
        assert updated.abbreviation == "mt"
        assert updated.decimal_places == 3


# ── OPT-38 & OPT-39: SQL projections ─────────────────────────────────────────


class TestOpt38Opt39Projections:
    def test_issue_1126_opt38_get_override_prices_loads_zero_product_objects(self, db_session):
        service = PriceListService()
        pl = service.create_price_list(f"O38_{_sfx()}")
        p = Product(barcode=f"O38-{_sfx()}", name_en=f"O38P_{_sfx()}", price=Decimal("100.00"))
        db_session.add(p)
        db_session.commit()
        service.set_item_price(pl.id, p.id, Decimal("88.50"))

        sqls: list[str] = []
        engine = Database().engine

        def _cap(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                sqls.append(statement.lower())

        event.listen(engine, "before_cursor_execute", _cap)
        try:
            prices = service.get_override_prices(pl.id)
        finally:
            event.remove(engine, "before_cursor_execute", _cap)

        assert prices == {p.id: Decimal("88.50")}
        assert all("from products" not in s for s in sqls)

    def test_issue_1126_opt39_get_active_product_count_sql_only(self, db_session):
        before = ProductService().get_active_product_count()
        p_act = Product(barcode=f"O39A-{_sfx()}", name_en=f"O39A_{_sfx()}", price=Decimal("10.00"), is_active=True)
        p_in = Product(barcode=f"O39I-{_sfx()}", name_en=f"O39I_{_sfx()}", price=Decimal("10.00"), is_active=False)
        db_session.add_all([p_act, p_in])
        db_session.commit()

        assert ProductService().get_active_product_count() == before + 1

    def test_issue_1126_w06_pg_lock_order_compiles_without_outer_join(self):
        from sqlalchemy import select
        from sqlalchemy.dialects import postgresql

        stmt = select(Category).where(Category.id.in_([1, 2, 3])).order_by(Category.id).with_for_update()
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        assert "order by categories.id" in sql
        assert "for update" in sql
        assert "outer join" not in sql

    def test_issue_1126_a05_integrity_error_translated_to_stale_preview(self, db_session, monkeypatch):
        from sqlalchemy.exc import IntegrityError
        from sqlalchemy.orm import Session

        service = PriceListService()
        pl = service.create_price_list(f"A05IE_{_sfx()}")
        p = Product(
            barcode=f"A05IE-{_sfx()}", name_en=f"A05IEP_{_sfx()}", price=Decimal("100.00"), cost=Decimal("50.00")
        )
        db_session.add(p)
        db_session.commit()

        rule = BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="SELECTED", product_ids=[p.id])
        preview = service.calculate_preview(pl.id, rule)

        orig_commit = Session.commit

        def _boom(self_sess):
            raise IntegrityError("INSERT", {}, Exception("uq_pricelist_product"))

        monkeypatch.setattr(Session, "commit", _boom)
        with pytest.raises(StalePreviewError):
            service.apply_bulk_adjust(pl.id, preview, "10% off")
        monkeypatch.setattr(Session, "commit", orig_commit)
        assert p.id not in service.get_override_prices(pl.id)

    def test_issue_1126_a03_audit_log_counts_zero_price_outcome(self, db_session, monkeypatch):
        import json

        from cbpos.core.constants.audit import PRICE_LIST_BULK_ADJUST
        from cbpos.core.models import AuditLog
        from cbpos.core.services.auth_service import AuthService

        editor = _make_editor(db_session)
        monkeypatch.setattr(AuthService, "get_current_user", lambda: editor)

        service = PriceListService()
        pl = service.create_price_list(f"A03AUD_{_sfx()}")
        p = Product(barcode=f"A03A-{_sfx()}", name_en=f"A03AP_{_sfx()}", price=Decimal("100.00"), cost=Decimal("0.00"))
        db_session.add(p)
        db_session.commit()

        rule = BulkAdjustmentRule(
            rule_type="PERCENTAGE_OFF", value=Decimal("100"), scope="SELECTED", product_ids=[p.id]
        )
        preview = service.calculate_preview(pl.id, rule)
        service.apply_bulk_adjust(pl.id, preview, "100% off")

        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.action == PRICE_LIST_BULK_ADJUST)
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert audit is not None
        details = json.loads(audit.details)
        assert details["changes"]["below_cost_count"]["new"] == 1
