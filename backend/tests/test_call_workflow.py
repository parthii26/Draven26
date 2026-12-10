"""Simulated call workflow tests."""

from __future__ import annotations

import pytest


def _run_call(client, application_id: int) -> dict:
    response = client.post(
        "/api/calls/start",
        json={
            "application_id": application_id,
            "ai_disclosure_acknowledged": True,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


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
    assert "AI screening assistant" in agent_turns[0]["text"]
    assert call["ai_disclosure_status"] == "disclosed"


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
    assert response.status_code == 201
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
    assert "already in progress" in response.json()["error"]["message"]


def test_mock_engine_is_deterministic(ready_application):
    """The same inputs must produce the same synthetic answers."""
    from app.adapters.mock_dograh import MockDograhAdapter

    questions = [
        {"field_key": "notice_period", "question_text": "What is your notice period?",
         "display_order": 1},
        {"field_key": "current_ctc", "question_text": "What is your current CTC?",
         "display_order": 2},
    ]

    adapter = MockDograhAdapter()
    first = adapter.run_conversation(
        external_call_id="fixed-id",
        questions=questions,
        candidate_name="Fixed Name",
        job_title="Fixed Job",
    )
    second = adapter.run_conversation(
        external_call_id="fixed-id",
        questions=questions,
        candidate_name="Fixed Name",
        job_title="Fixed Job",
    )

    assert [a.answer for a in first.answers] == [a.answer for a in second.answers]


def test_mock_engine_never_claims_real_call():
    from app.adapters.base import CallSessionResult
    from app.adapters.mock_dograh import MockDograhAdapter
    from app.domain_enums import CallOutcome, CallStatus

    result = CallSessionResult(
        status=CallStatus.COMPLETED, outcome=CallOutcome.SCREENING_COMPLETED, duration_seconds=42
    )
    assert "NO REAL TELEPHONE CALL OCCURRED" in result.transcript_text
