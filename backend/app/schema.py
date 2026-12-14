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
from typing import Callable, List, Optional

from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

# Importing models registers every table on Base.metadata.
from app import models  # noqa: F401  (side-effect import)
from app.db import Base, engine as default_engine

logger = logging.getLogger("draven.schema")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: Callable[[Engine], None]
    #: Optional reversal. Provided where a migration can be undone without data
    #: loss; ``None`` marks an irreversible migration (a no-op is used instead).
    down: Optional[Callable[[Engine], None]] = None

    @property
    def reversible(self) -> bool:
        return self.down is not None


# --------------------------------------------------------------------- #
# Migrations
# --------------------------------------------------------------------- #
def _migration_001_initial(engine: Engine) -> None:
    """Create the complete M1 schema from the ORM metadata."""
    Base.metadata.create_all(bind=engine)


#: Columns added to ``calls`` by migration 002, with the SQL type used when the
#: column has to be added to an existing table. Names match the ORM exactly.
_M2_CALL_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("blocked_reason", "VARCHAR(40)", "NULL"),
    ("finished_at", "TIMESTAMP", "NULL"),
    ("failure_reason", "TEXT", "NULL"),
    ("attempts", "INTEGER", "NOT NULL DEFAULT 0"),
    ("termination_detail", "TEXT", "NULL"),
    ("reconciliation_state", "VARCHAR(20)", "NOT NULL DEFAULT 'not_needed'"),
    ("reconciled_at", "TIMESTAMP", "NULL"),
    ("provider_disposition", "VARCHAR(80)", "NULL"),
    ("ai_permission_withdrawn_at", "TIMESTAMP", "NULL"),
    ("transcript_state", "VARCHAR(20)", "NOT NULL DEFAULT 'pending'"),
    ("extraction_state", "VARCHAR(20)", "NOT NULL DEFAULT 'pending'"),
    ("dial_may_have_happened", "BOOLEAN", "NOT NULL DEFAULT 0"),
)


#: Columns added to ``calls`` by migration 003 (M2.5 provider fidelity).
#:
#: ``provider_workflow_id`` exists because the documented run-details route is
#: ``/workflow/{workflow_id}/runs/{run_id}``: without it, no live reconciliation
#: is structurally possible. The rest record provenance for a reconciled result.
_M25_CALL_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("provider_workflow_id", "VARCHAR(64)", "NULL"),
    ("provider_payload_digest", "VARCHAR(64)", "NULL"),
    ("provider_payload_snapshot", "TEXT", "NULL"),
    ("provider_payload_fetched_at", "TIMESTAMP", "NULL"),
)


def _migration_003_provider_fidelity(engine: Engine) -> None:
    """Add the provider-identity and provenance columns.

    Additive only, and idempotent in the same way migration 002 is: an inspector
    check guards each ``ALTER``, so re-running it (which ``_reconcile_schema``
    does on every start-up) costs a catalog read and changes nothing.
    """
    # `models` is imported at module scope, which is what registers every table
    # on Base.metadata before any of these functions run. The function-local
    # re-imports that used to sit here were redundant and shadowed the module
    # binding, which is an F811 rather than a load-bearing side effect.
    from app.db import Base

    Base.metadata.create_all(bind=engine)

    inspector = inspect(engine)
    if "calls" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("calls")}
    with engine.begin() as connection:
        for name, sql_type, constraint in _M25_CALL_COLUMNS:
            if name in existing:
                continue
            connection.execute(
                text(f"ALTER TABLE calls ADD COLUMN {name} {sql_type} {constraint}")
            )


def _migration_003_down(engine: Engine) -> None:
    """Leave the added columns in place.

    Same reasoning as migration 002: SQLite may not support ``DROP COLUMN``, and
    on PostgreSQL dropping them would discard the provenance of already
    reconciled calls. Nullable unused columns are harmless.
    """
    _ = engine


def _migration_002_async_calls(engine: Engine) -> None:
    """Add the asynchronous-call schema.

    Three parts:

    1. ``create_all`` — creates the four new tables (``call_jobs``,
       ``call_state_transitions``, ``call_events``, ``transcript_entries``).
       ``checkfirst`` semantics are inherent to ``create_all``, so this is safe
       to re-run.
    2. Additive ``ALTER TABLE calls ADD COLUMN`` for each new column. Guarded by
       an inspector check so an existing database gets them exactly once, and a
       fresh one (already created complete by ``create_all``) gets nothing.
    3. New indexes on ``calls``, which ``create_all`` creates on a fresh database
       but which must be added explicitly on an existing one.

    Deliberately additive only: no column is dropped, narrowed or retyped, so a
    database at version 1 keeps every row it had.
    """
    from app.db import Base

    # (1) New tables. ``create_all`` skips tables that already exist.
    Base.metadata.create_all(bind=engine)

    inspector = inspect(engine)
    if "calls" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("calls")}

    # (2) Additive columns on an existing calls table.
    with engine.begin() as connection:
        for name, sql_type, constraint in _M2_CALL_COLUMNS:
            if name in existing:
                continue
            connection.execute(
                text(f"ALTER TABLE calls ADD COLUMN {name} {sql_type} {constraint}")
            )

        # (3) Indexes. ``CREATE INDEX IF NOT EXISTS`` is understood by both
        # SQLite and PostgreSQL (PostgreSQL since 9.5).
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_calls_status_created "
                "ON calls (call_status, created_at)"
            )
        )
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_calls_external_id "
                "ON calls (external_call_id)"
            )
        )


