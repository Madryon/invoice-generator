"""20+ deterministic unit tests for invoice text parsing and OCR digit repair."""

from __future__ import annotations

from decimal import Decimal

import pytest

from backend.services.text_parser import (
    normalize_numeric_token,
    parse_decimal_token,
    parse_invoice_text,
    parse_line_text,
)


def test_parse_suffix_2x_with_at_and_amount():
    item = parse_line_text("Widget A   2x   @ $15.00   $30.00")
    assert item is not None
    assert item.description == "Widget A"
    assert item.qty == "2"
    assert item.rate == "15.00"
    assert item.amount == "30.00"
    assert item.needs_review is False


def test_parse_prefix_x2_with_at_and_amount():
    item = parse_line_text("Widget B   x2   @ $15.00   $30.00")
    assert item is not None
    assert item.description == "Widget B"
    assert item.qty == "2"
    assert item.rate == "15.00"
    assert item.amount == "30.00"
    assert item.needs_review is False


def test_parse_leading_2x_expression():
    item = parse_line_text("2x Espresso @ 4.50 9.00")
    assert item is not None
    assert item.description == "Espresso"
    assert item.qty == "2"
    assert item.rate == "4.50"
    assert item.amount == "9.00"
    assert item.needs_review is False


def test_parse_leading_qty_with_unit_and_equals():
    item = parse_line_text("2 pcs Coffee Mug @ ₹120.00 = ₹240.00")
    assert item is not None
    assert item.description == "Coffee Mug"
    assert item.qty == "2"
    assert item.unit == "pcs"
    assert item.rate == "120.00"
    assert item.amount == "240.00"
    assert item.needs_review is False


def test_parse_qty_x_rate_equals_amount():
    item = parse_line_text("Wireless Mouse 2 x 25.00 = 50.00")
    assert item is not None
    assert item.description == "Wireless Mouse"
    assert item.qty == "2"
    assert item.rate == "25.00"
    assert item.amount == "50.00"
    assert item.needs_review is False


def test_parse_at_without_explicit_amount_computes_amount():
    item = parse_line_text("Keyboard 3 @ 40.00")
    assert item is not None
    assert item.description == "Keyboard"
    assert item.qty == "3"
    assert item.rate == "40.00"
    assert item.amount == "120.00"
    assert item.needs_review is False


def test_parse_various_units():
    for unit in ("pcs", "hrs", "kg", "box", "nos"):
        item = parse_line_text(f"Consulting {unit} Item  2 {unit}  @ 100.00  200.00")
        assert item is not None
        assert item.qty == "2"
        assert item.unit == unit
        assert item.amount == "200.00"


def test_parse_currency_symbols_rupee_dollar_euro_pound():
    for sym in ("₹", "$", "€", "£", "Rs."):
        item = parse_line_text(f"Notebook  2  {sym}50.00  {sym}100.00")
        assert item is not None
        assert item.qty == "2"
        assert item.rate == "50.00"
        assert item.amount == "100.00"


def test_parse_western_thousand_separators():
    item = parse_line_text("Enterprise Server  2  1,250.50  2,501.00")
    assert item is not None
    assert item.rate == "1250.50"
    assert item.amount == "2501.00"
    assert item.needs_review is False


def test_parse_indian_thousand_separators():
    item = parse_line_text("Annual Retainer  1  ₹1,23,456.78  ₹1,23,456.78")
    assert item is not None
    assert item.rate == "123456.78"
    assert item.amount == "123456.78"


def test_parse_european_decimal_formats():
    val1, _ = parse_decimal_token("1.234,56")
    val2, _ = parse_decimal_token("12,50")
    assert val1 == Decimal("1234.56")
    assert val2 == Decimal("12.50")


def test_ocr_confusion_o_to_zero_inside_numeric_token():
    item = parse_line_text("Laptop Stand  2 x 15O.00 = 3O0.00")
    assert item is not None
    assert item.rate == "150.00"
    assert item.amount == "300.00"
    assert item.needs_review is False


def test_ocr_confusion_l_and_i_to_one_inside_numeric_token():
    item = parse_line_text("USB Adapter  l2 pcs @ l5.00 = 180.00")
    assert item is not None
    assert item.qty == "12"
    assert item.rate == "15.00"
    assert item.amount == "180.00"
    assert item.needs_review is False


def test_ocr_confusion_s_to_five_inside_numeric_token():
    item = parse_line_text("Soap Bar  2 pcs @ ₹S0.00 = ₹100.00")
    assert item is not None
    assert item.description == "Soap Bar"
    assert item.rate == "50.00"
    assert item.amount == "100.00"


