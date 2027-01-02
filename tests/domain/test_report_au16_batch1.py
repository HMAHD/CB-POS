"""Regression and query-count tests for AU16 reports (R05, OPT-17, OPT-18, OPT-19)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import event

from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind, ShiftStatus
from cbpos.core.database import Database
from cbpos.core.models import (
    Category,
    Permission,
    Product,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    Shift,
    Supplier,
    User,
)
from cbpos.core.reports.definitions.financial_reports import TaxFilingSummaryReport
from cbpos.core.reports.definitions.inventory_reports import LowStockReport
from cbpos.core.reports.definitions.product_and_discount_reports import DiscountsOverridesReport
from cbpos.core.reports.definitions.shift_variance_report import ShiftVarianceReport
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.transaction_service import TransactionService


def _count_selects(fn):
    """Run ``fn()`` while capturing executed SELECT statements and returning (result, statements)."""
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
def report_user(db_session):
    suffix = uuid.uuid4().hex[:8]
    perm = Permission(code=f"au16_rep_{suffix}")
    role = Role(name=f"AU16RepRole_{suffix}", permissions=[perm])
    user = User(username=f"au16_cashier_{suffix}", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([perm, role, user])
    db_session.flush()
    return user


@pytest.fixture
def report_product(db_session):
    suffix = uuid.uuid4().hex[:8]
    cat = Category(name=f"AU16Cat_{suffix}")
    db_session.add(cat)
    db_session.flush()
    product = Product(
        name_en=f"AU16Item_{suffix}",
        barcode=f"AU16P_{suffix}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        stock_qty=Decimal("100.000"),
        reorder_point=Decimal("5.000"),
        preferred_qty=Decimal("20.000"),
        category_id=cat.id,
        is_active=True,
    )
    db_session.add(product)
    db_session.flush()
    return product


class TestR05DiscountsOverridesReport:
    """R05: Use stored line totals, preserve zero subtotals, distinguish promo pricing."""

    def test_r05_line_discount_probe_case(self, db_session, report_user, report_product):
        """Baseline probe: Rs 100 sale with 10% line discount settling at Rs 90."""
        db_session.commit()
        with patch.object(AuthService, "get_current_user", return_value=report_user):
            cart = CartService()
            cart.add_item(report_product)
            cart.apply_line_discount(0, "PERCENTAGE", Decimal("10"))
            TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("90.00")}])

        sale = db_session.query(Sale).one()
        assert sale.total_amount == Decimal("90.00")

        df = DiscountsOverridesReport().generate({})
        assert df["Line Discounts"].tolist() == [Decimal("10.00")]
        assert df["Bill Discount"].tolist() == [Decimal("0.00")]
        assert df["Total Discount"].tolist() == [Decimal("10.00")]

    def test_r05_zero_subtotal_preserved_for_free_line_and_bill_discount(self, db_session, report_user, report_product):
        """100% discounted line (subtotal=0.00) must not fall back to unit_price * qty."""
        sale = Sale(
            document_number="INV-R05-ZERO",
            date=datetime(2026, 6, 1, 10, 0, 0),
            user_id=report_user.id,
            status=DocumentStatus.COMPLETED,
            total_amount=Decimal("0.00"),
            payment_method="Cash",
            additional_discount_type="PERCENTAGE",
            additional_discount_value=Decimal("10.00"),
        )
        db_session.add(sale)
        db_session.flush()
        db_session.add(
            SaleItem(
                sale_id=sale.id,
                product_id=report_product.id,
                qty=Decimal("1.000"),
                original_price=Decimal("100.00"),
                unit_price=Decimal("100.00"),
                discount_type="PERCENTAGE",
                discount_value=Decimal("100.00"),
                subtotal=Decimal("0.00"),
                is_manual_price=False,
            )
        )
        db_session.commit()

        df = DiscountsOverridesReport().generate({"date_range": {"start": date(2026, 6, 1), "end": date(2026, 6, 1)}})
        assert len(df) == 1
        row = df.iloc[0]
        assert row["Line Discounts"] == Decimal("100.00")
        assert row["Bill Discount"] == Decimal("0.00")
        assert row["Total Discount"] == Decimal("100.00")

    def test_r05_promotional_pricing_distinguished_from_explicit_discount(
        self, db_session, report_user, report_product
    ):
        """Promo-only markdown is excluded; explicit line discount on promo price reports only the explicit part."""
        promo_only = Sale(
            document_number="INV-R05-PROMO-ONLY",
            date=datetime(2026, 6, 2, 10, 0, 0),
            user_id=report_user.id,
            status=DocumentStatus.COMPLETED,
            total_amount=Decimal("80.00"),
            payment_method="Cash",
        )
        promo_plus_disc = Sale(
            document_number="INV-R05-PROMO-DISC",
            date=datetime(2026, 6, 2, 11, 0, 0),
            user_id=report_user.id,
            status=DocumentStatus.COMPLETED,
            total_amount=Decimal("72.00"),
            payment_method="Cash",
        )
        db_session.add_all([promo_only, promo_plus_disc])
        db_session.flush()
        db_session.add_all(
            [
                SaleItem(
                    sale_id=promo_only.id,
                    product_id=report_product.id,
                    qty=Decimal("1.000"),
                    original_price=Decimal("100.00"),
                    unit_price=Decimal("80.00"),
                    discount_type="NONE",
                    discount_value=Decimal("0.00"),
                    subtotal=Decimal("80.00"),
                    is_manual_price=False,
                ),
                SaleItem(
                    sale_id=promo_plus_disc.id,
                    product_id=report_product.id,
                    qty=Decimal("1.000"),
                    original_price=Decimal("100.00"),
                    unit_price=Decimal("80.00"),
                    discount_type="PERCENTAGE",
                    discount_value=Decimal("10.00"),
                    subtotal=Decimal("72.00"),
                    is_manual_price=False,
                ),
            ]
        )
        db_session.commit()

        df = DiscountsOverridesReport().generate({"date_range": {"start": date(2026, 6, 2), "end": date(2026, 6, 2)}})
        assert df["Invoice #"].tolist() == ["INV-R05-PROMO-DISC"]
        assert df["Line Discounts"].tolist() == [Decimal("8.00")]
        assert df["Total Discount"].tolist() == [Decimal("8.00")]

    def test_r05_manual_override_markdown_remains_reported(self, db_session, report_user, report_product):
        """Manual price override below original_price stays reported with override count."""
        sale = Sale(
            document_number="INV-R05-OVERRIDE",
            date=datetime(2026, 6, 3, 10, 0, 0),
            user_id=report_user.id,
            status=DocumentStatus.COMPLETED,
            total_amount=Decimal("180.00"),
            payment_method="Cash",
        )
        db_session.add(sale)
        db_session.flush()
        db_session.add(
            SaleItem(
                sale_id=sale.id,
                product_id=report_product.id,
                qty=Decimal("2.000"),
                original_price=Decimal("100.00"),
                unit_price=Decimal("90.00"),
                discount_type="NONE",
                discount_value=Decimal("0.00"),
                subtotal=Decimal("180.00"),
                is_manual_price=True,
            )
        )
        db_session.commit()

        df = DiscountsOverridesReport().generate({"date_range": {"start": date(2026, 6, 3), "end": date(2026, 6, 3)}})
        assert len(df) == 1
        assert df.iloc[0]["Line Discounts"] == Decimal("20.00")
        assert int(df.iloc[0]["Manual Overrides"]) == 1


class TestOPT17LowStockReport:
    """OPT-17: Outer-join supplier name instead of lazy-loading per product."""

    def test_opt17_low_stock_uses_single_select_and_keeps_null_suppliers(self, db_session):
        s1 = Supplier(company_name="Supplier Alpha")
        s2 = Supplier(company_name="Supplier Beta")
        db_session.add_all([s1, s2])
        db_session.flush()

        p1 = Product(
            name_en="Low1",
            barcode="LS1",
            price=Decimal("10.00"),
            cost=Decimal("5.00"),
            stock_qty=Decimal("1.000"),
            reorder_point=Decimal("5.000"),
            preferred_qty=Decimal("10.000"),
            default_supplier_id=s1.id,
            is_active=True,
        )
        p2 = Product(
            name_en="Low2",
            barcode="LS2",
            price=Decimal("10.00"),
            cost=Decimal("5.00"),
            stock_qty=Decimal("2.000"),
            reorder_point=Decimal("5.000"),
            preferred_qty=Decimal("10.000"),
            default_supplier_id=s2.id,
            is_active=True,
        )
        p_no_sup = Product(
            name_en="LowNoSup",
            barcode="LS3",
            price=Decimal("10.00"),
            cost=Decimal("5.00"),
            stock_qty=Decimal("0.000"),
            reorder_point=Decimal("5.000"),
            preferred_qty=Decimal("10.000"),
            default_supplier_id=None,
            is_active=True,
        )
        db_session.add_all([p1, p2, p_no_sup])
        db_session.commit()
        db_session.expire_all()

        df, selects = _count_selects(lambda: LowStockReport().generate({}))
        assert len(selects) == 1, f"Expected 1 SELECT, got {len(selects)}: {selects}"
        by_name = dict(zip(df["Name"], df["Supplier"], strict=True))
        assert by_name == {
            "Low1": "Supplier Alpha",
            "Low2": "Supplier Beta",
            "LowNoSup": "Unknown",
        }


class TestOPT18ShiftVarianceReport:
    """OPT-18: Project username through the existing Shift-User join."""

    def test_opt18_shift_variance_uses_single_select_for_multiple_cashiers(self, db_session):
        role = Role(name="OPT18Role")
        db_session.add(role)
        db_session.flush()
        users = [User(username=f"opt18_u{i}", pin_hash="h", role=role, is_active=True) for i in range(4)]
        db_session.add_all(users)
        db_session.flush()
        for i, u in enumerate(users):
            db_session.add(
                Shift(
                    user_id=u.id,
                    start_time=datetime(2026, 6, 10, 8 + i, 0, 0),
                    end_time=datetime(2026, 6, 10, 16 + i, 0, 0),
                    starting_cash=Decimal("100.00"),
                    expected_cash=Decimal("500.00"),
                    actual_cash=Decimal("500.00") - Decimal(str(i * 10)),
                    status=ShiftStatus.CLOSED,
                    terminal_id="T1",
                )
            )
        db_session.commit()
        db_session.expire_all()

        df, selects = _count_selects(
            lambda: ShiftVarianceReport().generate({"date_range": {"start": "2026-06-10", "end": "2026-06-10"}})
        )
        assert len(selects) == 1, f"Expected 1 SELECT, got {len(selects)}: {selects}"
        assert set(df["Cashier"]) == {u.username for u in users}


class TestOPT19TaxFilingSummaryReport:
    """OPT-19: Avoid items x payments Cartesian join and unused refund items join."""

    def test_opt19_no_cartesian_join_on_split_payment_30_items(self, db_session, report_user):
        products = [
            Product(
                name_en=f"Opt19P{i}",
                barcode=f"OPT19_{i}",
                price=Decimal("10.00"),
                cost=Decimal("5.00"),
                stock_qty=Decimal("100.000"),
                is_active=True,
            )
            for i in range(30)
        ]
        db_session.add_all(products)
        db_session.flush()

        sale = Sale(
            document_number="INV-OPT19-1",
            date=datetime(2026, 7, 1, 10, 0, 0),
            total_amount=Decimal("300.00"),
            net_revenue=Decimal("300.00"),
            tax_vat=Decimal("0.00"),
            tax_sscl=Decimal("0.00"),
            user_id=report_user.id,
            payment_method="Split",
            status=DocumentStatus.COMPLETED,
        )
        db_session.add(sale)
        db_session.flush()
        db_session.add_all(
            [
                SaleItem(
                    sale_id=sale.id,
                    product_id=p.id,
                    qty=Decimal("1.000"),
                    original_price=Decimal("10.00"),
                    unit_price=Decimal("10.00"),
                    subtotal=Decimal("10.00"),
                )
                for p in products
            ]
        )
        db_session.add_all(
            [
                SalePayment(
                    sale_id=sale.id,
                    payment_method="Cash",
                    method_kind=PaymentMethodKind.CASH,
                    amount=Decimal("100.00"),
                ),
                SalePayment(
                    sale_id=sale.id,
                    payment_method="Card",
                    method_kind=PaymentMethodKind.CARD,
                    amount=Decimal("200.00"),
                ),
            ]
        )

        refund = Sale(
            document_number="REF-OPT19-1",
            date=datetime(2026, 7, 1, 12, 0, 0),
            total_amount=Decimal("-300.00"),
            net_revenue=Decimal("-300.00"),
            tax_vat=Decimal("0.00"),
            tax_sscl=Decimal("0.00"),
            user_id=report_user.id,
            payment_method="REFUND",
            refund_of_sale_id=sale.id,
            status=DocumentStatus.COMPLETED,
        )
        db_session.add(refund)
        db_session.flush()
        db_session.add_all(
            [
                SaleItem(
                    sale_id=refund.id,
                    product_id=p.id,
                    qty=Decimal("-1.000"),
                    original_price=Decimal("10.00"),
                    unit_price=Decimal("10.00"),
                    subtotal=Decimal("-10.00"),
                )
                for p in products
            ]
        )
        db_session.add_all(
            [
                SalePayment(
                    sale_id=refund.id,
                    payment_method="Cash",
                    method_kind=PaymentMethodKind.CASH,
                    amount=Decimal("-100.00"),
                ),
                SalePayment(
                    sale_id=refund.id,
                    payment_method="Card",
                    method_kind=PaymentMethodKind.CARD,
                    amount=Decimal("-200.00"),
                ),
            ]
        )
        db_session.commit()
        db_session.expire_all()

        df, selects = _count_selects(
            lambda: TaxFilingSummaryReport().generate({"date_range": {"start": "2026-07-01", "end": "2026-07-01"}})
        )
        # No single SELECT should join both sale_items and sale_payments
        for stmt in selects:
            low = stmt.lower()
            assert not ("sale_items" in low and "sale_payments" in low), f"Cartesian join detected: {stmt}"
        # Refund query should never load sale_items
        item_selects = [s for s in selects if "sale_items" in s.lower()]
        assert len(item_selects) == 1, f"Expected sale_items loaded only for sales, got {len(item_selects)}: {selects}"

        vals = dict(zip(df["Description"], df["Amount"], strict=False))
        assert vals["Total Sales (MRP)"] == Decimal("300.00")
        assert vals["Total Refunds"] == Decimal("300.00")
        assert vals["Net Sales"] == Decimal("0.00")
        assert vals["Cash"] == Decimal("0.00")
        assert vals["Card"] == Decimal("0.00")
