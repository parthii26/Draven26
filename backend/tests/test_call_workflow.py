"""Simulated call workflow tests.

These were rewritten for M2.2. In M1 the mock conversation ran inside
``POST /calls/start`` so the endpoint returned a finished call with a transcript;
the M2 specification requires the request to return immediately (202) and a
durable worker to do the calling. ``_run_call`` therefore queues the call and then
drives the worker explicitly, and the tests assert on the *finished* call that the
worker produces. The previous expectations (201, transcript in the start
response) are deliberately not preserved — the milestone overturns them.
"""

from __future__ import annotations

import pytest


def _start_call(client, application_id: int):
    """Queue a call. Returns the 202 response, which has no transcript yet."""
    response = client.post(
        "/api/calls/start",
        json={
            "application_id": application_id,
            "ai_disclosure_acknowledged": True,
        },
    )
    assert response.status_code == 202, response.text
    return response


def _run_call(client, application_id: int, worker=None) -> dict:
    """Queue a call, run the worker, and return the finished call."""
    from app.services.worker import CallWorker

    body = _start_call(client, application_id).json()
    (worker or CallWorker()).drain()

    detail = client.get(f"/api/calls/{body['call']['id']}")
    assert detail.status_code == 200, detail.text
    body["call"] = detail.json()
    return body


