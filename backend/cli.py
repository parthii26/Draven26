"""Developer CLI: database setup, demo data, health.

python cli.py init-db        # create/upgrade the schema
python cli.py seed-demo      # insert synthetic demo candidates and jobs
python cli.py reset-db       # DROP everything and recreate (destructive)
python cli.py status         # show schema version and row counts
python cli.py demo-seed      # seed the ISOLATED demonstration database
"""

from __future__ import annotations

import argparse
import logging
import os
import pathlib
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
        f"This will DELETE all Draven data in {settings.database_url}\nType 'yes' to continue: "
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


def cmd_provision_key() -> int:
    """Create the encryption key that protects stored provider credentials, once."""
    from app.security import credentials as creds

    status = creds.key_status()
    if status.configured and status.protection_verified:
        logger.info("A verified credential key already exists at %s", status.path)
        logger.info("Refusing to replace it: that would make every stored credential unreadable.")
        return 0
    # Default alongside the database, so a deployment has one directory to protect.
    # The env var, when set, always wins — that is how a container or a Windows runner
    # points at a path outside the working tree.
    db_path = settings.database_path
    default_target = (
        db_path.parent / "credentials.key"
        if db_path is not None
        else pathlib.Path("data/credentials.key")
    )
    target = os.environ.get(creds.KEY_PATH_ENV) or str(default_target)
    try:
        result = creds.provision_key_file(target)
    except creds.CredentialStoreError as exc:
        logger.error("%s", exc)
        return 1
    logger.info("Credential key created at %s", result.path)
    logger.info(
        "Protection: %s (%s)",
        result.protection_mechanism,
        "verified" if result.protection_verified else "NOT verified",
    )
    logger.info("Keep this file. Losing it makes every stored credential unreadable.")
    return 0


def cmd_set_credential() -> int:
    """Store a provider credential. The value is read without echo and never printed."""
    import getpass

    from app.security.credentials import CredentialStoreError
    from app.services import provider_credentials as store

    provider = input(f"Provider ({', '.join(sorted(store.KNOWN_CREDENTIALS))}): ").strip().lower()
    if provider not in store.KNOWN_CREDENTIALS:
        logger.error("Unknown provider %r.", provider)
        return 2
    names = sorted(store.KNOWN_CREDENTIALS[provider])
    name = input(f"Credential ({', '.join(names)}): ").strip().lower()
    if name not in names:
        logger.error("Unknown credential %r for %s.", name, provider)
        return 2

    # getpass, so the key never appears on the terminal, in shell history, or in a
    # scrollback buffer that gets pasted somewhere later.
    value = getpass.getpass(f"Paste the {provider}/{name} value (input is hidden): ")
    if not value.strip():
        logger.error("Nothing entered. No credential was stored.")
        return 1

    db = SessionLocal()
    try:
        summary = store.set_credential(db, provider=provider, name=name, value=value)
    except (store.CredentialInputError, CredentialStoreError) as exc:
        logger.error("%s", exc)
        return 1
    finally:
        db.close()
        # Drop the reference so a traceback in this frame cannot capture it.
        del value

    print()
    logger.info("Stored %s/%s — %s", summary.provider, summary.name, summary.hint)
    logger.info("The value is encrypted at rest and will never be displayed again.")
    return 0


def cmd_credentials() -> int:
    """List every credential slot and whether it is filled. Never a value."""
    from app.services import provider_credentials as store

    db = SessionLocal()
    try:
        rows = store.list_credentials(db)
    finally:
        db.close()
    print()
    print(f"  {'provider':<10} {'credential':<12} {'set':<5} hint")
    for row in rows:
        print(
            f"  {row.provider:<10} {row.name:<12} {'yes' if row.configured else 'no':<5} {row.hint}"
        )
    print()
    return 0


