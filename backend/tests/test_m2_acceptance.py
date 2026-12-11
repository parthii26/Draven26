"""M2.2 / M2.3 acceptance tests.

One test per scenario named in Part F of the milestone brief. These are written
against the *behaviour* the milestone requires, not against the implementation, so
they stay meaningful if the internals are refactored.

Scenario map
------------
1.  start returns without waiting for the call
2.  the call continues asynchronously and completes on its own
3.  work survives a restart (durable queue)
4.  a duplicate start is refused
5.  a duplicate webhook is deduplicated
6.  an invalid webhook is rejected
7.  a forged body cannot fabricate answers
8.  reconciliation uses the canonical result, not the notification body
9.  a temporary reconciliation failure retries and then succeeds
10. lifecycle transitions are validated, and terminal states are absorbing
11. transcript ordering
12. duplicate transcript prevention
13. extraction of the twelve fields with evidence
14. HR corrections preserve the original answer
15. withdrawal mid-call
16. recording is disabled
17. Do Not Contact is absolute

Plus audit persistence, which Part F also requires.
"""

from __future__ import annotations

import json
import time

import pytest

from app.domain_enums import CallStatus


# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #
def _make_app(client, make_candidate, make_job, make_application, *, phone: str, **cand):
    candidate = make_candidate(phone=phone, **cand)
    job = make_job(title=f"Acceptance Job {phone}")
    application = make_application(candidate["id"], job["id"])
    return candidate, job, application


def _start(client, application_id: int, **extra):
    payload = {"application_id": application_id, "ai_disclosure_acknowledged": True}
    payload.update(extra)
    return client.post("/api/calls/start", json=payload)


def _run(client, application_id: int, worker=None, *, completed: bool = False):
    """Queue a call and run it to completion.

    ``completed=True`` pins the simulated provider's outcome to a completed
    screening. The mock declines for a deterministic minority of seeds so that
    demo data exercises the withdrawal path; a test about extraction must not be
    defeated by an unlucky phone number.
    """
    from app.services.worker import CallWorker

    response = _start(client, application_id)
    assert response.status_code == 202, response.text
    call_id = response.json()["call"]["id"]

    # Dial with reconciliation held back, then pin the outcome and reconcile.
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import force_completed, get_call_adapter

    if completed:
        adapter = get_call_adapter()
        real_fetch = adapter.fetch_run
        adapter.fetch_run = lambda rid: (_ for _ in ()).throw(
            EngineUnavailable("pin the outcome first")
        )
        CallWorker(adapter=adapter).drain()
        adapter.fetch_run = real_fetch

        from app.db import session_scope
        from app.models import Call as _Call

        with session_scope() as session:
            row = session.get(_Call, call_id)
            run_id = row.external_call_id
        assert run_id, "the call must have been dialled"
        assert force_completed(run_id)

        # Make the outstanding job due, then reconcile normally.
        _make_retries_due(call_id)

    (worker or CallWorker()).drain()
    return client.get(f"/api/calls/{call_id}").json()


def _make_retries_due(call_id: int) -> None:
    """Clear any backoff so the next drain picks the job up immediately."""
    from datetime import datetime, timedelta, timezone

    from app.db import session_scope
    from app.models import CallJob

    with session_scope() as session:
        for job in session.query(CallJob).filter(CallJob.call_id == call_id).all():
            if job.state in {"pending", "failed"}:
                job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)


def _run_id(client, call_id: int) -> str:
    body = client.get(f"/api/calls/{call_id}").json()
    assert body["external_call_id"], "a dialled call must have a provider run id"
    return body["external_call_id"]


def _post_webhook(client, payload: dict, *, secret: str | None = None, raw: bytes | None = None):
    headers = {}
    if secret is not None:
        headers["X-Draven-Webhook-Secret"] = secret
    body = raw if raw is not None else json.dumps(payload).encode()
    return client.post("/api/webhooks/dograh", content=body, headers=headers)


