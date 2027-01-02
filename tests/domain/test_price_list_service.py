"""
Unit tests for PriceListService's update/delete-override gaps (#303, #304).

PriceListService previously had no update_price_list() at all, so a price
list's name and validity dates could only ever be set once, at creation --
fixing a typo'd date or renaming "Happy Hour" to "Weekend Special" meant
deleting and recreating the whole list, losing every product override on
it. Separately, set_item_price() only ever upserted a PriceListItem row;
there was no way to remove a per-product override and fall back to the
product's base price once one had been set.
"""

from datetime import datetime
from decimal import Decimal

import pytest

from cbpos.core.models import Product
from cbpos.core.services.price_list_service import PriceListService

_counter = 0


def _next_suffix() -> str:
    global _counter
    _counter += 1
    return str(_counter)


@pytest.fixture
def service():
    return PriceListService()


@pytest.fixture
def test_list(db_session, service):
    return service.create_price_list(f"TestList_{_next_suffix()}")


@pytest.fixture
def test_product(db_session):
    p = Product(
        barcode=f"PL-{_next_suffix()}",
        name_en=f"Product_{_next_suffix()}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
    )
    db_session.add(p)
    db_session.flush()
    return p


class TestUpdatePriceList:
    def test_renames_a_price_list(self, db_session, service, test_list):
        new_name = f"{test_list.name}_Renamed"
        updated = service.update_price_list(test_list.id, name=new_name)

        assert updated.name == new_name

    def test_updates_the_date_range(self, db_session, service, test_list):
        start = datetime(2026, 1, 1)
        end = datetime(2026, 12, 31)

        updated = service.update_price_list(test_list.id, start_date=start, end_date=end)

        assert updated.start_date == start
        assert updated.end_date == end

    def test_can_clear_dates_back_to_none(self, db_session, service, test_list):
        service.update_price_list(test_list.id, start_date=datetime(2026, 1, 1), end_date=datetime(2026, 12, 31))

        updated = service.update_price_list(test_list.id, start_date=None, end_date=None)

        assert updated.start_date is None
        assert updated.end_date is None

    def test_omitting_a_field_leaves_it_unchanged(self, db_session, service, test_list):
        start = datetime(2026, 1, 1)
        service.update_price_list(test_list.id, start_date=start)

        updated = service.update_price_list(test_list.id, name=f"{test_list.name}_X")

        assert updated.start_date == start

    def test_list_not_found_raises(self, db_session, service):
        with pytest.raises(ValueError, match="not found"):
            service.update_price_list(999999, name="Whatever")

    def test_rejects_renaming_to_a_name_used_by_another_list(self, db_session, service, test_list):
        other = service.create_price_list(f"Other_{_next_suffix()}")

        with pytest.raises(ValueError, match="already exists"):
            service.update_price_list(test_list.id, name=other.name)

    def test_renaming_to_its_own_current_name_is_not_a_duplicate(self, db_session, service, test_list):
        updated = service.update_price_list(test_list.id, name=test_list.name)
        assert updated.name == test_list.name


class TestDeleteItemPrice:
    def test_removes_an_existing_override(self, db_session, service, test_list, test_product):
        service.set_item_price(test_list.id, test_product.id, Decimal("75.00"))

        service.delete_item_price(test_list.id, test_product.id)

        assert service.get_items(test_list.id) == []

    def test_no_override_exists_raises(self, db_session, service, test_list, test_product):
        with pytest.raises(ValueError, match="No price override"):
            service.delete_item_price(test_list.id, test_product.id)

    def test_removing_one_override_does_not_touch_another_products(self, db_session, service, test_list, test_product):
        other_product = Product(
            barcode=f"PL-{_next_suffix()}",
            name_en=f"Product_{_next_suffix()}",
            price=Decimal("200.00"),
            cost=Decimal("100.00"),
        )
        db_session.add(other_product)
        db_session.flush()

        service.set_item_price(test_list.id, test_product.id, Decimal("75.00"))
        service.set_item_price(test_list.id, other_product.id, Decimal("150.00"))

        service.delete_item_price(test_list.id, test_product.id)

        remaining = service.get_items(test_list.id)
        assert len(remaining) == 1
        assert remaining[0].product_id == other_product.id


def test_override_counts_include_empty_lists(service, test_list, test_product):
    other = service.create_price_list(f"Empty_{_next_suffix()}")
    service.set_item_price(test_list.id, test_product.id, Decimal("19.99"))
    counts = service.get_override_counts()
    assert counts[test_list.id] == 1
    assert counts[other.id] == 0


