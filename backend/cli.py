"""Developer CLI: database setup, demo data, health.

python cli.py init-db        # create/upgrade the schema
python cli.py seed-demo      # insert synthetic demo candidates and jobs
python cli.py reset-db       # DROP everything and recreate (destructive)
python cli.py status         # show schema version and row counts
python cli.py demo-seed      # seed the ISOLATED demonstration database
"""

from __future__ import annotations

import argparse
import contextlib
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
    # Same resolver the read path uses. Deriving the path here independently is how the
    # two drifted before: provision-key wrote to one location and every later command
    # reported "no key available".
    resolved = creds.resolve_key_path()
    if resolved is None:
        logger.error("Could not determine where to write the credential key.")
        return 1
    # Create the directory rather than depending on `init-db` having run first. The
    # underlying key writer reports "could not be created (FileNotFoundError)", which
    # does not tell an operator that the fix is `mkdir`. Provisioning the key is a
    # standalone step and should not silently require another one.
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.error("Could not create the key directory %s: %s", resolved.parent, exc)
        return 1
    target = str(resolved)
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

    from app.security import credentials as creds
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

    # Check the encryption key exists BEFORE prompting for the secret. Discovering it
    # is missing afterwards makes the operator paste the key a second time, which is
    # both annoying and an extra chance for it to end up somewhere it should not.
    status = creds.key_status()
    if not (status.configured and status.acceptable):
        logger.error(
            "No usable credential encryption key, so nothing was stored.\n"
            "Run this once, then repeat this command:\n"
            "\n"
            "    python cli.py provision-key\n"
            "\n"
            "Reason: %s",
            status.detail or "the key file is missing or not adequately protected",
        )
        return 1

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
    logger.info("Stored %s/%s - %s", summary.provider, summary.name, summary.hint)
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
    # One plain-language verdict, so the four outcomes an operator must tell apart are
    # never inferred from a boolean plus a free-text field.
    verdicts = {
        "connected": ("SUCCESS", "Key authenticates and the Live API accepted the session setup."),
        "auth_failed": (
            "AUTH FAILURE",
            "The key was rejected. Do NOT treat this as a network problem.",
        ),
        "quota_exhausted": (
            "QUOTA / PERMISSIONS",
            "The key was accepted; the request was refused for quota reasons.",
        ),
        "model_unavailable": (
            "MODEL UNAVAILABLE",
            "Endpoint or model not found for this key/tier.",
        ),
        "network_blocked": (
            "LOCAL NETWORK BLOCKED",
            "No HTTP response at all. This says nothing about the key.",
        ),
        "not_configured": ("NOT CONFIGURED", "No key stored; nothing was attempted."),
    }
    if result.connected:
        code, explanation = verdicts["connected"]
    else:
        code, explanation = verdicts.get(
            result.error_kind or "", ("FAILED", "Unclassified failure; see detail below.")
        )
    print()
    print(f"  VERDICT          {code}")
    print(f"  {explanation}")
    print()
    print(f"  model            {report['model']}")
    print(f"  attempted        {report['attempted']}")
    print(f"  connected        {report['connected']}")
    print(f"  setup complete   {report['setup_complete']}")
    if report["error_kind"]:
        print(f"  error kind       {report['error_kind']}")
    print(f"  language         {CONTRACT.language}")
    print(f"  detail           {report['detail']}")
    print()
    if result.connected:
        print(f"  This proves:      {report['what_this_proves']}")
    else:
        # Printing "this proves a session opened" next to connected=False would be a
        # false statement in the same block as the contradiction.
        print("  This proves:      nothing - no session was established.")
    print(f"  This does NOT:    {report['what_this_does_not_prove']}")
    print()
    return 0 if result.connected else 1


def cmd_gemini_audio() -> int:
    """Stream synthetic audio through a real Gemini Live session.

    Sends a generated voice-like tone. No microphone, no file, no candidate audio, no
    telephone call. Placed after check-gemini because a working handshake should be
    established before spending quota on a stream.
    """
    from app.adapters import gemini_audio_demo as demo
    from app.adapters.gemini_realtime import CONTRACT
    from app.services import provider_credentials as store

    db = SessionLocal()
    try:
        key = store.get_credential(db, provider="gemini", name="api_key")
    finally:
        db.close()
    if key is None:
        logger.error(
            "No Gemini key is stored. Run `python cli.py set-credential` first. "
            "Nothing was attempted."
        )
        return 2

    logger.info("Opening a real Gemini Live session and streaming synthetic audio ...")
    try:
        result = demo.run_demo(
            key,
            model=CONTRACT.model,
            voice=CONTRACT.voice,
            language=CONTRACT.language,
        )
    finally:
        del key

    r = result.to_report()
    print()
    verdict = (
        "AUDIO ROUND TRIP"
        if result.audio_bytes_received
        else ("CONNECTED, NO AUDIO RETURNED" if result.connected else "FAILED")
    )
    print(f"  VERDICT              {verdict}")
    print(f"  connected            {result.connected}")
    print(f"  frames sent          {r['frames_sent']} ({r['bytes_sent']} bytes at 16 kHz)")
    print(f"  audio bytes received {r['audio_bytes_received']}")
    print(f"  input transcript     {r['input_transcript'] or '(none)'}")
    print(f"  output transcript    {r['output_transcript'] or '(none)'}")
    if r["error_kind"]:
        print(f"  error kind           {r['error_kind']}")
    print(f"  detail               {r['detail']}")
    print()
    print(f"  audio source         {r['audio_source']}")
    if result.audio_bytes_received:
        print(f"  This proves          {r['what_this_proves']}")
    else:
        # Same rule as check-gemini: never assert a success in the same block that
        # reports it did not happen.
        print(
            "  This proves          nothing - no audio completed a round trip "
            f"({r['frames_sent']} frames sent, {r['audio_bytes_received']} bytes back)."
        )
    print(f"  This does NOT prove  {r['what_this_does_not_prove']}")
    print()
    return 0 if result.audio_bytes_received else 1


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
        print("  Phone    : none yet - enter your own authorised number in the candidate screen")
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
    sub.add_parser(
        "gemini-audio",
        help="Stream SYNTHETIC audio through a real Gemini session (no call, no mic)",
    )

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
        "gemini-audio": cmd_gemini_audio,
        "status": cmd_status,
    }
    return handlers[args.command]()


def _make_output_safe() -> None:
    """Stop a non-UTF-8 console from crashing the CLI on a stray character.

    A Windows console defaults to the OEM code page (cp437, cp1252, ...) rather than
    UTF-8. Any character outside it raises ``UnicodeEncodeError`` at print time, which
    would abort a command *after* it had already done its work -- the worst kind of
    failure, because the credential is stored but the operator sees a traceback and
    assumes it was not.

    The output strings are ASCII, so this is a backstop rather than the fix. ``replace``
    is chosen over ``strict`` deliberately: a mangled em-dash in a status line is
    harmless, and an exception during credential setup is not.
    """
    for stream in (sys.stdout, sys.stderr):
        # A redirected pipe has no reconfigure(), and that is fine.
        with contextlib.suppress(Exception):
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]


if __name__ == "__main__":
    _make_output_safe()
    sys.exit(main())
