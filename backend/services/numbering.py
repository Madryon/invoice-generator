"""Atomic invoice numbering with configurable prefix and financial-year reset."""

from __future__ import annotations

from datetime import date

from sqlalchemy import text
from sqlmodel import Session


def compute_fiscal_year(issue_date: date, fy_start_month: int = 4) -> str:
    """
    Compute fiscal year label for a given issue date.
    - When `fy_start_month == 1`: returns `"YYYY"` (e.g. `"2026"`).
    - Otherwise (e.g. April = 4): returns `"YYYY-YY"` (e.g. `"2026-27"` for 2026-04-01..2027-03-31).
    """
    if not 1 <= fy_start_month <= 12:
        raise ValueError("fy_start_month must be between 1 and 12")

    if fy_start_month == 1:
        return str(issue_date.year)

    start_year = issue_date.year if issue_date.month >= fy_start_month else issue_date.year - 1
    end_short = (start_year + 1) % 100
    return f"{start_year}-{end_short:02d}"


def format_invoice_number(prefix: str, fiscal_year: str, seq: int) -> str:
    clean_prefix = prefix.strip().upper()
    return f"{clean_prefix}-{fiscal_year}-{seq:04d}"


def allocate_invoice_number(
    session: Session,
    *,
    prefix: str,
    issue_date: date,
    fy_start_month: int = 4,
) -> str:
    """
    Atomically increment and return the next invoice number inside an active write transaction.
    Caller must run inside `immediate_session(engine)` (`BEGIN IMMEDIATE`) so concurrent
    requests serialize cleanly at SQLite's write lock with zero duplicate numbers.
    """
    clean_prefix = prefix.strip().upper()
    fiscal_year = compute_fiscal_year(issue_date, fy_start_month)

    row = session.exec(
        text(
            """
            INSERT INTO invoice_sequences (prefix, fiscal_year, last_seq)
            VALUES (:prefix, :fiscal_year, 1)
            ON CONFLICT(prefix, fiscal_year)
            DO UPDATE SET last_seq = invoice_sequences.last_seq + 1
            RETURNING last_seq;
            """
        ).bindparams(prefix=clean_prefix, fiscal_year=fiscal_year)
    ).one()

    seq = int(row[0])
    return format_invoice_number(clean_prefix, fiscal_year, seq)
