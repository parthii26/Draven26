"""Developer CLI: database setup, demo data, health.

    python cli.py init-db        # create/upgrade the schema
    python cli.py seed-demo      # insert synthetic demo candidates and jobs
    python cli.py reset-db       # DROP everything and recreate (destructive)
    python cli.py status         # show schema version and row counts
"""

from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal, engine
from app.schema import current_version, drop_all, init_db, table_names

logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")
logger = logging.getLogger("draven.cli")


def cmd_init_db() -> int:
    settings.ensure_directories()
    version = init_db()
    logger.info("Schema ready at version %s", version)
    logger.info("Database URL: %s", settings.database_url)
    if settings.database_path:
        logger.info("Database file: %s", settings.database_path)
    return 0


def cmd_reset_db() -> int:
    answer = input(
        f"This will DELETE all Draven data in {settings.database_url}\n"
        "Type 'yes' to continue: "
    )
    if answer.strip().lower() != "yes":
        logger.info("Aborted.")
        return 1
    drop_all(engine)
    version = init_db()
    logger.info("Database reset. Schema version %s", version)
    return 0


def cmd_seed_demo() -> int:
    from app.seed_data import seed_demo_data

    settings.ensure_directories()
    init_db(verbose=False)
    db = SessionLocal()
    try:
        created = seed_demo_data(db)
        db.commit()
    finally:
        db.close()
    logger.info("Demo data: %s", created)
    logger.info(
        "All records are synthetic. Phone numbers use the 90000000xx range and "
        "emails use the .invalid domain."
    )
    return 0


def cmd_status() -> int:
    from app.models import Application, AuditEvent, Call, Candidate, Job, ScreeningAnswer

    settings.ensure_directories()
    version = current_version()
    print(f"App name         : {settings.app_name}")
    print(f"Environment      : {settings.app_env}")
    print(f"Database URL     : {settings.database_url}")
    print(f"Schema version   : {version}")
    print(f"Tables           : {', '.join(table_names())}")
    print(f"Call provider    : {settings.call_provider} (simulated only)")
    print(f"Authentication   : disabled (local development)")
    print()

    db = SessionLocal()
    try:
        for model, label in (
            (Candidate, "Candidates"),
            (Job, "Jobs"),
            (Application, "Applications"),
            (Call, "Calls"),
            (ScreeningAnswer, "Screening answers"),
            (AuditEvent, "Audit events"),
        ):
            count = db.scalar(select(func.count()).select_from(model)) or 0
            print(f"{label:<18}: {count}")
    finally:
        db.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draven developer CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="Create or upgrade the database schema")
    sub.add_parser("reset-db", help="Drop and recreate all tables (destructive)")
    sub.add_parser("seed-demo", help="Insert synthetic demo data")
    sub.add_parser("status", help="Show schema version and row counts")

    args = parser.parse_args(argv)
    handlers = {
        "init-db": cmd_init_db,
        "reset-db": cmd_reset_db,
        "seed-demo": cmd_seed_demo,
        "status": cmd_status,
    }
    return handlers[args.command]()


if __name__ == "__main__":
    sys.exit(main())
