"""Regression tests for AU16 Batch 2 report and export findings (#1130).

Covers: X18, X19, Y22, Y23, Y24, Y25, Y26.
"""

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind
from cbpos.core.models import (
    AuditLog,
    Category,
    Product,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    Supplier,
    User,
    WarrantyClaim,
)
from cbpos.core.reports.definitions.product_and_discount_reports import SalesByProductReport
from cbpos.core.reports.definitions.sales_reports import SalesByCategoryReport
from cbpos.core.reports.definitions.void_refund_report import PaymentMethodSummaryReport, VoidRefundReport
from cbpos.core.reports.definitions.warranty_reports import ClaimsByProductSupplierReport
from cbpos.core.services.data_export_service import DataExportService
from cbpos.core.services.export_service import ExportService
from cbpos.i18n import _t


@pytest.fixture
def au16_user(db_session):
    suffix = uuid.uuid4().hex[:8]
    role = Role(name=f"AU16Role_{suffix}")
    user = User(username=f"au16_user_{suffix}", pin_hash="hash", role=role)
    manager = User(username=f"au16_mgr_{suffix}", pin_hash="hash", role=role)
    db_session.add_all([role, user, manager])
    db_session.flush()
    return user, manager


def test_issue_1130_x18_full_and_partial_refunds_match_bill_discount_basis(db_session, au16_user):
    """X18: Sales by Product and Sales by Category net to zero on full and successive partial returns
    of bill-discounted sales, including mixed-product / mixed-category bills."""
    user, _ = au16_user
    suffix = uuid.uuid4().hex[:6]
    cat_a = Category(name=f"X18CatA_{suffix}")
    cat_b = Category(name=f"X18CatB_{suffix}")
    db_session.add_all([cat_a, cat_b])
    db_session.flush()

    p_single = Product(
        name_en=f"X18Single_{suffix}",
        barcode=f"X18S{suffix}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        category_id=cat_a.id,
    )
    p_mix_a = Product(
        name_en=f"X18MixA_{suffix}",
        barcode=f"X18MA{suffix}",
        price=Decimal("60.00"),
        cost=Decimal("30.00"),
        category_id=cat_a.id,
    )
    p_mix_b = Product(
        name_en=f"X18MixB_{suffix}",
        barcode=f"X18MB{suffix}",
        price=Decimal("40.00"),
        cost=Decimal("20.00"),
        category_id=cat_b.id,
    )
    db_session.add_all([p_single, p_mix_a, p_mix_b])
    db_session.flush()

    day = date(2026, 5, 10)
    dt = datetime(2026, 5, 10, 10, 0, 0)
    day_str = day.strftime("%Y-%m-%d")

    # 1. Single-item bill: subtotal 100, bill discount 10 -> charged 90, fully refunded (-90)
    sale1 = Sale(
        document_number=f"X18-S1-{suffix}",
        date=dt,
        total_amount=Decimal("90.00"),
        user_id=user.id,
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(sale1)
    db_session.flush()
    s1_item = SaleItem(
        sale_id=sale1.id,
        product_id=p_single.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("100.00"),
        original_price=Decimal("100.00"),
        subtotal=Decimal("100.00"),
    )
    db_session.add(s1_item)
    db_session.flush()

    ref1 = Sale(
        document_number=f"X18-R1-{suffix}",
        date=dt + timedelta(hours=1),
        total_amount=Decimal("-90.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale1.id,
    )
    db_session.add(ref1)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=ref1.id,
            product_id=p_single.id,
            qty=Decimal("-1.000"),
            unit_price=Decimal("100.00"),
            original_price=Decimal("100.00"),
            subtotal=Decimal("-90.00"),
            refund_of_item_id=s1_item.id,
        )
    )

    # 2. Mixed-product / mixed-category bill: A=60, B=40, bill discount 10 -> total 90 (A net 54, B net 36)
    sale2 = Sale(
        document_number=f"X18-S2-{suffix}",
        date=dt + timedelta(hours=2),
        total_amount=Decimal("90.00"),
        user_id=user.id,
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(sale2)
    db_session.flush()
    s2_a = SaleItem(
        sale_id=sale2.id,
        product_id=p_mix_a.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("60.00"),
        original_price=Decimal("60.00"),
        subtotal=Decimal("60.00"),
    )
    s2_b = SaleItem(
        sale_id=sale2.id,
        product_id=p_mix_b.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("40.00"),
        original_price=Decimal("40.00"),
        subtotal=Decimal("40.00"),
    )
    db_session.add_all([s2_a, s2_b])
    db_session.flush()

    # Partial return of A only (-54)
    ref2a = Sale(
        document_number=f"X18-R2A-{suffix}",
        date=dt + timedelta(hours=3),
        total_amount=Decimal("-54.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale2.id,
    )
    db_session.add(ref2a)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=ref2a.id,
            product_id=p_mix_a.id,
            qty=Decimal("-1.000"),
            unit_price=Decimal("60.00"),
            original_price=Decimal("60.00"),
            subtotal=Decimal("-54.00"),
            refund_of_item_id=s2_a.id,
        )
    )
    db_session.commit()

    prod_df = SalesByProductReport().generate({"date_range": {"start": day_str, "end": day_str}})
    cat_df = SalesByCategoryReport().generate({"date_range": {"start": day_str, "end": day_str}})

    r_single = prod_df[prod_df["Product"] == p_single.name_en].iloc[0]
    assert r_single["Qty Sold"] == Decimal("0.000")
    assert r_single["Gross Revenue"] == Decimal("0.00")

    r_mix_a = prod_df[prod_df["Product"] == p_mix_a.name_en].iloc[0]
    assert r_mix_a["Qty Sold"] == Decimal("0.000")
    assert r_mix_a["Gross Revenue"] == Decimal("0.00")

    r_mix_b = prod_df[prod_df["Product"] == p_mix_b.name_en].iloc[0]
    assert r_mix_b["Qty Sold"] == Decimal("1.000")
    assert r_mix_b["Gross Revenue"] == Decimal("36.00")

    # Category filter must still allocate bill discount across the full mixed bill
    prod_df_cat_b = SalesByProductReport().generate(
        {"date_range": {"start": day_str, "end": day_str}, "category_id": cat_b.id}
    )
    assert len(prod_df_cat_b) == 1
    assert prod_df_cat_b.iloc[0]["Gross Revenue"] == Decimal("36.00")

    c_a = cat_df[cat_df["Category"] == cat_a.name].iloc[0]
    assert c_a["Gross Revenue"] == Decimal("0.00")
    c_b = cat_df[cat_df["Category"] == cat_b.name].iloc[0]
    assert c_b["Gross Revenue"] == Decimal("36.00")


