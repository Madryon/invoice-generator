"""Decimal money math and server-authoritative invoice total calculations."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable


TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")
HUNDRED = Decimal("100")


def to_decimal(value: Decimal | int | float | str) -> Decimal:
    """Convert numeric input safely into Decimal without binary float drift."""
    if isinstance(value, Decimal):
        d = value
    elif isinstance(value, float):
        d = Decimal(str(value))
    else:
        try:
            d = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid decimal value: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite decimal value: {value!r}")
    return d


def quantize_money(amount: Decimal | int | float | str) -> Decimal:
    return to_decimal(amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def quantize_qty(qty: Decimal | int | float | str) -> Decimal:
    return to_decimal(qty).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def major_to_minor(amount: Decimal | int | float | str) -> int:
    """Convert major currency amount (e.g. 12.34) to integer minor units (1234)."""
    q = quantize_money(amount)
    return int((q * HUNDRED).to_integral_value(rounding=ROUND_HALF_UP))


def minor_to_major(minor: int) -> Decimal:
    """Convert integer minor units (1234) back to 2-place Decimal (12.34)."""
    return (Decimal(minor) / HUNDRED).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def format_minor(minor: int) -> str:
    return f"{minor_to_major(minor):.2f}"


@dataclass(frozen=True)
class LineCalculationInput:
    qty: Decimal
    rate: Decimal
    tax_rate: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class ComputedLineTotals:
    qty_str: str
    rate_minor: int
    tax_rate_str: str
    line_subtotal_minor: int
    line_tax_minor: int
    line_total_minor: int


@dataclass(frozen=True)
class ComputedInvoiceTotals:
    items: list[ComputedLineTotals]
    subtotal_minor: int
    discount_minor: int
    tax_amount_minor: int
    total_minor: int


def calculate_invoice_totals(
    items: Iterable[LineCalculationInput],
    *,
    discount_amount: Decimal = Decimal("0.00"),
    invoice_tax_rate: Decimal = Decimal("0.00"),
) -> ComputedInvoiceTotals:
    """
    Compute authoritative line and invoice totals using ROUND_HALF_UP Decimal math.
    - Each item's line_subtotal = quantize(qty * rate).
    - Discount applies against subtotal (validated 0 <= discount <= subtotal).
    - Tax: per-item `tax_rate` applies when > 0; otherwise invoice-level `invoice_tax_rate`
      applies to the post-discount share of those items.
    """
    item_list = list(items)
    if not item_list:
        raise ValueError("Invoice must contain at least one line item")

    discount_q = quantize_money(discount_amount)
    if discount_q < Decimal("0.00"):
        raise ValueError("Discount cannot be negative")

    inv_tax_q = quantize_money(invoice_tax_rate)
    if inv_tax_q < Decimal("0.00") or inv_tax_q > HUNDRED:
        raise ValueError("Invoice tax_rate must be between 0 and 100")

    raw_subtotals: list[Decimal] = []
    normalized_items: list[tuple[Decimal, Decimal, Decimal]] = []

    for item in item_list:
        qty_q = quantize_qty(item.qty)
        rate_q = quantize_money(item.rate)
        item_tax_q = quantize_money(item.tax_rate)
        if qty_q <= Decimal("0"):
            raise ValueError("Item qty must be greater than 0")
        if rate_q < Decimal("0"):
            raise ValueError("Item rate cannot be negative")
        if item_tax_q < Decimal("0") or item_tax_q > HUNDRED:
            raise ValueError("Item tax_rate must be between 0 and 100")

        line_sub = quantize_money(qty_q * rate_q)
        raw_subtotals.append(line_sub)
        normalized_items.append((qty_q, rate_q, item_tax_q))

    subtotal_dec = sum(raw_subtotals, Decimal("0.00"))
    subtotal_minor = major_to_minor(subtotal_dec)
    discount_minor = major_to_minor(discount_q)

    if discount_minor > subtotal_minor:
        raise ValueError("Discount cannot exceed invoice subtotal")

    # Proportionate discount factor applied to taxable base per line if discount > 0
    taxable_factor = (
        (subtotal_dec - discount_q) / subtotal_dec
        if subtotal_dec > Decimal("0.00") and discount_q > Decimal("0.00")
        else Decimal("1")
    )

    computed_lines: list[ComputedLineTotals] = []
    total_tax_minor = 0

    for (qty_q, rate_q, item_tax_q), line_sub in zip(normalized_items, raw_subtotals):
        effective_tax_rate = item_tax_q if item_tax_q > Decimal("0.00") else inv_tax_q
        taxable_line = line_sub * taxable_factor
        line_tax_dec = quantize_money(taxable_line * effective_tax_rate / HUNDRED)

        line_sub_minor = major_to_minor(line_sub)
        line_tax_minor = major_to_minor(line_tax_dec)
        line_total_minor = line_sub_minor + line_tax_minor
        total_tax_minor += line_tax_minor

        # Format qty cleanly (strip trailing zeros only past 2 places, or keep compact canonical str)
        qty_norm = qty_q.normalize()
        qty_str = format(qty_norm, "f") if "." in format(qty_norm, "f") else str(qty_norm)

        computed_lines.append(
            ComputedLineTotals(
                qty_str=qty_str,
                rate_minor=major_to_minor(rate_q),
                tax_rate_str=f"{effective_tax_rate:.2f}",
                line_subtotal_minor=line_sub_minor,
                line_tax_minor=line_tax_minor,
                line_total_minor=line_total_minor,
            )
        )

    # When only invoice-level tax is used with no per-item overrides, compute tax on exact
    # (subtotal - discount) to avoid per-line rounding drift vs invoice-level percentage.
    has_item_tax = any(item_tax_q > Decimal("0.00") for _, _, item_tax_q in normalized_items)
    if not has_item_tax:
        taxable_total_dec = subtotal_dec - discount_q
        total_tax_minor = major_to_minor(quantize_money(taxable_total_dec * inv_tax_q / HUNDRED))

    total_minor = subtotal_minor - discount_minor + total_tax_minor

    return ComputedInvoiceTotals(
        items=computed_lines,
        subtotal_minor=subtotal_minor,
        discount_minor=discount_minor,
        tax_amount_minor=total_tax_minor,
        total_minor=total_minor,
    )
