"""M2.5 — end-to-end provider fidelity through the real call lifecycle.

These tests drive the HTTP API, the durable worker and the reconciler exactly as
production does. The mock provider emits payloads in **Dograh's documented shape**
(see :mod:`app.adapters.dograh_fixtures`), so every assertion here is also a
regression test on the provider mapping.

Covered: workflow identifiers, transcript ingestion and turn counts, duplicate
ingestion, disclosure fail-closed behaviour, the withdrawal policy end to end,
recording-freedom, and restart recovery.
"""

from __future__ import annotations

import pytest

from app.adapters import dograh_fixtures
from app.models import AuditEvent


# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #
def _queue_call(client, application_id: int):
    response = client.post(
        "/api/calls/start",
        json={"application_id": application_id, "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202, response.text
    return response.json()["call"]


def _drain():
    from app.services.worker import CallWorker

    CallWorker().drain()


@pytest.fixture()
def ready(client, make_candidate, make_job, make_application):
    def _make(phone: str = "+919000040001", title: str = "Backend Engineer"):
        candidate = make_candidate(phone=phone)
        job = make_job(title=title)
        application = make_application(candidate["id"], job["id"])
        return candidate, job, application

    return _make


# ===================================================================== #
# 1. Workflow identifiers are persisted and correct
# ===================================================================== #
def test_the_workflow_id_is_persisted_against_the_call(client, ready):
    candidate, job, application = ready()
    call = _queue_call(client, application["id"])
    _drain()

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["call_status"] == "completed"
    # Without this, the documented run-details route cannot be addressed at all.
    assert detail["provider_workflow_id"] == str(dograh_fixtures.FIXTURE_WORKFLOW_ID)


def test_the_call_records_a_payload_digest_and_fetch_time(client, ready):
    candidate, job, application = ready(phone="+919000040002")
    call = _queue_call(client, application["id"])
    _drain()

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["provider_payload_digest"]
    assert len(detail["provider_payload_digest"]) == 64
    assert detail["provider_payload_fetched_at"] is not None


def test_the_stored_payload_snapshot_contains_no_secrets(client, ready, db):
    from app.models import Call

    candidate, job, application = ready(phone="+919000040003")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    assert row.provider_payload_snapshot
    lowered = row.provider_payload_snapshot.lower()
    for forbidden in ("token=", "api_key", "secret", "authorization"):
        assert forbidden not in lowered


def test_a_run_belonging_to_another_call_is_refused(client, ready, db):
    """The worst possible failure: one candidate's transcript on another's file."""
    from app.adapters.mock_dograh import get_call_adapter, get_mock_run
    from app.models import Call
    from app.services import reconciliation

    candidate, job, application = ready(phone="+919000040004")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    run = get_mock_run(row.external_call_id)
    # The provider now claims the run belongs to a different Draven call.
    run.payload["initial_context"]["draven_call_id"] = row.id + 999

    # Re-open so the reconciler will consider it again.
    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()

    result = reconciliation.reconcile_call(db, get_call_adapter(), row)
    assert result.applied is False
    assert "different call" in result.reason


def test_a_run_from_a_different_workflow_is_refused(client, ready, db):
    from app.adapters.mock_dograh import get_call_adapter, get_mock_run
    from app.models import Call
    from app.services import reconciliation

    candidate, job, application = ready(phone="+919000040005")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    run = get_mock_run(row.external_call_id)
    run.payload["workflow_id"] = dograh_fixtures.FIXTURE_OTHER_WORKFLOW_ID
    # Keep the echo consistent so only the workflow check can fire.
    run.payload["initial_context"]["draven_call_id"] = row.id

    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()

    result = reconciliation.reconcile_call(db, get_call_adapter(), row)
    assert result.applied is False
    assert "different workflow" in result.reason


# ===================================================================== #
# 2. Duration and transcript ingestion from the documented payload
# ===================================================================== #
def test_duration_comes_from_cost_info_end_to_end(client, ready):
    candidate, job, application = ready(phone="+919000040006")
    call = _queue_call(client, application["id"])
    _drain()

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["duration_seconds"] and detail["duration_seconds"] > 0


def test_transcript_turn_count_matches_the_provider_document(client, ready):
    from app.adapters.mock_dograh import get_mock_transcript
    from app.models import Call

    candidate, job, application = ready(phone="+919000040007")
    call = _queue_call(client, application["id"])
    _drain()

    payload = client.get(f"/api/calls/{call['id']}/transcript").json()
    assert len(payload["turns"]) > 0

    # The stored turns must be the provider document's turns, not a re-invention.
    from app.db import SessionLocal

    with SessionLocal() as session:
        row = session.get(Call, call["id"])
        document = get_mock_transcript(row.external_call_id)
    assert len(payload["turns"]) == len(document)


def test_provider_speakers_reach_the_transcript_as_draven_roles(client, ready):
    candidate, job, application = ready(phone="+919000040008")
    call = _queue_call(client, application["id"])
    _drain()

    payload = client.get(f"/api/calls/{call['id']}/transcript").json()
    speakers = {turn["speaker"] for turn in payload["turns"]}
    # The mock document says "agent"/"user"; Draven must never store those raw.
    assert "agent" not in speakers
    assert "user" not in speakers
    assert "ai_agent" in speakers
    assert "candidate" in speakers


def test_reconciliation_is_idempotent_and_does_not_duplicate_turns(client, ready, db):
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, TranscriptEntry
    from app.services import reconciliation

    candidate, job, application = ready(phone="+919000040030")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    # Belt and braces: this test is about transcript ingestion, not about the
    # seeded decline path, so normalise the run even though the phone number was
    # chosen to complete.
    from app.adapters.mock_dograh import force_completed

    force_completed(row.external_call_id)
    db.expire_all()
    row = db.get(Call, call["id"])
    before = (
        db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    )
    assert before > 0

    # Reconciling a terminal call is a no-op, and re-ingesting would be too.
    result = reconciliation.reconcile_call(db, get_call_adapter(), row)
    assert result.applied is False

    after = (
        db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    )
    assert after == before


def test_direct_reingestion_does_not_duplicate_lines(client, ready, db):
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, TranscriptEntry
    from app.services import transcripts

    candidate, job, application = ready(phone="+919000040010")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    before = (
        db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    )

    snapshot = get_call_adapter().fetch_run(row.external_call_id)
    for _ in range(3):
        transcripts.ingest_transcript(db, row, snapshot)
        db.flush()

    after = (
        db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    )
    assert after == before


def test_a_missing_transcript_document_yields_no_turns_not_invented_ones(
    client, ready, db
):
    """A run whose transcript has not been produced must not fabricate a dialogue."""
    from app.adapters.mock_dograh import forget_mock_transcript, get_call_adapter
    from app.models import Call

    candidate, job, application = ready(phone="+919000040032")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    assert get_call_adapter().fetch_run(row.external_call_id).turns, (
        "the provider produced a transcript for this run"
    )

    # The provider has since dropped the transcript document.
    forget_mock_transcript(row.external_call_id)
    assert get_call_adapter().fetch_run(row.external_call_id).turns == []


# ===================================================================== #
# 3. Disclosure fail-closed, end to end
# ===================================================================== #
def test_a_provider_that_omits_disclosure_is_recorded_as_unknown(client, ready, db):
    """Dograh documents no disclosure field. Silently claiming DISCLOSED is unsafe."""
    from app.adapters.mock_dograh import get_call_adapter, get_mock_run
    from app.models import Call
    from app.services import reconciliation

    candidate, job, application = ready(phone="+919000040012")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    run = get_mock_run(row.external_call_id)
    run.payload["gathered_context"].pop("ai_disclosure_status", None)
    run.payload["initial_context"]["draven_call_id"] = row.id

    # Re-open and reconcile against the disclosure-free payload.
    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()

    result = reconciliation.reconcile_call(db, get_call_adapter(), row)
    assert result.applied is True
    assert row.ai_disclosure_status == "unknown"


def test_unknown_disclosure_is_not_treated_as_completed_disclosure(client, ready, db):
    """The status ledger and the proof flag must disagree only in the safe direction."""
    from app.domain_enums import AiDisclosureStatus

    candidate, job, application = ready(phone="+919000040031")
    call = _queue_call(client, application["id"])
    _drain()

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["call_status"] == "completed", detail
    status = AiDisclosureStatus(detail["ai_disclosure_status"])
    # The simulated workflow does prove disclosure, so this is DISCLOSED...
    assert status is AiDisclosureStatus.DISCLOSED
    # ...and the proof flag agrees with the enum, not with wishful thinking.
    assert status.is_proven is True


def test_a_call_dialled_but_not_reconciled_is_never_marked_disclosed(client, ready, db):
    """M2.4 wrote DISCLOSED at dial time; nothing had observed the disclosure."""
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040014")
    call = _queue_call(client, application["id"])

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(
        EngineUnavailable("provider down")
    )
    try:
        CallWorker(adapter=adapter).drain()
    finally:
        adapter.fetch_run = original

    row = db.get(Call, call["id"])
    assert row.external_call_id, "the dial happened"
    assert row.ai_disclosure_status != "disclosed"
    assert row.ai_disclosure_status == "pending"


# ===================================================================== #
# 4. Withdrawal policy, end to end
# ===================================================================== #
def test_withdrawal_stops_the_call_erases_content_and_blocks_the_next_dial(
    client, ready, db
):
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import force_withdrawal, get_call_adapter
    from app.models import Call, ScreeningAnswer, TranscriptEntry
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040015")
    call = _queue_call(client, application["id"])

    # Dial, but make reconciliation fail so the call stays mid-flight.
    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(
        EngineUnavailable("not ready")
    )
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    row = db.get(Call, call["id"])
    db.refresh(row)
    run_id = row.external_call_id
    assert run_id

    # The provider now reports that the candidate withdrew permission.
    assert force_withdrawal(run_id)

    # Make the retried reconcile job due immediately.
    from datetime import datetime, timedelta, timezone

    from app.models import CallJob

    for job_row in db.query(CallJob).filter(CallJob.call_id == call["id"]).all():
        if job_row.state in {"pending", "failed"}:
            job_row.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    CallWorker().drain()
    db.expire_all()

    row = db.get(Call, call["id"])
    assert row.call_status == "ai_processing_withdrawn"
    assert row.call_outcome == "ai_processing_withdrawn"
    assert row.ai_permission_withdrawn_at is not None
    assert row.ai_disclosure_status == "declined"

    # Nothing about the conversation is retained.
    assert row.transcript_turns == []
    assert row.transcript is None
    assert (
        db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count() == 0
    )
    assert (
        db.query(ScreeningAnswer).filter(ScreeningAnswer.call_id == row.id).count() == 0
    )

    # Consent gate blocks any further AI call.
    from app.models import Candidate

    person = db.get(Candidate, candidate["id"])
    assert person.ai_processing_permission == "withdrawn"

    from app.services.withdrawal import may_dial_again

    assert may_dial_again(person) is False


def test_withdrawal_does_not_set_do_not_contact(client, ready, db):
    """The candidate declined AI processing, not all contact."""
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import force_withdrawal, get_call_adapter
    from app.models import Call, Candidate
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040016")
    call = _queue_call(client, application["id"])

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("x"))
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    row = db.get(Call, call["id"])
    db.refresh(row)
    force_withdrawal(row.external_call_id)

    from app.adapters.mock_dograh import get_call_adapter as factory
    from app.services import reconciliation

    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()
    reconciliation.reconcile_call(db, factory(), row)
    db.flush()

    person = db.get(Candidate, candidate["id"])
    db.refresh(person)
    assert person.do_not_contact is False
    assert person.recording_permission == "granted"  # untouched
    assert person.contact_permission == "granted"  # untouched


def test_a_withdrawal_termination_request_is_recorded_honestly(client, ready, db):
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import force_withdrawal, get_call_adapter
    from app.models import Call
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040017")
    call = _queue_call(client, application["id"])

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("x"))
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    db.expire_all()
    row = db.get(Call, call["id"])
    force_withdrawal(row.external_call_id)

    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()

    from app.adapters.mock_dograh import get_call_adapter as factory
    from app.services import reconciliation

    result = reconciliation.reconcile_call(db, factory(), row)
    assert result.applied is True
    # The mock does implement cancel, so the request was actually made.
    assert result.details["termination"] == "accepted"