def cmd_check_gemini() -> int:
    """Open one real Gemini Live session and report whether setup was accepted.

    Makes a genuine network call to Google. Sends no audio and places no call.
    """
    from app.adapters import gemini_live_check as live
    from app.adapters.gemini_realtime import CONTRACT
    from app.services import provider_credentials as store

    db = SessionLocal()
    try:
        key = store.get_credential(db, provider="gemini", name="api_key")
    finally:
        db.close()

    if key is None:
        logger.error(
            "No Gemini key is stored. Run `python cli.py set-credential` first "
            "(provider: gemini, credential: api_key). Nothing was attempted."
        )
        return 2

    logger.info("Contacting %s ...", live.LIVE_API_HOST)
    try:
        result = live.check_connection(
            key,
            model=CONTRACT.model,
            voice=CONTRACT.voice,
            language=CONTRACT.language,
        )
    finally:
        del key

    report = result.to_report()
    print()
    print(f"  model            {report['model']}")
    print(f"  attempted        {report['attempted']}")
    print(f"  connected        {report['connected']}")
    print(f"  setup complete   {report['setup_complete']}")
    if report["error_kind"]:
        print(f"  error kind       {report['error_kind']}")
    print(f"  detail           {report['detail']}")
    print()
    if result.connected:
        print(f"  This proves:      {report['what_this_proves']}")
    else:
        # Printing "this proves a session opened" next to connected=False would be a
        # false statement in the same block as the contradiction.
        print("  This proves:      nothing — no session was established.")
    print(f"  This does NOT:    {report['what_this_does_not_prove']}")
    print()
    return 0 if result.connected else 1


def cmd_demo_seed() -> int:
    """Seed the isolated demonstration workspace.

    Refuses to run unless ``DATABASE_URL`` points at a demo database. The whole point
    of the demonstration is that synthetic records never share a file with real ones,
    so isolation is enforced here rather than documented as a convention someone has
    to remember.
    """
    from app.demo_workspace import seed_demo_workspace
    from app.schema import init_db as _init

    url = settings.database_url
    if "demo" not in url.lower():
        logger.error(
            "Refusing to seed demo data into %s.\n"
            "Point DATABASE_URL at a dedicated demo database first, for example:\n"
            "    set DATABASE_URL=sqlite:///./data/draven-demo.db",
            url,
        )
        return 2

    settings.ensure_directories()
    _init(verbose=False)
    db = SessionLocal()
    try:
        summary = seed_demo_workspace(db)
    finally:
        db.close()

    logger.info("Demo workspace: %s", url)
    print()
    print(f"  Vacancy   : {summary['job_title']} (job {summary['job_id']})")
    print(f"  Candidate : {summary['candidate_name']} (candidate {summary['candidate_id']})")
    print(f"  Application: {summary['application_id']}")
    print(
        f"  Questions : {summary['questions_total']} "
        f"({summary['questions_created']} created this run)"
    )
    if summary["candidate_has_usable_phone"]:
        print("  Phone    : an authorised test number is on file")
    else:
        print("  Phone    : none yet — enter your own authorised number in the candidate screen")
    print()
    from app.demo_workspace import describe_missing_prerequisites

    print("  Outstanding before a real call:")
    for item in describe_missing_prerequisites():
        print(f"    - {item}")
    print()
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
    print("Authentication   : disabled (local development)")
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
    sub.add_parser("seed-demo", help="Insert synthetic demo data into the app DB")
    sub.add_parser(
        "demo-seed",
        help="Seed the ISOLATED demonstration workspace (requires a *demo* DATABASE_URL)",
    )
    sub.add_parser("status", help="Show schema version and row counts")
    sub.add_parser("provision-key", help="Create the credential encryption key (once)")
    sub.add_parser("set-credential", help="Store a provider credential, encrypted")
    sub.add_parser("credentials", help="List credential slots (never values)")
    sub.add_parser("check-gemini", help="Open one real Gemini Live session to test the key")

    args = parser.parse_args(argv)
    handlers = {
        "init-db": cmd_init_db,
        "reset-db": cmd_reset_db,
        "seed-demo": cmd_seed_demo,
        "demo-seed": cmd_demo_seed,
        "provision-key": cmd_provision_key,
        "set-credential": cmd_set_credential,
        "credentials": cmd_credentials,
        "check-gemini": cmd_check_gemini,
        "status": cmd_status,
    }
    return handlers[args.command]()


if __name__ == "__main__":
    sys.exit(main())
