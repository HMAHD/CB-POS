"""Bulk-imports products from CSV and Excel (.xlsx) files into inventory (#1095)."""

from __future__ import annotations

import csv
import inspect
import io
import json
import logging
import math
import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import openpyxl
import xlsxwriter
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Database
from cbpos.core.models import (
    AuditLog,
    Category,
    Product,
    ProductBatch,
    Role,
    Supplier,
    Unit,
    User,
    WarrantyPolicy,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.inventory_service import InventoryService, StaleProductError
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.utils.money import round_money, round_qty
from cbpos.core.utils.paths import ensure_writable_target
from cbpos.core.utils.spreadsheet_safety import XLSX_WRITER_OPTIONS, csv_safe
from cbpos.core.utils.terminal_guard import require_catalog_writable
from cbpos.core.utils.validators import ProductValidator

logger = logging.getLogger(__name__)

_SUPPORTED_SUFFIXES = {".csv", ".xlsx"}
_VALID_SERIAL_MODES = {"OFF", "OPTIONAL", "REQUIRED"}
_TRUE_VALUES = {"true", "yes", "y", "1"}
_FALSE_VALUES = {"false", "no", "n", "0"}
_FOOTER_PREFIX = "powered by cb pos"
_SAMPLE_BARCODES = {"SAMPLE-001", "SAMPLE-002"}
_CURRENCY_PREFIX_RE = re.compile(r"^(?:rs\.?|lkr)\s*", re.IGNORECASE)
_DOT_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_COMMA_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?$")

# Shared export/import header definitions (single source of truth for DataExportService & ImportService).
PRODUCT_EXPORT_HEADERS: dict[str, str] = {
    "barcode": "Barcode",
    "name_en": "Name",
    "name_si": "Name (Sinhala)",
    "name_ta": "Name (Tamil)",
    "price": "Price",
    "cost": "Cost",
    "stock_qty": "Stock",
    "category": "Category",
    "unit": "Unit",
    "reorder_point": "Reorder Point",
    "preferred_qty": "Preferred Qty",
    "default_supplier": "Default Supplier",
    "is_service": "Service Item",
    "is_age_restricted": "Age Restricted",
    "price_change_allowed": "Allow Price Change",
    "purchase_unit": "Purchase Unit",
    "purchase_factor": "Purchase Factor",
    "tracks_batches": "Track Batches",
    "is_weighted": "Weighted",
    "price_changes_often": "Daily Price Board",
    "serial_mode": "Serial Mode",
    "warranty_policy": "Warranty Policy",
}


class ImportError_(Exception):
    """Raised when file-level errors prevent product import."""

    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message
        super().__init__(message or code)


class ImportMappingError(Exception):
    """Raised when column headers cannot be mapped or contain duplicates."""

    def __init__(self, code: str, field: str = "", header: str = "", message: str = ""):
        self.code = code
        self.field = field
        self.header = header
        msg = message or f"Column mapping error ({code}): field='{field}', header='{header}'"
        super().__init__(msg)


CANONICAL_FIELDS: dict[str, set[str]] = {
    "barcode": {"barcode", "code", "sku", "itemcode"},
    "name_en": {"name", "nameen", "nameenglish", "productname", "itemname", "description"},
    "name_si": {"namesi", "namesinhala", "sinhalaname", "sinhala"},
    "name_ta": {"nameta", "nametamil", "tamilname", "tamil"},
    "price": {"price", "sellingprice", "sellprice", "retailprice", "mrp", "saleprice"},
    "cost": {"cost", "costprice", "buyingprice", "purchaseprice", "unitcost"},
    "stock_qty": {"stock", "openingstock", "qty", "quantity", "stockqty", "onhand"},
    "category": {"category", "categoryname"},
    "unit": {"unit", "unitname", "uom"},
    "reorder_point": {"reorderpoint", "reorderlevel", "reorder", "minstock"},
    "preferred_qty": {"preferredqty", "targetstock", "maxstock"},
    "default_supplier": {"defaultsupplier", "supplier", "suppliername", "vendor"},
    "is_weighted": {"isweighted", "weighted", "soldbyweight"},
    "is_service": {"isservice", "service", "serviceitem"},
    "is_age_restricted": {"isagerestricted", "agerestricted", "agerestriction"},
    "price_change_allowed": {"pricechangeallowed", "allowpricechange"},
    "price_changes_often": {"pricechangesoften", "priceboard", "dailyprice", "dailypriceboard"},
    "purchase_unit": {"purchaseunit", "buyunit", "bulkunit"},
    "purchase_factor": {"purchasefactor", "conversionfactor", "unitsperpack"},
    "tracks_batches": {"tracksbatches", "trackbatches", "batchtracked", "batches"},
    "batch_no": {"batchno", "batchnumber", "lotno", "lot"},
    "expiry_date": {"expirydate", "expiry", "expdate", "expirydateyyyymmdd"},
    "serial_mode": {"serialmode", "serialimei", "serialtracking", "imei"},
    "warranty_policy": {"warrantypolicy", "warranty", "defaultwarranty"},
}


def normalize_header(header: str) -> str:
    """Normalize a header string: lowercase, strip, remove spaces, _ - ( ) . *"""
    return re.sub(r"[\s_\-().*]+", "", str(header).strip().lower())


def _clean_cell_text(val: Any) -> str:
    """Convert a CSV/Excel cell value cleanly to string without float barcode artifacts."""
    if val is None:
        return ""
    if isinstance(val, bool):
        return "Yes" if val else "No"
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, float):
        if not math.isfinite(val):
            return str(val)
        if val.is_integer():
            return str(int(val))
        return format(Decimal(str(val)), "f").rstrip("0").rstrip(".")
    if isinstance(val, Decimal):
        return format(val, "f")
    return str(val).strip()


