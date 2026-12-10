"""Spatial OCR row grouping and column layout detection."""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from typing import Any, Sequence


HEADER_KEYWORDS: dict[str, set[str]] = {
    "description": {
        "item",
        "items",
        "description",
        "desc",
        "particulars",
        "product",
        "service",
        "services",
        "goods",
        "details",
        "name",
    },
    "qty": {"qty", "quantity", "qnty", "nos", "units", "pcs", "count"},
    "rate": {"rate", "price", "unit price", "unit rate", "unit cost", "mrp", "cost"},
    "amount": {
        "amount",
        "amt",
        "total",
        "line total",
        "value",
        "net",
        "net amount",
        "subtotal",
    },
    "tax": {"tax", "gst", "vat", "cgst", "sgst", "igst"},
}

_NUMERIC_CELL_RE = re.compile(
    r"^\s*(?:[₹$€£]|Rs\.?|INR|USD|EUR|GBP)?\s*[+-]?[\dOlISs|.,]+(?:\s*[xX*])?"
    r"(?:\s*(?:pcs|pc|nos|hrs|hr|kg|g|ml|l|ea|units?|box|pack))?\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class OcrBox:
    text: str
    confidence: float
    x_min: float
    y_min: float
    x_max: float
    y_max: float

    @property
    def width(self) -> float:
        return max(1.0, self.x_max - self.x_min)

    @property
    def height(self) -> float:
        return max(1.0, self.y_max - self.y_min)

    @property
    def center_x(self) -> float:
        return (self.x_min + self.x_max) * 0.5

    @property
    def center_y(self) -> float:
        return (self.y_min + self.y_max) * 0.5


@dataclass(frozen=True)
class ColumnSpan:
    role: str  # description | qty | rate | amount | tax
    x_min: float
    center_x: float
    x_max: float


@dataclass
class GroupedRow:
    row_index: int
    boxes: list[OcrBox]
    text: str
    confidence: float
    is_header: bool = False
    cells: dict[str, str] = field(default_factory=dict)


def normalize_ocr_box(raw: Any) -> OcrBox | None:
    """Convert EasyOCR / dict / 4-point polygon / 4-float bbox input into OcrBox."""
    if isinstance(raw, OcrBox):
        return raw if raw.text.strip() else None

    if hasattr(raw, "bbox") and hasattr(raw, "text") and hasattr(raw, "confidence"):
        bbox = raw.bbox
        text = str(raw.text).strip()
        conf = float(raw.confidence)
    elif isinstance(raw, dict):
        bbox = raw.get("bbox")
        text = str(raw.get("text", "")).strip()
        conf = float(raw.get("confidence", 1.0))
    elif isinstance(raw, (tuple, list)) and len(raw) == 3:
        bbox, raw_text, raw_conf = raw
        text = str(raw_text).strip()
        conf = float(raw_conf)
    else:
        raise ValueError(f"Unsupported OCR box format: {raw!r}")

    if not text:
        return None

    if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and isinstance(bbox[0], (int, float)):
        x_min, y_min, x_max, y_max = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    elif isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        xs = [float(pt[0]) for pt in bbox]
        ys = [float(pt[1]) for pt in bbox]
        x_min, x_max = min(xs), max(xs)
        y_min, y_max = min(ys), max(ys)
    else:
        raise ValueError(f"Unsupported bbox geometry: {bbox!r}")

    return OcrBox(
        text=text,
        confidence=min(1.0, max(0.0, conf)),
        x_min=x_min,
        y_min=y_min,
        x_max=x_max,
        y_max=y_max,
    )


def _match_header_role(text: str) -> str | None:
    cleaned = re.sub(r"[.:/#()%]+", " ", text.lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return None
    for role, keywords in HEADER_KEYWORDS.items():
        if cleaned in keywords:
            return role
    # Check multi-word partial tokens for headers like "Unit Price" or "Qty."
    tokens = cleaned.split()
    if len(tokens) <= 3:
        for role, keywords in HEADER_KEYWORDS.items():
            if any(tok in keywords for tok in tokens):
                return role
    return None


def _is_numeric_cell(text: str) -> bool:
    s = text.strip()
    if not s or not re.search(r"\d", s):
        return False
    return bool(_NUMERIC_CELL_RE.match(s))


def _detect_columns_from_header(rows: list[list[OcrBox]]) -> tuple[int | None, list[ColumnSpan]]:
    for idx, row in enumerate(rows):
        matched: list[ColumnSpan] = []
        seen_roles: set[str] = set()
        for box in row:
            role = _match_header_role(box.text)
            if role and role not in seen_roles:
                seen_roles.add(role)
                matched.append(
                    ColumnSpan(
                        role=role,
                        x_min=box.x_min,
                        center_x=box.center_x,
                        x_max=box.x_max,
                    )
                )
        # Require at least two header columns including amount or qty/rate
        if len(matched) >= 2 and (
            "amount" in seen_roles or ("qty" in seen_roles and "rate" in seen_roles) or "description" in seen_roles
        ):
            matched.sort(key=lambda c: c.center_x)
            return idx, matched
    return None, []


def _cluster_numeric_x_columns(
    rows: list[list[OcrBox]], median_height: float
) -> list[ColumnSpan]:
    """Fallback column detection by clustering x-positions of numeric/money cells."""
    numeric_boxes: list[OcrBox] = []
    max_x = 0.0
    for row in rows:
        for box in row:
            max_x = max(max_x, box.x_max)
            if _is_numeric_cell(box.text):
                numeric_boxes.append(box)

    if not numeric_boxes:
        return []

    x_tol = max(median_height * 2.0, max_x * 0.05)
    # Sort right-to-left by x_max/center_x to cluster right-aligned monetary columns first
    sorted_boxes = sorted(numeric_boxes, key=lambda b: b.center_x)
    clusters: list[list[OcrBox]] = []

    for box in sorted_boxes:
        placed = False
        for cluster in clusters:
            mean_cx = sum(b.center_x for b in cluster) / len(cluster)
            mean_xmax = sum(b.x_max for b in cluster) / len(cluster)
            overlap_x = min(box.x_max, max(b.x_max for b in cluster)) - max(
                box.x_min, min(b.x_min for b in cluster)
            )
            if (
                abs(box.center_x - mean_cx) <= x_tol
                or abs(box.x_max - mean_xmax) <= x_tol * 0.75
                or overlap_x > 0
            ):
                cluster.append(box)
                placed = True
                break
        if not placed:
            clusters.append([box])

    # Keep clusters ordered left-to-right
    clusters.sort(key=lambda cl: sum(b.center_x for b in cl) / len(cl))
    if not clusters:
        return []

    # Map rightmost clusters to amount / rate / qty
    spans: list[ColumnSpan] = []
    count = len(clusters)
    if count >= 3:
        role_tail = ["qty", "rate", "amount"]
        selected = clusters[-3:]
    elif count == 2:
        # Distinguish qty vs rate for the second-rightmost cluster
        left_cluster = clusters[0]
        has_decimal = any("." in b.text or "," in b.text for b in left_cluster)
        role_tail = ["rate" if has_decimal else "qty", "amount"]
        selected = clusters
    else:
        role_tail = ["amount"]
        selected = clusters

    for role, cl in zip(role_tail, selected):
        spans.append(
            ColumnSpan(
                role=role,
                x_min=min(b.x_min for b in cl),
                center_x=sum(b.center_x for b in cl) / len(cl),
                x_max=max(b.x_max for b in cl),
            )
        )
    return spans


def _assign_cells(
    row: list[OcrBox], columns: list[ColumnSpan], median_height: float
) -> dict[str, str]:
    if not columns:
        return {}

    numeric_cols = [c for c in columns if c.role != "description"]
    desc_col = next((c for c in columns if c.role == "description"), None)
    first_num_x = min((c.x_min for c in numeric_cols), default=float("inf"))

    assigned: dict[str, list[str]] = {}
    tol = max(median_height * 1.8, 24.0)

    for box in row:
        # Prefer explicit horizontal overlap or close right-alignment for numeric columns
        best_col: ColumnSpan | None = None
        best_dist = float("inf")

        for col in numeric_cols:
            overlap = min(box.x_max, col.x_max + tol * 0.35) - max(box.x_min, col.x_min - tol * 0.35)
            dist = min(abs(box.center_x - col.center_x), abs(box.x_max - col.x_max))
            if overlap >= 0 or dist <= tol:
                if dist < best_dist:
                    best_dist = dist
                    best_col = col

        if best_col is not None and (_is_numeric_cell(box.text) or best_dist <= tol * 0.6):
            assigned.setdefault(best_col.role, []).append(box.text)
        elif desc_col is not None or box.center_x < first_num_x:
            assigned.setdefault("description", []).append(box.text)
        else:
            # Nearest column fallback
            nearest = min(columns, key=lambda c: abs(box.center_x - c.center_x))
            assigned.setdefault(nearest.role, []).append(box.text)

    return {role: " ".join(parts).strip() for role, parts in assigned.items() if parts}


def _join_row_boxes(row: list[OcrBox], median_height: float) -> str:
    if not row:
        return ""
    parts = [row[0].text]
    gap_threshold = max(4.0, median_height * 0.9)
    for prev, curr in zip(row, row[1:]):
        gap = curr.x_min - prev.x_max
        parts.append("  " if gap >= gap_threshold else " ")
        parts.append(curr.text)
    return "".join(parts).strip()


def group_boxes_into_rows(raw_detections: Sequence[Any]) -> tuple[list[GroupedRow], list[ColumnSpan]]:
    """
    Cluster OCR detections spatially into reading-order rows:
    1. Cluster by `center_y` within `0.5 * median_height`.
    2. Sort boxes within each row left-to-right by `x_min`.
    3. Detect table columns from header keywords or numeric x-clusters.
    """
    boxes: list[OcrBox] = []
    for item in raw_detections:
        norm = normalize_ocr_box(item)
        if norm is not None:
            boxes.append(norm)

    if not boxes:
        return [], []

    median_height = statistics.median(b.height for b in boxes)
    y_threshold = 0.5 * median_height

    sorted_boxes = sorted(boxes, key=lambda b: (b.center_y, b.x_min))
    raw_rows: list[list[OcrBox]] = []
    current_row: list[OcrBox] = [sorted_boxes[0]]
    anchor_y = sorted_boxes[0].center_y

    for box in sorted_boxes[1:]:
        if abs(box.center_y - anchor_y) <= y_threshold:
            current_row.append(box)
            anchor_y = sum(b.center_y for b in current_row) / len(current_row)
        else:
            current_row.sort(key=lambda b: (b.x_min, b.center_x))
            raw_rows.append(current_row)
            current_row = [box]
            anchor_y = box.center_y

    current_row.sort(key=lambda b: (b.x_min, b.center_x))
    raw_rows.append(current_row)

    header_idx, columns = _detect_columns_from_header(raw_rows)
    if not columns:
        columns = _cluster_numeric_x_columns(raw_rows, median_height)

    grouped: list[GroupedRow] = []
    for idx, row in enumerate(raw_rows):
        is_header = header_idx is not None and idx == header_idx
        row_conf = sum(b.confidence for b in row) / len(row)
        cells = {}
        if columns and not is_header and (header_idx is None or idx > header_idx):
            cells = _assign_cells(row, columns, median_height)

        grouped.append(
            GroupedRow(
                row_index=idx,
                boxes=row,
                text=_join_row_boxes(row, median_height),
                confidence=round(row_conf, 4),
                is_header=is_header,
                cells=cells,
            )
        )

    return grouped, columns