def test_a_second_call_is_blocked_after_withdrawal(client, ready):
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import force_withdrawal, get_call_adapter
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040018")
    call = _queue_call(client, application["id"])

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("x"))
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    from app.db import SessionLocal
    from app.models import Call

    with SessionLocal() as session:
        row = session.get(Call, call["id"])
        force_withdrawal(row.external_call_id)
        row.call_status = "in_progress"
        row.reconciliation_state = "pending"
        session.commit()

    CallWorker().drain()

    # Trying to start another call must be refused by the consent gate.
    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code in (403, 409), response.text


# ===================================================================== #
# 5. Recording-freedom
# ===================================================================== #
def test_no_recording_artifact_is_ever_created(client, ready):
    from app.config import settings

    candidate, job, application = ready(phone="+919000040019")
    call = _queue_call(client, application["id"])
    _drain()

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["recording_status"] == "disabled"
    assert detail["recording_path"] is None

    directory = settings.storage_path / "calls" / f"call-{call['id']:06d}"
    assert not (directory / "recording.json").exists()
    assert not (directory / "recording.mp3").exists()


def test_the_provider_payload_contains_no_recording_url(client, ready, db):
    from app.adapters.mock_dograh import get_mock_run
    from app.models import Call

    candidate, job, application = ready(phone="+919000040020")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    run = get_mock_run(row.external_call_id)
    assert run.payload["recording_url"] is None


