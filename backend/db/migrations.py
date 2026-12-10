"""Database schema creation, SQLite indexes, FTS5 search table, and default seed."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Engine, text
from sqlmodel import Session, SQLModel, select

# Import models so SQLModel.metadata registers all tables before create_all.
from backend.models.tables import (  # noqa: F401
    BusinessProfile,
    Client,
    Invoice,
    InvoiceItem,
    InvoiceSequence,
    ScanCache,
)


def init_db(engine: Engine, default_prefix: str = "INV") -> None:
    """Create tables, FTS5 virtual table, composite/search indexes, and default profile."""
    SQLModel.metadata.create_all(engine)

    with engine.begin() as conn:
        # Case-insensitive index for fast LIKE prefix searches and FTS5 for full-text search
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_invoices_client_name_nocase "
                "ON invoices (client_name COLLATE NOCASE);"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_clients_name_nocase "
                "ON clients (name COLLATE NOCASE);"
            )
        )
        conn.execute(
            text(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS invoices_fts USING fts5(
                    invoice_id UNINDEXED,
                    invoice_number,
                    client_name,
                    notes,
                    items_text,
                    tokenize='unicode61'
                );
                """
            )
        )

    # Seed singleton BusinessProfile if absent
    with Session(engine) as session:
        profile = session.exec(select(BusinessProfile).where(BusinessProfile.id == 1)).first()
        if profile is None:
            now = datetime.now(timezone.utc)
            session.add(
                BusinessProfile(
                    id=1,
                    business_name="My Business",
                    default_currency="INR",
                    default_tax_rate_str="0.00",
                    invoice_prefix=default_prefix,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()


def run_pragma_optimize(engine: Engine) -> None:
    """Run SQLite query planner optimization."""
    with engine.connect() as conn:
        conn.execute(text("PRAGMA optimize;"))
