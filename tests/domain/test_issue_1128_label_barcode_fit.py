"""Regression tests for AU14 V11 — Label barcode module width fits narrower of label and printer."""

from decimal import Decimal
from unittest.mock import MagicMock

from cbpos.core.services.label_service import LabelOptions, LabelService
from cbpos.core.utils.barcode import code128_module_count
from cbpos.core.utils.thermal_image import PAPER_DOT_WIDTH


def _make_product(barcode: str, name: str = "Test Item"):
    p = MagicMock()
    p.id = 1
    p.name_en = name
    p.name_si = ""
    p.name_ta = ""
    p.barcode = barcode
    p.price = Decimal("100.00")
    p.get_display_name = lambda lang="en": name
    return p


def test_v11_module_width_fits_narrower_of_label_and_58mm_printer():
    """On a 58mm printer (384 dots), a 58mm label must still fit within 384 dots (not 58*8=464)."""
    prod = _make_product("ITEM-12345678")
    opts = LabelOptions(preset="58mm", width_mm=58.0, height_mm=40.0, paper_width="58mm")
    layout = LabelService.create_layout(prod, opts)

    bc_cmd = next(c for c in layout.commands if c["type"] == "barcode")
    modules = code128_module_count(layout.barcode_payload)
    assert modules * bc_cmd["width"] <= PAPER_DOT_WIDTH["58mm"]
    assert layout.barcode_overflow is False


def test_v11_module_width_fits_narrower_label_on_80mm_printer():
    """On an 80mm printer (576 dots), a 40mm label (320 dots) constrains the module width."""
    prod = _make_product("123456789012")  # even digits -> CODE128 {C
    opts = LabelOptions(preset="40x25", width_mm=40.0, height_mm=25.0, paper_width="80mm")
    layout = LabelService.create_layout(prod, opts)

    bc_cmd = next(c for c in layout.commands if c["type"] == "barcode")
    modules = code128_module_count(layout.barcode_payload)
    assert modules * bc_cmd["width"] <= int(40.0 * 8)
    assert layout.barcode_overflow is False


def test_v11_overflow_barcode_flagged_and_clamped_to_width_1():
    """A barcode too wide even at module width 1 sets barcode_overflow=True and width=1."""
    prod = _make_product("VERY-LONG-SKU-1234567890-ABCDEFGH")
    opts = LabelOptions(preset="40x25", width_mm=40.0, height_mm=25.0, paper_width="58mm")
    layout = LabelService.create_layout(prod, opts)

    bc_cmd = next(c for c in layout.commands if c["type"] == "barcode")
    assert bc_cmd["width"] == 1
    assert layout.barcode_overflow is True