def test_recording_is_disabled_in_configuration():
    from app.config import settings

    assert settings.recording_enabled is False
    assert settings.provider_recording_suppression_verified is False


# ===================================================================== #
# 6. Regression: async engine and webhook reconciliation still work
# ===================================================================== #
def test_the_call_still_completes_asynchronously(client, ready):
    candidate, job, application = ready(phone="+919000040021")
    call = _queue_call(client, application["id"])

    # Queued, not finished, and no transcript yet.
    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["call_status"] == "queued"
    assert detail["duration_seconds"] is None

    _drain()
    finished = client.get(f"/api/calls/{call['id']}").json()
    assert finished["call_status"] == "completed"
    assert finished["duration_seconds"] > 0


def test_a_webhook_still_triggers_canonical_reconciliation(client, ready, db):
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040022")
    call = _queue_call(client, application["id"])

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("x"))
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    db.expire_all()
    row = db.get(Call, call["id"])
    assert row.call_status == "in_progress"

    # A notification arrives. It must not carry the result itself; it triggers a
    # canonical fetch.
    response = client.post(
        "/api/webhooks/dograh",
        json={"workflow_run_id": row.external_call_id, "event_type": "completed"},
    )
    assert response.status_code in (200, 202), response.text

    from datetime import datetime, timedelta, timezone

    from app.models import CallJob

    for job_row in db.query(CallJob).filter(CallJob.call_id == row.id).all():
        if job_row.state in {"pending", "failed"}:
            job_row.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    CallWorker().drain()
    db.expire_all()
    row = db.get(Call, call["id"])
    assert row.call_status == "completed"