# --------------------------------------------------------------------- #
# 1. Start returns without waiting
# --------------------------------------------------------------------- #
def test_01_start_returns_before_the_call_happens(
    client, make_candidate, make_job, make_application
):
    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000001"
    )

    started = time.monotonic()
    response = _start(client, application["id"])
    elapsed = time.monotonic() - started

    assert response.status_code == 202
    call = response.json()["call"]

    # The whole point of M2.2: no conversation has happened yet.
    assert call["call_status"] == "queued"
    assert call["transcript"] is None
    assert call["external_call_id"] is None
    assert call["answer_count"] == 0
    assert call["duration_seconds"] is None
    assert response.json()["queued"] is True
    assert response.json()["poll_url"] == f"/calls/{call['id']}"

    # A queued call that took a conversation's worth of time would be a
    # regression to the M1 design even if it returned the right status code.
    assert elapsed < 2.0, f"start took {elapsed:.2f}s; it must not run the call"


# --------------------------------------------------------------------- #
# 2. Asynchronous continuation
# --------------------------------------------------------------------- #
def test_02_call_continues_asynchronously_and_completes(
    client, make_candidate, make_job, make_application
):
    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000002"
    )
    from app.services.worker import CallWorker

    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    # Nothing has happened yet.
    assert client.get(f"/api/calls/{call_id}").json()["call_status"] == "queued"

    # The worker advances it without any further client involvement.
    processed = CallWorker().drain()
    assert processed >= 1

    finished = client.get(f"/api/calls/{call_id}").json()
    assert finished["call_status"] in {"completed", "no_answer", "busy", "callback_requested"}
    assert finished["external_call_id"]
    assert finished["transcript"]
    assert finished["duration_seconds"] and finished["duration_seconds"] > 0


# --------------------------------------------------------------------- #
# 3. Restart survival
# --------------------------------------------------------------------- #
def test_03_queued_work_survives_a_restart(
    client, make_candidate, make_job, make_application, db
):
    """A call queued before a process stop must still be dialled afterwards.

    The queue is a table, so "restart" is simulated by discarding every in-memory
    object, dropping the adapter singleton and the worker, then recovering from the
    database exactly as ``main.on_startup`` does.
    """
    from app.adapters.mock_dograh import reset_adapter_singleton, reset_mock_store
    from app.models import Call
    from app.services.worker import CallWorker, recover_after_restart, reset_worker

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000003"
    )
    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    db.commit()
    db.expire_all()

    # --- simulated process death ---
    reset_worker()
    reset_adapter_singleton()
    reset_mock_store()

    # The queued row is still there, with its job.
    persisted = db.get(Call, call_id)
    db.refresh(persisted)
    assert persisted.call_status == CallStatus.QUEUED.value

    # --- simulated process start ---
    recovery = recover_after_restart(db)
    db.commit()
    assert recovery["requeued"] >= 0  # the dial job was never lost

    processed = CallWorker().drain()
    assert processed >= 1

    db.expire_all()
    finished = db.get(Call, call_id)
    db.refresh(finished)
    assert finished.call_status in {
        CallStatus.COMPLETED.value,
        CallStatus.NO_ANSWER.value,
        CallStatus.BUSY.value,
        CallStatus.CALLBACK_REQUESTED.value,
    }
    assert finished.external_call_id


def test_03b_stranded_call_is_requeued_after_restart(
    client, make_candidate, make_job, make_application, db
):
    """A call left mid-flight with no outstanding job must be recovered.

    This is the harder restart case: the dial already happened (so the provider
    may be holding a live run) but the process died before reconciling it. Nothing
    would ever move the call again without recovery.
    """

    from app.models import Call, CallJob
    from app.services.worker import recover_after_restart

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000013"
    )
    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    # Simulate: the worker dialled and then died. No job remains.
    call = db.get(Call, call_id)
    call.call_status = CallStatus.IN_PROGRESS.value
    call.external_call_id = "999999"
    call.reconciled_at = None
    for job in db.query(CallJob).filter(CallJob.call_id == call_id).all():
        db.delete(job)
    db.commit()

    recovery = recover_after_restart(db)
    db.commit()

    assert call_id in recovery["call_ids"]
    kinds = {j.kind for j in db.query(CallJob).filter(CallJob.call_id == call_id).all()}
    assert "reconcile" in kinds


