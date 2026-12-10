"""Business profile Pydantic schemas."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.schemas.common import CurrencyCode, parse_money_field


class BusinessProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    business_name: str = Field(min_length=1, max_length=200)
    legal_name: Optional[str] = Field(default=None, max_length=200)
    tax_id: Optional[str] = Field(default=None, max_length=64)
    email: Optional[str] = Field(default=None, max_length=200)
    phone: Optional[str] = Field(default=None, max_length=50)
    address_line1: Optional[str] = Field(default=None, max_length=255)
    address_line2: Optional[str] = Field(default=None, max_length=255)
    city: Optional[str] = Field(default=None, max_length=100)
    state: Optional[str] = Field(default=None, max_length=100)
    postal_code: Optional[str] = Field(default=None, max_length=32)
    country: Optional[str] = Field(default=None, max_length=100)
    default_currency: CurrencyCode = "INR"
    default_tax_rate: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"), le=Decimal("100"))
    invoice_prefix: str = Field(default="INV", min_length=1, max_length=16, pattern=r"^[A-Za-z0-9_-]+$")
    upi_id: Optional[str] = Field(default=None, max_length=120)
    bank_details: Optional[str] = Field(default=None, max_length=2000)
    terms_and_conditions: Optional[str] = Field(default=None, max_length=4000)

    @field_validator("default_tax_rate", mode="before")
    @classmethod
    def _coerce_tax(cls, v: object) -> Decimal:
        return parse_money_field(v)


class BusinessProfileResponse(BaseModel):
    id: int
    business_name: str
    legal_name: Optional[str] = None
    tax_id: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    country: Optional[str] = None
    default_currency: CurrencyCode
    default_tax_rate: str
    invoice_prefix: str
    upi_id: Optional[str] = None
    bank_details: Optional[str] = None
    terms_and_conditions: Optional[str] = None
    created_at: datetime
    updated_at: datetime
