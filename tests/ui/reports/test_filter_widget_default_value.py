"""Regression test for X20: FilterWidget selects combo defaults by value (#1130)."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from cbpos.core.constants.status import DocumentStatus
from cbpos.core.models import Product, Role, Sale, SaleItem, User, Warranty, WarrantyPolicy
from cbpos.core.reports.definitions.warranty_reports import ExpiringWarrantiesReport
from cbpos.ui.views.reports.filter_widget import FilterWidget

pytestmark = pytest.mark.usefixtures("qapp")


def test_issue_1130_x20_expiring_warranty_default_selects_30_days(db_session, qtbot):
    """X20: Expiring Warranties declares default=30; FilterWidget must select 30 (not first option 7)."""
    suffix = uuid.uuid4().hex[:6]
    role = Role(name=f"X20Role_{suffix}")
    user = User(username=f"x20_user_{suffix}", pin_hash="hash", role=role)
    policy = WarrantyPolicy(
        name=f"X20Policy_{suffix}",
        warranty_type="SHOP",
        duration=1,
        duration_unit="MONTHS",
        remedy="REPAIR_OR_REPLACE",
    )
    prod = Product(
        name_en=f"X20Prod_{suffix}",
        barcode=f"X20P{suffix}",
        price=Decimal("500.00"),
        cost=Decimal("300.00"),
    )
    db_session.add_all([role, user, policy, prod])
    db_session.flush()

    sale = Sale(
        document_number=f"X20-S-{suffix}",
        total_amount=Decimal("500.00"),
        user_id=user.id,
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(sale)
    db_session.flush()
    item = SaleItem(
        sale_id=sale.id,
        product_id=prod.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("500.00"),
        original_price=Decimal("500.00"),
        subtotal=Decimal("500.00"),
    )
    db_session.add(item)
    db_session.flush()

    in_14_days = date.today() + timedelta(days=14)
    w = Warranty(
        code=f"X20-W14-{suffix}",
        sale_id=sale.id,
        sale_item_id=item.id,
        product_id=prod.id,
        policy_id=policy.id,
        unit_index=1,
        warranty_type="SHOP",
        duration=1,
        duration_unit="MONTHS",
        remedy="REPAIR_OR_REPLACE",
        start_date=date.today() - timedelta(days=16),
        end_date=in_14_days,
        status="ACTIVE",
    )
    db_session.add(w)
    db_session.commit()

    rep = ExpiringWarrantiesReport()
    widget = FilterWidget()
    qtbot.addWidget(widget)
    widget.build_filters(rep.get_filter_definitions())

    initial_filters = widget.get_filter_values()
    assert initial_filters["days_ahead"] == 30

    df_initial = rep.generate(initial_filters)
    assert w.code in set(df_initial["Warranty Code"].tolist())

    combo = widget.inputs["days_ahead"]["widget"]
    combo.setCurrentIndex(combo.findData(7))
    df_7 = rep.generate(widget.get_filter_values())
    assert w.code not in set(df_7["Warranty Code"].tolist())