# --------------------------------------------------------------------- #
# 4. Duplicate start
# --------------------------------------------------------------------- #
def test_04_duplicate_start_is_refused(
    client, make_candidate, make_job, make_application
):
    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000004"
    )

    first = _start(client, application["id"])
    assert first.status_code == 202

    # The first call is queued, which is an active state.
    second = _start(client, application["id"])
    assert second.status_code == 409
    assert second.json()["error"]["details"]["active_call_id"] == first.json()["call"]["id"]

    # Exactly one call row exists.
    calls = client.get("/api/calls", params={"application_id": application["id"]}).json()
    assert calls["total"] == 1


# --------------------------------------------------------------------- #
# 5. Duplicate webhook
# --------------------------------------------------------------------- #
def test_05_duplicate_webhook_is_deduplicated(
    client, make_candidate, make_job, make_application, db
):
    from app.models import CallEvent

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000005"
    )
    call = _run(client, application["id"])
    run_id = call["external_call_id"]
    payload = {"workflow_run_id": run_id, "event_type": "completed"}

    first = _post_webhook(client, payload)
    assert first.status_code == 200
    assert first.json()["status"] == "queued"

    second = _post_webhook(client, payload)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"

    db.expire_all()
    events = db.query(CallEvent).filter(CallEvent.call_id == call["id"]).all()

    # Exactly one delivery is the authoritative one; the replay is recorded but
    # marked duplicate, and carries a distinct key so it does not collide.
    primary = [e for e in events if e.event_type == "completed" and e.processing_state != "duplicate"]
    duplicates = [e for e in events if e.processing_state == "duplicate"]
    assert len(primary) == 1, "only one delivery may be treated as authoritative"
    assert len(duplicates) == 1
    assert duplicates[0].event_key.startswith(primary[0].event_key)


# --------------------------------------------------------------------- #
# 6. Invalid webhook
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "raw_body, expected_status",
    [
        (b"", 400),
        (b"not json at all", 400),
        (b'["a", "list"]', 400),
        (json.dumps({"no_run_id": True}).encode(), 400),
    ],
)
def test_06_invalid_webhook_is_rejected(client, raw_body, expected_status):
    response = _post_webhook(client, {}, raw=raw_body)
    assert response.status_code == expected_status


def test_06b_webhook_with_wrong_secret_is_unauthorised(client, monkeypatch):
    # A SecretStr, not a bare string. monkeypatch bypasses validation, so a plain
    # str here would install a value the production type never allows and the
    # test would then be exercising a state that cannot occur.
    from pydantic import SecretStr

    from app.config import settings

    monkeypatch.setattr(
        settings, "dograh_webhook_secret", SecretStr("expected-secret"), raising=False
    )

    response = _post_webhook(client, {"workflow_run_id": "123"}, secret="wrong-secret")
    assert response.status_code == 401

    # The correct secret is accepted (the run is unknown, but not unauthorised).
    response = _post_webhook(
        client, {"workflow_run_id": "123"}, secret="expected-secret"
    )
    assert response.status_code == 200


