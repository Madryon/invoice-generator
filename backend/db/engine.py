"""SQLAlchemy/SQLModel engine configuration with SQLite WAL performance pragmas."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, event
from sqlmodel import Session, create_engine

from backend.config import Settings, get_settings


def _ensure_sqlite_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///"):
        raw_path = database_url[len("sqlite:///") :]
        if raw_path and raw_path != ":memory:":
            Path(raw_path).resolve().parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(settings: Settings | None = None) -> Engine:
    """Create SQLAlchemy engine tuned for local SQLite concurrency and durability."""
    cfg = settings or get_settings()
    _ensure_sqlite_dir(cfg.database_url)

    is_sqlite = cfg.database_url.startswith("sqlite")
    is_memory = cfg.database_url in ("sqlite://", "sqlite:///:memory:")
    connect_args = {"check_same_thread": False, "timeout": 30.0} if is_sqlite else {}
    engine_kwargs: dict = {
        "echo": False,
        "connect_args": connect_args,
        "pool_pre_ping": True,
    }
    if is_sqlite and not is_memory:
        engine_kwargs["pool_size"] = 10
        engine_kwargs["max_overflow"] = 20
        engine_kwargs["pool_timeout"] = 30
    engine = create_engine(cfg.database_url, **engine_kwargs)

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
            # Allow explicit BEGIN / BEGIN IMMEDIATE control via SQLAlchemy `begin` hook.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.execute("PRAGMA busy_timeout=5000;")
                cursor.execute("PRAGMA cache_size=-20000;")
                cursor.execute("PRAGMA temp_store=MEMORY;")
                cursor.execute("PRAGMA mmap_size=67108864;")
            finally:
                cursor.close()

        @event.listens_for(engine, "begin")
        def _sqlite_begin(conn) -> None:
            sql = "BEGIN IMMEDIATE" if conn.info.get("begin_immediate") else "BEGIN"
            conn.exec_driver_sql(sql)

    return engine


@contextmanager
def immediate_session(engine: Engine) -> Iterator[Session]:
    """
    Open a SQLModel Session inside an immediate SQLite write transaction (`BEGIN IMMEDIATE`).
    Prevents snapshot-upgrade SQLITE_BUSY errors during atomic invoice sequence allocation.
    """
    conn = engine.connect()
    conn.info["begin_immediate"] = True
    try:
        with conn.begin():
            with Session(bind=conn, expire_on_commit=False) as session:
                yield session
                session.flush()
    finally:
        conn.info.pop("begin_immediate", None)
        conn.close()
