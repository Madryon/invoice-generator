"""Invoice repository with selectinload anti-N+1 queries, FTS5 search, and atomic creation."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Engine, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from backend.config import Settings
from backend.core.errors import ConflictError, NotFoundError, ValidationAppError
from backend.db.engine import immediate_session
from backend.models.tables import BusinessProfile, Client, Invoice, InvoiceItem
from backend.schemas.invoice import (
    InvoiceCreate,
    InvoiceItemResponse,
    InvoiceListResponse,
    InvoiceResponse,
    InvoiceStatsResponse,
    InvoiceUpdate,
)
from backend.services.calc import (
    LineCalculationInput,
    calculate_invoice_totals,
    format_minor,
)
from backend.services.numbering import allocate_invoice_number


def invoice_to_response(inv: Invoice) -> InvoiceResponse:
    assert inv.id is not None
    sorted_items = sorted(inv.items, key=lambda it: it.position)
    return InvoiceResponse(
        id=inv.id,
        invoice_number=inv.invoice_number,
        client_id=inv.client_id,
        client_name=inv.client_name,
        client_email=inv.client_email,
        client_phone=inv.client_phone,
        client_tax_id=inv.client_tax_id,
        client_address=inv.client_address,
        status=inv.status,  # type: ignore[arg-type]
        currency=inv.currency,  # type: ignore[arg-type]
        issue_date=inv.issue_date,
        due_date=inv.due_date,
        tax_rate=inv.tax_rate_str,
        subtotal=format_minor(inv.subtotal_minor),
        subtotal_minor=inv.subtotal_minor,
        discount_amount=format_minor(inv.discount_minor),
        discount_minor=inv.discount_minor,
        tax_amount=format_minor(inv.tax_amount_minor),
        tax_amount_minor=inv.tax_amount_minor,
        total=format_minor(inv.total_minor),
        total_minor=inv.total_minor,
        notes=inv.notes,
        terms=inv.terms,
        source_scan_hash=inv.source_scan_hash,
        items=[
            InvoiceItemResponse(
                id=it.id or 0,
                position=it.position,
                description=it.description,
                qty=it.qty_str,
                unit=it.unit,
                rate=format_minor(it.rate_minor),
                rate_minor=it.rate_minor,
                tax_rate=it.tax_rate_str,
                line_subtotal=format_minor(it.line_subtotal_minor),
                line_subtotal_minor=it.line_subtotal_minor,
                line_tax=format_minor(it.line_tax_minor),
                line_tax_minor=it.line_tax_minor,
                line_total=format_minor(it.line_total_minor),
                line_total_minor=it.line_total_minor,
                confidence=it.confidence,
                needs_review=it.needs_review,
            )
            for it in sorted_items
        ],
        created_at=inv.created_at,
        updated_at=inv.updated_at,
    )


def _format_client_address(client: Client) -> str | None:
    parts = [
        p
        for p in (
            client.address_line1,
            client.address_line2,
            ", ".join(x for x in (client.city, client.state, client.postal_code) if x),
            client.country,
        )
        if p
    ]
    return "\n".join(parts) if parts else None


def _resolve_client_snapshot(session: Session, payload: Any) -> dict[str, Any]:
    client_name = payload.client_name.strip() if payload.client_name else None
    client_email = payload.client_email
    client_phone = payload.client_phone
    client_tax_id = payload.client_tax_id
    client_address = payload.client_address

    if payload.client_id is not None:
        client = session.get(Client, payload.client_id)
        if client is None:
            raise NotFoundError(f"Client {payload.client_id} not found")
        client_name = client_name or client.name
        client_email = client_email if client_email is not None else client.email
        client_phone = client_phone if client_phone is not None else client.phone
        client_tax_id = client_tax_id if client_tax_id is not None else client.tax_id
        client_address = client_address if client_address is not None else _format_client_address(client)

    if not client_name:
        raise ValidationAppError("client_name is required when client_id is not provided")

    return {
        "client_id": payload.client_id,
        "client_name": client_name,
        "client_email": client_email,
        "client_phone": client_phone,
        "client_tax_id": client_tax_id,
        "client_address": client_address,
    }


def _sync_fts(session: Session, inv: Invoice, items_descriptions: list[str]) -> None:
    assert inv.id is not None
    session.exec(text("DELETE FROM invoices_fts WHERE invoice_id = :inv_id").bindparams(inv_id=inv.id))
    session.exec(
        text(
            """
            INSERT INTO invoices_fts (invoice_id, invoice_number, client_name, notes, items_text)
            VALUES (:invoice_id, :invoice_number, :client_name, :notes, :items_text)
            """
        ).bindparams(
            invoice_id=inv.id,
            invoice_number=inv.invoice_number,
            client_name=inv.client_name,
            notes=inv.notes or "",
            items_text=" ".join(items_descriptions),
        )
    )


def _delete_fts(session: Session, invoice_id: int) -> None:
    session.exec(text("DELETE FROM invoices_fts WHERE invoice_id = :inv_id").bindparams(inv_id=invoice_id))


def create_invoice(
    engine: Engine,
    settings: Settings,
    payload: InvoiceCreate,
) -> InvoiceResponse:
    """Create an invoice atomically with server-computed totals and race-free numbering."""
    try:
        computed = calculate_invoice_totals(
            [
                LineCalculationInput(qty=it.qty, rate=it.rate, tax_rate=it.tax_rate)
                for it in payload.items
            ],
            discount_amount=payload.discount_amount,
            invoice_tax_rate=payload.tax_rate,
        )
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc

    try:
        with immediate_session(engine) as session:
            snapshot = _resolve_client_snapshot(session, payload)
            if payload.invoice_number:
                invoice_number = payload.invoice_number.strip()
            else:
                profile = session.exec(select(BusinessProfile).where(BusinessProfile.id == 1)).first()
                prefix = payload.prefix or (
                    profile.invoice_prefix if profile else settings.default_invoice_prefix
                )
                invoice_number = allocate_invoice_number(
                    session,
                    prefix=prefix,
                    issue_date=payload.issue_date,
                    fy_start_month=settings.financial_year_start_month,
                )

            now = datetime.now(timezone.utc)
            inv = Invoice(
                invoice_number=invoice_number,
                client_id=snapshot["client_id"],
                client_name=snapshot["client_name"],
                client_email=snapshot["client_email"],
                client_phone=snapshot["client_phone"],
                client_tax_id=snapshot["client_tax_id"],
                client_address=snapshot["client_address"],
                status=payload.status,
                currency=payload.currency,
                issue_date=payload.issue_date,
                due_date=payload.due_date,
                tax_rate_str=f"{payload.tax_rate:.2f}",
                subtotal_minor=computed.subtotal_minor,
                discount_minor=computed.discount_minor,
                tax_amount_minor=computed.tax_amount_minor,
                total_minor=computed.total_minor,
                notes=payload.notes,
                terms=payload.terms,
                source_scan_hash=payload.source_scan_hash,
                created_at=now,
                updated_at=now,
            )
            session.add(inv)
            session.flush()
            assert inv.id is not None

            descriptions: list[str] = []
            created_items: list[InvoiceItem] = []
            for pos, (raw_item, calc_item) in enumerate(zip(payload.items, computed.items)):
                descriptions.append(raw_item.description)
                row_item = InvoiceItem(
                    invoice_id=inv.id,
                    position=pos,
                    description=raw_item.description,
                    qty_str=calc_item.qty_str,
                    unit=raw_item.unit,
                    rate_minor=calc_item.rate_minor,
                    tax_rate_str=calc_item.tax_rate_str,
                    line_subtotal_minor=calc_item.line_subtotal_minor,
                    line_tax_minor=calc_item.line_tax_minor,
                    line_total_minor=calc_item.line_total_minor,
                    confidence=raw_item.confidence,
                    needs_review=raw_item.needs_review,
                )
                session.add(row_item)
                created_items.append(row_item)

            session.flush()
            inv.items = created_items
            _sync_fts(session, inv, descriptions)
            return invoice_to_response(inv)
    except IntegrityError as exc:
        raise ConflictError(f"Invoice number '{payload.invoice_number}' already exists") from exc


def get_invoice(session: Session, invoice_id: int) -> InvoiceResponse:
    stmt = (
        select(Invoice)
        .where(Invoice.id == invoice_id)
        .options(selectinload(Invoice.items))  # type: ignore[arg-type]
    )
    inv = session.exec(stmt).first()
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} not found")
    return invoice_to_response(inv)


def _fts_matching_ids(session: Session, q: str) -> list[int] | None:
    tokens = re.findall(r"[A-Za-z0-9_]+", q)
    if not tokens:
        return None
    fts_query = " AND ".join(f"{tok}*" for tok in tokens)
    rows = session.exec(
        text("SELECT invoice_id FROM invoices_fts WHERE invoices_fts MATCH :query").bindparams(
            query=fts_query
        )
    ).all()
    return [int(r[0]) for r in rows]


def _apply_invoice_filters(
    session: Session,
    stmt: Any,
    count_stmt: Any,
    *,
    status: str | None,
    client_id: int | None,
    q: str | None,
) -> tuple[Any, Any]:
    if status:
        stmt = stmt.where(Invoice.status == status)
        count_stmt = count_stmt.where(Invoice.status == status)
    if client_id is not None:
        stmt = stmt.where(Invoice.client_id == client_id)
        count_stmt = count_stmt.where(Invoice.client_id == client_id)
    if q and q.strip():
        cleaned = q.strip()
        pattern = f"%{cleaned}%"
        fts_ids = _fts_matching_ids(session, cleaned)
        like_cond = (
            Invoice.invoice_number.ilike(pattern)  # type: ignore[union-attr]
            | Invoice.client_name.ilike(pattern)  # type: ignore[union-attr]
        )
        if fts_ids:
            cond = like_cond | Invoice.id.in_(fts_ids)  # type: ignore[union-attr]
        else:
            cond = like_cond
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    return stmt, count_stmt


def list_invoices(
    session: Session,
    *,
    limit: int = 20,
    offset: int = 0,
    status: str | None = None,
    client_id: int | None = None,
    q: str | None = None,
    sort: str = "created_at_desc",
) -> InvoiceListResponse:
    stmt = select(Invoice).options(selectinload(Invoice.items))  # type: ignore[arg-type]
    count_stmt = select(func.count()).select_from(Invoice)
    stmt, count_stmt = _apply_invoice_filters(
        session, stmt, count_stmt, status=status, client_id=client_id, q=q
    )

    if sort == "created_at_asc":
        order_clauses = (Invoice.created_at.asc(), Invoice.id.asc())  # type: ignore[union-attr]
    elif sort == "issue_date_desc":
        order_clauses = (Invoice.issue_date.desc(), Invoice.id.desc())  # type: ignore[union-attr]
    else:
        order_clauses = (Invoice.created_at.desc(), Invoice.id.desc())  # type: ignore[union-attr]

    total = int(session.exec(count_stmt).one())
    rows = session.exec(stmt.order_by(*order_clauses).offset(offset).limit(limit)).all()

    return InvoiceListResponse(
        items=[invoice_to_response(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def list_all_invoices_for_export(
    session: Session,
    *,
    status: str | None = None,
    client_id: int | None = None,
    q: str | None = None,
) -> list[InvoiceResponse]:
    stmt = select(Invoice).options(selectinload(Invoice.items))  # type: ignore[arg-type]
    count_stmt = select(func.count()).select_from(Invoice)
    stmt, _ = _apply_invoice_filters(
        session, stmt, count_stmt, status=status, client_id=client_id, q=q
    )
    rows = session.exec(
        stmt.order_by(Invoice.created_at.desc(), Invoice.id.desc())  # type: ignore[union-attr]
    ).all()
    return [invoice_to_response(r) for r in rows]


def update_invoice(
    session: Session,
    invoice_id: int,
    payload: InvoiceUpdate,
) -> InvoiceResponse:
    stmt = (
        select(Invoice)
        .where(Invoice.id == invoice_id)
        .options(selectinload(Invoice.items))  # type: ignore[arg-type]
    )
    inv = session.exec(stmt).first()
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} not found")

    try:
        computed = calculate_invoice_totals(
            [
                LineCalculationInput(qty=it.qty, rate=it.rate, tax_rate=it.tax_rate)
                for it in payload.items
            ],
            discount_amount=payload.discount_amount,
            invoice_tax_rate=payload.tax_rate,
        )
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc

    snapshot = _resolve_client_snapshot(session, payload)
    inv.client_id = snapshot["client_id"]
    inv.client_name = snapshot["client_name"]
    inv.client_email = snapshot["client_email"]
    inv.client_phone = snapshot["client_phone"]
    inv.client_tax_id = snapshot["client_tax_id"]
    inv.client_address = snapshot["client_address"]
    inv.status = payload.status
    inv.currency = payload.currency
    inv.issue_date = payload.issue_date
    inv.due_date = payload.due_date
    inv.tax_rate_str = f"{payload.tax_rate:.2f}"
    inv.subtotal_minor = computed.subtotal_minor
    inv.discount_minor = computed.discount_minor
    inv.tax_amount_minor = computed.tax_amount_minor
    inv.total_minor = computed.total_minor
    inv.notes = payload.notes
    inv.terms = payload.terms
    inv.source_scan_hash = payload.source_scan_hash
    inv.updated_at = datetime.now(timezone.utc)

    # Replace items cleanly via orphan deletion
    inv.items.clear()
    session.flush()

    descriptions: list[str] = []
    assert inv.id is not None
    for pos, (raw_item, calc_item) in enumerate(zip(payload.items, computed.items)):
        descriptions.append(raw_item.description)
        inv.items.append(
            InvoiceItem(
                invoice_id=inv.id,
                position=pos,
                description=raw_item.description,
                qty_str=calc_item.qty_str,
                unit=raw_item.unit,
                rate_minor=calc_item.rate_minor,
                tax_rate_str=calc_item.tax_rate_str,
                line_subtotal_minor=calc_item.line_subtotal_minor,
                line_tax_minor=calc_item.line_tax_minor,
                line_total_minor=calc_item.line_total_minor,
                confidence=raw_item.confidence,
                needs_review=raw_item.needs_review,
            )
        )

    session.add(inv)
    session.flush()
    _sync_fts(session, inv, descriptions)
    return invoice_to_response(inv)


def update_invoice_status(
    session: Session, invoice_id: int, new_status: str
) -> InvoiceResponse:
    stmt = (
        select(Invoice)
        .where(Invoice.id == invoice_id)
        .options(selectinload(Invoice.items))  # type: ignore[arg-type]
    )
    inv = session.exec(stmt).first()
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} not found")
    inv.status = new_status
    inv.updated_at = datetime.now(timezone.utc)
    session.add(inv)
    session.flush()
    return invoice_to_response(inv)


def delete_invoice(session: Session, invoice_id: int) -> None:
    inv = session.get(Invoice, invoice_id)
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} not found")
    _delete_fts(session, invoice_id)
    session.delete(inv)
    session.flush()


def get_invoice_stats(session: Session) -> InvoiceStatsResponse:
    rows = session.exec(
        select(
            Invoice.status,
            Invoice.currency,
            func.count(Invoice.id),
            func.coalesce(func.sum(Invoice.total_minor), 0),
        ).group_by(Invoice.status, Invoice.currency)
    ).all()

    counts = {"draft": 0, "issued": 0, "paid": 0, "cancelled": 0}
    paid_minor: dict[str, int] = {}
    outstanding_minor: dict[str, int] = {}

    for status_val, currency, cnt, total_minor in rows:
        counts[status_val] = counts.get(status_val, 0) + int(cnt)
        if status_val == "paid":
            paid_minor[currency] = paid_minor.get(currency, 0) + int(total_minor or 0)
        elif status_val in ("draft", "issued"):
            outstanding_minor[currency] = outstanding_minor.get(currency, 0) + int(total_minor or 0)

    return InvoiceStatsResponse(
        total_count=sum(counts.values()),
        draft_count=counts["draft"],
        issued_count=counts["issued"],
        paid_count=counts["paid"],
        cancelled_count=counts["cancelled"],
        paid_totals_by_currency={k: format_minor(v) for k, v in sorted(paid_minor.items())},
        outstanding_totals_by_currency={
            k: format_minor(v) for k, v in sorted(outstanding_minor.items())
        },
    )