def test_06c_webhook_for_unknown_run_is_recorded_not_applied(
    client, make_candidate, make_job, make_application, db
):
    from app.models import CallEvent

    _make_app(client, make_candidate, make_job, make_application, phone="+919100000016")

    response = _post_webhook(
        client, {"workflow_run_id": "555555", "event_type": "completed"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ignored"

    db.expire_all()
    events = db.query(CallEvent).filter(CallEvent.call_id.is_(None)).all()
    assert events, "an unknown run must still be recorded for audit"
    assert events[-1].processing_state == "rejected"


# --------------------------------------------------------------------- #
# 7. Forged body cannot fabricate answers
# --------------------------------------------------------------------- #
def test_07_forged_body_cannot_fabricate_answers(
    client, make_candidate, make_job, make_application
):
    """The core security property of the webhook design.

    A caller who knows a valid run id sends a body full of invented screening
    answers. None of them may reach the database, because the receiver never reads
    answers — it fetches the canonical result from the provider.
    """
    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000007"
    )
    call = _run(client, application["id"], completed=True)
    run_id = call["external_call_id"]

    real_answers = {
        a["field_key"]: a["original_answer"]
        for a in client.get(f"/api/calls/{call['id']}/answers").json()
    }
    assert real_answers, "the genuine call must have real answers to compare against"

    forged = {
        "workflow_run_id": run_id,
        "event_type": "completed",
        # Everything below is fabricated and must be ignored.
        "answers": [
            {
                "field_key": "expected_ctc",
                "answer": "FABRICATED 99 LAKH",
                "confidence": 0.99,
            }
        ],
        "gathered_context": {"expected_ctc": "FABRICATED 99 LAKH"},
        "call_status": "completed",
        "call_disposition": "completed",
        "transcript": "FABRICATED TRANSCRIPT",
    }

    response = _post_webhook(client, forged)
    assert response.status_code == 200

    from app.services.worker import CallWorker

    CallWorker().drain()

    stored = {
        a["field_key"]: a["original_answer"]
        for a in client.get(f"/api/calls/{call['id']}/answers").json()
    }

    # No fabricated value anywhere, and the genuine values are untouched.
    assert "FABRICATED 99 LAKH" not in json.dumps(stored)
    assert stored == real_answers

    detail = client.get(f"/api/calls/{call['id']}").json()
    assert "FABRICATED TRANSCRIPT" not in (detail["transcript"] or "")


# --------------------------------------------------------------------- #
# 8. Canonical reconciliation
# --------------------------------------------------------------------- #
def test_08_reconciliation_uses_the_canonical_result(
    client, make_candidate, make_job, make_application, monkeypatch
):
    """The outcome must come from ``fetch_run``, not from the notification."""
    from app.adapters.mock_dograh import get_call_adapter

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000008"
    )
    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    adapter = get_call_adapter()
    original_fetch = adapter.fetch_run
    fetched: list[str] = []

    def spy(run_id):
        fetched.append(run_id)
        return original_fetch(run_id)

    monkeypatch.setattr(adapter, "fetch_run", spy)

    from app.services.worker import CallWorker

    CallWorker(adapter=adapter).drain()

    assert fetched, "reconciliation must fetch the canonical run"
    assert fetched[0] == client.get(f"/api/calls/{call_id}").json()["external_call_id"]

    detail = client.get(f"/api/calls/{call_id}").json()
    assert detail["reconciliation_state"] == "confirmed"
    assert detail["reconciled_at"] is not None


# --------------------------------------------------------------------- #
# 9. Temporary reconciliation failure
# --------------------------------------------------------------------- #
def test_09_temporary_reconciliation_failure_retries(
    client, make_candidate, make_job, make_application, db
):
    """A flaky provider must be retried, not treated as a failed call."""
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, CallJob
    from app.services import reconciliation
    from app.services.worker import CallWorker

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000009"
    )
    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    # Dial only: run the worker with reconciliation forced to fail, so the call
    # ends up dialled but unreconciled — the state the retry path must handle.
    adapter = get_call_adapter()
    real_fetch = adapter.fetch_run
    failures = {"n": 2}

    def flaky(run_id_arg):
        if failures["n"] > 0:
            failures["n"] -= 1
            raise EngineUnavailable("temporary provider outage")
        return real_fetch(run_id_arg)

    adapter.fetch_run = flaky

    # Dial: initiate succeeds, the first fetch fails, so the job is retried.
    # CallWorker is already imported at the top of this test; re-importing it here
    # shadowed the first binding for no reason.
    CallWorker(adapter=adapter).drain()

    db.expire_all()
    call = db.get(Call, call_id)
    run_id = call.external_call_id
    assert run_id, "the call must have been dialled"
    failures["n"] = 2

    def reconcile_once():
        call = db.get(Call, call_id)
        db.refresh(call)
        return reconciliation.reconcile_call(db, adapter, call, expected_run_id=run_id)

    first = reconcile_once()
    assert first.applied is False
    assert first.retryable is True

    # The call is untouched: a temporary failure must not look like a real outcome.
    db.expire_all()
    call = db.get(Call, call_id)
    assert call.call_status == CallStatus.IN_PROGRESS.value
    assert call.reconciliation_state == "pending"
    assert call.call_outcome is None

    second = reconcile_once()
    assert second.applied is False and second.retryable is True

    third = reconcile_once()
    assert third.applied is True
    db.commit()

    db.expire_all()
    call = db.get(Call, call_id)
    assert call.reconciliation_state == "confirmed"
    assert call.call_outcome is not None

    # The queue recorded the retries honestly rather than hiding them.
    jobs = db.query(CallJob).filter(CallJob.call_id == call_id).all()
    assert any(j.attempts > 0 for j in jobs)


