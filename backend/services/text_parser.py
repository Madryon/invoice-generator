"""Deterministic invoice text and OCR row parser (no LLM)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from backend.schemas.scan import ParsedLineItem, ParsedMetadata
from backend.services.calc import quantize_money, quantize_qty
from backend.services.row_parser import GroupedRow


_OCR_DIGIT_TRANS = str.maketrans(
    {
        "O": "0",
        "o": "0",
        "l": "1",
        "I": "1",
        "|": "1",
        "S": "5",
        "s": "5",
    }
)

_UNIT_WORDS = r"(?:pcs|pc|nos|no|units?|hrs?|hr|kg|g|gm|ml|ltr|l|ea|box|boxes|packs?|pack|sets?|set)"
_CURRENCY_PREFIX_RE = re.compile(r"^(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)\s*", re.IGNORECASE)
_UNIT_SUFFIX_RE = re.compile(rf"\s*{_UNIT_WORDS}\.?$", re.IGNORECASE)
_CONFUSABLE_CHARS = set("OolI|Ss")

_SUMMARY_LINE_RE = re.compile(
    r"^\s*(?:sub\s*[- ]?total|subtotal|tax(?:able\s+value)?|cgst|sgst|igst|ugst|gst|vat|"
    r"discount|round\s*off|grand\s*total|net\s*(?:total|amount|payable)|total\s*(?:due|amount|payable)?|"
    r"amount\s*due|balance\s*due|paid|change)\b",
    re.IGNORECASE,
)

_METADATA_SKIP_RE = re.compile(
    r"^\s*(?:invoice\s*(?:no|num|number|#)|inv\s*(?:no|#)|bill\s*(?:no|#)|receipt\s*(?:no|#)|"
    r"date\s*[:#]|due\s*date\s*[:#]|gstin|pan\b|vat\s*(?:no|id)|tin\b|phone|tel\b|mobile|"
    r"email|bill\s*to|ship\s*to|sold\s*by|thank\s*you|terms\b|authorized\s*signatory|page\s+\d+)",
    re.IGNORECASE,
)

_TABLE_HEADER_RE = re.compile(
    r"^\s*(?:item|description|particulars|product|service)\b.*\b(?:qty|quantity|rate|price|amount|total)\b",
    re.IGNORECASE,
)

_INVOICE_NO_RE = re.compile(
    r"(?:invoice|inv|bill|receipt)\s*(?:no\.?|number|#|:)\s*[:#-]?\s*([A-Z0-9][A-Z0-9_/-]{1,32})",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"(?:date|dated)\s*[:#-]?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})",
    re.IGNORECASE,
)

_CURRENCY_DETECT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("INR", re.compile(r"(?:₹|\bINR\b|\bRs\.?)", re.IGNORECASE)),
    ("USD", re.compile(r"(?:\$|\bUSD\b)", re.IGNORECASE)),
    ("EUR", re.compile(r"(?:€|\bEUR\b)", re.IGNORECASE)),
    ("GBP", re.compile(r"(?:£|\bGBP\b)", re.IGNORECASE)),
]

# Inline expressions such as `2x`, `x2`, `2 pcs`, `2 x 150.00`, `@ 15.00`
_QTY_MULTIPLIER_PREFIX_RE = re.compile(
    rf"^(?P<qty>[\dOlISs|.,]+)\s*(?P<unit>{_UNIT_WORDS})?\s*(?P<op>[xX*@])?\s*(?P<rest>.+)$"
)
_EXPLICIT_QTY_X_RATE_RE = re.compile(
    rf"(?<!\w)(?:[xX]\s*)?(?P<qty>[\dOlISs|.,]+)\s*(?:(?P<unit>{_UNIT_WORDS})\b\s*)?(?:[xX*]\s*@?\s*|@\s*)"
    rf"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)?\s*(?P<rate>[\dOlISs|.,]+)"
    rf"(?:\s*(?:=|->)?\s*(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)?\s*(?P<amount>[\dOlISs|.,]+))?\s*$",
    re.IGNORECASE,
)
_X_PREFIX_QTY_RE = re.compile(
    r"(?:^|\s)[xX]\s*(?P<qty>[\dOlISs|.,]+)\b"
)
_MONEY_TOKEN_RE = re.compile(
    r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)?\s*[\dOlISs|]+(?:[.,][\dOlISs|]+)*",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TokenFixResult:
    text: str
    fixed: bool


def normalize_numeric_token(token: str, *, allow_pure_confusable: bool = False) -> TokenFixResult:
    """
    Replace OCR digit confusions (`O->0`, `l->1`, `S->5`) strictly inside numeric tokens.
    Never alters alphabetic words like "Oil", "Soap", "Steel", or "USB".
    """
    raw = token.strip()
    if not raw:
        return TokenFixResult(raw, False)

    prefix = ""
    suffix = ""
    core = raw

    m_curr = _CURRENCY_PREFIX_RE.match(core)
    if m_curr:
        prefix = m_curr.group(0)
        core = core[len(prefix) :]

    # Preserve leading `x` or `@` operator when attached (`x2`, `@150`)
    if core.startswith(("x", "X", "@")):
        prefix += core[0]
        core = core[1:]

    # Preserve trailing `x` multiplier (`2x`) or unit (`2pcs`)
    if core.lower().endswith("x") and len(core) > 1:
        suffix = core[-1] + suffix
        core = core[:-1]
    else:
        m_unit = _UNIT_SUFFIX_RE.search(core)
        if m_unit:
            suffix = m_unit.group(0) + suffix
            core = core[: m_unit.start()]

    core_stripped = core.strip()
    if not core_stripped:
        return TokenFixResult(raw, False)

    allowed_chars = set("0123456789.,") | _CONFUSABLE_CHARS
    if not all(ch in allowed_chars for ch in core_stripped):
        return TokenFixResult(raw, False)

    has_digit = any(ch.isdigit() for ch in core_stripped)
    has_currency_or_op = bool(prefix.strip()) or bool(suffix.strip())
    if not has_digit and not (allow_pure_confusable or has_currency_or_op):
        return TokenFixResult(raw, False)

    fixed_core = core_stripped.translate(_OCR_DIGIT_TRANS)
    # Require at least one valid digit after translation
    if not any(ch.isdigit() for ch in fixed_core):
        return TokenFixResult(raw, False)

    changed = fixed_core != core_stripped
    return TokenFixResult(f"{prefix}{fixed_core}{suffix}", changed)


def parse_decimal_token(token: str, *, allow_pure_confusable: bool = False) -> tuple[Decimal | None, bool]:
    """Normalize OCR numeric confusions and parse comma/dot decimal formatting."""
    fixed = normalize_numeric_token(token, allow_pure_confusable=allow_pure_confusable)
    s = fixed.text.strip()
    s = _CURRENCY_PREFIX_RE.sub("", s).strip()
    s = _UNIT_SUFFIX_RE.sub("", s).strip()
    s = s.lstrip("@xX").rstrip("xX").strip()

    if not s or not re.search(r"\d", s):
        return None, False

    # Disambiguate thousand separators vs decimal commas:
    # - "1,234.56" or "1,23,456.78" -> remove commas
    # - "1.234,56" -> remove dots, replace comma with dot
    # - "12,50" (single comma + 2 trailing digits, no dots) -> replace comma with dot
    # - "1,250" (comma + 3 digits) -> remove commas
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # European 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) == 2 and parts[0].isdigit() and parts[1].isdigit():
            s = f"{parts[0]}.{parts[1]}"
        elif all(p.isdigit() for p in parts):
            s = "".join(parts)
        else:
            return None, False
    elif s.count(".") > 1:
        # e.g. 1.234.567 -> thousand dots
        parts = s.split(".")
        if all(len(p) == 3 for p in parts[1:]):
            s = "".join(parts)
        else:
            return None, False

    try:
        value = Decimal(s)
        if not value.is_finite():
            return None, False
        return value, fixed.fixed
    except (InvalidOperation, ValueError):
        return None, False


def _detect_currency(text: str) -> str | None:
    for code, pattern in _CURRENCY_DETECT_PATTERNS:
        if pattern.search(text):
            return code
    return None


def _extract_trailing_amount(line: str) -> Decimal | None:
    matches = _MONEY_TOKEN_RE.findall(line)
    for tok in reversed(matches):
        val, _ = parse_decimal_token(tok, allow_pure_confusable=False)
        if val is not None:
            return quantize_money(val)
    return None


def _validate_line_math(
    *,
    description: str,
    qty: Decimal,
    unit: str | None,
    rate: Decimal,
    amount: Decimal,
    base_confidence: float,
    ocr_fixed: bool,
    raw_text: str,
) -> ParsedLineItem:
    qty_q = quantize_qty(qty)
    rate_q = quantize_money(rate)
    amount_q = quantize_money(amount)
    computed_q = quantize_money(qty_q * rate_q)

    reasons: list[str] = []
    needs_review = False
    conf = base_confidence

    if ocr_fixed:
        conf = max(0.1, conf - 0.05)

    diff = abs(computed_q - amount_q)
    if diff > Decimal("0.02"):
        needs_review = True
        reasons.append(
            f"qty * rate ({qty_q.normalize()} * {rate_q:.2f} = {computed_q:.2f}) != amount ({amount_q:.2f})"
        )
        conf = min(conf * 0.65, 0.65)

    if base_confidence < 0.75:
        needs_review = True
        reasons.append(f"Low OCR confidence ({base_confidence:.2f})")

    clean_desc = re.sub(r"\s+", " ", description).strip(" -|:\t")
    if len(clean_desc) < 2:
        needs_review = True
        reasons.append("Short or missing item description")
        conf = min(conf, 0.60)
        if not clean_desc:
            clean_desc = "Unrecognized Item"

    qty_norm = qty_q.normalize()
    qty_str = format(qty_norm, "f") if "." in format(qty_norm, "f") else str(qty_norm)

    return ParsedLineItem(
        description=clean_desc,
        qty=qty_str,
        unit=unit.lower() if unit else None,
        rate=f"{rate_q:.2f}",
        amount=f"{amount_q:.2f}",
        computed_amount=f"{computed_q:.2f}",
        confidence=round(min(1.0, max(0.0, conf)), 4),
        needs_review=needs_review,
        review_reasons=reasons,
        raw_text=raw_text,
    )


def _extract_unit_and_qty(token: str) -> tuple[Decimal | None, str | None, bool]:
    s = token.strip()
    unit_match = _UNIT_SUFFIX_RE.search(s)
    unit = unit_match.group(0).strip().rstrip(".").lower() if unit_match else None
    val, fixed = parse_decimal_token(s, allow_pure_confusable=False)
    return val, unit, fixed


def parse_line_text(line: str, base_confidence: float = 0.95) -> ParsedLineItem | None:
    """Parse a single line of invoice text into a structured ParsedLineItem, or None if non-item."""
    raw = line.strip()
    if not raw:
        return None
    if _SUMMARY_LINE_RE.match(raw) or _METADATA_SKIP_RE.match(raw) or _TABLE_HEADER_RE.match(raw):
        return None

    # Normalize pipe/tab column separators to double spaces for uniform parsing
    normalized_line = re.sub(r"\s*[|\t]+\s*", "  ", raw)
    ocr_fixed = False

    # Pattern 1: Leading qty like "2x Coffee @ 4.50 9.00" or "2 pcs Mug @ ₹120.00 ₹240.00"
    leading_qty: Decimal | None = None
    leading_unit: str | None = None
    m_lead = re.match(
        rf"^\s*(?P<qty>[\dOlISs|.,]+)\s*(?P<unit>{_UNIT_WORDS}\b\.?)?\s*(?P<x>[xX*])?\s+(?P<rest>.+)$",
        normalized_line,
        re.IGNORECASE,
    )
    if m_lead and (m_lead.group("x") or m_lead.group("unit") or "@" in m_lead.group("rest")):
        q_val, q_fixed = parse_decimal_token(m_lead.group("qty"))
        if q_val is not None and q_val > Decimal("0"):
            leading_qty = q_val
            leading_unit = m_lead.group("unit").rstrip(".").lower() if m_lead.group("unit") else None
            ocr_fixed = ocr_fixed or q_fixed
            normalized_line = m_lead.group("rest").strip()

    # Pattern 2: Explicit "qty [unit] x/@ rate [= amount]" at tail of line
    m_explicit = _EXPLICIT_QTY_X_RATE_RE.search(normalized_line)
    if m_explicit and leading_qty is None:
        desc_part = normalized_line[: m_explicit.start()].strip()
        q_val, q_fixed = parse_decimal_token(m_explicit.group("qty"), allow_pure_confusable=True)
        r_val, r_fixed = parse_decimal_token(m_explicit.group("rate"), allow_pure_confusable=True)
        amt_raw = m_explicit.group("amount")
        a_val: Decimal | None = None
        a_fixed = False
        if amt_raw:
            a_val, a_fixed = parse_decimal_token(amt_raw, allow_pure_confusable=True)

        if q_val is not None and q_val > 0 and r_val is not None and r_val >= 0 and desc_part:
            # Check if description itself ends with a rate/amount? No, m_explicit runs to end.
            final_amount = a_val if a_val is not None else quantize_money(q_val * r_val)
            unit = m_explicit.group("unit")
            return _validate_line_math(
                description=desc_part,
                qty=q_val,
                unit=unit,
                rate=r_val,
                amount=final_amount,
                base_confidence=base_confidence,
                ocr_fixed=ocr_fixed or q_fixed or r_fixed or a_fixed,
                raw_text=raw,
            )

    # Pattern 3: `x2` multiplier anywhere in line before trailing money tokens (e.g. "Widget x2 @ 15.00 30.00" or "Widget x2 15.00 30.00")
    m_xpref = _X_PREFIX_QTY_RE.search(normalized_line)
    if m_xpref and leading_qty is None:
        q_val, q_fixed = parse_decimal_token(m_xpref.group("qty"), allow_pure_confusable=True)
        if q_val is not None and q_val > 0:
            leading_qty = q_val
            ocr_fixed = ocr_fixed or q_fixed
            normalized_line = (
                normalized_line[: m_xpref.start()] + " " + normalized_line[m_xpref.end() :]
            ).strip()

    # Extract `@ rate` and trailing money/numeric tokens from remaining line
    # Split on `@` if present to isolate rate and amount after `@`
    if "@" in normalized_line:
        before_at, after_at = normalized_line.split("@", 1)
        tail_nums: list[tuple[Decimal, bool, str]] = []
        for tok in re.findall(
            r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)?\s*[\dOlISs|]+(?:[.,][\dOlISs|]+)*",
            after_at,
            re.IGNORECASE,
        ):
            val, fxd = parse_decimal_token(tok, allow_pure_confusable=True)
            if val is not None:
                tail_nums.append((val, fxd, tok))
        if tail_nums:
            rate_val, r_fxd, _ = tail_nums[0]
            ocr_fixed = ocr_fixed or r_fxd
            if len(tail_nums) >= 2:
                amt_val, a_fxd, _ = tail_nums[-1]
                ocr_fixed = ocr_fixed or a_fxd
            else:
                amt_val = quantize_money((leading_qty or Decimal("1")) * rate_val)

            # Check if before_at ends with a qty/unit token when leading_qty is still None
            desc_part = before_at.strip()
            if leading_qty is None:
                m_tail_qty = re.search(
                    rf"(?P<qty>[\dOlISs|.,]+)\s*(?P<unit>{_UNIT_WORDS}\b\.?)?\s*[xX*]?\s*$",
                    desc_part,
                    re.IGNORECASE,
                )
                if m_tail_qty:
                    q_val, q_fxd = parse_decimal_token(m_tail_qty.group("qty"))
                    if q_val is not None and q_val > 0:
                        leading_qty = q_val
                        if m_tail_qty.group("unit"):
                            leading_unit = m_tail_qty.group("unit").rstrip(".").lower()
                        ocr_fixed = ocr_fixed or q_fxd
                        desc_part = desc_part[: m_tail_qty.start()].strip()

            return _validate_line_math(
                description=desc_part,
                qty=leading_qty or Decimal("1"),
                unit=leading_unit,
                rate=rate_val,
                amount=amt_val,
                base_confidence=base_confidence,
                ocr_fixed=ocr_fixed,
                raw_text=raw,
            )

    # Pattern 4: If line has explicit multi-space/tab/pipe column gaps, parse column segments cleanly
    col_segments = [seg.strip() for seg in re.split(r"\s{2,}|\t+|\s*\|\s*", raw) if seg.strip()]
    if len(col_segments) >= 2 and leading_qty is None:
        seg_tail: list[tuple[Decimal, str | None, bool, int]] = []
        s_idx = len(col_segments) - 1
        while s_idx >= 1 and len(seg_tail) < 3:
            seg = col_segments[s_idx]
            val, unit, fxd = _extract_unit_and_qty(seg)
            if val is not None:
                seg_tail.append((val, unit, fxd, s_idx))
                s_idx -= 1
            else:
                break
        if seg_tail:
            seg_tail.reverse()
            desc_part = " ".join(col_segments[: seg_tail[0][3]]).strip()
            if desc_part:
                nums = [t[0] for t in seg_tail]
                units = [t[1] for t in seg_tail]
                fixed_any = ocr_fixed or any(t[2] for t in seg_tail)
                if len(nums) == 3 and nums[0] > 0:
                    return _validate_line_math(
                        description=desc_part,
                        qty=nums[0],
                        unit=units[0],
                        rate=nums[1],
                        amount=nums[2],
                        base_confidence=base_confidence,
                        ocr_fixed=fixed_any,
                        raw_text=raw,
                    )
                if len(nums) == 2 and nums[0] > 0:
                    return _validate_line_math(
                        description=desc_part,
                        qty=nums[0],
                        unit=units[0],
                        rate=quantize_money(nums[1] / nums[0]),
                        amount=nums[1],
                        base_confidence=base_confidence,
                        ocr_fixed=fixed_any,
                        raw_text=raw,
                    )
                if len(nums) == 1:
                    return _validate_line_math(
                        description=desc_part,
                        qty=Decimal("1"),
                        unit=units[0],
                        rate=nums[0],
                        amount=nums[0],
                        base_confidence=base_confidence,
                        ocr_fixed=fixed_any,
                        raw_text=raw,
                    )

    # Pattern 5: Fallback right-hand numeric token scan for single-spaced lines
    tokens = normalized_line.split()
    numeric_tail: list[tuple[Decimal, str | None, bool, int]] = []
    idx = len(tokens) - 1
    while idx >= 0 and len(numeric_tail) < 3:
        tok = tokens[idx]
        # Merge detached unit suffix such as "2" + "pcs"
        if idx > 0 and re.fullmatch(rf"{_UNIT_WORDS}\.?", tok, re.IGNORECASE):
            prev_val, prev_fixed = parse_decimal_token(tokens[idx - 1])
            if prev_val is not None:
                numeric_tail.append((prev_val, tok.rstrip(".").lower(), prev_fixed, idx - 1))
                idx -= 2
                continue
        # Merge detached currency token such as "₹" + "150.00"
        val, unit, fxd = _extract_unit_and_qty(tok)
        if val is not None:
            start_idx = idx
            if idx > 0 and _CURRENCY_PREFIX_RE.fullmatch(tokens[idx - 1]):
                start_idx = idx - 1
                idx -= 2
            else:
                idx -= 1
            numeric_tail.append((val, unit, fxd, start_idx))
        else:
            break

    if numeric_tail:
        numeric_tail.reverse()  # left-to-right
        first_num_idx = numeric_tail[0][3]
        desc_tokens = tokens[:first_num_idx]
        desc_part = " ".join(desc_tokens).strip()

        if desc_part or leading_qty is not None:
            if not desc_part:
                # Re-examine if no description remained (e.g., all numbers -> skip)
                return None

            nums = [t[0] for t in numeric_tail]
            units = [t[1] for t in numeric_tail]
            fixed_any = ocr_fixed or any(t[2] for t in numeric_tail)

            if leading_qty is not None:
                if len(nums) >= 2:
                    rate_val = nums[-2]
                    amt_val = nums[-1]
                else:
                    rate_val = quantize_money(nums[0] / leading_qty)
                    amt_val = nums[0]
                return _validate_line_math(
                    description=desc_part,
                    qty=leading_qty,
                    unit=leading_unit or next((u for u in units if u), None),
                    rate=rate_val,
                    amount=amt_val,
                    base_confidence=base_confidence,
                    ocr_fixed=fixed_any,
                    raw_text=raw,
                )

            if len(nums) == 3:
                qty_val, rate_val, amt_val = nums[0], nums[1], nums[2]
                if qty_val > 0:
                    return _validate_line_math(
                        description=desc_part,
                        qty=qty_val,
                        unit=units[0],
                        rate=rate_val,
                        amount=amt_val,
                        base_confidence=base_confidence,
                        ocr_fixed=fixed_any,
                        raw_text=raw,
                    )
            elif len(nums) == 2:
                first_val, second_val = nums[0], nums[1]
                if first_val > 0:
                    # Receipt/short format: [qty, amount] -> infer unit rate
                    rate_inferred = quantize_money(second_val / first_val)
                    return _validate_line_math(
                        description=desc_part,
                        qty=first_val,
                        unit=units[0],
                        rate=rate_inferred,
                        amount=second_val,
                        base_confidence=base_confidence,
                        ocr_fixed=fixed_any,
                        raw_text=raw,
                    )
            elif len(nums) == 1:
                amt_val = nums[0]
                return _validate_line_math(
                    description=desc_part,
                    qty=Decimal("1"),
                    unit=units[0],
                    rate=amt_val,
                    amount=amt_val,
                    base_confidence=base_confidence,
                    ocr_fixed=fixed_any,
                    raw_text=raw,
                )

    return None


def _parse_grouped_row(row: GroupedRow) -> ParsedLineItem | None:
    """Parse a spatially grouped row using detected column cells when available."""
    if row.is_header or not row.text:
        return None
    if _SUMMARY_LINE_RE.match(row.text) or _METADATA_SKIP_RE.match(row.text) or _TABLE_HEADER_RE.match(row.text):
        return None

    cells = row.cells
    if cells and "amount" in cells and "description" in cells:
        desc = cells["description"].strip()
        amt_val, amt_fxd = parse_decimal_token(cells["amount"], allow_pure_confusable=True)
        if amt_val is not None and desc:
            qty_val = Decimal("1")
            unit: str | None = None
            qty_fxd = False
            if "qty" in cells:
                q_parsed, q_unit, q_f = _extract_unit_and_qty(cells["qty"])
                if q_parsed is not None and q_parsed > 0:
                    qty_val = q_parsed
                    unit = q_unit
                    qty_fxd = q_f

            rate_val: Decimal | None = None
            rate_fxd = False
            if "rate" in cells:
                r_parsed, r_f = parse_decimal_token(cells["rate"], allow_pure_confusable=True)
                if r_parsed is not None and r_parsed >= 0:
                    rate_val = r_parsed
                    rate_fxd = r_f

            if rate_val is None:
                rate_val = quantize_money(amt_val / qty_val)

            return _validate_line_math(
                description=desc,
                qty=qty_val,
                unit=unit,
                rate=rate_val,
                amount=amt_val,
                base_confidence=row.confidence,
                ocr_fixed=amt_fxd or qty_fxd or rate_fxd,
                raw_text=row.text,
            )

    return parse_line_text(row.text, base_confidence=row.confidence)


def extract_metadata(lines: list[str], default_currency: str | None = None) -> ParsedMetadata:
    """Extract vendor, invoice number, date, currency, and summary totals from text lines."""
    full_text = "\n".join(lines)
    currency = _detect_currency(full_text) or default_currency

    inv_match = _INVOICE_NO_RE.search(full_text)
    invoice_number = inv_match.group(1) if inv_match else None

    date_match = _DATE_RE.search(full_text)
    invoice_date = date_match.group(1) if date_match else None

    vendor_name: str | None = None
    for line in lines[:5]:
        s = line.strip()
        if (
            s
            and not _INVOICE_NO_RE.search(s)
            and not _DATE_RE.search(s)
            and not _TABLE_HEADER_RE.match(s)
            and not _SUMMARY_LINE_RE.match(s)
            and len(s) >= 3
        ):
            vendor_name = s[:200]
            break

    detected_subtotal: str | None = None
    detected_tax: str | None = None
    detected_total: str | None = None

    for line in lines:
        low = line.lower().strip()
        if re.match(r"^(?:sub\s*[- ]?total|subtotal)\b", low):
            val = _extract_trailing_amount(line)
            if val is not None:
                detected_subtotal = f"{val:.2f}"
        elif re.match(r"^(?:cgst|sgst|igst|gst|vat|tax)\b", low):
            val = _extract_trailing_amount(line)
            if val is not None:
                if detected_tax is None:
                    detected_tax = f"{val:.2f}"
                else:
                    detected_tax = f"{(Decimal(detected_tax) + val):.2f}"
        elif re.match(r"^(?:grand\s*total|net\s*(?:total|amount|payable)|total(?:\s*(?:due|amount|payable))?)\b", low):
            val = _extract_trailing_amount(line)
            if val is not None:
                detected_total = f"{val:.2f}"

    return ParsedMetadata(
        vendor_name=vendor_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        currency=currency,  # type: ignore[arg-type]
        detected_subtotal=detected_subtotal,
        detected_tax=detected_tax,
        detected_total=detected_total,
    )


def parse_invoice_text(text: str, default_currency: str = "INR") -> tuple[list[ParsedLineItem], ParsedMetadata]:
    """Parse multi-line raw text into structured line items and metadata."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    items: list[ParsedLineItem] = []
    for line in lines:
        parsed = parse_line_text(line, base_confidence=0.95)
        if parsed is not None:
            items.append(parsed)
    metadata = extract_metadata(lines, default_currency=default_currency)
    return items, metadata


def parse_invoice_rows(
    rows: list[GroupedRow], default_currency: str = "INR"
) -> tuple[list[ParsedLineItem], ParsedMetadata]:
    """Parse spatially grouped OCR rows into structured line items and metadata."""
    lines = [r.text for r in rows if r.text]
    items: list[ParsedLineItem] = []
    for row in rows:
        parsed = _parse_grouped_row(row)
        if parsed is not None:
            items.append(parsed)
    metadata = extract_metadata(lines, default_currency=default_currency)
    return items, metadata