@pytest.fixture()
def ready_application(make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000020001")
    job = make_job(title="Backend Engineer")
    application = make_application(candidate["id"], job["id"])
    return {"candidate": candidate, "job": job, "application": application}


def test_call_completes_and_produces_transcript(client, ready_application):
    body = _run_call(client, ready_application["application"]["id"])
    call = body["call"]

    assert call["call_status"] == "completed"
    assert call["is_simulated"] is True
    assert call["call_provider"] == "mock"
    assert call["duration_seconds"] and call["duration_seconds"] > 0
    assert call["call_outcome"] in {
        "screening_completed",
        "partial_screening",
        "call_back_requested",
        "candidate_not_interested",
    }

    # The simulation notice must always be present.
    assert "SIMULATED CALL" in body["simulated_notice"]
    assert body["disclosure_message"]


def test_transcript_is_stored_and_labelled(client, ready_application):
    call = _run_call(client, ready_application["application"]["id"])["call"]

    response = client.get(f"/api/calls/{call['id']}/transcript")
    assert response.status_code == 200
    payload = response.json()

    assert payload["is_simulated"] is True
    assert "NO REAL TELEPHONE CALL OCCURRED" in payload["transcript"]
    assert len(payload["turns"]) > 0

    speakers = {turn["speaker"] for turn in payload["turns"]}
    assert "ai_agent" in speakers
    assert "candidate" in speakers


def test_disclosure_is_the_first_agent_turn(client, ready_application):
    call = _run_call(client, ready_application["application"]["id"])["call"]
    payload = client.get(f"/api/calls/{call['id']}/transcript").json()

    agent_turns = [t for t in payload["turns"] if t["speaker"] == "ai_agent"]
    # M3.0 splits the opening into four stages, and the AI disclosure is the
    # *first* thing said (stage 1), with the permission request at stage 2 and
    # identity confirmation only at stage 3. So the disclosure is bounded to the
    # first agent turn alone — a stronger claim than the earlier two-turn union.
    opening = agent_turns[0]["text"].lower()

    assert "ai recruitment assistant" in opening
    assert "not a person" in opening
    # Stage 1 must not name the vacancy or the candidate before consent.
    assert ready_application["job"]["title"].lower() not in opening
    assert call["ai_disclosure_status"] == "disclosed"

    # "Am I speaking with X?" is now stage 3, reached only after permission, and
    # the permission request itself must carry the right to stop.
    consent = agent_turns[1]["text"].lower()
    assert "is it all right for me to continue" in consent
    assert "stop" in consent


def test_answers_are_extracted_for_every_question(client, ready_application):
    job = ready_application["job"]
    questions = client.get(f"/api/jobs/{job['id']}/questions").json()
    expected_keys = {q["field_key"] for q in questions}

    call = _run_call(client, ready_application["application"]["id"])["call"]
    answers = client.get(f"/api/calls/{call['id']}/answers").json()

    assert len(answers) > 0
    assert {a["field_key"] for a in answers} <= expected_keys

    for answer in answers:
        assert answer["original_answer"]
        assert 0.0 <= answer["confidence"] <= 1.0
        assert answer["review_status"] == "pending"
        assert answer["hr_answer"] is None
        assert answer["is_corrected"] is False


def test_application_moves_out_of_calling_status(client, ready_application):
    application_id = ready_application["application"]["id"]
    _run_call(client, application_id)

    application = client.get(f"/api/applications/{application_id}").json()
    assert application["recruitment_status"] != "calling"
    assert application["recruitment_status"] in {
        "hr_review_pending",
        "not_interested",
        "call_back_requested",
        "no_answer",
        "busy",
        "call_failed",
    }


def test_transcript_file_written_to_local_storage(client, ready_application):
    """Artifacts land in the local storage root, never an external service."""
    from app.config import settings

    call = _run_call(client, ready_application["application"]["id"])["call"]
    assert call["transcript_path"] is not None

    path = settings.storage_path.parent / call["transcript_path"]
    assert path.exists()
    content = path.read_text(encoding="utf-8")
    assert "SIMULATED SCREENING CALL" in content


def test_second_call_allowed_after_completion(client, ready_application):
    application_id = ready_application["application"]["id"]
    first = _run_call(client, application_id)["call"]

    # Put the application back into a callable state.
    client.patch(
        f"/api/applications/{application_id}",
        json={"hr_notes": "Rescheduling a second screening."},
    )
    client.post(
        f"/api/applications/{application_id}/status",
        json={"status": "call_scheduled", "reason": "Retry"},
    )

    response = client.post(
        "/api/calls/start",
        json={"application_id": application_id, "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202
    assert response.json()["call"]["id"] != first["id"]


def test_call_requires_screening_questions(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000020002")
    job = make_job(title="No Questions Job", seed_questions=False)
    application = make_application(candidate["id"], job["id"])

    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 409
    assert "no active screening questions" in response.json()["error"]["message"]


def test_call_in_progress_conflict_is_reported(client, ready_application, db):
    """A second call while one is still running must be refused."""
    from datetime import datetime, timezone

    from app.models import Call

    application_id = ready_application["application"]["id"]
    db.add(
        Call(
            candidate_id=ready_application["candidate"]["id"],
            application_id=application_id,
            call_provider="mock",
            call_status="in_progress",
            started_at=datetime.now(timezone.utc),
            is_simulated=True,
        )
    )
    db.commit()

    response = client.post(
        "/api/calls/start",
        json={"application_id": application_id, "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 409
    assert "already active" in response.json()["error"]["message"]


def test_mock_engine_is_deterministic(ready_application):
    """The same inputs must produce the same synthetic answers.

    M1 called ``run_conversation`` and got a finished result synchronously. The M2
    adapter splits that into ``initiate`` (returns a run id) and ``fetch_run``
    (returns the canonical snapshot), so determinism is asserted across the new
    two-step interface.
    """
    from app.adapters.base import InitiateCallRequest
    from app.adapters.mock_dograh import MockDograhAdapter, reset_mock_store

    questions = [
        {
            "field_key": "notice_period",
            "question_text": "What is your notice period?",
            "display_order": 1,
        },
        {
            "field_key": "current_ctc",
            "question_text": "What is your current CTC?",
            "display_order": 2,
        },
    ]

    def answers_for(call_id: int) -> list[str]:
        adapter = MockDograhAdapter()
        result = adapter.initiate(
            InitiateCallRequest(
                draven_call_id=call_id,
                candidate_first_name="Fixed",
                candidate_phone="+919000020003",
                job_title="Fixed Job",
                questions=questions,
                recording_permitted=False,
            )
        )
        snapshot = adapter.fetch_run(result.external_call_id)
        return [a.answer for a in snapshot.answers]

    # Answers are seeded from the call's own identity, so the same candidate and
    # call id must yield the same answers on a fresh adapter.
    reset_mock_store()
    first = answers_for(4242)
    reset_mock_store()
    second = answers_for(4242)
    assert first == second
    assert first, "the mock must actually produce answers"


def test_mock_engine_never_claims_real_call(client, ready_application):
    """Every artifact of a simulated call must say so, in the transcript itself.

    The M1 test asserted this on ``CallSessionResult.transcript_text``, which no
    longer exists. The property that matters is unchanged, so it is now asserted
    against the transcript the worker actually stored.
    """
    body = _run_call(client, ready_application["application"]["id"])
    transcript = body["call"]["transcript"]
    assert transcript, "a completed simulated call must have a transcript"
    assert "NO REAL TELEPHONE CALL OCCURRED" in transcript
    assert body["call"]["is_simulated"] is True
    assert body["call"]["recording_status"] == "disabled"