def test_ocr_confusion_never_corrupts_alphabetic_words():
    assert normalize_numeric_token("Oil").text == "Oil"
    assert normalize_numeric_token("Soap").text == "Soap"
    assert normalize_numeric_token("Steel").text == "Steel"
    assert normalize_numeric_token("USB").text == "USB"
    item = parse_line_text("Samsung S20  1 x 500.00 = 500.00")
    assert item is not None
    assert item.description == "Samsung S20"
    item2 = parse_line_text("Olive Oil & Steel Pan  2  250.00  500.00")
    assert item2 is not None
    assert item2.description == "Olive Oil & Steel Pan"


def test_product_name_with_trailing_model_number_preserved():
    item = parse_line_text("iPhone 15   999.00")
    assert item is not None
    assert item.description == "iPhone 15"
    assert item.qty == "1"
    assert item.rate == "999.00"
    assert item.amount == "999.00"


def test_model_s_description_not_parsed_as_qty_5():
    item = parse_line_text("Model S Case 100.00")
    assert item is not None
    assert item.description == "Model S Case"
    assert item.qty == "1"
    assert item.amount == "100.00"


def test_math_mismatch_flags_needs_review_and_reduces_confidence():
    item = parse_line_text("Widget  2 x 15.00 = 35.00")
    assert item is not None
    assert item.needs_review is True
    assert item.confidence <= 0.65
    assert item.computed_amount == "30.00"
    assert item.amount == "35.00"
    assert any("!=" in reason for reason in item.review_reasons)


def test_small_rounding_tolerance_passes_without_review():
    item = parse_line_text("Bulk Cable  3 x 3.33 = 10.00")
    assert item is not None
    assert item.needs_review is False


def test_single_trailing_amount_defaults_qty_to_one():
    item = parse_line_text("Setup & Onboarding Fee   750.00")
    assert item is not None
    assert item.description == "Setup & Onboarding Fee"
    assert item.qty == "1"
    assert item.rate == "750.00"
    assert item.amount == "750.00"


def test_pipe_and_tab_delimited_columns():
    item_pipe = parse_line_text("HDMI Cable | 3 | 12.50 | 37.50")
    item_tab = parse_line_text("Patch Cord\t4\t10.00\t40.00")
    assert item_pipe is not None and item_pipe.description == "HDMI Cable" and item_pipe.amount == "37.50"
    assert item_tab is not None and item_tab.description == "Patch Cord" and item_tab.amount == "40.00"


def test_low_ocr_confidence_flags_needs_review():
    item = parse_line_text("Thermal Paper Roll  2  50.00  100.00", base_confidence=0.60)
    assert item is not None
    assert item.needs_review is True
    assert any("Low OCR confidence" in r for r in item.review_reasons)


def test_ocr_fix_reduces_confidence_relative_to_clean_line():
    clean = parse_line_text("Desk Lamp  1 x 100.00 = 100.00", base_confidence=0.95)
    fixed = parse_line_text("Desk Lamp  1 x 1O0.00 = 1O0.00", base_confidence=0.95)
    assert clean is not None and fixed is not None
    assert fixed.confidence < clean.confidence


def test_multiline_invoice_text_skips_summary_and_extracts_metadata():
    sample = """
    APEX HARDWARE PVT LTD
    Invoice No: INV-2026-88
    Date: 2026-09-14
    Description          Qty    Rate      Amount
    Mechanical Keyboard  2      ₹1,500.00 ₹3,000.00
    Mouse Pad            1      ₹400.00   ₹400.00
    Subtotal: ₹3,400.00
    GST 18%: ₹612.00
    Grand Total: ₹4,012.00
    Thank you for your business!
    """
    items, meta = parse_invoice_text(sample)
    assert len(items) == 2
    assert items[0].description == "Mechanical Keyboard"
    assert items[1].description == "Mouse Pad"
    assert meta.vendor_name == "APEX HARDWARE PVT LTD"
    assert meta.invoice_number == "INV-2026-88"
    assert meta.invoice_date == "2026-09-14"
    assert meta.currency == "INR"
    assert meta.detected_subtotal == "3400.00"
    assert meta.detected_tax == "612.00"
    assert meta.detected_total == "4012.00"


def test_non_item_and_blank_lines_ignored():
    items, _ = parse_invoice_text("\n   \nBill To: John Doe\nTotal: 0.00\n")
    assert items == []


def test_fractional_hours_and_currency_code_prefixes():
    item = parse_line_text("UI Design Sprint  1.5 hrs @ USD 120.00 = USD 180.00")
    assert item is not None
    assert item.qty == "1.5"
    assert item.unit == "hrs"
    assert item.rate == "120.00"
    assert item.amount == "180.00"
    assert item.needs_review is False

    _, meta = parse_invoice_text("Engineering  2 hrs @ EUR 75.00 = EUR 150.00")
    assert meta.currency == "EUR"
