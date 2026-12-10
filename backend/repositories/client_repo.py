"""Client CRUD repository."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func
from sqlmodel import Session, select

from backend.core.errors import NotFoundError
from backend.models.tables import Client
from backend.schemas.client import ClientCreate, ClientListResponse, ClientResponse, ClientUpdate


def _to_response(row: Client) -> ClientResponse:
    assert row.id is not None
    return ClientResponse(
        id=row.id,
        name=row.name,
        email=row.email,
        phone=row.phone,
        tax_id=row.tax_id,
        address_line1=row.address_line1,
        address_line2=row.address_line2,
        city=row.city,
        state=row.state,
        postal_code=row.postal_code,
        country=row.country,
        notes=row.notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def create_client(session: Session, payload: ClientCreate) -> ClientResponse:
    now = datetime.now(timezone.utc)
    row = Client(
        **payload.model_dump(),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.flush()
    session.refresh(row)
    return _to_response(row)


def get_client(session: Session, client_id: int) -> ClientResponse:
    row = session.get(Client, client_id)
    if row is None:
        raise NotFoundError(f"Client {client_id} not found")
    return _to_response(row)


def list_clients(
    session: Session,
    *,
    limit: int = 20,
    offset: int = 0,
    q: str | None = None,
) -> ClientListResponse:
    stmt = select(Client)
    count_stmt = select(func.count()).select_from(Client)

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        cond = (
            Client.name.ilike(pattern)  # type: ignore[union-attr]
            | Client.email.ilike(pattern)  # type: ignore[union-attr]
            | Client.tax_id.ilike(pattern)  # type: ignore[union-attr]
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int(session.exec(count_stmt).one())
    rows = session.exec(
        stmt.order_by(Client.created_at.desc(), Client.id.desc())  # type: ignore[union-attr]
        .offset(offset)
        .limit(limit)
    ).all()

    return ClientListResponse(
        items=[_to_response(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def update_client(session: Session, client_id: int, payload: ClientUpdate) -> ClientResponse:
    row = session.get(Client, client_id)
    if row is None:
        raise NotFoundError(f"Client {client_id} not found")

    updates = payload.model_dump(exclude_unset=True)
    for key, val in updates.items():
        setattr(row, key, val)
    row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    session.flush()
    session.refresh(row)
    return _to_response(row)


def delete_client(session: Session, client_id: int) -> None:
    row = session.get(Client, client_id)
    if row is None:
        raise NotFoundError(f"Client {client_id} not found")
    session.delete(row)
    session.flush()