def test_a_duplicate_webhook_does_not_apply_twice(client, ready, db):
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, CallEvent
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040023")
    call = _queue_call(client, application["id"])

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("x"))
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    db.expire_all()
    row = db.get(Call, call["id"])
    body = {"workflow_run_id": row.external_call_id, "event_type": "completed"}

    first = client.post("/api/webhooks/dograh", json=body)
    second = client.post("/api/webhooks/dograh", json=body)
    assert first.status_code in (200, 202)
    assert second.status_code in (200, 202)

    events = (
        db.query(CallEvent)
        .filter(CallEvent.event_key.like(f"%{row.external_call_id}%"))
        .all()
    )
    # One row per (provider, run, type): replay is a recorded no-op.
    assert len({event.event_key for event in events}) == len(events)


def test_a_queued_call_survives_a_restart(client, ready, db):
    """The queue is the database, so work outlives the process."""
    from app.models import CallJob
    from app.services import worker as worker_module

    candidate, job, application = ready(phone="+919000040024")
    call = _queue_call(client, application["id"])

    jobs = db.query(CallJob).filter(CallJob.call_id == call["id"]).all()
    assert jobs, "the dial must be queued durably"

    # Simulate a restart: drop the in-process worker and build a new one.
    worker_module.reset_worker()
    from app.services.worker import CallWorker

    CallWorker(worker_id="post-restart").drain()

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert detail["call_status"] == "completed"


