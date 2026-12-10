"""Unit and concurrency tests for Decimal money math and atomic invoice numbering."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest

from backend.config import Settings
from backend.db.engine import create_db_engine
from backend.db.migrations import init_db
from backend.repositories import invoice_repo
from backend.schemas.invoice import InvoiceCreate, InvoiceItemCreate
from backend.services.calc import (
    LineCalculationInput,
    calculate_invoice_totals,
    major_to_minor,
    minor_to_major,
    quantize_money,
)
from backend.services.numbering import compute_fiscal_year


def test_decimal_round_half_up_and_minor_units():
    assert quantize_money(Decimal("10.005")) == Decimal("10.01")
    assert quantize_money(Decimal("10.004")) == Decimal("10.00")
    assert major_to_minor(Decimal("123.45")) == 12345
    assert minor_to_major(12345) == Decimal("123.45")


def test_invoice_totals_with_discount_and_tax():
    res = calculate_invoice_totals(
        [
            LineCalculationInput(qty=Decimal("2"), rate=Decimal("150.00")),
            LineCalculationInput(qty=Decimal("1.5"), rate=Decimal("200.00")),
        ],
        discount_amount=Decimal("100.00"),
        invoice_tax_rate=Decimal("18.00"),
    )
    # Subtotal = 300 + 300 = 600; discount = 100 -> taxable = 500; tax 18% = 90; total = 590
    assert res.subtotal_minor == 60000
    assert res.discount_minor == 10000
    assert res.tax_amount_minor == 9000
    assert res.total_minor == 59000


def test_discount_exceeding_subtotal_raises():
    with pytest.raises(ValueError, match="Discount cannot exceed"):
        calculate_invoice_totals(
            [LineCalculationInput(qty=Decimal("1"), rate=Decimal("50.00"))],
            discount_amount=Decimal("60.00"),
        )


def test_fiscal_year_calculation_and_reset_boundaries():
    # April FY boundary
    assert compute_fiscal_year(date(2026, 3, 31), fy_start_month=4) == "2025-26"
    assert compute_fiscal_year(date(2026, 4, 1), fy_start_month=4) == "2026-27"
    # Calendar year mode
    assert compute_fiscal_year(date(2026, 12, 31), fy_start_month=1) == "2026"


def test_concurrent_invoice_creations_produce_unique_sequential_numbers(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'concurrent.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        pdf_cache_dir=tmp_path / "pdf_cache",
        model_dir=tmp_path / "models",
    )
    engine = create_db_engine(settings)
    init_db(engine, default_prefix="INV")

    def _create_one(idx: int) -> str:
        payload = InvoiceCreate(
            client_name=f"Concurrent Client {idx}",
            issue_date=date(2026, 5, 1),
            currency="INR",
            items=[InvoiceItemCreate(description="Service", qty=1, rate="100.00")],
        )
        inv = invoice_repo.create_invoice(engine, settings, payload)
        return inv.invoice_number

    with ThreadPoolExecutor(max_workers=20) as pool:
        numbers = list(pool.map(_create_one, range(20)))

    engine.dispose()

    assert len(numbers) == 20
    assert len(set(numbers)) == 20
    expected = {f"INV-2026-27-{i:04d}" for i in range(1, 21)}
    assert set(numbers) == expected


def test_financial_year_rollover_resets_sequence(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'fy.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        pdf_cache_dir=tmp_path / "pdf_cache",
        model_dir=tmp_path / "models",
    )
    engine = create_db_engine(settings)
    init_db(engine, default_prefix="BILL")

    inv_old = invoice_repo.create_invoice(
        engine,
        settings,
        InvoiceCreate(
            client_name="Client A",
            issue_date=date(2026, 3, 31),
            prefix="BILL",
            items=[InvoiceItemCreate(description="Item", qty=1, rate="10.00")],
        ),
    )
    inv_new = invoice_repo.create_invoice(
        engine,
        settings,
        InvoiceCreate(
            client_name="Client A",
            issue_date=date(2026, 4, 1),
            prefix="BILL",
            items=[InvoiceItemCreate(description="Item", qty=1, rate="10.00")],
        ),
    )
    engine.dispose()

    assert inv_old.invoice_number == "BILL-2025-26-0001"
    assert inv_new.invoice_number == "BILL-2026-27-0001"
