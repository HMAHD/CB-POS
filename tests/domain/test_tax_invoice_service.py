"""Domain tests for TaxInvoiceService (#814)."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.models import (
    Permission,
    Product,
    Role,
    Sale,
    SaleItem,
    Unit,
    User,
)
from cbpos.core.models.tax_invoice import TaxInvoiceSequence
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.tax_invoice_service import TaxInvoiceService
from cbpos.core.services.transaction_service import TransactionService


@pytest.fixture
def test_db(db_session: Session):
    """Setup standard config and seed data for tax invoice testing."""
    ConfigService.set("vat_registered", True)
    ConfigService.set("tax_vat_rate", 18.0)
    ConfigService.set("company_tax_id", "123456789")
    ConfigService.set("vat_number", "")
    ConfigService.set("tax_tin", "")
    ConfigService.set("shop_name", "Test Lanka Stores")
    ConfigService.set("shop_address", "123 Galle Road, Colombo 03")
    ConfigService.set("shop_phone", "+94 11 234 5678")
    ConfigService.set("terminal_id", "MAIN-01")
    ConfigService.set("terminal_mode", "standalone")

    # Role & User with sales.tax_invoice
    role = Role(name="TaxAdmin", access_level=9)
    db_session.add(role)
    db_session.flush()

    perm_code = Permissions.SALES_TAX_INVOICE
    perm = db_session.query(Permission).filter_by(code=perm_code).first()
    if not perm:
        perm = Permission(code=perm_code, description="Tax Invoice", group="Sales")
        db_session.add(perm)
        db_session.flush()
    role.permissions.append(perm)

    user = User(username="tax_user", pin_hash=AuthService.hash_pin("1234"), role_id=role.id)
    db_session.add(user)
    db_session.commit()
    AuthService._current_user = user

    yield db_session


def _create_sample_sale(
    session: Session,
    days_ago: int = 0,
    subtotal: Decimal = Decimal("1000.00"),
    vat: Decimal = Decimal("180.00"),
    total: Decimal = Decimal("1180.00"),
    discount: Decimal = Decimal("0.00"),
    is_void: bool = False,
    is_refund: bool = False,
) -> Sale:
    user = session.query(User).filter_by(username="tax_user").first()
    product = Product(
        barcode=f"BC-{datetime.now().timestamp()}",
        name_en="Test Item 1",
        price=Decimal("500.00"),
        cost=Decimal("300.00"),
        stock_qty=Decimal("100.000"),
    )
    session.add(product)
    session.flush()

    status = DocumentStatus.VOID if is_void else DocumentStatus.COMPLETED
    doc_num = f"INV-{int(datetime.now().timestamp() * 1000)}"
    payment_method = "REFUND" if is_refund else "CASH"

    sale = Sale(
        document_number=doc_num,
        type="sale",
        date=datetime.now() - timedelta(days=days_ago),
        user_id=user.id,
        status=status,
        total_amount=total,
        tax_vat=vat,
        net_revenue=total - vat - discount,
        additional_discount_value=discount,
        payment_method=payment_method,
    )
    session.add(sale)
    session.flush()

    item = SaleItem(
        sale_id=sale.id,
        product_id=product.id,
        qty=Decimal("2.000"),
        unit_price=Decimal("500.00"),
        original_price=Decimal("500.00"),
        subtotal=subtotal,
    )
    session.add(item)
    session.commit()
    return sale


def test_serial_format_and_locale_independence(test_db):
    """Verify serial format matches regex YYMMM_QQQQ_XXXXX and uses English uppercase months."""
    regex = r"^\d{2}[A-Z]{3}_[A-Z0-9]{1,15}_\d{5,}$"

    # Test all 12 months
    for month in range(1, 13):
        dt = datetime(2026, month, 15, 10, 30)
        serial = TaxInvoiceService.generate_serial(issued_at=dt, terminal_code="MAIN")
        assert re.match(regex, serial)
        assert serial.startswith("26")
        expected_months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
        assert expected_months[month - 1] in serial

    # A terminal's sequence starts again for the new issuance period.
    december = TaxInvoiceService.generate_serial(issued_at=datetime(2026, 12, 31, 23, 59, 59), terminal_code="TILL01")
    assert december == "26DEC_TILL01_00001"
    dt = datetime(2027, 1, 1)
    s1 = TaxInvoiceService.generate_serial(issued_at=dt, terminal_code="TILL01")
    s2 = TaxInvoiceService.generate_serial(issued_at=dt, terminal_code="TILL01")
    assert s1 == "27JAN_TILL01_00001"
    assert s2 == "27JAN_TILL01_00002"


def test_eligibility_validation(test_db):
    """Test eligibility conditions: VAT active, terminal mode, sale status, 28-day window."""
    sale = _create_sample_sale(test_db, days_ago=5)

    # 1. Eligible sale
    ok, err = TaxInvoiceService.validate_eligibility(sale.id)
    assert ok is True
    assert err is None

    # 2. VAT not active
    ConfigService.set("vat_registered", False)
    ok, err = TaxInvoiceService.validate_eligibility(sale.id)
    assert ok is False
    assert err == "tax_invoice.error_vat_not_active"
    ConfigService.set("vat_registered", True)

    # 3. Terminal mode restriction (till in network mode cannot issue)
    ConfigService.set("terminal_mode", "terminal")
    ok, err = TaxInvoiceService.validate_eligibility(sale.id)
    assert ok is False
    assert err == "tax_invoice.network_mode_restriction"
    ConfigService.set("terminal_mode", "standalone")

    # 4. Sale older than 28 days
    old_sale = _create_sample_sale(test_db, days_ago=29)
    ok, err = TaxInvoiceService.validate_eligibility(old_sale.id)
    assert ok is False
    assert err == "tax_invoice.error_window_expired"

    # 5. Voided sale
    void_sale = _create_sample_sale(test_db, is_void=True)
    ok, err = TaxInvoiceService.validate_eligibility(void_sale.id)
    assert ok is False
    assert err == "tax_invoice.error_sale_void"

    # 6. Refund sale
    refund_sale = _create_sample_sale(test_db, is_refund=True)
    ok, err = TaxInvoiceService.validate_eligibility(refund_sale.id)
    assert ok is False
    assert err == "tax_invoice.error_cannot_issue_on_refund"


def test_buyer_details_validation(test_db):
    """Buyer TIN must be exactly 9 digits, name and address non-empty."""
    sale = _create_sample_sale(test_db)
    user = test_db.query(User).filter_by(username="tax_user").first()

    # Invalid TIN: 8 digits
    with pytest.raises(ValueError, match="invalid_tin"):
        TaxInvoiceService.issue_tax_invoice(
            sale.id,
            {"name": "Lanka Corp", "address": "Colombo", "tin": "12345678"},
            user_id=user.id,
        )

    # Invalid TIN: alphanumeric
    with pytest.raises(ValueError, match="invalid_tin"):
        TaxInvoiceService.issue_tax_invoice(
            sale.id,
            {"name": "Lanka Corp", "address": "Colombo", "tin": "12345678A"},
            user_id=user.id,
        )

    # Missing name
    with pytest.raises(ValueError, match="missing_buyer_details"):
        TaxInvoiceService.issue_tax_invoice(
            sale.id,
            {"name": "  ", "address": "Colombo", "tin": "123456789"},
            user_id=user.id,
        )


def test_issue_tax_invoice_and_snapshots(test_db):
    """Test issuance creates immutable snapshots, reconciles lines, and formats amount in words."""
    sale = _create_sample_sale(
        test_db,
        subtotal=Decimal("1000.00"),
        vat=Decimal("180.00"),
        total=Decimal("1180.00"),
    )
    user = test_db.query(User).filter_by(username="tax_user").first()

    buyer = {
        "name": "Acme Holdings (Pvt) Ltd",
        "address": "45 Nawam Mawatha, Colombo 02",
        "phone": "+94 11 987 6543",
        "tin": "987654321",
    }

    inv = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user_id=user.id)
    assert inv is not None
    assert inv.id is not None
    assert inv.serial.startswith(inv.issued_at.strftime("%y"))
    assert inv.buyer_name == "Acme Holdings (Pvt) Ltd"
    assert inv.buyer_tin == "987654321"
    assert inv.supplier_name == "Test Lanka Stores"
    assert inv.supplier_tin == "123456789"
    assert inv.total_amount == Decimal("1180.00")
    assert inv.net_amount == Decimal("1000.00")
    assert inv.tax_vat == Decimal("180.00")
    assert inv.amount_in_words == "One Thousand One Hundred Eighty Rupees Only"
    assert inv.print_count == 0
    assert inv.original_printed_at is None  # Verify line snapshot
    assert len(inv.lines) == 1
    line = inv.lines[0]
    assert line.product_name_snapshot == "Test Item 1"
    assert line.quantity == Decimal("2.000")
    assert line.unit_price == Decimal("500.00")
    assert line.net_amount == Decimal("1000.00")
    assert line.vat_amount == Decimal("180.00")
    assert line.total_amount == Decimal("1180.00")

    # Mutation test: changing original product price/name does not change the snapshot
    product = test_db.query(Product).filter_by(name_en="Test Item 1").first()
    product.name_en = "Mutated Product"
    product.price = Decimal("9999.00")
    test_db.commit()

    reloaded_inv = TaxInvoiceService.get_tax_invoice_by_sale_id(sale.id)
    assert reloaded_inv.lines[0].product_name_snapshot == "Test Item 1"
    assert reloaded_inv.lines[0].unit_price == Decimal("500.00")


def test_idempotent_issuance(test_db):
    """Calling issue_tax_invoice multiple times returns the exact same record."""
    sale = _create_sample_sale(test_db)
    user = test_db.query(User).filter_by(username="tax_user").first()
    buyer = {"name": "Lanka Corp", "address": "Colombo", "tin": "111222333"}

    inv1 = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user_id=user.id)
    inv2 = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user_id=user.id)
    assert inv1.id == inv2.id
    assert inv1.serial == inv2.serial


def test_void_sale_prevented_when_tax_invoice_issued(test_db):
    """Under VAT Act Section 25, sales with tax invoices cannot be voided."""
    sale = _create_sample_sale(test_db)
    user = test_db.query(User).filter_by(username="tax_user").first()
    buyer = {"name": "Lanka Corp", "address": "Colombo", "tin": "111222333"}

    TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user_id=user.id)

    with pytest.raises(ValueError, match="cannot_void_tax_invoice_sale"):
        TransactionService.void_sale(sale.id, user_id=user.id, reason="Customer cancel")


def test_record_print_lifecycle(test_db):
    """Verify original/copy marking lifecycle via record_print."""
    sale = _create_sample_sale(test_db)
    user = test_db.query(User).filter_by(username="tax_user").first()
    buyer = {"name": "Lanka Corp", "address": "Colombo", "tin": "111222333"}

    inv = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user_id=user.id)
    assert inv.print_count == 0
    assert inv.original_printed_at is None  # First print
    inv = TaxInvoiceService.record_print(inv.id, user_id=user.id)
    assert inv.print_count == 1
    assert inv.original_printed_at is not None
    first_printed_at = inv.original_printed_at

    # Second print (reprint)
    inv = TaxInvoiceService.record_print(inv.id, user_id=user.id)
    assert inv.print_count == 2
    assert inv.original_printed_at == first_printed_at


@pytest.mark.parametrize("assigned", [False, True])
def test_checkout_atomic_issuance(test_db, assigned):
    """Test process_sale with tax_invoice_details commits Sale and TaxInvoice in one transaction."""
    from cbpos.core.models import PaymentMethod
    from cbpos.core.services.cart_service import CartService

    # Ensure CASH payment method exists
    pm = test_db.query(PaymentMethod).filter_by(name="CASH").first()
    if not pm:
        test_db.add(PaymentMethod(name="CASH", kind="CASH", is_active=True))
        test_db.commit()

    product = Product(
        barcode=f"BC-ATOMIC-{datetime.now().timestamp()}",
        name_en="Atomic Item",
        unit=Unit(name="Each", abbreviation="ea") if assigned else None,
        price=Decimal("1000.00"),
        cost=Decimal("600.00"),
        stock_qty=Decimal("100.000"),
    )
    test_db.add(product)
    test_db.commit()

    cart = CartService()
    cart.add_item(product, qty=Decimal("1.000"))

    buyer = {
        "name": "Atomic Corp",
        "address": "Colombo 01",
        "tin": "123456789",
    }

    sale = TransactionService.process_sale(
        cart_service=cart,
        payments=[{"method": "CASH", "amount": Decimal("1000.00")}],
        tax_invoice_details=buyer,
    )
    assert sale is not None

    inv = TaxInvoiceService.get_tax_invoice_by_sale_id(sale.id)
    assert inv is not None
    assert inv.lines[0].unit_snapshot == ("ea" if assigned else "pcs")
    assert inv.buyer_name == "Atomic Corp"
    assert inv.total_amount == Decimal("1000.00")


@pytest.mark.parametrize(("abbreviation", "expected"), [("ea", "ea"), ("", "Each")])
def test_issue_later_snapshots_the_selling_unit(test_db, abbreviation, expected):
    sale = _create_sample_sale(test_db)
    product = test_db.get(Product, sale.items[0].product_id)
    product.unit = Unit(name="Each", abbreviation=abbreviation)
    test_db.commit()
    buyer = {"name": "Buyer", "address": "Colombo", "tin": "123456789"}
    invoice = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user_id=sale.user_id)
    assert invoice.lines[0].unit_snapshot == expected
    product.unit.abbreviation = "pc"
    test_db.commit()
    test_db.expire_all()
    assert TaxInvoiceService.get_tax_invoice_by_sale_id(sale.id).lines[0].unit_snapshot == expected


def test_backward_vat_calculation_from_inclusive_mrp(test_db):
    """CB POS prices are VAT-inclusive MRP. TaxInvoiceLine must extract VAT backward, not add it forward."""
    # 1 item at Rs. 1180.00 inclusive of 18% VAT: Net must be Rs. 1000.00, VAT Rs. 180.00, Total Rs. 1180.00
    sale = _create_sample_sale(
        test_db,
        subtotal=Decimal("1180.00"),
        vat=Decimal("180.00"),
        total=Decimal("1180.00"),
    )
    user = test_db.query(User).filter_by(username="tax_user").first()
    buyer = {"name": "Lanka Corp", "address": "Colombo 02", "tin": "123456789"}

    inv = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user.id)
    assert len(inv.lines) == 1
    line = inv.lines[0]
    assert line.total_amount == Decimal("1180.00")
    assert line.net_amount == Decimal("1000.00")
    assert line.vat_amount == Decimal("180.00")
    assert line.net_amount + line.vat_amount == line.total_amount


def test_conflicting_supplier_tin_fails_closed(test_db):
    """If company_tax_id and legacy vat_number/tax_tin conflict, fail closed with an error."""
    ConfigService.set("company_tax_id", "123456789")
    ConfigService.set("vat_number", "987654321")
    try:
        sale = _create_sample_sale(test_db)
        user = test_db.query(User).filter_by(username="tax_user").first()
        buyer = {"name": "Buyer Corp", "address": "Colombo 03", "tin": "111222333"}

        with pytest.raises(ValueError, match="conflicting_supplier_tin"):
            TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user.id)
    finally:
        ConfigService.set("vat_number", "")


def test_missing_sale_date_is_ineligible(test_db):
    """A sale missing a date must be ineligible; it must never fall back to 'now'."""
    sale = _create_sample_sale(test_db)
    with test_db.no_autoflush:
        sale.date = None
        ok, err = TaxInvoiceService.validate_eligibility(sale.id, session=test_db)
        assert not ok
        assert err == "tax_invoice.error_missing_sale_date"
    test_db.rollback()


def test_timezone_aware_and_naive_sale_date_comparison(test_db):
    """Aware and naive dates must normalize before comparison and not raise TypeError."""

    sale = _create_sample_sale(test_db)
    sale.date = datetime.now(UTC) - timedelta(days=5)
    test_db.commit()

    ok, _ = TaxInvoiceService.validate_eligibility(sale.id, session=test_db)
    assert ok is True


def test_unbound_session_fails_clearly():
    """Generating serial on an unbound session must raise RuntimeError, not silently default to SQLite."""
    unbound = Session()
    with pytest.raises(RuntimeError, match="Unbound session"):
        TaxInvoiceService.generate_serial(session=unbound)


def test_serial_overflow_handling(test_db):
    """When sequence exceeds 99999, expand to 6+ digits without wrap-around; fail if >40 chars."""
    now = datetime(2026, 11, 15)
    seq_row = TaxInvoiceSequence(prefix="26NOV_MAIN", last_seq=99999)
    test_db.add(seq_row)
    test_db.commit()

    serial = TaxInvoiceService.generate_serial(issued_at=now, terminal_code="MAIN", session=test_db)
    assert serial == "26NOV_MAIN_100000"
    assert len(serial) <= 40

    # Overly long terminal code that exceeds 40 chars must fail closed
    long_term = "A" * 35
    with pytest.raises(OverflowError, match="40 characters"):
        TaxInvoiceService.generate_serial(issued_at=now, terminal_code=long_term, session=test_db)


def test_issue_artifact_atomic_write_and_state(test_db, tmp_path):
    """issue_artifact must atomically generate PDF, write to destination, update print_count, and audit."""
    sale = _create_sample_sale(test_db)
    user = test_db.query(User).filter_by(username="tax_user").first()
    buyer = {"name": "Lanka Corp", "address": "Colombo 02", "tin": "123456789"}

    inv = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user.id)
    dest_pdf = tmp_path / "exported_tax_inv.pdf"

    # First export: is_original is True
    res1 = TaxInvoiceService.issue_artifact(inv.id, str(dest_pdf), user.id)
    assert res1.is_original is True
    assert res1.print_count == 1
    assert dest_pdf.exists()

    # Second export: is_original is False
    dest_pdf_copy = tmp_path / "exported_tax_inv_copy.pdf"
    res2 = TaxInvoiceService.issue_artifact(inv.id, str(dest_pdf_copy), user.id)
    assert res2.is_original is False
    assert res2.print_count == 2
    assert dest_pdf_copy.exists()


def test_issue_artifact_failure_does_not_consume_original(test_db, tmp_path):
    """If PDF generation or write fails, original state is NOT consumed."""
    sale = _create_sample_sale(test_db)
    user = test_db.query(User).filter_by(username="tax_user").first()
    buyer = {"name": "Lanka Corp", "address": "Colombo 02", "tin": "123456789"}

    inv = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user.id)

    # Invalid path where directory cannot be created (e.g. file as directory)
    dummy_file = tmp_path / "blocker.txt"
    dummy_file.write_text("blocked")
    invalid_dest = dummy_file / "sub" / "out.pdf"

    with pytest.raises((OSError, RuntimeError)):
        TaxInvoiceService.issue_artifact(inv.id, str(invalid_dest), user.id)

    # Verify invoice state was rolled back and ORIGINAL was not consumed
    test_db.refresh(inv)
    assert inv.print_count == 0
    assert inv.original_printed_at is None


def test_issue_926_tax_invoice_includes_batch_and_expiry(test_db):
    """Statutory TaxInvoice snapshot includes batch number and expiry date (D49)."""
    from cbpos.core.models import ProductBatch

    user = test_db.query(User).filter_by(username="tax_user").first()
    prod = Product(
        barcode="TAX-BATCH-01",
        name_en="Insulin Vial",
        price=Decimal("1180.00"),
        cost=Decimal("800.00"),
        stock_qty=Decimal("10.000"),
        tracks_batches=True,
    )
    test_db.add(prod)
    test_db.flush()

    batch = ProductBatch(
        product_id=prod.id,
        batch_no="INS-2028",
        expiry_date=datetime(2028, 6, 30).date(),
        qty_on_hand=Decimal("10.000"),
        mrp=Decimal("1180.00"),
    )
    test_db.add(batch)
    test_db.flush()

    sale = Sale(
        document_number="INV-TAX-BATCH-001",
        date=datetime.now(UTC),
        tax_vat=Decimal("180.00"),
        tax_sscl=Decimal("0.00"),
        total_amount=Decimal("1180.00"),
        net_revenue=Decimal("1000.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=user.id,
    )
    test_db.add(sale)
    test_db.flush()
    test_db.add(
        SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            qty=Decimal("1.000"),
            unit_price=Decimal("1180.00"),
            original_price=Decimal("1180.00"),
            subtotal=Decimal("1180.00"),
            batch_id=batch.id,
        )
    )
    test_db.commit()

    buyer = {"name": "Med Care", "address": "Colombo 07", "tin": "123456789"}
    inv = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, user.id)
    assert len(inv.lines) == 1
    assert "INS-2028" in inv.lines[0].product_name_snapshot
    assert "2028-06-30" in inv.lines[0].product_name_snapshot


@pytest.mark.parametrize(("percent", "sscl"), [(10, False), (0, True), (10, True)])
def test_issue_1125_checkout_invoice_reconciles_to_posted_sale_and_pdf(test_db, tmp_path, percent, sscl):
    import pypdf

    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.tax_invoice_pdf_builder import TaxInvoicePDFBuilder
    from cbpos.core.utils.formatters import format_currency

    ConfigService.set("sscl_registered", sscl)
    cart = CartService()
    for number in (1, 2):
        product = Product(barcode=f"INV-{number}", name_en=f"Item {number}", price=Decimal(500), stock_qty=Decimal(5))
        test_db.add(product)
        test_db.flush()
        cart.add_item(product, qty=Decimal(1))
    test_db.commit()
    if percent:
        cart.restore_cart_discount("PERCENTAGE", Decimal(percent))
    due = Decimal(900 if percent else 1000)
    sale = TransactionService.process_sale(
        cart,
        [{"method": "Cash", "amount": due}],
        tax_invoice_details={"name": "Buyer", "address": "Colombo", "tin": "123456789"},
    )
    invoice = TaxInvoiceService.get_tax_invoice_by_sale_id(sale.id)
    assert bool(sale.tax_sscl) == sscl
    assert invoice.discount_amount == 1000 - due
    assert invoice.net_amount == due - sale.tax_vat
    assert sale.net_revenue == invoice.net_amount - sale.tax_sscl
    assert [line.total_amount for line in invoice.lines] == [due / 2] * 2
    assert sum(line.vat_amount for line in invoice.lines) == sale.tax_vat
    assert sum(line.net_amount for line in invoice.lines) == invoice.net_amount
    assert sum(line.discount_amount for line in invoice.lines) == invoice.discount_amount

    path = tmp_path / "checkout.pdf"
    TaxInvoicePDFBuilder.generate_pdf(invoice, str(path))
    text = " ".join(pypdf.PdfReader(path).pages[0].extract_text().split())
    assert f"Net Liable (Excl. VAT): {format_currency(due - sale.tax_vat)}" in text
    assert f"Output VAT (18%): {format_currency(sale.tax_vat)}" in text
    assert f"TOTAL AMOUNT DUE: {format_currency(due)}" in text
    if percent:
        assert f"Bill Discount: -{format_currency(100)}" in text


def test_issue_1125_late_invoice_combines_loyalty_and_percent_without_taxing_exempt_line(test_db):
    sale = _create_sample_sale(test_db, subtotal=Decimal(500), total=Decimal(850), vat=Decimal("64.83"))
    sale.additional_discount_type = "PERCENTAGE"
    sale.additional_discount_value = Decimal(10)
    sale.loyalty_points_value = Decimal(50)
    sale.tax_sscl = Decimal(20)
    sale.net_revenue = sale.total_amount - sale.tax_vat - sale.tax_sscl
    first = sale.items[0]
    first.qty = Decimal(1)
    first.vat_exempt = False
    test_db.add(
        SaleItem(
            sale_id=sale.id,
            product_id=first.product_id,
            qty=1,
            unit_price=500,
            original_price=500,
            subtotal=500,
            vat_exempt=True,
        )
    )
    test_db.commit()
    test_db.expire_all()
    buyer = {"name": "Buyer", "address": "Colombo", "tin": "123456789"}
    invoice = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, sale.user_id)
    assert invoice.discount_amount == 150
    assert sorted((line.total_amount, line.vat_amount) for line in invoice.lines) == [(425, 0), (425, Decimal("64.83"))]
    assert all(line.discount_amount == 75 for line in invoice.lines)
    assert invoice.net_amount == Decimal("785.17")


def test_issue_1125_one_cent_lines_use_stable_discount_allocation(test_db):
    sale = _create_sample_sale(test_db, subtotal=Decimal("0.01"), total=Decimal("0.05"), vat=Decimal("0.01"))
    sale.additional_discount_type = "FIXED"
    sale.additional_discount_value = Decimal("0.05")
    first = sale.items[0]
    first.qty = Decimal(1)
    first.unit_price = first.original_price = Decimal("0.01")
    for _ in range(9):
        test_db.add(
            SaleItem(
                sale_id=sale.id,
                product_id=first.product_id,
                qty=1,
                unit_price=Decimal("0.01"),
                original_price=Decimal("0.01"),
                subtotal=Decimal("0.01"),
            )
        )
    test_db.commit()
    test_db.expire_all()
    buyer = {"name": "Buyer", "address": "Colombo", "tin": "123456789"}
    invoice = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, sale.user_id)
    lines = sorted(invoice.lines, key=lambda line: line.item_number)
    assert [line.total_amount for line in lines] == [Decimal(0)] * 5 + [Decimal("0.01")] * 5
    assert sum(line.vat_amount for line in lines) == Decimal("0.01")
    assert all(0 <= line.vat_amount <= line.total_amount for line in lines)
    assert all(line.total_amount + line.discount_amount == Decimal("0.01") for line in lines)


def test_issue_1125_inconsistent_sale_cannot_consume_invoice_number(test_db):
    sale = _create_sample_sale(test_db, subtotal=Decimal(100), total=Decimal(150), vat=Decimal(18))
    buyer = {"name": "Buyer", "address": "Colombo", "tin": "123456789"}
    sale_id = sale.id
    user_id = sale.user_id
    with pytest.raises(ValueError, match="invalid_sale_totals"):
        TaxInvoiceService.issue_tax_invoice(sale_id, buyer, user_id)
    assert TaxInvoiceService.get_tax_invoice_by_sale_id(sale_id) is None
    assert test_db.query(TaxInvoiceSequence).count() == 0


@pytest.mark.parametrize(("kind", "value"), [("FIXED", 50), ("PERCENTAGE", 10)])
def test_issue_1125_item_and_bill_discounts_are_printed_once(test_db, tmp_path, kind, value):
    import pypdf

    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.tax_invoice_pdf_builder import TaxInvoicePDFBuilder

    product = Product(barcode="BOTH", name_en="Combined", price=Decimal(500), stock_qty=Decimal(5))
    test_db.add(product)
    test_db.commit()
    cart = CartService()
    cart.add_item(product, qty=Decimal(1))
    cart.restore_line_discount(0, kind, Decimal(value))
    cart.restore_cart_discount("PERCENTAGE", Decimal(10))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal(405)}])
    buyer = {"name": "Buyer", "address": "Colombo", "tin": "123456789"}
    invoice = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, sale.user_id)
    line = invoice.lines[0]
    assert line.discount_amount == 45
    assert line.total_amount == 405
    assert invoice.subtotal_amount == 450
    assert invoice.discount_amount == 45
    path = tmp_path / "combined.pdf"
    TaxInvoicePDFBuilder.generate_pdf(invoice, str(path))
    text = " ".join(pypdf.PdfReader(path).pages[0].extract_text().split())
    from cbpos.core.utils.formatters import format_currency

    assert f"Line subtotal: {format_currency(450)}" in text
    assert f"Bill Discount: -{format_currency(45)}" in text


@pytest.mark.parametrize(
    ("kind", "value", "due", "manual"),
    [
        ("FIXED", "0.20", "0.85", False),
        ("PERCENTAGE", "20", "0.84", False),
        ("PERCENTAGE", "20", "0.84", True),
    ],
)
def test_issue_1125_fractional_lots_keep_posted_subtotals(test_db, kind, value, due, manual):
    from cbpos.core.models import ProductBatch
    from cbpos.core.services.cart_service import CartService

    product = Product(
        name_en="Rice",
        barcode="LOT-1125",
        price=Decimal("1.05"),
        stock_qty=Decimal(1),
        tracks_batches=True,
        is_weighted=True,
    )
    test_db.add(product)
    test_db.flush()
    lots = [ProductBatch(product_id=product.id, batch_no=batch, qty_on_hand=Decimal("0.5")) for batch in ("A", "B")]
    test_db.add_all(lots)
    test_db.commit()
    cart = CartService()
    if manual:
        for lot in lots:
            index = cart.add_item(product, qty=Decimal("0.5"), batch_id=lot.id)
            cart.restore_line_discount(index, kind, Decimal(value))
    else:
        cart.add_item(product, qty=Decimal(1))
        cart.restore_line_discount(0, kind, Decimal(value))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal(due)}])
    buyer = {"name": "Buyer", "address": "Colombo", "tin": "123456789"}
    invoice = TaxInvoiceService.issue_tax_invoice(sale.id, buyer, sale.user_id)
    assert len(invoice.lines) == 2
    assert sum(line.total_amount for line in invoice.lines) == Decimal(due)
    assert sorted(line.total_amount for line in invoice.lines) == sorted(
        item.subtotal for item in test_db.get(Sale, sale.id).items
    )
    assert all(line.discount_amount == 0 for line in invoice.lines)
    assert invoice.discount_amount == 0