# --------------------------------------------------------------------- #
# 10. Transition validation
# --------------------------------------------------------------------- #
def test_10_invalid_transitions_are_rejected():
    """Backward and nonsensical moves must be refused by the authority."""
    from app.services import call_lifecycle

    # Cannot go backwards out of Answered.
    assert not call_lifecycle.decide(CallStatus.ANSWERED, CallStatus.RINGING).allowed
    # Cannot re-open a Completed call.
    assert not call_lifecycle.decide(CallStatus.COMPLETED, CallStatus.IN_PROGRESS).allowed
    # Cannot skip from Created straight to Completed.
    assert not call_lifecycle.decide(CallStatus.CREATED, CallStatus.COMPLETED).allowed

    # Legal moves still work.
    assert call_lifecycle.decide(CallStatus.QUEUED, CallStatus.INITIATING).allowed
    assert call_lifecycle.decide(CallStatus.IN_PROGRESS, CallStatus.COMPLETED).allowed


def test_10b_terminal_states_absorb_duplicate_events(
    client, make_candidate, make_job, make_application, db
):
    """A late or repeated event must never overwrite a final outcome."""
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call
    from app.services import reconciliation

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000010"
    )
    call = _run(client, application["id"])
    call_id = call["id"]
    original_status = call["call_status"]
    run_id = call["external_call_id"]

    db.expire_all()
    row = db.get(Call, call_id)
    row.call_status = CallStatus.FAILED.value
    row.call_outcome = "failed"
    row.reconciled_at = None
    db.commit()

    db.expire_all()
    row = db.get(Call, call_id)
    result = reconciliation.reconcile_call(
        db, get_call_adapter(), row, expected_run_id=run_id
    )
    db.commit()

    db.expire_all()
    row = db.get(Call, call_id)
    # The terminal state stands, and reconciliation says so rather than thrashing.
    assert row.call_status == CallStatus.FAILED.value
    assert row.call_outcome == "failed"
    assert result.applied is False
    assert original_status in {s.value for s in CallStatus}


# --------------------------------------------------------------------- #
# 11. Transcript ordering
# --------------------------------------------------------------------- #
def test_11_transcript_is_stored_in_conversation_order(
    client, make_candidate, make_job, make_application
):
    call = _run(
        client,
        _make_app(
            client, make_candidate, make_job, make_application, phone="+919100000011"
        )[2]["id"], completed=True
    )

    entries = client.get(f"/api/calls/{call['id']}/transcript").json()["turns"]
    assert entries

    indices = [turn["turn_index"] for turn in entries]
    assert indices == sorted(indices), "turn indices must be monotonic"
    assert indices == list(range(len(indices))), "indices must be dense, not sparse"

    timestamps = [turn["at_seconds"] for turn in entries]
    assert timestamps == sorted(timestamps), "timestamps must increase"

    # The disclosure arrives in the opening, before any screening question. Under
    # M3.0 the opening is four stages and the disclosure is the whole of the
    # first agent turn, so it is asserted on that turn alone; identity is not
    # confirmed until stage 3, after permission has been granted.
    agent_turns = [t for t in entries if t["speaker"] == "ai_agent"]
    first = agent_turns[0]["text"].lower()
    assert "ai recruitment assistant" in first
    assert "not a person" in first


# --------------------------------------------------------------------- #
# 12. Duplicate transcript prevention
# --------------------------------------------------------------------- #
def test_12_reingesting_a_transcript_does_not_duplicate_lines(
    client, make_candidate, make_job, make_application, db
):
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, TranscriptEntry
    from app.services import transcripts

    call = _run(
        client,
        _make_app(
            client, make_candidate, make_job, make_application, phone="+919100000012"
        )[2]["id"], completed=True
    )

    db.expire_all()
    row = db.get(Call, call["id"])
    before = (
        db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    )
    assert before > 0

    adapter = get_call_adapter()
    snapshot = adapter.fetch_run(row.external_call_id)

    transcripts.ingest_transcript(db, row, snapshot)
    transcripts.ingest_transcript(db, row, snapshot)
    db.commit()

    after = db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    assert after == before, "re-ingestion must replace, not append"


