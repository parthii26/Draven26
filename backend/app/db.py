"""Database engine and session management.

Design notes
------------
* **Synchronous SQLAlchemy 2.x.** Simpler to reason about, no async plugin for
  the test suite, and identical semantics on SQLite and PostgreSQL.
* **Dialect-neutral schema.** No SQLite-only column types, no ``AUTOINCREMENT``
  keywords, no JSON-text hacks. Enum-like columns are stored as validated
  ``String`` values (see ``app.domain_enums``) rather than native ``ENUM``
  types, so the same models create cleanly on both engines.
* **PostgreSQL migration path.** Only ``DATABASE_URL`` changes. Connection
  pooling arguments are applied conditionally so SQLite does not receive
  ``pool_size`` (which it rejects).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    """Declarative base shared by every model."""


def _build_engine(url: str | None = None, *, echo: bool | None = None) -> Engine:
    """Create an engine with dialect-appropriate options."""
    resolved_url = url or settings.database_url
    is_sqlite = resolved_url.startswith("sqlite")

    kwargs: dict = {
        "echo": settings.sql_echo if echo is None else echo,
        "future": True,
    }
    if is_sqlite:
        # Allow use across threads (TestClient / uvicorn threadpool).
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 10

    engine = create_engine(resolved_url, **kwargs)

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _connection_record):  # pragma: no cover
            """Enable foreign keys and WAL on every SQLite connection."""
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


engine: Engine = _build_engine()

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
)


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a request-scoped session.

    Commits on success, rolls back on any exception, always closes.
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session for scripts, tests and background work."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
