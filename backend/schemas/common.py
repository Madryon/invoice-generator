"""Shared Pydantic enums, numeric coercers, and standard error/pagination types."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.services.calc import quantize_money, to_decimal


CurrencyCode = Literal["INR", "USD", "EUR", "GBP"]
InvoiceStatus = Literal["draft", "issued", "paid", "cancelled"]

CURRENCY_SYMBOLS: dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
}


def parse_decimal_field(value: Any) -> Decimal:
    return to_decimal(value)


def parse_money_field(value: Any) -> Decimal:
    return quantize_money(to_decimal(value))


class ErrorResponse(BaseModel):
    error: str
    detail: Any
    request_id: str


class DeleteResponse(BaseModel):
    deleted: bool = True
    id: int


class PaginationParams(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
