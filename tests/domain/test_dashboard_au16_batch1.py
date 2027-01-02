"""Regression and query-count tests for AU16 DashboardService (R24, R25, OPT-01, OPT-02, OPT-03)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import Customer, Product, Role, Sale, SaleItem, User
from cbpos.core.services.dashboard_service import DashboardService


def _count_selects(fn):
    engine = Database().engine
    selects: list[str] = []

    def _listener(_conn, _cursor, statement, _params, _ctx, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        return fn(), selects
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


@pytest.fixture
def dash_setup(db_session):
    suffix = uuid.uuid4().hex[:8]
    role = Role(name=f"DashAU16Role_{suffix}")
    db_session.add(role)
    db_session.flush()
    user = User(username=f"dash_au16_{suffix}", pin_hash="h", role=role, is_active=True)
    product = Product(
        name_en=f"DashProd_{suffix}",
        barcode=f"DP_{suffix}",
        price=Decimal("50.00"),
        cost=Decimal("20.00"),
        stock_qty=Decimal("100.000"),
        is_active=True,
    )
    c_buyer = Customer(name="Buyer", phone=f"071{suffix[:7]}")
    c_void = Customer(name="VoidOnly", phone=f"072{suffix[:7]}")
    c_refund = Customer(name="RefundOnly", phone=f"073{suffix[:7]}")
    db_session.add_all([user, product, c_buyer, c_void, c_refund])
    db_session.flush()
    return user, product, c_buyer, c_void, c_refund


class TestR24UniqueCustomersPredicate:
    """R24: Void-only and refund-only customers must not count as unique buying customers."""

    def test_r24_void_only_customer_not_counted(self, db_session, dash_setup):
        user, _product, _c_buyer, c_void, _c_refund = dash_setup
        d = date(2026, 8, 1)
        db_session.add(
            Sale(
                document_number="VOID-R24-1",
                date=datetime(2026, 8, 1, 10, 0, 0),
                total_amount=Decimal("150.00"),
                status=DocumentStatus.VOID,
                payment_method="Cash",
                user_id=user.id,
                customer_id=c_void.id,
            )
        )
        db_session.commit()

        stats = DashboardService.get_period_stats(d, d)
        assert stats["txn_count"] == 0
        assert stats["unique_customers"] == 0
        assert stats["total_sales"] == Decimal("0")

    def test_r24_refund_only_customer_excluded_from_unique_customers(self, db_session, dash_setup):
        user, product, c_buyer, c_void, c_refund = dash_setup
        prior_sale = Sale(
            document_number="SALE-R24-PRIOR",
            date=datetime(2026, 7, 30, 10, 0, 0),
            total_amount=Decimal("100.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
            customer_id=c_refund.id,
        )
        db_session.add(prior_sale)
        db_session.flush()

        # Refund-only activity on 2026-08-02 for c_refund
        refund_doc = Sale(
            document_number="REF-R24-1",
            date=datetime(2026, 8, 2, 11, 0, 0),
            total_amount=Decimal("-40.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="REFUND",
            refund_of_sale_id=prior_sale.id,
            user_id=user.id,
            customer_id=c_refund.id,
        )
        db_session.add(refund_doc)
        db_session.flush()
        db_session.add(
            SaleItem(
                sale_id=refund_doc.id,
                product_id=product.id,
                qty=Decimal("-1.000"),
                original_price=Decimal("40.00"),
                unit_price=Decimal("40.00"),
                subtotal=Decimal("-40.00"),
            )
        )
        db_session.commit()

        d = date(2026, 8, 2)
        stats_refund_only = DashboardService.get_period_stats(d, d)
        assert stats_refund_only["txn_count"] == 0
        assert stats_refund_only["unique_customers"] == 0
        assert stats_refund_only["total_sales"] == Decimal("-40.00")
        assert stats_refund_only["items_sold"] == Decimal("-1.000")

        # Now add a real completed sale for c_buyer and a void for c_void on the same day
        db_session.add_all(
            [
                Sale(
                    document_number="SALE-R24-REAL",
                    date=datetime(2026, 8, 2, 14, 0, 0),
                    total_amount=Decimal("200.00"),
                    status=DocumentStatus.COMPLETED,
                    payment_method="Cash",
                    user_id=user.id,
                    customer_id=c_buyer.id,
                ),
                Sale(
                    document_number="VOID-R24-2",
                    date=datetime(2026, 8, 2, 15, 0, 0),
                    total_amount=Decimal("99.00"),
                    status=DocumentStatus.VOID,
                    payment_method="Cash",
                    user_id=user.id,
                    customer_id=c_void.id,
                ),
            ]
        )
        db_session.commit()

        stats_mixed = DashboardService.get_period_stats(d, d)
        assert stats_mixed["txn_count"] == 1
        assert stats_mixed["unique_customers"] == 1
        assert stats_mixed["total_sales"] == Decimal("160.00")


class TestR25HourlySalesAllHours:
    """R25: Include all 24 trading hours (00-23) and reconcile to period total."""

    def test_r25_late_night_and_early_morning_hours_included_and_reconcile(self, db_session, dash_setup):
        user, _product, _c_buyer, _c_void, _c_refund = dash_setup
        d = date(2026, 8, 5)
        s_mid = Sale(
            document_number="H-00",
            date=datetime(2026, 8, 5, 0, 15, 0),
            total_amount=Decimal("10.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
        )
        s_early = Sale(
            document_number="H-05",
            date=datetime(2026, 8, 5, 5, 30, 0),
            total_amount=Decimal("15.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
        )
        s_late = Sale(
            document_number="H-23",
            date=datetime(2026, 8, 5, 23, 0, 0),
            total_amount=Decimal("20.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
        )
        s_ref = Sale(
            document_number="H-14-SALE",
            date=datetime(2026, 8, 5, 14, 0, 0),
            total_amount=Decimal("5.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
        )
        db_session.add_all([s_mid, s_early, s_late, s_ref])
        db_session.flush()
        db_session.add(
            Sale(
                document_number="H-14-REF",
                date=datetime(2026, 8, 5, 14, 30, 0),
                total_amount=Decimal("-25.00"),
                status=DocumentStatus.COMPLETED,
                payment_method="REFUND",
                refund_of_sale_id=s_ref.id,
                user_id=user.id,
            )
        )
        db_session.commit()

        hourly = DashboardService.get_hourly_sales(d, d)
        assert [h["hour"] for h in hourly] == list(range(24))
        by_hour = {h["hour"]: h for h in hourly}
        assert by_hour[0]["label"] == "12AM"
        assert by_hour[0]["total"] == Decimal("10.00")
        assert by_hour[5]["total"] == Decimal("15.00")
        assert by_hour[12]["label"] == "12PM"
        assert by_hour[14]["total"] == Decimal("-20.00")
        assert by_hour[23]["label"] == "11PM"
        assert by_hour[23]["total"] == Decimal("20.00")

        stats = DashboardService.get_period_stats(d, d)
        assert sum((h["total"] for h in hourly), Decimal("0")) == stats["total_sales"]


class TestOPT01OPT02OPT03DashboardQueries:
    """OPT-01, OPT-02, OPT-03: Query counts, combined header, and half-open timestamp bounds."""

    def test_opt01_yearly_summary_reuses_monthly_rows(self, db_session, dash_setup):
        user, _p, _cb, _cv, _cr = dash_setup
        db_session.add(
            Sale(
                document_number="OPT01-1",
                date=datetime(2026, 3, 10, 12, 0, 0),
                total_amount=Decimal("250.00"),
                status=DocumentStatus.COMPLETED,
                payment_method="Cash",
                user_id=user.id,
            )
        )
        db_session.commit()

        def _fetch_both():
            monthly = DashboardService.get_monthly_sales(2026)
            summary = DashboardService.get_yearly_summary(2026, monthly=monthly)
            return monthly, summary

        (_monthly, summary), selects = _count_selects(_fetch_both)
        assert len(selects) == 1, f"Expected 1 SELECT, got {len(selects)}"
        assert summary == DashboardService.get_yearly_summary(2026)
        assert summary["total"] == Decimal("250.00")
        assert summary["top_month_name"] == "March"

    def test_opt02_period_stats_combines_header_aggregates(self, db_session, dash_setup):
        user, product, c_buyer, _cv, _cr = dash_setup
        d = date(2026, 8, 10)
        sale = Sale(
            document_number="OPT02-1",
            date=datetime(2026, 8, 10, 9, 0, 0),
            total_amount=Decimal("100.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="Cash",
            user_id=user.id,
            customer_id=c_buyer.id,
        )
        db_session.add(sale)
        db_session.flush()
        # Two lines on one sale must NOT multiply total_sales
        db_session.add_all(
            [
                SaleItem(
                    sale_id=sale.id,
                    product_id=product.id,
                    qty=Decimal("1.000"),
                    original_price=Decimal("50.00"),
                    unit_price=Decimal("50.00"),
                    subtotal=Decimal("50.00"),
                ),
                SaleItem(
                    sale_id=sale.id,
                    product_id=product.id,
                    qty=Decimal("1.000"),
                    original_price=Decimal("50.00"),
                    unit_price=Decimal("50.00"),
                    subtotal=Decimal("50.00"),
                ),
            ]
        )
        db_session.commit()

        stats, selects = _count_selects(lambda: DashboardService.get_period_stats(d, d))
        assert len(selects) == 2, f"Expected 2 SELECTs (header + items), got {len(selects)}: {selects}"
        assert stats["total_sales"] == Decimal("100.00")
        assert stats["txn_count"] == 1
        assert stats["items_sold"] == Decimal("2.000")
        assert stats["unique_customers"] == 1
        assert stats["avg_order"] == Decimal("100.00")

    def test_opt03_half_open_timestamp_ranges_and_midnight_boundaries(self, db_session, dash_setup):
        user, product, c_buyer, _cv, _cr = dash_setup
        start_d = date(2026, 8, 20)
        end_d = date(2026, 8, 21)

        boundary_sales = [
            ("B-BEFORE", datetime(2026, 8, 19, 23, 59, 59, 999999), Decimal("10.00")),
            ("B-START", datetime(2026, 8, 20, 0, 0, 0), Decimal("20.00")),
            ("B-END", datetime(2026, 8, 21, 23, 59, 59, 999999), Decimal("30.00")),
            ("B-AFTER", datetime(2026, 8, 22, 0, 0, 0), Decimal("40.00")),
        ]
        for doc, dt, amt in boundary_sales:
            s = Sale(
                document_number=doc,
                date=dt,
                total_amount=amt,
                status=DocumentStatus.COMPLETED,
                payment_method="Cash",
                user_id=user.id,
                customer_id=c_buyer.id,
            )
            db_session.add(s)
            db_session.flush()
            db_session.add(
                SaleItem(
                    sale_id=s.id,
                    product_id=product.id,
                    qty=Decimal("1.000"),
                    original_price=amt,
                    unit_price=amt,
                    subtotal=amt,
                )
            )
        db_session.commit()

        def _run_all():
            return (
                DashboardService.get_period_stats(start_d, end_d),
                DashboardService.get_period_top_products(start_d, end_d),
                DashboardService.get_top_categories(start_d, end_d),
                DashboardService.get_top_customers(start_d, end_d),
            )

        (stats, prods, _cats, custs), selects = _count_selects(_run_all)
        for stmt in selects:
            assert "date(documents.date)" not in stmt.lower() and "date(sales.date)" not in stmt.lower(), (
                f"Found date() wrapper in SQL: {stmt}"
            )

        assert stats["total_sales"] == Decimal("50.00")
        assert stats["txn_count"] == 2
        assert prods[0]["total"] == Decimal("50.00")
        assert custs[0]["total"] == Decimal("50.00")
