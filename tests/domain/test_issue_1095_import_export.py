"""Regression tests for #1095 (Batch U2.7): CSV/Excel import, templates & export round-trip."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import (
    AuditLog,
    Category,
    FeatureFlag,
    Permission,
    Product,
    ProductBatch,
    Role,
    StockMovement,
    Supplier,
    Unit,
    User,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.data_export_service import DataExportService
from cbpos.core.services.export_service import ExportService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.import_service import ImportService


def _make_user(db_session, name: str, *, with_edit: bool = True) -> User:
    perm = db_session.query(Permission).filter_by(code=Permissions.INVENTORY_EDIT).first()
    if perm is None:
        perm = Permission(code=Permissions.INVENTORY_EDIT, description="Edit inventory")
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"Role_{name}", access_level=9 if with_edit else 1)
    if with_edit:
        role.permissions.append(perm)
    user = User(username=f"user_{name}", pin_hash="x", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _enable_feature(db_session, name: str, enabled: bool = True) -> None:
    flag = db_session.query(FeatureFlag).filter_by(name=name).first()
    if flag is None:
        flag = FeatureFlag(name=name, enabled=enabled)
        db_session.add(flag)
    else:
        flag.enabled = enabled
    db_session.flush()
    FeatureFlags.invalidate_cache()


@pytest.fixture(autouse=True)
def _reset_feature_flags_cache():
    FeatureFlags.invalidate_cache()
    yield
    FeatureFlags.invalidate_cache()


class TestIssue1095ImportFixes:
    def test_issue_1095_category_and_unit_abbreviation_do_not_crash(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "cat_unit")
        cat = Category(name="Dairy")
        unit = Unit(name="Kilogram", abbreviation="kg")
        db_session.add_all([cat, unit])
        db_session.flush()

        csv_file = tmp_path / "cats.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock,Category,Unit,Reorder Point\n"
            "8905001,Milk Powder,1250.00,1000.00,10,dairy,KG,3\n",
            encoding="utf-8-sig",
        )

        result = ImportService().import_products_from_csv(str(csv_file), acting_user_id=user.id)
        assert result["success"] == 1
        assert result["failed"] == 0
        prod = db_session.query(Product).filter_by(barcode="8905001").one()
        assert prod.category_id == cat.id
        assert prod.unit_id == unit.id
        assert prod.reorder_point == Decimal("3.000")

    def test_issue_1095_create_missing_categories_opt_in(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "new_cat")
        csv_file = tmp_path / "new_cat.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock,Category\n8905002,Soap,150.00,100.00,5,Toiletries\n",
            encoding="utf-8-sig",
        )

        res = ImportService().import_products_from_csv(
            str(csv_file),
            acting_user_id=user.id,
            create_missing_categories=True,
        )
        assert res["success"] == 1
        prod = db_session.query(Product).filter_by(barcode="8905002").one()
        assert prod.category is not None
        assert prod.category.name == "Toiletries"

    def test_issue_1095_fail_closed_auth_and_audit_log(self, db_session, tmp_path: Path):
        prev = AuthService._current_user
        AuthService._current_user = None
        csv_file = tmp_path / "auth.csv"
        csv_file.write_text("Barcode,Name,Price,Cost,Stock\n8905003,Tea,200.00,150.00,2\n", encoding="utf-8")
        try:
            with pytest.raises(PermissionError):
                ImportService().import_products_from_csv(str(csv_file))

            cashier = _make_user(db_session, "cashier_no_edit", with_edit=False)
            with pytest.raises(PermissionError):
                ImportService().import_products_from_csv(str(csv_file), acting_user_id=cashier.id)

            admin = _make_user(db_session, "admin_ok", with_edit=True)
            res = ImportService().import_products_from_csv(str(csv_file), acting_user_id=admin.id)
            assert res["success"] == 1

            prod = db_session.query(Product).filter_by(barcode="8905003").one()
            mv = db_session.query(StockMovement).filter_by(product_id=prod.id).one()
            assert mv.user_id == admin.id

            audit = db_session.query(AuditLog).filter_by(action="PRODUCTS_IMPORTED", user_id=admin.id).first()
            assert audit is not None
        finally:
            AuthService._current_user = prev

    def test_issue_1095_money_cleaning_negative_reorder_and_blank_rows(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "clean")
        csv_file = tmp_path / "clean.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock,Reorder Point\n"
            '8905010,Fancy Tea,"Rs. 1,250.50","1,000.00",4,2\n'
            "8905011,Bad Reorder,100.00,50.00,1,-3\n"
            ",,,,,\n"
            "\n",
            encoding="utf-8-sig",
        )
        res = ImportService().import_products_from_csv(str(csv_file), acting_user_id=user.id)
        assert res["success"] == 1
        assert res["failed"] == 1  # blank rows ignored, only Bad Reorder fails
        prod = db_session.query(Product).filter_by(barcode="8905010").one()
        assert prod.price == Decimal("1250.50")
        assert prod.cost == Decimal("1000.00")

    def test_issue_1095_duplicate_mode_update_preserves_stock_and_cost(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "upsert")
        existing = Product(
            barcode="8905020",
            name_en="Old Name",
            price=Decimal("100.00"),
            cost=Decimal("70.00"),
            stock_qty=Decimal("25.000"),
            reorder_point=Decimal("2.000"),
            is_active=True,
        )
        db_session.add(existing)
        db_session.flush()

        csv_file = tmp_path / "upsert.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock,Reorder Point\n8905020,New Name,140.00,99.00,999,8\n",
            encoding="utf-8-sig",
        )

        # Skip mode leaves product unchanged
        res_skip = ImportService().import_products_from_csv(
            str(csv_file), acting_user_id=user.id, duplicate_mode="skip"
        )
        assert res_skip["skipped"] == 1
        assert res_skip["updated"] == 0
        db_session.refresh(existing)
        assert existing.name_en == "Old Name"
        assert existing.price == Decimal("100.00")

        # Update mode changes details but preserves stock_qty & cost
        res_upd = ImportService().import_products_from_csv(
            str(csv_file), acting_user_id=user.id, duplicate_mode="update"
        )
        assert res_upd["updated"] == 1
        assert res_upd["success"] == 0
        db_session.refresh(existing)
        assert existing.name_en == "New Name"
        assert existing.price == Decimal("140.00")
        assert existing.reorder_point == Decimal("8.000")
        assert existing.stock_qty == Decimal("25.000")
        assert existing.cost == Decimal("70.00")

    def test_issue_1095_xlsx_import_skips_footer_and_handles_float_barcode_and_batch(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "xlsx")
        _enable_feature(db_session, Features.BATCHES, True)
        _enable_feature(db_session, Features.EXPIRY_DATES, True)
        _enable_feature(db_session, Features.UNIT_CONVERSION, True)
        sup = Supplier(company_name="Lanka Distributors")
        u_pcs = Unit(name="Pieces", abbreviation="pcs")
        u_box = Unit(name="Box", abbreviation="box")
        db_session.add_all([sup, u_pcs, u_box])
        db_session.flush()

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Products"
        ws.append(
            [
                "Barcode",
                "Name (English)*",
                "Selling Price*",
                "Cost",
                "Opening Stock",
                "Unit",
                "Purchase Unit",
                "Purchase Factor",
                "Default Supplier",
                "Track Batches",
                "Batch No",
                "Expiry Date (YYYY-MM-DD)",
            ]
        )
        ws.append(
            [
                8901234567890.0,
                "Paracetamol 500mg",
                120.0,
                80.0,
                50,
                "pcs",
                "box",
                10,
                "Lanka Distributors",
                "Yes",
                "LOT-2026-A",
                "2027-06-30",
            ]
        )
        ws.append(["Powered by CB POS — ceybyte.com"])
        xlsx_path = tmp_path / "import.xlsx"
        wb.save(xlsx_path)

        res = ImportService().import_products_from_csv(str(xlsx_path), acting_user_id=user.id)
        assert res["success"] == 1
        assert res["failed"] == 0

        prod = db_session.query(Product).filter_by(barcode="8901234567890").one()
        assert prod.unit_id == u_pcs.id
        assert prod.purchase_unit_id == u_box.id
        assert prod.purchase_factor == Decimal("10.000")
        assert prod.default_supplier_id == sup.id
        assert prod.tracks_batches is True
        batch = db_session.query(ProductBatch).filter_by(product_id=prod.id).one()
        assert batch.batch_no == "LOT-2026-A"
        assert batch.expiry_date == date(2027, 6, 30)

    def test_issue_1095_excel_and_csv_templates_feature_aware(self, db_session, tmp_path: Path):
        _enable_feature(db_session, Features.BATCHES, True)
        _enable_feature(db_session, Features.UNIT_CONVERSION, False)
        cat = Category(name="Beverages")
        unit = Unit(name="Bottle", abbreviation="btl")
        db_session.add_all([cat, unit])
        db_session.flush()

        # CSV template includes enabled Batch column and excludes disabled Purchase Unit
        csv_tpl = ImportService.generate_template(include_enabled_features=True)
        header_line = csv_tpl.splitlines()[0]
        assert "Name (Sinhala)" in header_line
        assert "Category" in header_line
        assert "Track Batches" in header_line
        assert "Purchase Unit" not in header_line

        # XLSX template has Products + Instructions sheets and '@' text format on Barcode
        xlsx_path = tmp_path / "template.xlsx"
        ImportService.generate_excel_template(xlsx_path)
        wb = openpyxl.load_workbook(xlsx_path)
        assert "Products" in wb.sheetnames
        assert "Instructions" in wb.sheetnames
        ws = wb["Products"]
        assert ws["A2"].number_format == "@"
        headers = [cell.value for cell in ws[1]]
        assert "Track Batches" in headers
        assert "Purchase Unit" not in headers

    def test_issue_1095_export_bom_empty_excel_and_round_trip(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "roundtrip")
        cat = Category(name="Grocery")
        unit = Unit(name="Pack", abbreviation="pk")
        db_session.add_all([cat, unit])
        db_session.flush()

        p = Product(
            barcode="8909999",
            name_en="Tea Pack",
            name_si="තේ පැකට්",
            name_ta="தேயிலை",
            price=Decimal("450.00"),
            cost=Decimal("320.00"),
            stock_qty=Decimal("12.000"),
            reorder_point=Decimal("4.000"),
            category_id=cat.id,
            unit_id=unit.id,
            is_active=True,
        )
        db_session.add(p)
        db_session.flush()

        # Export CSV has UTF-8 BOM
        df = DataExportService.get_products_dataframe()
        assert "Name (Sinhala)" in df.columns
        assert "Name (Tamil)" in df.columns
        assert "Reorder Point" in df.columns
        csv_out = tmp_path / "products_export.csv"
        ExportService().export_to_csv(df, str(csv_out))
        assert csv_out.read_bytes().startswith(b"\xef\xbb\xbf")

        # Empty Excel export does not crash on NaN width
        empty_xlsx = tmp_path / "empty.xlsx"
        ExportService().export_to_excel(pd.DataFrame(columns=["Barcode", "Name", "Price"]), str(empty_xlsx))
        assert empty_xlsx.exists()

        # Re-export Excel -> delete product -> re-import Excel preserves SI/TA/category/unit/reorder
        xlsx_out = tmp_path / "products_export.xlsx"
        ExportService().export_to_excel(df, str(xlsx_out))
        db_session.delete(p)
        db_session.flush()

        res = ImportService().import_products_from_csv(str(xlsx_out), acting_user_id=user.id)
        assert res["success"] == 1
        assert res["failed"] == 0
        restored = db_session.query(Product).filter_by(barcode="8909999").one()
        assert restored.name_si == "තේ පැකට්"
        assert restored.name_ta == "தேயிலை"
        assert restored.category_id == cat.id
        assert restored.unit_id == unit.id
        assert restored.reorder_point == Decimal("4.000")

    def test_issue_1095_xlsx_float_precision_and_sample_row_skip(self, db_session, tmp_path: Path):
        user = _make_user(db_session, "float_prec")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Products"
        ws.append(["Barcode", "Name (English)*", "Selling Price*", "Cost", "Opening Stock"])
        ws.append(["SAMPLE-001", "Sample Soap", 150.0, 100.0, 24])
        ws.append(["8907777", "Laptop", 245500.50, 212345.75, 2])
        xlsx_path = tmp_path / "high_value.xlsx"
        wb.save(xlsx_path)

        res = ImportService().import_products_from_csv(str(xlsx_path), acting_user_id=user.id)
        assert res["success"] == 1
        assert res["skipped"] == 1
        assert any("SAMPLE-001" in w for w in res["warnings"])
        assert db_session.query(Product).filter_by(barcode="SAMPLE-001").first() is None
        prod = db_session.query(Product).filter_by(barcode="8907777").one()
        assert prod.price == Decimal("245500.50")
        assert prod.cost == Decimal("212345.75")

    def test_issue_1095_warranty_policy_savepoint_and_update_blank_preservation(self, db_session, tmp_path: Path):
        from cbpos.core.models.warranty import WarrantyPolicy

        perm_w = db_session.query(Permission).filter_by(code=Permissions.WARRANTY_EDIT).first()
        if perm_w is None:
            perm_w = Permission(code=Permissions.WARRANTY_EDIT, description="Edit warranty")
            db_session.add(perm_w)
            db_session.flush()
        user = _make_user(db_session, "warr_import")
        user.role.permissions.append(perm_w)
        wp = WarrantyPolicy(
            name="1 Year Shop",
            warranty_type="SHOP",
            duration=12,
            duration_unit="MONTHS",
            remedy="REPAIR_OR_REPLACE",
            is_active=True,
        )
        db_session.add(wp)
        db_session.flush()

        # Row 1: valid with warranty policy (must set override='POLICY')
        # Row 2: invalid (weighted + REQUIRED serial) -> must fail alone via SAVEPOINT
        csv_file = tmp_path / "warr.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock,Weighted,Serial Mode,Warranty Policy\n"
            "8908881,Power Drill,15000.00,12000.00,3,No,OPTIONAL,1 Year Shop\n"
            "8908882,Rice Bulk,250.00,200.00,10,Yes,REQUIRED,\n",
            encoding="utf-8-sig",
        )
        res = ImportService().import_products_from_csv(str(csv_file), acting_user_id=user.id)
        assert res["success"] == 1
        assert res["failed"] == 1
        p1 = db_session.query(Product).filter_by(barcode="8908881").one()
        assert p1.warranty_override == "POLICY"
        assert p1.warranty_policy_id == wp.id
        assert db_session.query(Product).filter_by(barcode="8908882").first() is None

        # Update with blank Reorder Point / blank Weighted must preserve existing values
        p1.reorder_point = Decimal("7.000")
        p1.is_weighted = False
        p1.price_change_allowed = False
        db_session.flush()

        upd_csv = tmp_path / "upd_blanks.csv"
        upd_csv.write_text(
            "Barcode,Name,Price,Reorder Point,Weighted,Allow Price Change\n8908881,Power Drill Pro,, , , \n",
            encoding="utf-8-sig",
        )
        res_u = ImportService().import_products_from_csv(str(upd_csv), acting_user_id=user.id, duplicate_mode="update")
        assert res_u["updated"] == 1
        db_session.refresh(p1)
        assert p1.name_en == "Power Drill Pro"
        assert p1.price == Decimal("15000.00")
        assert p1.reorder_point == Decimal("7.000")
        assert p1.price_change_allowed is False

    def test_issue_1095_empty_export_headers_and_nonblocking_category_dropdown(self, db_session, tmp_path: Path):
        df = DataExportService.get_products_dataframe()
        assert "Barcode" in df.columns
        assert "Name (Sinhala)" in df.columns

        cat = Category(name="Electronics")
        db_session.add(cat)
        db_session.flush()
        tpl = tmp_path / "tpl_cat.xlsx"
        ImportService.generate_excel_template(tpl)
        import zipfile

        with zipfile.ZipFile(tpl) as zf:
            xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert 'errorStyle="information"' in xml