def _clean_barcode(val: str) -> str:
    """Normalize barcode text, stripping trailing '.0' from Excel numeric cells."""
    text = val.strip()
    if re.fullmatch(r"\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def _clean_number(val: str, *, decimal_separator: str = ".") -> str:
    """Strip currency prefixes (Rs./LKR) and validate numeric grouping for the decimal format."""
    if decimal_separator not in (".", ","):
        raise ValueError(f"Unsupported decimal_separator: '{decimal_separator}' (expected '.' or ',').")
    text = _CURRENCY_PREFIX_RE.sub("", val.strip()).strip()
    if not text:
        return ""
    if decimal_separator == ".":
        if "," in text:
            if not _DOT_THOUSANDS_RE.fullmatch(text):
                raise ValueError(
                    f"Ambiguous or invalid number format '{val}'. "
                    "Use dot (.) for decimals and comma (,) only for thousands grouping."
                )
            text = text.replace(",", "")
        return text
    # Comma-decimal format (e.g. "12,50" or "1.250,50")
    if "." in text:
        if not _COMMA_THOUSANDS_RE.fullmatch(text):
            raise ValueError(
                f"Ambiguous or invalid number format '{val}'. "
                "Use comma (,) for decimals and dot (.) only for thousands grouping."
            )
        text = text.replace(".", "")
    if text.count(",") > 1:
        raise ValueError(
            f"Ambiguous or invalid number format '{val}'. "
            "Use comma (,) for decimals and dot (.) only for thousands grouping."
        )
    return text.replace(",", ".")


def _parse_bool(val: str, field_name: str, *, default: bool = False) -> bool:
    """Parse boolean strictly; raises ValueError on unrecognized non-empty text."""
    text = val.strip().lower()
    if not text:
        return default
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ValueError(f"Invalid Yes/No value for {field_name}: '{val}'")


def _parse_date(val: Any) -> date | None:
    """Parse YYYY-MM-DD (or date/datetime) into a date object."""
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid date '{text}' (use YYYY-MM-DD)")


def _require_inventory_edit(session, acting_user_id: int | None) -> int:
    """Fail-closed permission check matching UnitService._require_inventory_edit."""
    effective_actor_id = acting_user_id
    if effective_actor_id is None:
        curr = AuthService.get_current_user()
        if curr:
            effective_actor_id = curr.id

    if effective_actor_id is None:
        raise PermissionError("Permission denied: inventory.edit required")

    user = session.get(User, effective_actor_id, options=[joinedload(User.role).joinedload(Role.permissions)])
    if not user or not PermissionService.user_has_permission(user, Permissions.INVENTORY_EDIT):
        raise PermissionError("Permission denied: inventory.edit required")
    return effective_actor_id


def _is_footer_or_blank_row(row: dict[str, Any]) -> bool:
    """Return True if all cells are blank or row is a CB POS export branding footer."""
    non_empty = [str(v).strip() for v in row.values() if v is not None and str(v).strip()]
    if not non_empty:
        return True
    return len(non_empty) == 1 and non_empty[0].lower().startswith(_FOOTER_PREFIX)


def _is_footer_or_blank_values(values: list[str]) -> bool:
    """Return True if a raw CSV row is blank or a CB POS export branding footer."""
    non_empty = [v.strip() for v in values if v and v.strip()]
    if not non_empty:
        return True
    return len(non_empty) == 1 and non_empty[0].lower().startswith(_FOOTER_PREFIX)


def _enabled_feature_columns(*, include_enabled_features: bool) -> list[tuple[str, str]]:
    """Return ordered list of (field_key, header_label) for template & export."""
    cols: list[tuple[str, str]] = [
        ("barcode", "Barcode"),
        ("name_en", "Name (English)*"),
        ("name_si", "Name (Sinhala)"),
        ("name_ta", "Name (Tamil)"),
        ("price", "Selling Price*"),
        ("cost", "Cost"),
        ("stock_qty", "Opening Stock"),
        ("category", "Category"),
        ("unit", "Unit"),
        ("reorder_point", "Reorder Point"),
        ("preferred_qty", "Preferred Qty"),
        ("default_supplier", "Default Supplier"),
    ]
    if not include_enabled_features:
        return cols

    def _on(flag: str) -> bool:
        try:
            return FeatureFlags.is_on(flag)
        except Exception:
            return False

    if _on(Features.UNIT_CONVERSION):
        cols.extend([("purchase_unit", "Purchase Unit"), ("purchase_factor", "Purchase Factor")])
    if _on(Features.BATCHES) or _on(Features.EXPIRY_DATES):
        cols.append(("tracks_batches", "Track Batches"))
        cols.append(("batch_no", "Batch No"))
        if _on(Features.EXPIRY_DATES):
            cols.append(("expiry_date", "Expiry Date (YYYY-MM-DD)"))
    if _on(Features.WEIGHT_SCALE):
        cols.append(("is_weighted", "Weighted"))
    if _on(Features.PRICE_BOARD):
        cols.append(("price_changes_often", "Daily Price Board"))
    if _on(Features.SERIAL_TRACKING):
        cols.append(("serial_mode", "Serial Mode"))
    if _on(Features.WARRANTY):
        cols.append(("warranty_policy", "Warranty Policy"))
    return cols


def _build_template_sample_rows(headers: list[tuple[str, str]]) -> list[list[Any]]:
    """Return 2 realistic Sri Lankan sample rows matching the requested template columns."""
    samples: list[dict[str, Any]] = [
        {
            "barcode": "SAMPLE-001",
            "name_en": "Sunlight Soap 120g",
            "name_si": "සන්ලයිට් සබන් 120g",
            "name_ta": "சன்லைட் சோப் 120g",
            "price": "150.00",
            "cost": "118.00",
            "stock_qty": "24",
            "category": "",
            "unit": "pcs",
            "reorder_point": "6",
            "preferred_qty": "24",
            "default_supplier": "",
            "purchase_unit": "",
            "purchase_factor": "",
            "tracks_batches": "No",
            "batch_no": "",
            "expiry_date": "",
            "is_weighted": "No",
            "price_changes_often": "No",
            "serial_mode": "OFF",
            "warranty_policy": "",
        },
        {
            "barcode": "SAMPLE-002",
            "name_en": "Anchor Milk Powder 400g",
            "name_si": "ඇන්කර් කිරිපිටි 400g",
            "name_ta": "ஆங்கர் பால்மா 400g",
            "price": "1250.00",
            "cost": "1090.00",
            "stock_qty": "10",
            "category": "",
            "unit": "pk",
            "reorder_point": "3",
            "preferred_qty": "12",
            "default_supplier": "",
            "purchase_unit": "",
            "purchase_factor": "",
            "tracks_batches": "Yes",
            "batch_no": "LOT-001",
            "expiry_date": "2027-06-30",
            "is_weighted": "No",
            "price_changes_often": "No",
            "serial_mode": "OFF",
            "warranty_policy": "",
        },
    ]
    return [[sample.get(key, "") for key, _ in headers] for sample in samples]


class ImportService:
    """Bulk-imports products from CSV or Excel (.xlsx) files into inventory."""

    def __init__(self):
        """Create an InventoryService instance used to create/update imported products."""
        self.inventory_service = InventoryService()

    @staticmethod
    def _validate_file_path(file_path: str, must_exist: bool = True) -> Path:
        """Validate file path existence and supported extension (.csv / .xlsx)."""
        resolved = Path(file_path).resolve()
        if must_exist and not resolved.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        if resolved.suffix.lower() not in _SUPPORTED_SUFFIXES:
            raise ValueError(f"Unsupported file type (expected .csv or .xlsx): {file_path}")
        return resolved

    @staticmethod
    def read_csv_text(file_path: str | Path) -> str:
        """Read CSV file content trying utf-8-sig first, falling back to cp1252."""
        path = Path(file_path)
        try:
            raw_bytes = path.read_bytes()
        except Exception as e:
            raise ImportError_("file_unreadable", str(e)) from e

        if not raw_bytes:
            raise ImportError_("empty", "File is empty")

        try:
            return raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                return raw_bytes.decode("cp1252")
            except UnicodeDecodeError as e:
                raise ImportError_("encoding", f"Unsupported file encoding: {e}") from e

    @classmethod
    def _read_rows(cls, file_path: Path) -> tuple[list[str], list[dict[str, str]]]:
        """Read headers and non-blank data rows from a .csv or .xlsx file."""
        if file_path.suffix.lower() == ".xlsx":
            wb = None
            try:
                wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
                ws = wb["Products"] if "Products" in wb.sheetnames else wb.active
                row_iter = ws.iter_rows(values_only=True)
                header_tuple = next(row_iter, None)
                if not header_tuple:
                    raise ImportError_("no_header", "Excel file has no headers")
                headers = [_clean_cell_text(h) for h in header_tuple]
                while headers and headers[-1] == "":
                    headers.pop()
                if not headers or all(h == "" for h in headers):
                    raise ImportError_("no_header", "Excel file has no headers")

                rows: list[dict[str, str]] = []
                for vals in row_iter:
                    row_dict = {
                        headers[i]: _clean_cell_text(vals[i]) if i < len(vals) else ""
                        for i in range(len(headers))
                        if headers[i]
                    }
                    if not _is_footer_or_blank_row(row_dict):
                        rows.append(row_dict)
                headers = [h for h in headers if h]
                return headers, rows
            except ImportError_:
                raise
            except Exception as e:
                raise ImportError_("file_unreadable", str(e)) from e
            finally:
                if wb is not None:
                    wb.close()

        content = cls.read_csv_text(file_path)
        reader = csv.reader(io.StringIO(content))
        raw_headers = next(reader, None)
        if not raw_headers:
            raise ImportError_("no_header", "CSV file has no headers")
        raw_header_count = len(raw_headers)
        trimmed_headers = [_clean_cell_text(h) for h in raw_headers]
        while trimmed_headers and trimmed_headers[-1] == "":
            trimmed_headers.pop()
        if not trimmed_headers or all(h == "" for h in trimmed_headers):
            raise ImportError_("no_header", "CSV file has no headers")

        trailing_empty_headers = raw_header_count - len(trimmed_headers)
        expected_count = len(trimmed_headers)
        headers = [h for h in trimmed_headers if h]
        rows = []
        data_row_num = 0
        for line_num, raw_vals in enumerate(reader, start=2):
            cleaned_vals = [_clean_cell_text(v) for v in raw_vals]
            if _is_footer_or_blank_values(cleaned_vals):
                continue
            data_row_num += 1
            if trailing_empty_headers > 0:
                trimmed_count = 0
                while (
                    len(cleaned_vals) > expected_count
                    and trimmed_count < trailing_empty_headers
                    and cleaned_vals[-1] == ""
                ):
                    cleaned_vals.pop()
                    trimmed_count += 1
            if len(cleaned_vals) != expected_count:
                raise ImportError_(
                    "column_count_mismatch",
                    f"Row {data_row_num} (line {line_num}) has {len(cleaned_vals)} field(s); "
                    f"expected {expected_count}. Quote values containing commas.",
                )
            row_dict = {trimmed_headers[i]: cleaned_vals[i] for i in range(expected_count) if trimmed_headers[i]}
            if not _is_footer_or_blank_row(row_dict):
                rows.append(row_dict)
        return headers, rows

    @classmethod
    def detect_mapping(cls, fieldnames: list[str]) -> dict[str, str]:
        """Auto-detect mapping from file headers to CB POS field names.

        Raises:
            ImportMappingError("duplicate_column", field, header) if two headers map to the same field.
        """
        field_to_header: dict[str, str] = {}
        mapping: dict[str, str] = {}

        for header in fieldnames:
            norm = normalize_header(header)
            matched_field = None
            for field, aliases in CANONICAL_FIELDS.items():
                if norm in aliases:
                    matched_field = field
                    break

            if matched_field:
                if matched_field in field_to_header:
                    raise ImportMappingError(
                        code="duplicate_column",
                        field=matched_field,
                        header=header,
                        message=(
                            f"Two columns ('{field_to_header[matched_field]}' and '{header}') map to '{matched_field}'."
                        ),
                    )
                field_to_header[matched_field] = header
                mapping[header] = matched_field
            else:
                mapping[header] = "(ignore)"

        return mapping

    @staticmethod
    def validate_mapping(mapping: dict[str, str]) -> None:
        """Validate that no two headers map to the same non-ignored target field."""
        target_to_header: dict[str, str] = {}
        for header, target in mapping.items():
            if target and target not in ("(ignore)", "ignore"):
                if target in target_to_header:
                    raise ImportMappingError(
                        code="duplicate_column",
                        field=target,
                        header=header,
                        message=f"Two columns ('{target_to_header[target]}' and '{header}') map to '{target}'.",
                    )
                target_to_header[target] = header

    def parse_preview(
        self,
        file_path: str,
        max_rows: int = 5,
    ) -> tuple[list[str], dict[str, str], list[dict[str, str]], int]:
        """Parse headers, default mapping, first rows, and total row count for preview."""
        validated_path = self._validate_file_path(file_path)
        headers, rows = self._read_rows(validated_path)
        if not rows:
            raise ImportError_("empty", "The file has no rows")

        try:
            default_mapping = self.detect_mapping(headers)
        except ImportMappingError:
            default_mapping = dict.fromkeys(headers, "(ignore)")

        return headers, default_mapping, rows[:max_rows], len(rows)

    def import_products_from_csv(
        self,
        file_path: str,
        mapping: dict[str, str] | None = None,
        acting_user_id: int | None = None,
        *,
        duplicate_mode: str = "skip",
        create_missing_categories: bool = False,
        skip_sample_rows: bool = True,
        decimal_separator: str = ".",
    ) -> dict[str, Any]:
        """Import products from a CSV or Excel file without progress reporting."""
        return self._import_file(
            file_path,
            progress_callback=None,
            mapping=mapping,
            acting_user_id=acting_user_id,
            duplicate_mode=duplicate_mode,
            create_missing_categories=create_missing_categories,
            skip_sample_rows=skip_sample_rows,
            decimal_separator=decimal_separator,
        )

    def import_products_from_csv_with_progress(
        self,
        file_path: str,
        progress_callback: Callable[..., None] | None = None,
        mapping: dict[str, str] | None = None,
        acting_user_id: int | None = None,
        *,
        duplicate_mode: str = "skip",
        create_missing_categories: bool = False,
        skip_sample_rows: bool = True,
        decimal_separator: str = ".",
    ) -> dict[str, Any]:
        """Import products with a progress callback (accepts 1-arg or 2-arg callable)."""
        return self._import_file(
            file_path,
            progress_callback=progress_callback,
            mapping=mapping,
            acting_user_id=acting_user_id,
            duplicate_mode=duplicate_mode,
            create_missing_categories=create_missing_categories,
            skip_sample_rows=skip_sample_rows,
            decimal_separator=decimal_separator,
        )

    def _import_file(
        self,
        file_path: str,
        progress_callback: Callable[..., None] | None = None,
        mapping: dict[str, str] | None = None,
        acting_user_id: int | None = None,
        *,
        duplicate_mode: str = "skip",
        create_missing_categories: bool = False,
        skip_sample_rows: bool = True,
        decimal_separator: str = ".",
    ) -> dict[str, Any]:
        require_catalog_writable()
        if duplicate_mode not in ("skip", "update"):
            raise ValueError(f"Invalid duplicate_mode: {duplicate_mode}")
        if decimal_separator not in (".", ","):
            raise ValueError(f"Unsupported decimal_separator: '{decimal_separator}' (expected '.' or ',').")

        db_auth = Database()
        with db_auth.get_session() as auth_session:
            effective_user_id = _require_inventory_edit(auth_session, acting_user_id)

        results: dict[str, Any] = {
            "success": 0,
            "updated": 0,
            "failed": 0,
            "skipped": 0,
            "errors": [],
            "warnings": [],
            "failed_rows": [],
        }

        validated_path = self._validate_file_path(file_path)
        effective_decimal_separator = "." if validated_path.suffix.lower() == ".xlsx" else decimal_separator
        headers, rows = self._read_rows(validated_path)
        if not rows:
            raise ImportError_("empty", "The file has no rows")

        if mapping is None:
            active_mapping = self.detect_mapping(headers)
        else:
            self.validate_mapping(mapping)
            active_mapping = mapping

        col_to_field = {
            col: field for col, field in active_mapping.items() if field and field not in ("(ignore)", "ignore")
        }

        two_arg_progress = False
        if progress_callback is not None:
            try:
                params = list(inspect.signature(progress_callback).parameters.values())
                two_arg_progress = len(params) >= 2
            except (TypeError, ValueError):
                two_arg_progress = False

        total_rows = len(rows)
        progress_step = max(1, total_rows // 50)
        auto_barcodes = bool(ConfigService.get("auto_generate_barcodes"))

        def _record_failure(row_num: int, raw_row: dict[str, str], msg: str) -> None:
            results["failed"] += 1
            results["errors"].append(f"Row {row_num}: {msg}")
            failed_copy = dict(raw_row)
            failed_copy["_error"] = msg
            results["failed_rows"].append(failed_copy)

        db = Database()
        with db.get_session() as session:
            for row_num, row in enumerate(rows, start=1):
                if progress_callback is not None and (
                    row_num == 1 or row_num == total_rows or row_num % progress_step == 0
                ):
                    if two_arg_progress:
                        progress_callback(row_num, total_rows)
                    else:
                        progress_callback(row_num)

                mapped: dict[str, str] = {}
                for col, field in col_to_field.items():
                    val = row.get(col)
                    if val is not None:
                        mapped[field] = val.strip()

                barcode = _clean_barcode(mapped.get("barcode", ""))
                name_en = mapped.get("name_en", "").strip()
                name_si = mapped.get("name_si", "").strip() or None
                name_ta = mapped.get("name_ta", "").strip() or None

                if skip_sample_rows and barcode.upper() in _SAMPLE_BARCODES:
                    results["skipped"] += 1
                    results["warnings"].append(f"Row {row_num}: Skipped template sample row '{barcode}'.")
                    continue

                if not name_en:
                    _record_failure(row_num, row, "Product name is required.")
                    continue
                if not barcode and not auto_barcodes:
                    _record_failure(row_num, row, "Barcode and product name are required.")
                    continue
                if len(barcode) > 50:
                    _record_failure(row_num, row, "Barcode must be 50 characters or fewer.")
                    continue
                if len(name_en) > 200 or (name_si and len(name_si) > 200) or (name_ta and len(name_ta) > 200):
                    _record_failure(row_num, row, "Product name must be 200 characters or fewer.")
                    continue

                existing = session.scalar(select(Product).where(Product.barcode == barcode)) if barcode else None
                if existing and not existing.is_active:
                    results["warnings"].append(f"Row {row_num}: Barcode '{barcode}' matches an inactive product.")
                if existing and duplicate_mode == "skip":
                    results["skipped"] += 1
                    continue

                try:
                    price_str = _clean_number(mapped.get("price", ""), decimal_separator=effective_decimal_separator)
                    cost_str = _clean_number(mapped.get("cost", ""), decimal_separator=effective_decimal_separator)
                    stock_str = _clean_number(
                        mapped.get("stock_qty", ""), decimal_separator=effective_decimal_separator
                    )
                    reorder_str = _clean_number(
                        mapped.get("reorder_point", ""), decimal_separator=effective_decimal_separator
                    )
                    preferred_str = _clean_number(
                        mapped.get("preferred_qty", ""), decimal_separator=effective_decimal_separator
                    )
                    factor_str = _clean_number(
                        mapped.get("purchase_factor", ""), decimal_separator=effective_decimal_separator
                    )

                    price = round_money(Decimal(price_str)) if price_str else (None if existing else Decimal("0.00"))
                    cost = round_money(Decimal(cost_str)) if cost_str else Decimal("0.00")
                    stock = round_qty(Decimal(stock_str)) if stock_str else Decimal("0.000")
                    reorder_point = (
                        round_qty(Decimal(reorder_str)) if reorder_str else (None if existing else Decimal("0.000"))
                    )
                    preferred_qty = round_qty(Decimal(preferred_str)) if preferred_str else None
                    purchase_factor = round_qty(Decimal(factor_str)) if factor_str else None
                except ValueError as e:
                    _record_failure(row_num, row, str(e))
                    continue
                except InvalidOperation:
                    _record_failure(row_num, row, "Invalid number for price, cost, stock, or quantity.")
                    continue

                if reorder_point is not None and reorder_point < 0:
                    _record_failure(row_num, row, "Reorder point cannot be negative.")
                    continue
                if preferred_qty is not None and preferred_qty < 0:
                    _record_failure(row_num, row, "Preferred quantity cannot be negative.")
                    continue
                if purchase_factor is not None and purchase_factor <= 0:
                    _record_failure(row_num, row, "Purchase factor must be greater than 0.")
                    continue

                try:
                    is_weighted = (
                        _parse_bool(mapped["is_weighted"], "Weighted")
                        if mapped.get("is_weighted", "").strip()
                        else None
                    )
                    is_service = (
                        _parse_bool(mapped["is_service"], "Service") if mapped.get("is_service", "").strip() else None
                    )
                    is_age_restricted = (
                        _parse_bool(mapped["is_age_restricted"], "Age Restricted")
                        if mapped.get("is_age_restricted", "").strip()
                        else None
                    )
                    price_change_allowed = (
                        _parse_bool(mapped["price_change_allowed"], "Price Change Allowed", default=True)
                        if mapped.get("price_change_allowed", "").strip()
                        else None
                    )
                    price_changes_often = (
                        _parse_bool(mapped["price_changes_often"], "Daily Price Board")
                        if mapped.get("price_changes_often", "").strip()
                        else None
                    )
                    tracks_batches = (
                        _parse_bool(mapped["tracks_batches"], "Track Batches")
                        if mapped.get("tracks_batches", "").strip()
                        else None
                    )
                    expiry_date = _parse_date(mapped.get("expiry_date")) if mapped.get("expiry_date") else None
                except ValueError as e:
                    _record_failure(row_num, row, str(e))
                    continue

                category_name = mapped.get("category", "").strip()
                if len(category_name) > 100:
                    _record_failure(row_num, row, "Category name must be 100 characters or fewer.")
                    continue

                batch_no = mapped.get("batch_no", "").strip() or None
                if batch_no and len(batch_no) > 50:
                    _record_failure(row_num, row, "Batch number must be 50 characters or fewer.")
                    continue

                effective_is_service = is_service if is_service is not None else False
                effective_tracks_batches = tracks_batches if tracks_batches is not None else False
                if (
                    not existing
                    and not effective_is_service
                    and stock > 0
                    and (batch_no or expiry_date)
                    and not effective_tracks_batches
                ):
                    _record_failure(
                        row_num,
                        row,
                        "Row has opening stock and batch/expiry details, but 'Track Batches' is not set to Yes.",
                    )
                    continue

                serial_mode = None
                if mapped.get("serial_mode"):
                    serial_mode = mapped["serial_mode"].strip().upper()
                    if serial_mode not in _VALID_SERIAL_MODES:
                        _record_failure(row_num, row, f"Invalid Serial Mode '{serial_mode}' (OFF/OPTIONAL/REQUIRED).")
                        continue

                product_data: dict[str, Any] = {"name_en": name_en}
                if price is not None:
                    product_data["price"] = price
                if reorder_point is not None:
                    product_data["reorder_point"] = reorder_point
                if barcode:
                    product_data["barcode"] = barcode
                if name_si is not None:
                    product_data["name_si"] = name_si
                if name_ta is not None:
                    product_data["name_ta"] = name_ta
                if preferred_qty is not None:
                    product_data["preferred_qty"] = preferred_qty
                if purchase_factor is not None:
                    product_data["purchase_factor"] = purchase_factor
                if is_weighted is not None:
                    product_data["is_weighted"] = is_weighted
                if is_service is not None:
                    product_data["is_service"] = is_service
                if is_age_restricted is not None:
                    product_data["is_age_restricted"] = is_age_restricted
                if price_change_allowed is not None:
                    product_data["price_change_allowed"] = price_change_allowed
                if price_changes_often is not None:
                    product_data["price_changes_often"] = price_changes_often
                if tracks_batches is not None:
                    product_data["tracks_batches"] = tracks_batches
                if serial_mode is not None:
                    product_data["serial_mode"] = serial_mode

                if not existing:
                    product_data["cost"] = cost
                    product_data["stock_qty"] = stock
                    product_data["is_active"] = True

                val_errors = ProductValidator.validate_product_data(
                    {
                        "name_en": name_en,
                        "price": price if price is not None else existing.price,
                        "cost": cost if not existing else existing.cost,
                        "stock_qty": stock if not existing else existing.stock_qty,
                    }
                )
                if val_errors:
                    _record_failure(row_num, row, "; ".join(val_errors))
                    continue

                if category_name:
                    cat = session.scalar(select(Category).where(func.lower(Category.name) == category_name.lower()))
                    if not cat and create_missing_categories:
                        cat = Category(name=category_name)
                        session.add(cat)
                        session.flush()
                    if cat:
                        product_data["category_id"] = cat.id
                    else:
                        results["warnings"].append(f"Row {row_num}: Category '{category_name}' not found (skipped).")

                unit_name = mapped.get("unit", "").strip()
                if unit_name:
                    u = session.scalar(
                        select(Unit).where(
                            or_(
                                func.lower(Unit.name) == unit_name.lower(),
                                func.lower(Unit.abbreviation) == unit_name.lower(),
                            )
                        )
                    )
                    if u:
                        product_data["unit_id"] = u.id
                    else:
                        results["warnings"].append(f"Row {row_num}: Unit '{unit_name}' not found (skipped).")

                pu_name = mapped.get("purchase_unit", "").strip()
                if pu_name:
                    pu = session.scalar(
                        select(Unit).where(
                            or_(
                                func.lower(Unit.name) == pu_name.lower(),
                                func.lower(Unit.abbreviation) == pu_name.lower(),
                            )
                        )
                    )
                    if pu:
                        product_data["purchase_unit_id"] = pu.id
                    else:
                        results["warnings"].append(f"Row {row_num}: Purchase Unit '{pu_name}' not found (skipped).")

                sup_name = mapped.get("default_supplier", "").strip()
                if sup_name:
                    sup = session.scalar(select(Supplier).where(func.lower(Supplier.company_name) == sup_name.lower()))
                    if sup:
                        product_data["default_supplier_id"] = sup.id
                    else:
                        results["warnings"].append(f"Row {row_num}: Supplier '{sup_name}' not found (skipped).")

                wp_name = mapped.get("warranty_policy", "").strip()
                if wp_name:
                    wp = session.scalar(
                        select(WarrantyPolicy).where(
                            func.lower(WarrantyPolicy.name) == wp_name.lower(),
                            WarrantyPolicy.is_active.is_(True),
                        )
                    )
                    if wp:
                        product_data["warranty_override"] = "POLICY"
                        product_data["warranty_policy_id"] = wp.id
                    else:
                        results["warnings"].append(
                            f"Row {row_num}: Active Warranty Policy '{wp_name}' not found (skipped)."
                        )

                try:
                    with session.begin_nested():
                        if existing:
                            # Update details only — preserve stock_qty and cost (#862 / D60).
                            self.inventory_service.update_product(
                                existing.id,
                                product_data,
                                user_id=effective_user_id,
                                session=session,
                            )
                            results["updated"] += 1
                        else:
                            created = self.inventory_service.create_product(
                                product_data,
                                user_id=effective_user_id,
                                session=session,
                            )
                            if (batch_no or expiry_date) and created.is_service:
                                results["warnings"].append(
                                    f"Row {row_num}: Batch/expiry ignored for service item '{name_en}'."
                                )
                            elif created.tracks_batches and stock > 0 and (batch_no or expiry_date):
                                batch = session.scalar(
                                    select(ProductBatch)
                                    .where(ProductBatch.product_id == created.id)
                                    .order_by(ProductBatch.id.desc())
                                )
                                if batch is not None:
                                    batch.batch_no = batch_no
                                    batch.expiry_date = expiry_date
                                    batch.mrp = price
                                    batch.cost = cost
                                    session.flush()
                            results["success"] += 1
                except (ValueError, IntegrityError, StaleProductError) as e:
                    _record_failure(row_num, row, str(e))
                    continue

            session.add(
                AuditLog(
                    user_id=effective_user_id,
                    action="PRODUCTS_IMPORTED",
                    event_type="INVENTORY",
                    details=json.dumps(
                        {
                            "file": validated_path.name,
                            "duplicate_mode": duplicate_mode,
                            "create_missing_categories": create_missing_categories,
                            "success": results["success"],
                            "updated": results["updated"],
                            "skipped": results["skipped"],
                            "failed": results["failed"],
                        }
                    ),
                )
            )
            session.commit()

        return results

    @staticmethod
    def generate_template(*, include_enabled_features: bool = True) -> str:
        """Return CSV template content (no BOM; callers write with encoding='utf-8-sig')."""
        cols = _enabled_feature_columns(include_enabled_features=include_enabled_features)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow([label for _, label in cols])
        for row in _build_template_sample_rows(cols):
            writer.writerow(row)
        return buf.getvalue()

    @staticmethod
    def generate_excel_template(filepath: str | Path, *, include_enabled_features: bool = True) -> Path:
        """Generate a beginner-friendly, feature-aware Excel (.xlsx) import template."""
        target = ensure_writable_target(str(filepath))
        cols = _enabled_feature_columns(include_enabled_features=include_enabled_features)
        samples = _build_template_sample_rows(cols)

        categories: list[str] = []
        units: list[str] = []
        suppliers: list[str] = []
        policies: list[str] = []
        try:
            db = Database()
            with db.get_session() as session:
                categories = list(session.scalars(select(Category.name).order_by(Category.name)).all())
                units = list(
                    session.scalars(select(Unit.abbreviation).where(Unit.is_active.is_(True)).order_by(Unit.name)).all()
                )
                suppliers = list(
                    session.scalars(
                        select(Supplier.company_name)
                        .where(Supplier.is_active.is_(True))
                        .order_by(Supplier.company_name)
                    ).all()
                )
                policies = list(
                    session.scalars(
                        select(WarrantyPolicy.name)
                        .where(WarrantyPolicy.is_active.is_(True))
                        .order_by(WarrantyPolicy.name)
                    ).all()
                )
        except Exception as e:
            logger.warning("Could not populate Excel template dropdown lists: %s", e)

        wb = xlsxwriter.Workbook(str(target), XLSX_WRITER_OPTIONS)
        try:
            ws = wb.add_worksheet("Products")
            ws_help = wb.add_worksheet("Instructions")
            ws_lists = wb.add_worksheet("_Lists")
            ws_lists.hide()

            hdr_fmt = wb.add_format(
                {"bold": True, "bg_color": "#0D6EFD", "font_color": "#FFFFFF", "border": 1, "valign": "vcenter"}
            )
            req_hdr_fmt = wb.add_format(
                {"bold": True, "bg_color": "#198754", "font_color": "#FFFFFF", "border": 1, "valign": "vcenter"}
            )
            text_fmt = wb.add_format({"num_format": "@"})
            money_fmt = wb.add_format({"num_format": "#,##0.00"})
            date_fmt = wb.add_format({"num_format": "yyyy-mm-dd"})
            title_fmt = wb.add_format({"bold": True, "font_size": 14})
            bold_fmt = wb.add_format({"bold": True})

            ws.freeze_panes(1, 0)
            ws.set_row(0, 24)

            # Write hidden lookup lists
            list_ranges: dict[str, str] = {}
            for col_idx, (list_name, values) in enumerate(
                [
                    ("category", categories),
                    ("unit", units),
                    ("supplier", suppliers),
                    ("warranty_policy", policies),
                    ("bool", ["Yes", "No"]),
                    ("serial_mode", ["OFF", "OPTIONAL", "REQUIRED"]),
                ]
            ):
                if values:
                    ws_lists.write_column(0, col_idx, values)
                    col_letter = xlsxwriter.utility.xl_col_to_name(col_idx)
                    list_ranges[list_name] = f"=_Lists!${col_letter}$1:${col_letter}${len(values)}"

            max_data_row = 1000
            for c_idx, (key, label) in enumerate(cols):
                is_req = label.endswith("*")
                ws.write(0, c_idx, label, req_hdr_fmt if is_req else hdr_fmt)
                width = max(len(label) + 4, 16)
                if key == "barcode":
                    ws.set_column(c_idx, c_idx, 20, text_fmt)
                elif key in ("price", "cost"):
                    ws.set_column(c_idx, c_idx, 15, money_fmt)
                elif key == "expiry_date":
                    ws.set_column(c_idx, c_idx, 22, date_fmt)
                else:
                    ws.set_column(c_idx, c_idx, width)

                # Attach Excel dropdown validations where applicable
                src = None
                if key == "category":
                    src = list_ranges.get("category")
                elif key in ("unit", "purchase_unit"):
                    src = list_ranges.get("unit")
                elif key == "default_supplier":
                    src = list_ranges.get("supplier")
                elif key == "warranty_policy":
                    src = list_ranges.get("warranty_policy")
                elif key in (
                    "tracks_batches",
                    "is_weighted",
                    "is_service",
                    "is_age_restricted",
                    "price_change_allowed",
                    "price_changes_often",
                ):
                    src = list_ranges.get("bool")
                elif key == "serial_mode":
                    src = list_ranges.get("serial_mode")

                if src:
                    validation_opts: dict[str, Any] = {
                        "validate": "list",
                        "source": src,
                        "ignore_blank": True,
                    }
                    if key == "category":
                        validation_opts["error_type"] = "information"
                    ws.data_validation(1, c_idx, max_data_row, c_idx, validation_opts)

            for r_idx, sample_row in enumerate(samples, start=1):
                for c_idx, (key, _label) in enumerate(cols):
                    val = sample_row[c_idx]
                    if key == "barcode":
                        ws.write_string(r_idx, c_idx, str(val), text_fmt)
                    elif key in ("price", "cost") and val != "":
                        ws.write_number(r_idx, c_idx, Decimal(str(val)), money_fmt)
                    else:
                        ws.write(r_idx, c_idx, val)

            # Sheet 2: Beginner-friendly Instructions
            ws_help.set_column(0, 0, 28)
            ws_help.set_column(1, 1, 72)
            ws_help.write(0, 0, "CB POS — Product Import Instructions", title_fmt)
            help_rows = [
                ("1. Start on 'Products' sheet", "Green headers (*) are required. Blue headers are optional."),
                (
                    "2. Delete or overwrite samples",
                    "Rows 2-3 (SAMPLE-001, SAMPLE-002) are examples only. Replace them with your real products.",
                ),
                (
                    "3. Barcode column",
                    "Formatted as Text so long 13-digit barcodes are never turned into 8.90E+12. Leave blank only if Auto-Generate Barcodes is enabled in Settings → System.",
                ),
                ("4. Sinhala / Tamil names", "Type Sinhala/Tamil directly in Excel — .xlsx preserves Unicode safely."),
                (
                    "5. Category & Unit dropdowns",
                    "Pick from your shop's existing lists, or tick 'Create missing categories' during import.",
                ),
                (
                    "6. Updating existing products",
                    "Keep the same Barcode and choose 'Update details' during import. Stock and Cost are preserved safely.",
                ),
                (
                    "7. Dates & Yes/No columns",
                    "Use YYYY-MM-DD (e.g., 2027-06-30) for Expiry Date and Yes / No for toggle columns.",
                ),
            ]
            for idx, (heading, detail) in enumerate(help_rows, start=2):
                ws_help.write(idx, 0, heading, bold_fmt)
                ws_help.write(idx, 1, detail)
        finally:
            wb.close()

        return target

    @staticmethod
    def export_failed_rows_csv(failed_rows: list[dict[str, Any]], filepath: str | Path) -> Path:
        """Write failed import rows with an Error column to a UTF-8 BOM CSV file."""
        target = ensure_writable_target(str(filepath))
        headers: list[str] = []
        for row in failed_rows:
            for k in row:
                if k not in ("_error", "Error") and k not in headers:
                    headers.append(k)
        headers.append("Error")

        with open(target, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([csv_safe(h) for h in headers])
            for row in failed_rows:
                vals = [row.get(h, "") for h in headers[:-1]] + [row.get("_error", "")]
                writer.writerow([csv_safe(v) for v in vals])
        return target