def test_incomplete_runs_become_incomplete_not_failed(client, ready, db):
    from app.adapters.mock_dograh import force_incomplete, get_call_adapter
    from app.models import Call
    from app.services.worker import CallWorker

    candidate, job, application = ready(phone="+919000040025")
    call = _queue_call(client, application["id"])

    from app.adapters.base import EngineUnavailable

    adapter = get_call_adapter()
    original = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("x"))
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = original

    db.expire_all()
    row = db.get(Call, call["id"])
    assert force_incomplete(row.external_call_id)

    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()

    from app.services import reconciliation

    reconciliation.reconcile_call(db, get_call_adapter(), row)
    db.flush()

    assert row.call_status == "incomplete"
    assert row.call_status != "failed"


# ===================================================================== #
# 7. Schema migration
# ===================================================================== #
def test_the_schema_reaches_the_latest_version():
    """The schema is at the newest migration and that version is applied.

    M3.0.1 added migration 4 (``disclosure_contract``), M3.0.2 added migration 5
    (``consent_events``), M3.1 added migration 6 (``telephony``) and M3.2 added
    migration 7 (``provider_credentials``). The assertion is against ``LATEST_VERSION`` as well as
    the literal, so it catches both a dropped migration and a bumped constant that
    no migration backs.
    The specific version is still pinned, so an *unexpected* change is caught
    rather than absorbed.
    """
    from app.schema import LATEST_VERSION, current_version

    assert LATEST_VERSION == 7
    assert current_version() == LATEST_VERSION


def test_the_provider_columns_exist_on_the_calls_table():
    from sqlalchemy import inspect

    from app.db import engine

    columns = {c["name"] for c in inspect(engine).get_columns("calls")}
    assert "provider_workflow_id" in columns
    assert "provider_payload_digest" in columns
    assert "provider_payload_snapshot" in columns
    assert "provider_payload_fetched_at" in columns


def test_schema_reconciliation_adds_a_missing_provider_column(db):
    """Mirrors the M2.3 regression: a version number is not proof of the schema."""
    from sqlalchemy import inspect, text

    from app.db import engine
    from app.schema import _reconcile_schema, current_version

    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE calls DROP COLUMN provider_payload_digest"))

    assert "provider_payload_digest" not in {
        c["name"] for c in inspect(engine).get_columns("calls")
    }

    _reconcile_schema(engine, upto=current_version(engine))

    assert "provider_payload_digest" in {
        c["name"] for c in inspect(engine).get_columns("calls")
    }