def test_price_list_dates_use_exclusive_upper_bound(service, test_list):
    """A01: [start_date, end_date) — start is inclusive, end is exclusive."""
    from datetime import timedelta

    now = datetime(2026, 1, 1)
    test_list.start_date = now
    test_list.end_date = now + timedelta(days=1)
    assert service.get_status(test_list, now) == "active"

    test_list.start_date = test_list.end_date = now
    assert service.get_status(test_list, now) == "expired"


class TestBulkAdjustIntegrity:
    def test_v03_incomplete_scope_rejected_only_all_matches_catalog(self, db_session, service, test_list, test_product):
        from cbpos.core.services.price_list_service import BulkAdjustmentRule

        product_id = test_product.id
        db_session.commit()

        with pytest.raises(ValueError, match="Selected scope"):
            service.calculate_preview(
                test_list.id,
                BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="SELECTED", product_ids=[]),
            )
        with pytest.raises(ValueError, match="Selected scope"):
            service.calculate_preview(
                test_list.id,
                BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="SELECTED", product_ids=None),
            )
        with pytest.raises(ValueError, match="Category scope"):
            service.calculate_preview(
                test_list.id,
                BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="CATEGORY", category_id=None),
            )
        with pytest.raises(ValueError, match="Invalid bulk adjustment scope"):
            service.calculate_preview(
                test_list.id,
                BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="UNKNOWN"),
            )

        all_preview = service.calculate_preview(
            test_list.id,
            BulkAdjustmentRule(rule_type="PERCENTAGE_OFF", value=Decimal("10"), scope="ALL"),
        )
        assert any(it.product_id == product_id for it in all_preview)

    def test_v04_apply_bulk_adjust_rejects_stale_price_or_cost(self, db_session, service, test_list, test_product):
        from cbpos.core.constants.audit import PRICE_LIST_BULK_ADJUST
        from cbpos.core.models import AuditLog
        from cbpos.core.services.price_list_service import BulkAdjustmentRule, StalePreviewError

        other = Product(
            barcode=f"PL-{_next_suffix()}",
            name_en=f"Other_{_next_suffix()}",
            price=Decimal("200.00"),
            cost=Decimal("100.00"),
        )
        db_session.add(other)
        db_session.commit()

        rule = BulkAdjustmentRule(
            rule_type="PERCENTAGE_OFF",
            value=Decimal("10"),
            scope="SELECTED",
            product_ids=[test_product.id, other.id],
        )

        # Concurrent price change on one product must abort the whole batch before any write
        preview = service.calculate_preview(test_list.id, rule)
        test_product.price = Decimal("120.00")
        db_session.commit()

        with pytest.raises(StalePreviewError, match="changed since preview"):
            service.apply_bulk_adjust(test_list.id, preview, rule_summary="10% off")

        assert service.get_items(test_list.id) == []
        assert db_session.query(AuditLog).filter_by(action=PRICE_LIST_BULK_ADJUST).count() == 0

        # Concurrent cost change after fresh preview must also abort before any write
        fresh_preview = service.calculate_preview(test_list.id, rule)
        other.cost = Decimal("150.00")
        db_session.commit()

        with pytest.raises(StalePreviewError, match="changed since preview"):
            service.apply_bulk_adjust(test_list.id, fresh_preview, rule_summary="10% off")

        assert service.get_items(test_list.id) == []
        assert db_session.query(AuditLog).filter_by(action=PRICE_LIST_BULK_ADJUST).count() == 0

        # Refreshing preview again allows apply to succeed
        final_preview = service.calculate_preview(test_list.id, rule)
        applied = service.apply_bulk_adjust(test_list.id, final_preview, rule_summary="10% off")
        assert applied == 2
        assert len(service.get_items(test_list.id)) == 2

        # Concurrent override change (old_list_price mismatch) must also abort before any write
        override_preview = service.calculate_preview(test_list.id, rule)
        service.set_item_price(test_list.id, test_product.id, Decimal("77.77"))

        with pytest.raises(StalePreviewError, match="changed since preview"):
            service.apply_bulk_adjust(test_list.id, override_preview, rule_summary="10% off")

        items_after = {it.product_id: it.price for it in service.get_items(test_list.id)}
        assert items_after[test_product.id] == Decimal("77.77")
