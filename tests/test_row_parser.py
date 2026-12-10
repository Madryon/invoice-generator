"""10+ unit tests for spatial OCR row grouping and column detection."""

from __future__ import annotations

from backend.services.row_parser import group_boxes_into_rows


def _box(x1: float, y1: float, x2: float, y2: float, text: str, conf: float = 0.95):
    return {"bbox": [x1, y1, x2, y2], "text": text, "confidence": conf}


def _poly_box(x1: float, y1: float, x2: float, y2: float, text: str, conf: float = 0.9):
    return ([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], text, conf)


def test_empty_detections_returns_empty():
    rows, cols = group_boxes_into_rows([])
    assert rows == []
    assert cols == []


def test_whitespace_only_boxes_filtered():
    rows, _ = group_boxes_into_rows([_box(10, 10, 50, 30, "   "), _box(10, 10, 50, 30, "")])
    assert rows == []


def test_same_line_boxes_within_half_median_height_cluster_together():
    # height = 20 -> threshold = 10 -> y centers 20 and 26 (diff=6 <= 10)
    boxes = [
        _box(10, 10, 100, 30, "Widget A"),
        _box(220, 16, 260, 36, "2"),
        _box(320, 12, 400, 32, "50.00"),
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert len(rows) == 1
    assert rows[0].text == "Widget A  2  50.00"


def test_out_of_order_boxes_sorted_top_to_bottom_and_left_to_right():
    boxes = [
        _box(300, 60, 380, 80, "90.00"),
        _box(10, 60, 120, 80, "Item Two"),
        _box(300, 10, 380, 30, "50.00"),
        _box(10, 10, 120, 30, "Item One"),
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert len(rows) == 2
    assert [b.text for b in rows[0].boxes] == ["Item One", "50.00"]
    assert [b.text for b in rows[1].boxes] == ["Item Two", "90.00"]


def test_boxes_beyond_half_median_height_split_into_separate_rows():
    # height = 20 -> threshold = 10 -> center_y 20 vs 35 (diff=15 > 10)
    boxes = [
        _box(10, 10, 120, 30, "Row 1"),
        _box(10, 25, 120, 45, "Row 2"),
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert len(rows) == 2
    assert rows[0].text == "Row 1"
    assert rows[1].text == "Row 2"


def test_slight_skew_keeps_single_row_grouped():
    # height = 24 -> threshold = 12 -> center_y progresses gently: 112, 116, 120
    boxes = [
        _box(10, 100, 120, 124, "USB Cable"),
        _box(200, 104, 240, 128, "3"),
        _box(310, 108, 390, 132, "12.00"),
        _box(430, 110, 510, 134, "36.00"),
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert len(rows) == 1
    assert len(rows[0].boxes) == 4


def test_median_height_robust_against_tall_title_box():
    boxes = [
        _box(10, 0, 300, 60, "ACME CORP"),  # tall title (h=60)
        _box(10, 80, 120, 100, "Mouse"),     # body h=20
        _box(300, 80, 380, 100, "25.00"),    # body h=20
        _box(10, 112, 120, 132, "Pad"),      # body h=20 (center diff=32 > 10)
        _box(300, 112, 380, 132, "15.00"),   # body h=20
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert len(rows) == 3
    assert rows[1].text == "Mouse  25.00"
    assert rows[2].text == "Pad  15.00"


def test_header_row_detects_columns_and_marks_header():
    boxes = [
        _box(10, 10, 140, 30, "Description"),
        _box(220, 10, 260, 30, "Qty"),
        _box(310, 10, 380, 30, "Rate"),
        _box(430, 10, 520, 30, "Amount"),
        _box(10, 50, 150, 70, "HDMI Cable"),
        _box(230, 50, 250, 70, "2"),
        _box(320, 50, 380, 70, "15.00"),
        _box(440, 50, 520, 70, "30.00"),
    ]
    rows, cols = group_boxes_into_rows(boxes)
    assert len(rows) == 2
    assert rows[0].is_header is True
    assert rows[1].is_header is False
    assert [c.role for c in cols] == ["description", "qty", "rate", "amount"]
    assert rows[1].cells == {
        "description": "HDMI Cable",
        "qty": "2",
        "rate": "15.00",
        "amount": "30.00",
    }


def test_numeric_x_cluster_fallback_without_header():
    boxes = [
        _box(10, 20, 150, 40, "Widget A"),
        _box(250, 20, 280, 40, "2"),
        _box(350, 20, 420, 40, "15.00"),
        _box(460, 20, 530, 40, "30.00"),
        _box(10, 60, 150, 80, "Widget B"),
        _box(250, 60, 280, 80, "3"),
        _box(350, 60, 420, 80, "10.00"),
        _box(460, 60, 530, 80, "30.00"),
    ]
    rows, cols = group_boxes_into_rows(boxes)
    assert [c.role for c in cols] == ["qty", "rate", "amount"]
    assert rows[0].cells["qty"] == "2"
    assert rows[0].cells["rate"] == "15.00"
    assert rows[0].cells["amount"] == "30.00"
    assert rows[0].cells["description"] == "Widget A"


def test_right_aligned_numbers_of_different_widths_cluster_by_xmax():
    # "9.00" (short) vs "1,250.00" (wide) both right-aligned at x_max=530
    boxes = [
        _box(10, 20, 150, 40, "Pen"),
        _box(490, 20, 530, 40, "9.00"),
        _box(10, 60, 150, 80, "Monitor"),
        _box(445, 60, 530, 80, "1,250.00"),
    ]
    rows, cols = group_boxes_into_rows(boxes)
    assert len(cols) == 1
    assert cols[0].role == "amount"
    assert rows[0].cells["amount"] == "9.00"
    assert rows[1].cells["amount"] == "1,250.00"


def test_easyocr_polygon_tuple_format_and_confidence_averaging():
    boxes = [
        _poly_box(10, 10, 120, 30, "Router", 0.80),
        _poly_box(300, 10, 380, 30, "120.00", 1.00),
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert len(rows) == 1
    assert rows[0].text == "Router  120.00"
    assert rows[0].confidence == 0.9


def test_adjacent_words_in_same_column_join_with_single_space():
    boxes = [
        _box(10, 10, 80, 30, "Wireless"),
        _box(88, 10, 150, 30, "Mouse"),   # gap = 8 < 0.9 * 20 = 18
        _box(320, 10, 390, 30, "25.00"),  # gap = 170 >= 18
    ]
    rows, _ = group_boxes_into_rows(boxes)
    assert rows[0].text == "Wireless Mouse  25.00"
