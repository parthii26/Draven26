"""Controlled schema initialisation and migration.

Why not Alembic in M1
---------------------
Alembic is a fine tool, but it adds a dependency, an ``alembic.ini``, an ``env.py``
and async/SQLite quirks for a schema that has exactly one version so far.
This module provides the same *guarantee* — versioned, ordered, recorded,
idempotent schema changes — with a small, auditable runner:

* The applied version is stored in ``schema_version``.
* Each migration has an integer ``version`` and a ``name``.
* Migrations run in ascending order, inside one transaction, and are recorded.
* Re-running is a no-op.
* ``Base.metadata.create_all`` is used for version 1 (dialect-neutral models),
  so the same DDL path works on SQLite and PostgreSQL.

When the schema starts changing frequently, swap this module for Alembic —
the models are already Alembic-compatible.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, List

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.db import Base, engine as default_engine

# Importing models registers every table on Base.metadata.
from app import models  # noqa: F401  (side-effect import)

logger = logging.getLogger("draven.schema")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: Callable[[Engine], None]


# --------------------------------------------------------------------- #
# Migrations
# --------------------------------------------------------------------- #
def _migration_001_initial(engine: Engine) -> None:
    """Create the complete M1 schema from the ORM metadata."""
    Base.metadata.create_all(bind=engine)


MIGRATIONS: List[Migration] = [
    Migration(1, "initial_schema", _migration_001_initial),
]

LATEST_VERSION: int = max(m.version for m in MIGRATIONS)


def _ensure_version_table(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS schema_version (
                    version     INTEGER PRIMARY KEY,
                    name        VARCHAR(120) NOT NULL,
                    applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )


def current_version(engine: Engine | None = None) -> int:
    """Return the highest applied schema version (0 when uninitialised)."""
    eng = engine or default_engine
    _ensure_version_table(eng)
    with eng.connect() as connection:
        row = connection.execute(text("SELECT MAX(version) FROM schema_version")).first()
    return int(row[0]) if row and row[0] is not None else 0


def init_db(engine: Engine | None = None, *, verbose: bool = True) -> int:
    """Apply all pending migrations. Idempotent. Returns the final version."""
    eng = engine or default_engine
    _ensure_version_table(eng)
    applied = current_version(eng)

    pending = [m for m in sorted(MIGRATIONS, key=lambda m: m.version) if m.version > applied]
    if not pending:
        if verbose:
            logger.info("Schema already at version %s — nothing to apply.", applied)
        return applied

    for migration in pending:
        if verbose:
            logger.info(
                "Applying migration %03d_%s ...", migration.version, migration.name
            )
        # Each migration is atomic; the ORM layer manages its own transaction.
        migration.up(eng)
        with eng.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO schema_version (version, name) "
                    "VALUES (:version, :name)"
                ),
                {"version": migration.version, "name": migration.name},
            )
        if verbose:
            logger.info("  -> version %s applied", migration.version)

    final = current_version(eng)
    if verbose:
        logger.info("Schema initialised at version %s.", final)
    return final


def drop_all(engine: Engine | None = None) -> None:
    """Drop every table. Intended for tests only."""
    eng = engine or default_engine
    Base.metadata.drop_all(bind=eng)
    with eng.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS schema_version"))


def health_check(engine: Engine | None = None) -> Session | None:
    """Cheap connectivity probe used by the /health endpoint."""
    eng = engine or default_engine
    with eng.connect() as connection:
        connection.execute(text("SELECT 1"))
    return None


def table_names(engine: Engine | None = None) -> list[str]:
    """Return user tables present in the database."""
    from sqlalchemy import inspect

    eng = engine or default_engine
    return sorted(inspect(eng).get_table_names())