# --------------------------------------------------------------------- #
# 13. Extraction
# --------------------------------------------------------------------- #
def test_13_all_twelve_fields_are_extracted_with_evidence(
    client, make_candidate, make_job, make_application
):
    expected = {
        "current_employment_status",
        "total_experience",
        "relevant_experience",
        "current_ctc",
        "expected_ctc",
        "notice_period",
        "last_working_day",
        "current_location",
        "relocation_willingness",
        "relevant_skills",
        "job_interest",
        "interview_availability",
    }

    call = _run(
        client,
        _make_app(
            client, make_candidate, make_job, make_application, phone="+919100000014"
        )[2]["id"], completed=True
    )
    answers = client.get(f"/api/calls/{call['id']}/answers").json()

    assert {a["field_key"] for a in answers} == expected

    for answer in answers:
        # Never invented: answered or explicitly absent.
        assert answer["original_answer"] is None or isinstance(answer["original_answer"], str)
        assert 0.0 <= answer["confidence"] <= 1.0
        # Every answer cites the transcript line it came from.
        assert answer["evidence_reference"]
        assert answer["evidence_turn_index"] is not None
        # Nothing is auto-accepted or auto-shortlisted.
        assert answer["review_status"] == "pending"
        assert answer["hr_answer"] is None


def test_13b_unanswered_questions_yield_no_invented_value(db):
    """An unanswered field must be stored as absent, never guessed."""
    from app.adapters.base import EngineRunSnapshot, ExtractedAnswer
    from app.adapters.mock_dograh import MockDograhAdapter

    adapter = MockDograhAdapter()
    snapshot = EngineRunSnapshot(
        external_call_id="1",
        status=CallStatus.COMPLETED,
        outcome=None,
        answers=[ExtractedAnswer(field_key="current_ctc", question_text="CTC?", answer=None)],
    )
    extracted = adapter.extract_answers(
        snapshot,
        [{"field_key": "current_ctc", "question_text": "CTC?", "display_order": 1}],
    )
    assert len(extracted) == 1
    assert extracted[0].answer is None


# --------------------------------------------------------------------- #
# 14. HR corrections
# --------------------------------------------------------------------- #
def test_14_hr_correction_preserves_the_original_answer(
    client, make_candidate, make_job, make_application
):
    call = _run(
        client,
        _make_app(
            client, make_candidate, make_job, make_application, phone="+919100000015"
        )[2]["id"], completed=True
    )
    answers = client.get(f"/api/calls/{call['id']}/answers").json()
    # Pick an answer that actually has content: a field the candidate did not
    # answer is stored as None, and correcting "nothing" is not the case under test.
    answer = next(a for a in answers if a["original_answer"])
    original = answer["original_answer"]

    corrected = client.patch(
        f"/api/calls/answers/{answer['id']}",
        json={"hr_answer": "HR CORRECTED THIS", "hr_comment": "Candidate misspoke."},
    )
    assert corrected.status_code == 200
    body = corrected.json()

    # Both values survive, side by side.
    assert body["original_answer"] == original
    assert body["hr_answer"] == "HR CORRECTED THIS"
    assert body["effective_answer"] == "HR CORRECTED THIS"
    assert body["is_corrected"] is True