# ===================================================================== #
# 8. Duplicate-delivery robustness (pre-existing bug found in M2.5)
# ===================================================================== #
def test_many_identical_webhook_deliveries_all_succeed(client, ready, db):
    """A retrying provider must never see a 5xx.

    Found while verifying M2.5: the duplicate bookkeeping row used a key derived
    only from the payload hash, so the *second* repeat collided with the first
    duplicate and raised an uncaught IntegrityError, surfacing as HTTP 500. Real
    providers retry on 5xx, which turned a harmless repeat into a retry storm.
    """
    from app.models import Call, CallEvent

    candidate, job, application = ready(phone="+919000040035")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    body = {"workflow_run_id": row.external_call_id, "event_type": "completed"}

    codes = [client.post("/api/webhooks/dograh", json=body).status_code for _ in range(6)]

    assert codes == [200] * 6, codes

    events = (
        db.query(CallEvent).filter(CallEvent.call_id == row.id).all()
    )
    states = [event.processing_state for event in events]
    assert states.count("received") == 1, "the first delivery is processed once"
    assert len(events) == 6, "every delivery is recorded"

    # The call itself is untouched.
    db.expire_all()
    assert db.get(Call, call["id"]).call_status == "completed"


# ===================================================================== #
# 9. Disclosure gate: unproven disclosure blocks screening completion
# ===================================================================== #
def test_unknown_disclosure_downgrades_a_completed_screening(client, ready, db):
    """The provider claiming 'screening_completed' is not enough.

    Dograh documents no disclosure field. If the workflow never reports one, the
    provider's own outcome is untrustworthy: the conversation happened, but
    nobody can prove the candidate knew it was an AI. The call must land as a
    partial screening, and HR must not be able to sign it off.
    """
    from app.adapters.mock_dograh import get_call_adapter, get_mock_run
    from app.models import Call
    from app.services import reconciliation

    candidate, job, application = ready(phone="+919000040036")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    run = get_mock_run(row.external_call_id)
    run.payload["gathered_context"].pop("ai_disclosure_status", None)
    run.payload["initial_context"]["draven_call_id"] = row.id

    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()

    result = reconciliation.reconcile_call(db, get_call_adapter(), row)

    assert result.applied is True
    assert row.ai_disclosure_status == "unknown"
    # The provider said "screening_completed"; the gate refuses to believe it.
    assert result.call_outcome == "partial_screening", result.call_outcome
    assert row.call_outcome == "partial_screening"
    assert row.screening_review_state == "not_started"

    actions = [
        event.action
        for event in db.query(AuditEvent).filter(AuditEvent.entity_id == row.id).all()
    ]
    assert "call.screening_blocked" in actions


def test_hr_cannot_complete_a_review_of_an_unverified_disclosure(client, ready, db):
    from app.adapters.mock_dograh import get_call_adapter, get_mock_run
    from app.models import Call
    from app.services import reconciliation

    candidate, job, application = ready(phone="+919000040030")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    run = get_mock_run(row.external_call_id)
    run.payload["gathered_context"].pop("ai_disclosure_status", None)
    run.payload["initial_context"]["draven_call_id"] = row.id
    row.call_status = "in_progress"
    row.reconciliation_state = "pending"
    db.flush()
    reconciliation.reconcile_call(db, get_call_adapter(), row)
    db.commit()

    response = client.post(
        f"/api/calls/{row.id}/review",
        json={"reviewed_by": "hr@example.com", "hr_notes": "looks fine"},
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_state_transition"
    assert error["details"]["ai_disclosure_status"] == "unknown"
    db.expire_all()
    assert db.get(Call, row.id).screening_review_state == "not_started"


def test_a_proven_disclosure_still_allows_review(client, ready, db):
    """The gate must not block the normal path."""
    from app.models import Call

    candidate, job, application = ready(phone="+919000040031")
    call = _queue_call(client, application["id"])
    _drain()

    row = db.get(Call, call["id"])
    assert row.ai_disclosure_status == "disclosed"
    assert row.call_outcome == "screening_completed"

    response = client.post(
        f"/api/calls/{row.id}/review",
        json={"reviewed_by": "hr@example.com", "hr_notes": "verified"},
    )
    assert response.status_code == 200, response.text
    db.expire_all()
    assert db.get(Call, row.id).screening_review_state == "reviewed"