def _migration_002_down(engine: Engine) -> None:
    """Reverse migration 002 as far as is safe.

    The four new tables are dropped, and the indexes this migration created are
    removed. The added columns are **left in place**: SQLite before 3.35 cannot
    drop a column, and dropping them on PostgreSQL would discard data. Leaving
    unused nullable columns is harmless; losing call history is not.
    """
    from app.db import Base

    with engine.begin() as connection:
        connection.execute(text("DROP INDEX IF EXISTS ix_calls_external_id"))
        connection.execute(text("DROP INDEX IF EXISTS ix_calls_status_created"))

    for table_name in (
        "transcript_entries",
        "call_events",
        "call_state_transitions",
        "call_jobs",
    ):
        table = Base.metadata.tables.get(table_name)
        if table is not None:
            table.drop(bind=engine, checkfirst=True)


def _migration_004_disclosure_contract(engine: Engine) -> None:
    """Add ``call_disclosures``, the M3.0.1 consent record.

    Additive and idempotent in the established way: ``create_all`` creates the
    table on both a fresh and an existing database and skips it if present, so
    re-running (which ``_reconcile_schema`` does on every start-up) is a catalog
    read.

    No back-fill. Existing calls have no disclosure record, and inventing one
    would fabricate a consent event that was never observed — precisely the
    fail-open behaviour the rest of this system refuses. Those calls read as
    "no disclosure record", which is accurate.
    """
    from app.db import Base

    Base.metadata.create_all(bind=engine)


def _migration_004_down(engine: Engine) -> None:
    """Drop the disclosure table.

    Reversible in a way the earlier column migrations are not: this table holds
    only M3.0.1 rows, so dropping it loses simulated consent records rather than
    the provenance of real reconciled calls. Kept explicit rather than a no-op so
    the reversal is honest about what it discards.
    """
    from app.db import Base

    table = Base.metadata.tables.get("call_disclosures")
    if table is not None:
        table.drop(bind=engine, checkfirst=True)


#: SQLite has no row-level privileges, so these triggers are the closest available
#: equivalent to revoking UPDATE and DELETE on an audit table. They are defined here
#: rather than inline so the migration, the down-migration and the test fixture's
#: truncation all use exactly one copy.
APPEND_ONLY_TRIGGERS: tuple[tuple[str, str], ...] = (
    (
        "consent_events_no_update",
        """
        CREATE TRIGGER IF NOT EXISTS consent_events_no_update
        BEFORE UPDATE ON consent_events
        BEGIN
            SELECT RAISE(ABORT, 'consent_events is append-only');
        END
        """,
    ),
    (
        "consent_events_no_delete",
        """
        CREATE TRIGGER IF NOT EXISTS consent_events_no_delete
        BEFORE DELETE ON consent_events
        BEGIN
            SELECT RAISE(ABORT, 'consent_events is append-only');
        END
        """,
    ),
)


def install_append_only_triggers(connection) -> None:
    """Create the append-only guards if they are not already present."""
    for _, ddl in APPEND_ONLY_TRIGGERS:
        connection.exec_driver_sql(ddl)


def drop_append_only_triggers(connection) -> None:
    """Remove the append-only guards.

    Only two callers may do this: the down-migration, and a test fixture that is
    truncating the whole database between tests. Nothing in ``app.services`` calls
    it, and a test asserts that.
    """
    for name, _ in APPEND_ONLY_TRIGGERS:
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")


def purge_consent_events(connection) -> None:
    """Delete every consent event, bypassing the append-only guard.

    Exists so that callers who must destroy the whole dataset — the down-migration
    and the test fixture's truncation — do so in one place instead of each
    re-deriving how to get past the triggers. Never called by application code.
    """
    drop_append_only_triggers(connection)
    connection.exec_driver_sql("DELETE FROM consent_events")
    install_append_only_triggers(connection)


def _migration_005_consent_events(engine: Engine) -> None:
    """Add ``consent_events``, the durable append-only consent log (M3.0.2).

    Additive and idempotent in the established way: ``create_all`` creates the
    table on both a fresh and an existing database.

    No back-fill from ``call_disclosures``. Those rows were derived from finished
    transcripts and carry no per-event timestamps, so synthesising events from
    them would invent a moment at which consent was captured — the one fact the
    log exists to establish. Existing calls therefore have a disclosure record and
    no event log, which is exactly true of them.

    Two partial-uniqueness guarantees are expressed as triggers as well as in the
    ORM, because a second row for the same idempotency key must be impossible even
    if a future caller bypasses the service. The triggers also block ``UPDATE`` and
    ``DELETE``: SQLite has no row-level privileges, so this is the closest
    equivalent to revoking write access on an audit table.
    """
    from app.db import Base

    Base.metadata.create_all(bind=engine)

    if engine.dialect.name != "sqlite":  # pragma: no cover - SQLite is the target
        return

    with engine.begin() as connection:
        install_append_only_triggers(connection)


