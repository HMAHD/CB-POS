"""Valuation cards and category totals must reconcile on the same snapshot."""

from decimal import Decimal

from sqlalchemy import event

from cbpos.core.models import Category, Product
from cbpos.core.services.report_service import ReportService
from cbpos.i18n import _t


def test_valuation_includes_loose_stock_and_excludes_inactive_products(db_session):
    db_session.add_all(
        [
            Product(name_en="Loose", barcode="LOOSE", price=100, stock_qty=5, cost=40),
            Product(
                name_en="Rice",
                barcode="RICE",
                category=Category(name="Grain"),
                price=50,
                stock_qty=Decimal("1.250"),
                cost=60,
            ),
            Product(name_en="Inactive", barcode="OLD", price=70, cost=40, stock_qty=5, is_active=False),
        ]
    )
    db_session.commit()
    result = ReportService().get_stock_valuation()
    rows = result["category_breakdown"]
    assert [row["category"] for row in rows] == [_t("reports.uncategorized"), "Grain"]
    assert [row["product_count"] for row in rows] == [1, 1]
    assert sum(row["cost_value"] for row in rows) == result["total_cost_value"] == Decimal(275)
    assert sum(row["retail_value"] for row in rows) == result["total_retail_value"] == Decimal("562.50")
    assert sum(row["profit"] for row in rows) == result["potential_profit"] == Decimal("287.50")


def test_empty_valuation_uses_one_aggregate(db_session):
    reads = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            reads.append(statement)

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        result = ReportService().get_stock_valuation()
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    assert result["category_breakdown"] == []
    for key in ("total_cost_value", "total_retail_value", "potential_profit"):
        assert result[key] == Decimal(0)
        assert isinstance(result[key], Decimal)
    assert len(reads) == 1
