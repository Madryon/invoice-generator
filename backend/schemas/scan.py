"""OCR scan and deterministic text parsing Pydantic schemas."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from backend.schemas.common import CurrencyCode


class ParsedLineItem(BaseModel):
    description: str
    qty: str
    unit: Optional[str] = None
    rate: str
    amount: str
    computed_amount: str
    confidence: float = Field(ge=0.0, le=1.0)
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    raw_text: str = ""


class ParsedMetadata(BaseModel):
    vendor_name: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    currency: Optional[CurrencyCode] = None
    detected_subtotal: Optional[str] = None
    detected_tax: Optional[str] = None
    detected_total: Optional[str] = None


class ScanTimings(BaseModel):
    preprocess_ms: float = 0.0
    ocr_ms: float = 0.0
    parse_ms: float = 0.0
    total_ms: float = 0.0


class ParseTextRequest(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)
    default_currency: CurrencyCode = "INR"


class ParseTextResponse(BaseModel):
    items: list[ParsedLineItem]
    metadata: ParsedMetadata
    timings: ScanTimings


class ScanImageResponse(BaseModel):
    image_sha256: str
    cached: bool
    engine: str
    image_width: int
    image_height: int
    stored_filename: str
    raw_text: str
    raw_rows: list[str]
    items: list[ParsedLineItem]
    metadata: ParsedMetadata
    timings: ScanTimings