# --------------------------------------------------------------------- #
# 15. Withdrawal mid-call
# --------------------------------------------------------------------- #
def test_15_withdrawal_mid_call_stops_everything(
    client, make_candidate, make_job, make_application, db
):
    """Part C, end to end.

    A candidate withdraws AI-processing permission mid-conversation. The provider
    reports this on the canonical run; everything downstream must follow from
    that one fact.
    """
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, ScreeningAnswer, TranscriptEntry
    from app.services.worker import CallWorker

    candidate, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000017"
    )
    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    # Dial the call but hold reconciliation back, so the call is mid-flight.
    from app.adapters.base import EngineUnavailable

    adapter = get_call_adapter()
    real_fetch = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(
        EngineUnavailable("temporarily unavailable")
    )
    CallWorker(adapter=adapter).drain()
    adapter.fetch_run = real_fetch

    db.expire_all()
    row = db.get(Call, call_id)
    run_id = row.external_call_id
    assert run_id, "the call must have been dialled"
    assert row.call_status == "in_progress"

    # The provider now reports a withdrawal.
    from app.adapters.mock_dograh import force_withdrawal, get_mock_run

    assert get_mock_run(run_id) is not None, (
        "the run id stored on the call must be the provider's own run id"
    )
    assert force_withdrawal(run_id)

    # The failed reconcile job has a short backoff; make it due again rather than
    # sleeping, so the test is fast and deterministic.
    from datetime import datetime, timedelta, timezone

    from app.models import CallJob

    db.expire_all()
    for job in db.query(CallJob).filter(CallJob.call_id == call_id).all():
        if job.state in {"pending", "failed"}:
            job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    # The reconcile job re-reads the canonical run, now withdrawn. The dial job
    # must NOT re-dial: a second call to the same candidate is a real harm.
    CallWorker().drain()

    db.expire_all()
    attempts = db.get(
        __import__("app.models", fromlist=["Call"]).Call, call_id
    ).attempts
    assert attempts == 1, "the candidate must not be dialled twice"

    detail = client.get(f"/api/calls/{call_id}").json()
    assert detail["call_status"] == "ai_processing_withdrawn"
    assert detail["call_outcome"] == "ai_processing_withdrawn"
    assert detail["ai_permission_withdrawn_at"] is not None

    # 1. No screening extraction survives.
    assert detail["answer_count"] == 0
    db.expire_all()
    assert db.query(ScreeningAnswer).filter(ScreeningAnswer.call_id == call_id).count() == 0

    # 2. No transcript survives, and no partial answers are presented as complete.
    assert db.query(TranscriptEntry).filter(TranscriptEntry.call_id == call_id).count() == 0
    assert detail["transcript"] is None
    assert detail["transcript_turns"] == []

    # 3. Withdrawal never auto-marks Do Not Contact.
    stored_candidate = client.get(f"/api/candidates/{candidate['id']}").json()
    assert stored_candidate["do_not_contact"] is False
    assert stored_candidate["ai_processing_permission"] == "withdrawn"

    # 4. The audit trail records it, attributed to the candidate.
    events = client.get("/api/audit", params={"limit": 200}).json()["items"]
    withdrawal = [e for e in events if e["action"] == "call.ai_permission_withdrawn"]
    assert withdrawal, "withdrawal must be audited"
    assert withdrawal[0]["actor"] == "candidate"

    # 5. Further AI calls are blocked until permission is explicitly re-granted.
    blocked = _start(client, application["id"])
    assert blocked.status_code == 403
    codes = blocked.json()["error"]["details"]["block_codes"]
    assert "ai_permission_withdrawn" in codes

    # 6. Re-granting permission restores the ability to call.
    client.put(
        f"/api/candidates/{candidate['id']}/consent",
        json={"ai_processing_permission": "granted"},
    )
    allowed = _start(client, application["id"])
    assert allowed.status_code == 202


# --------------------------------------------------------------------- #
# 16. Recording disabled
# --------------------------------------------------------------------- #
def test_16_recording_is_disabled_even_when_permitted(
    client, make_candidate, make_job, make_application
):
    _, _, application = _make_app(
        client,
        make_candidate,
        make_job,
        make_application,
        phone="+919100000018",
        recording_permission="granted",
    )
    call = _run(client, application["id"])

    assert call["recording_permission_snapshot"] == "granted"
    assert call["recording_status"] == "disabled"
    assert call["recording_path"] is None

    info = client.get(f"/api/calls/{call['id']}/recording-status").json()
    assert info["artifact_exists"] is False
    assert info["permitted"] is True
    assert info["recording_enabled"] is False
    assert info["provider_suppression_verified"] is False

    # The message must state that recording is off even though permission was
    # given, and that nothing was captured. Claiming an artifact would be a lie in
    # the opposite direction; claiming the candidate refused would also be a lie.
    message = info["message"].lower()
    assert "recording is disabled" in message
    assert "no audio was captured" in message