def test_issue_1130_x19_warranty_claim_rate_normalizes_refund_signs(db_session, au16_user):
    """X19: Negative, positive, and mixed historical refund quantities all subtract from sold units."""
    user, _ = au16_user
    suffix = uuid.uuid4().hex[:6]
    supp = Supplier(company_name=f"X19Supp_{suffix}")
    db_session.add(supp)
    db_session.flush()

    p_neg = Product(
        name_en=f"X19Neg_{suffix}",
        barcode=f"X19N{suffix}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        default_supplier_id=supp.id,
    )
    p_mix = Product(
        name_en=f"X19Mix_{suffix}",
        barcode=f"X19M{suffix}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        default_supplier_id=supp.id,
    )
    db_session.add_all([p_neg, p_mix])
    db_session.flush()

    now = datetime(2026, 5, 11, 10, 0, 0)
    sale = Sale(
        document_number=f"X19-S-{suffix}",
        date=now,
        total_amount=Decimal("2000.00"),
        user_id=user.id,
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(sale)
    db_session.flush()
    db_session.add_all(
        [
            SaleItem(
                sale_id=sale.id,
                product_id=p_neg.id,
                qty=Decimal("10.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("1000.00"),
            ),
            SaleItem(
                sale_id=sale.id,
                product_id=p_mix.id,
                qty=Decimal("10.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("1000.00"),
            ),
        ]
    )

    # Negative refund convention (refund_service.py): 10 sold - 2 returned = 8 net
    ref_neg = Sale(
        document_number=f"X19-RN-{suffix}",
        date=now + timedelta(hours=1),
        total_amount=Decimal("-200.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale.id,
    )
    # Mixed sign refund rows for p_mix: -3 and +1 -> total returned = 4 -> 10 - 4 = 6 net
    ref_mix_a = Sale(
        document_number=f"X19-RM1-{suffix}",
        date=now + timedelta(hours=2),
        total_amount=Decimal("-300.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale.id,
    )
    ref_mix_b = Sale(
        document_number=f"X19-RM2-{suffix}",
        date=now + timedelta(hours=3),
        total_amount=Decimal("100.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale.id,
    )
    db_session.add_all([ref_neg, ref_mix_a, ref_mix_b])
    db_session.flush()
    db_session.add_all(
        [
            SaleItem(
                sale_id=ref_neg.id,
                product_id=p_neg.id,
                qty=Decimal("-2.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("-200.00"),
            ),
            SaleItem(
                sale_id=ref_mix_a.id,
                product_id=p_mix.id,
                qty=Decimal("-3.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("-300.00"),
            ),
            SaleItem(
                sale_id=ref_mix_b.id,
                product_id=p_mix.id,
                qty=Decimal("1.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("100.00"),
            ),
        ]
    )

    # 2 claims on p_neg -> 2 / 8 = 25.00%
    db_session.add_all(
        [
            WarrantyClaim(
                document_number=f"WC-X19-1-{suffix}",
                product_id=p_neg.id,
                supplier_id=supp.id,
                user_id=user.id,
                intake_date=now,
                defect_description="Defect 1",
                claim_status="INTAKE",
            ),
            WarrantyClaim(
                document_number=f"WC-X19-2-{suffix}",
                product_id=p_neg.id,
                supplier_id=supp.id,
                user_id=user.id,
                intake_date=now,
                defect_description="Defect 2",
                claim_status="INTAKE",
            ),
        ]
    )
    db_session.commit()

    rep = ClaimsByProductSupplierReport()
    day_str = now.strftime("%Y-%m-%d")

    df_prod = rep.generate({"group_by": "product", "date_range": {"start": day_str, "end": day_str}})
    r_neg = df_prod[df_prod["Name"] == p_neg.name_en].iloc[0]
    assert r_neg["Net Units Sold"] == Decimal("8.000")
    assert r_neg["Claim Rate"] == "25.00%"

    r_mix = df_prod[df_prod["Name"] == p_mix.name_en].iloc[0]
    assert r_mix["Net Units Sold"] == Decimal("6.000")

    df_supp = rep.generate({"group_by": "supplier", "date_range": {"start": day_str, "end": day_str}})
    r_supp = df_supp[df_supp["Name"] == supp.company_name].iloc[0]
    assert r_supp["Net Units Sold"] == Decimal("14.000")  # 8 + 6


def test_issue_1130_y22_y23_payment_summary_uses_method_kind_and_distinct_sales(db_session, au16_user):
    """Y22/Y23: Renamed CASH ('Salli') counts as 100% cash, noncash label containing 'cash'
    ('Cashless QR') does NOT count as cash, and multiple tenders on one sale count as 1 transaction."""
    user, _ = au16_user
    day = date(2026, 5, 12)
    dt = datetime(2026, 5, 12, 10, 0, 0)
    day_str = day.strftime("%Y-%m-%d")

    sale_cash = Sale(
        document_number="Y22-CASH-1",
        date=dt,
        total_amount=Decimal("100.00"),
        user_id=user.id,
        payment_method="Salli",
        status=DocumentStatus.COMPLETED,
    )
    sale_qr = Sale(
        document_number="Y22-QR-1",
        date=dt + timedelta(minutes=5),
        total_amount=Decimal("50.00"),
        user_id=user.id,
        payment_method="Cashless QR",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add_all([sale_cash, sale_qr])
    db_session.flush()

    db_session.add_all(
        [
            SalePayment(
                sale_id=sale_cash.id,
                payment_method="Salli",
                method_kind=PaymentMethodKind.CASH,
                amount=Decimal("40.00"),
            ),
            SalePayment(
                sale_id=sale_cash.id,
                payment_method="Salli",
                method_kind=PaymentMethodKind.CASH,
                amount=Decimal("60.00"),
            ),
            SalePayment(
                sale_id=sale_qr.id,
                payment_method="Cashless QR",
                method_kind=PaymentMethodKind.QR,
                amount=Decimal("50.00"),
            ),
        ]
    )
    db_session.commit()

    rep = PaymentMethodSummaryReport()
    df = rep.generate({"date_range": {"start": day_str, "end": day_str}})

    cash_row = df[df["Payment Method"] == "Cash"].iloc[0]
    assert cash_row["Total Amount"] == Decimal("100.00")
    assert cash_row["Transactions"] == 1  # Y23: distinct sale IDs, not 2 payment rows

    qr_row = df[df["Payment Method"] == "QR Code"].iloc[0]
    assert qr_row["Total Amount"] == Decimal("50.00")
    assert qr_row["Transactions"] == 1

    summary = {c["key"]: c["value"] for c in rep.get_summary(df)}
    # 100 / 150 = 66.67% cash share, 33.33% non-cash share
    assert summary["cash_share"] == "66.67%"
    assert summary["non_cash_share"] == "33.33%"


def test_issue_1130_y24_void_refund_scope_is_per_document_and_stable(db_session, au16_user):
    """Y24: Completing a second partial refund must not rewrite the first refund's scope from Part to Full."""
    user, _ = au16_user
    suffix = uuid.uuid4().hex[:6]
    prod = Product(
        name_en=f"Y24Prod_{suffix}",
        barcode=f"Y24P{suffix}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
    )
    db_session.add(prod)
    db_session.flush()

    day1 = datetime(2026, 5, 13, 10, 0, 0)
    sale = Sale(
        document_number=f"Y24-S-{suffix}",
        date=day1,
        total_amount=Decimal("200.00"),
        user_id=user.id,
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(sale)
    db_session.flush()
    item = SaleItem(
        sale_id=sale.id,
        product_id=prod.id,
        qty=Decimal("2.000"),
        unit_price=Decimal("100.00"),
        original_price=Decimal("100.00"),
        subtotal=Decimal("200.00"),
        refunded_qty=Decimal("2.000"),  # both units returned over two documents
    )
    db_session.add(item)
    db_session.flush()

    ret1 = Sale(
        document_number=f"Y24-RET1-{suffix}",
        date=day1 + timedelta(hours=1),
        total_amount=Decimal("-100.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale.id,
    )
    ret2 = Sale(
        document_number=f"Y24-RET2-{suffix}",
        date=day1 + timedelta(days=1),
        total_amount=Decimal("-100.00"),
        user_id=user.id,
        payment_method="REFUND",
        status=DocumentStatus.COMPLETED,
        refund_of_sale_id=sale.id,
    )
    db_session.add_all([ret1, ret2])
    db_session.flush()
    db_session.add_all(
        [
            SaleItem(
                sale_id=ret1.id,
                product_id=prod.id,
                qty=Decimal("-1.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("-100.00"),
                refund_of_item_id=item.id,
            ),
            SaleItem(
                sale_id=ret2.id,
                product_id=prod.id,
                qty=Decimal("-1.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("-100.00"),
                refund_of_item_id=item.id,
            ),
        ]
    )
    db_session.commit()

    rep = VoidRefundReport()
    df_day1 = rep.generate({"date_range": {"start": "2026-05-13", "end": "2026-05-13"}})
    row_ret1 = df_day1[df_day1["Document #"] == ret1.document_number].iloc[0]
    assert row_ret1["Scope"] == _t("reports.scope_part")


def test_issue_1130_y25_void_refund_matches_exact_document_tokens(db_session, au16_user):
    """Y25: INV-10 must not inherit INV-100's reason or approver even when INV-100 audit is inserted first."""
    cashier, mgr_other = au16_user
    suffix = uuid.uuid4().hex[:6]
    role = Role(name=f"Y25Role_{suffix}")
    mgr_actual = User(username=f"actual_mgr_{suffix}", pin_hash="hash", role=role)
    db_session.add_all([role, mgr_actual])
    db_session.flush()

    dt = datetime(2026, 5, 14, 10, 0, 0)
    inv_10 = Sale(
        document_number="INV-10",
        date=dt,
        total_amount=Decimal("50.00"),
        user_id=cashier.id,
        payment_method="CASH",
        status=DocumentStatus.VOID,
    )
    inv_100 = Sale(
        document_number="INV-100",
        date=dt + timedelta(minutes=1),
        total_amount=Decimal("100.00"),
        user_id=cashier.id,
        payment_method="CASH",
        status=DocumentStatus.VOID,
    )
    db_session.add_all([inv_10, inv_100])
    db_session.flush()

    # Insert INV-100 BEFORE INV-10
    db_session.add_all(
        [
            AuditLog(
                user_id=mgr_other.id,
                action="VOID_SALE",
                event_type="TRANSACTION",
                details="Voided sale INV-100. Reason: other",
            ),
            AuditLog(
                user_id=mgr_actual.id,
                action="VOID_SALE",
                event_type="TRANSACTION",
                details="Voided sale INV-10. Reason: actual",
            ),
        ]
    )
    db_session.commit()

    df = VoidRefundReport().generate({"date_range": {"start": "2026-05-14", "end": "2026-05-14"}})
    row_10 = df[df["Document #"] == "INV-10"].iloc[0]
    row_100 = df[df["Document #"] == "INV-100"].iloc[0]
    assert row_10["Reason"] == "actual"
    assert row_10["Approver"] == mgr_actual.username
    assert row_100["Reason"] == "other"
    assert row_100["Approver"] == mgr_other.username


def test_issue_1130_y26_empty_sales_and_customers_csv_preserve_headers(db_session, tmp_path):
    """Y26: Empty date-range sales and customer DataFrames export the same CSV headers as populated exports."""
    empty_sales = DataExportService.get_sales_dataframe(datetime(2099, 1, 1), datetime(2099, 1, 2))
    empty_customers = DataExportService.get_customers_dataframe()

    assert list(empty_sales.columns) == ["Invoice", "Date", "Customer", "Total", "VAT", "Payment", "Status"]
    assert list(empty_customers.columns) == ["Name", "Company", "Phone", "Email", "Credit Limit", "Current Debt"]

    out = tmp_path / "empty_sales.csv"
    ExportService().export_to_csv(empty_sales, str(out))
    header = out.read_text(encoding="utf-8-sig").strip()
    assert header == "Invoice,Date,Customer,Total,VAT,Payment,Status"
