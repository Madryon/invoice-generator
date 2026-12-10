"""FastAPI database session dependency and engine holder."""

from __future__ import annotations

from typing import Iterator

from fastapi import Request
from sqlalchemy import Engine
from sqlmodel import Session


def get_engine_from_request(request: Request) -> Engine:
    return request.app.state.engine


def get_session(request: Request) -> Iterator[Session]:
    """Yield a per-request SQLModel session with transaction commit/rollback."""
    engine: Engine = request.app.state.engine
    with Session(engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