# --------------------------------------------------------------------- #
# 17. Do Not Contact
# --------------------------------------------------------------------- #
def test_17_do_not_contact_blocks_absolutely(
    client, make_candidate, make_job, make_application
):
    candidate, _, application = _make_app(
        client,
        make_candidate,
        make_job,
        make_application,
        phone="+919100000019",
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="granted",
    )

    # Do Not Contact has its own endpoint so that setting it is always an explicit
    # act with a reason, never a side effect of a general candidate edit.
    marked = client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": True, "reason": "Candidate asked us to stop calling."},
    )
    assert marked.status_code == 200
    assert marked.json()["do_not_contact"] is True

    response = _start(client, application["id"])
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "do_not_contact"
    assert "do_not_contact" in error["details"]["block_codes"]

    # Not even a queued call row is created.
    calls = client.get("/api/calls", params={"application_id": application["id"]}).json()
    assert calls["total"] == 0


# --------------------------------------------------------------------- #
# Audit persistence
# --------------------------------------------------------------------- #
def test_18_audit_records_the_whole_async_lifecycle(
    client, make_candidate, make_job, make_application
):
    # The run is the side effect; test 18 asserts on the audit table, not on the
    # returned call, so the result is deliberately not bound.
    _run(
        client,
        _make_app(
            client, make_candidate, make_job, make_application, phone="+919100000020"
        )[2]["id"],
    )

    events = client.get("/api/audit", params={"limit": 300}).json()["items"]
    actions = {e["action"] for e in events if e["entity_type"] == "call"}

    assert "call.initiated" in actions
    assert "call.dialled" in actions
    assert "call.completed" in actions

    # The audit is append-only and survives the request that caused it.
    call_events = [e for e in events if e["entity_type"] == "call"]
    assert len(call_events) >= 3


def test_19_cancellation_stops_queued_work(
    client, make_candidate, make_job, make_application, db
):
    from app.models import CallJob
    from app.services.worker import CallWorker

    _, _, application = _make_app(
        client, make_candidate, make_job, make_application, phone="+919100000021"
    )
    response = _start(client, application["id"])
    call_id = response.json()["call"]["id"]

    cancelled = client.post(
        f"/api/calls/{call_id}/cancel", json={"reason": "HR withdrew the request."}
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["call_status"] == "cancelled"

    # No job is left to dial.
    db.expire_all()
    pending = (
        db.query(CallJob)
        .filter(CallJob.call_id == call_id, CallJob.state == "pending")
        .count()
    )
    assert pending == 0

    # Draining does nothing: the worker must not dial a cancelled call.
    CallWorker().drain()
    assert client.get(f"/api/calls/{call_id}").json()["call_status"] == "cancelled"


def test_20_cancelling_a_finished_call_is_refused(
    client, make_candidate, make_job, make_application
):
    call = _run(
        client,
        _make_app(
            client, make_candidate, make_job, make_application, phone="+919100000022"
        )[2]["id"],
    )
    response = client.post(f"/api/calls/{call['id']}/cancel", json={"reason": "too late"})
    assert response.status_code == 409


# --------------------------------------------------------------------- #
# Schema convergence
# --------------------------------------------------------------------- #
def test_21_schema_converges_when_a_column_is_missing(tmp_path):
    """A database stamped at the latest version must still gain missing columns.

    Real failure this guards: a developer's database reached version 2, a column
    was later added to migration 2, and the version check skipped it — the app then
    died at start-up with "no such column". The version number is not proof that
    every object exists.
    """
    from sqlalchemy import create_engine, inspect, text

    from app.schema import init_db

    eng = create_engine(f"sqlite:///{tmp_path/'converge.db'}")
    init_db(eng, verbose=False)

    # Simulate the older shape by dropping a column SQLite allows us to rebuild
    # around: easier and more faithful is to recreate the table without it.
    with eng.begin() as connection:
        connection.execute(text("ALTER TABLE calls DROP COLUMN dial_may_have_happened"))

    cols = {c["name"] for c in inspect(eng).get_columns("calls")}
    assert "dial_may_have_happened" not in cols

    # The version table still says 2, so a naive migration runner would do nothing.
    init_db(eng, verbose=False)

    cols = {c["name"] for c in inspect(eng).get_columns("calls")}
    assert "dial_may_have_happened" in cols, "reconciliation must restore the column"