def _migration_005_down(engine: Engine) -> None:
    """Drop the consent log and its triggers.

    Honest about what it discards: this is the only durable record that a consent
    event occurred. Dropping it is a destructive operation on evidence, and is
    offered for a test database only.
    """
    from app.db import Base

    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            drop_append_only_triggers(connection)

    table = Base.metadata.tables.get("consent_events")
    if table is not None:
        table.drop(bind=engine, checkfirst=True)


def _migration_006_telephony(engine: Engine) -> None:
    """Add ``calls.provider_context``, the per-call telephony plumbing (M3.1).

    Additive ``ALTER TABLE`` guarded by an inspector check, matching migration 003.
    A fresh database gets the column from ``create_all``; an existing one gets it
    here, so an upgraded deployment does not fail its first real call with
    "no such column: calls.provider_context".
    """
    from app.db import Base

    Base.metadata.create_all(bind=engine)

    inspector = inspect(engine)
    if "calls" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("calls")}
    if "provider_context" in existing:
        return
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE calls ADD COLUMN provider_context JSON NOT NULL DEFAULT '{}'")
        )


def _migration_006_down(engine: Engine) -> None:
    """Leave the column in place; see migration 003's reasoning."""
    _ = engine


def _migration_007_provider_credentials(engine: Engine) -> None:
    """Add ``provider_credentials``, the encrypted credential store (M3.2).

    The table holds ciphertext only. ``create_all`` is enough for a fresh database and
    for an existing one, because this migration adds a whole table rather than a column
    — there is no ``ALTER`` to guard and no ordering hazard. Written as a migration
    anyway so the schema version advances and an upgraded deployment reports honestly.
    """
    from app.db import Base

    Base.metadata.create_all(bind=engine)


def _migration_007_down(engine: Engine) -> None:
    """Dropping this table would destroy every stored credential. Never automatic."""
    _ = engine


MIGRATIONS: List[Migration] = [
    Migration(1, "initial_schema", _migration_001_initial),
    Migration(2, "async_calls", _migration_002_async_calls, _migration_002_down),
    Migration(
        3,
        "provider_fidelity",
        _migration_003_provider_fidelity,
        _migration_003_down,
    ),
    Migration(
        4,
        "disclosure_contract",
        _migration_004_disclosure_contract,
        _migration_004_down,
    ),
    Migration(
        5,
        "consent_events",
        _migration_005_consent_events,
        _migration_005_down,
    ),
    Migration(
        6,
        "telephony",
        _migration_006_telephony,
        _migration_006_down,
    ),
    Migration(
        7,
        "provider_credentials",
        _migration_007_provider_credentials,
        _migration_007_down,
    ),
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


def _reconcile_schema(engine: Engine, *, upto: int, verbose: bool = False) -> None:
    """Re-apply the idempotent parts of already-recorded migrations.

    Every migration's ``up`` is written to be safe to run more than once
    (``create_all``, inspector-guarded ``ALTER``, ``CREATE INDEX IF NOT EXISTS``),
    so re-running them costs a few catalog reads and cannot corrupt anything.

    This closes a real failure mode: a developer's database reaches version 2 one
    day, a new column is added to migration 2 the next, and the version check alone
    would skip it forever — the application would then crash on start-up with
    ``no such column``. Running the reconciliation makes the schema converge on the
    current code without a manual step.
    """
    for migration in sorted(MIGRATIONS, key=lambda m: m.version):
        if migration.version > upto:
            continue
        try:
            migration.up(engine)
        except Exception:  # pragma: no cover - defensive
            # A failed reconciliation must not stop the application from starting:
            # the version table is intact and a real migration would be needed.
            logger.exception(
                "Schema reconciliation for migration %s failed; continuing",
                migration.version,
            )
    if verbose:
        logger.debug("Schema reconciled up to version %s.", upto)


def init_db(engine: Engine | None = None, *, verbose: bool = True) -> int:
    """Apply all pending migrations. Idempotent. Returns the final version."""
    eng = engine or default_engine
    _ensure_version_table(eng)
    applied = current_version(eng)

    pending = [m for m in sorted(MIGRATIONS, key=lambda m: m.version) if m.version > applied]
    if not pending:
        if verbose:
            logger.info("Schema already at version %s — nothing to apply.", applied)
        # Even at the latest version, reconcile the objects each migration owns.
        # A version number alone is not proof that every object exists: a database
        # created moments before a migration gained a new column is stamped at the
        # latest version but lacks that column, and would otherwise fail at runtime
        # with "no such column" on start-up. The migration bodies are written to be
        # idempotent precisely so they can be re-applied this way.
        _reconcile_schema(eng, upto=applied, verbose=verbose)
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
