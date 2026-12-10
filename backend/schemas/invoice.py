"""Invoice and InvoiceItem Pydantic schemas with strict validation."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.schemas.common import CurrencyCode, InvoiceStatus, parse_decimal_field, parse_money_field


class InvoiceItemCreate(BaseModel):
    # Extra fields (like tampered frontend line_total) are intentionally ignored.
    model_config = ConfigDict(extra="ignore")

    description: str = Field(min_length=1, max_length=500)
    qty: Decimal = Field(gt=Decimal("0"), le=Decimal("1000000"))
    unit: Optional[str] = Field(default=None, max_length=32)
    rate: Decimal = Field(ge=Decimal("0"), le=Decimal("100000000"))
    tax_rate: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"))
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    needs_review: bool = False

    @field_validator("description")
    @classmethod
    def _strip_description(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Item description cannot be blank")
        return s

    @field_validator("qty", mode="before")
    @classmethod
    def _coerce_qty(cls, v: object) -> Decimal:
        return parse_decimal_field(v)

    @field_validator("rate", "tax_rate", mode="before")
    @classmethod
    def _coerce_money(cls, v: object) -> Decimal:
        return parse_money_field(v)


class InvoiceItemResponse(BaseModel):
    id: int
    position: int
    description: str
    qty: str
    unit: Optional[str] = None
    rate: str
    rate_minor: int
    tax_rate: str
    line_subtotal: str
    line_subtotal_minor: int
    line_tax: str
    line_tax_minor: int
    line_total: str
    line_total_minor: int
    confidence: Optional[float] = None
    needs_review: bool = False


class _InvoiceMutationBase(BaseModel):
    # Ignore tampered totals sent by untrusted clients.
    model_config = ConfigDict(extra="ignore")

    client_id: Optional[int] = Field(default=None, ge=1)
    client_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    client_email: Optional[str] = Field(default=None, max_length=200)
    client_phone: Optional[str] = Field(default=None, max_length=50)
    client_tax_id: Optional[str] = Field(default=None, max_length=64)
    client_address: Optional[str] = Field(default=None, max_length=500)

    status: InvoiceStatus = "draft"
    currency: CurrencyCode = "INR"
    issue_date: date = Field(default_factory=date.today)
    due_date: Optional[date] = None

    tax_rate: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"))
    discount_amount: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100000000"))

    notes: Optional[str] = Field(default=None, max_length=4000)
    terms: Optional[str] = Field(default=None, max_length=4000)
    source_scan_hash: Optional[str] = Field(default=None, max_length=64)
    items: list[InvoiceItemCreate] = Field(min_length=1, max_length=200)

    @field_validator("tax_rate", "discount_amount", mode="before")
    @classmethod
    def _coerce_decimal_fields(cls, v: object) -> Decimal:
        return parse_money_field(v)

    @model_validator(mode="after")
    def _validate_dates_and_client(self) -> "_InvoiceMutationBase":
        if self.due_date is not None and self.due_date < self.issue_date:
            raise ValueError("due_date cannot be earlier than issue_date")
        if self.client_id is None and not (self.client_name and self.client_name.strip()):
            raise ValueError("Either client_id or client_name must be provided")
        return self


class InvoiceCreate(_InvoiceMutationBase):
    invoice_number: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_/-]+$",
    )
    prefix: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=16,
        pattern=r"^[A-Za-z0-9_-]+$",
    )


class InvoiceUpdate(_InvoiceMutationBase):
    pass


class InvoicePdfPreviewRequest(_InvoiceMutationBase):
    invoice_number: str = Field(default="PREVIEW-0001", min_length=1, max_length=64)
    client_name: str = Field(default="Walk-in Customer", min_length=1, max_length=200)


class InvoiceResponse(BaseModel):
    id: int
    invoice_number: str
    client_id: Optional[int] = None
    client_name: str
    client_email: Optional[str] = None
    client_phone: Optional[str] = None
    client_tax_id: Optional[str] = None
    client_address: Optional[str] = None

    status: InvoiceStatus
    currency: CurrencyCode
    issue_date: date
    due_date: Optional[date] = None

    tax_rate: str
    subtotal: str
    subtotal_minor: int
    discount_amount: str
    discount_minor: int
    tax_amount: str
    tax_amount_minor: int
    total: str
    total_minor: int

    notes: Optional[str] = None
    terms: Optional[str] = None
    source_scan_hash: Optional[str] = None
    items: list[InvoiceItemResponse]
    created_at: datetime
    updated_at: datetime


class InvoiceListResponse(BaseModel):
    items: list[InvoiceResponse]
    total: int
    limit: int
    offset: int


class InvoiceStatusUpdate(BaseModel):
    status: InvoiceStatus


class InvoiceStatsResponse(BaseModel):
    total_count: int
    draft_count: int
    issued_count: int
    paid_count: int
    cancelled_count: int
    paid_totals_by_currency: dict[str, str]
    outstanding_totals_by_currency: dict[str, str]
