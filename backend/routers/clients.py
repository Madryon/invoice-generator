"""Client CRUD endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlmodel import Session

from backend.db.session import get_session
from backend.repositories import client_repo
from backend.schemas.client import (
    ClientCreate,
    ClientListResponse,
    ClientResponse,
    ClientUpdate,
)
from backend.schemas.common import DeleteResponse

router = APIRouter(prefix="/api/clients", tags=["clients"])


@router.post("", response_model=ClientResponse, status_code=status.HTTP_201_CREATED)
def create_client(
    payload: ClientCreate,
    session: Session = Depends(get_session),
) -> ClientResponse:
    return client_repo.create_client(session, payload)


@router.get("", response_model=ClientListResponse)
def list_clients(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    q: Optional[str] = Query(default=None, max_length=120),
    session: Session = Depends(get_session),
) -> ClientListResponse:
    return client_repo.list_clients(session, limit=limit, offset=offset, q=q)


@router.get("/{client_id}", response_model=ClientResponse)
def get_client(
    client_id: int,
    session: Session = Depends(get_session),
) -> ClientResponse:
    return client_repo.get_client(session, client_id)


@router.put("/{client_id}", response_model=ClientResponse)
def update_client(
    client_id: int,
    payload: ClientUpdate,
    session: Session = Depends(get_session),
) -> ClientResponse:
    return client_repo.update_client(session, client_id, payload)


@router.delete("/{client_id}", response_model=DeleteResponse)
def delete_client(
    client_id: int,
    session: Session = Depends(get_session),
) -> DeleteResponse:
    client_repo.delete_client(session, client_id)
    return DeleteResponse(deleted=True, id=client_id)
