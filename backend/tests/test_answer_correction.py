"""HR answer correction: the original extracted answer must survive."""

from __future__ import annotations

import pytest


@pytest.fixture()
def completed_call(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000030001")
    job = make_job(title="Correction Test Job")
    application = make_application(candidate["id"], job["id"])

    # M2: the request queues the call, so the worker is driven explicitly before
    # any answer can exist.
    from app.services.worker import CallWorker

    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202, response.text
    call_id = response.json()["call"]["id"]

    CallWorker().drain()
    call = client.get(f"/api/calls/{call_id}").json()

    answers = client.get(f"/api/calls/{call_id}/answers").json()
    assert answers, "the simulated call should have produced answers"
    return {"call": call, "answers": answers, "application": application}


def test_correction_preserves_original_answer(client, completed_call):
    answer = completed_call["answers"][0]
    original = answer["original_answer"]

    response = client.patch(
        f"/api/calls/answers/{answer['id']}",
        json={"hr_answer": "Corrected by HR.", "hr_comment": "Candidate clarified."},
    )
    assert response.status_code == 200
    body = response.json()

    assert body["original_answer"] == original, "original extraction must be untouched"
    assert body["hr_answer"] == "Corrected by HR."
    assert body["effective_answer"] == "Corrected by HR."
    assert body["is_corrected"] is True
    assert body["review_status"] == "corrected"


def test_correction_does_not_change_original_on_repeated_edits(client, completed_call):
    answer = completed_call["answers"][0]
    original = answer["original_answer"]

    for text in ("First correction.", "Second correction.", "Third correction."):
        client.patch(f"/api/calls/answers/{answer['id']}", json={"hr_answer": text})

    final = client.get(f"/api/calls/{completed_call['call']['id']}/answers").json()
    match = next(a for a in final if a["id"] == answer["id"])
    assert match["original_answer"] == original
    assert match["hr_answer"] == "Third correction."


def test_original_answer_field_is_rejected_by_the_schema(client, completed_call):
    """A client must not be able to overwrite the AI extraction directly."""
    answer = completed_call["answers"][0]
    original = answer["original_answer"]

    response = client.patch(
        f"/api/calls/answers/{answer['id']}",
        json={"original_answer": "TAMPERED", "hr_answer": "Legitimate correction."},
    )
    # The unknown field is ignored; the original stays intact.
    assert response.status_code == 200
    body = response.json()
    assert body["original_answer"] == original
    assert body["original_answer"] != "TAMPERED"


def test_clearing_correction_restores_effective_answer(client, completed_call):
    answer = completed_call["answers"][0]
    original = answer["original_answer"]

    client.patch(f"/api/calls/answers/{answer['id']}", json={"hr_answer": "Temporary."})
    cleared = client.patch(f"/api/calls/answers/{answer['id']}", json={"hr_answer": None})

    assert cleared.status_code == 200
    body = cleared.json()
    assert body["hr_answer"] is None
    assert body["effective_answer"] == original
    assert body["is_corrected"] is False
    assert body["review_status"] == "pending"


def test_correction_creates_audit_event(client, completed_call, db):
    from sqlalchemy import select

    from app.models import AuditEvent

    answer = completed_call["answers"][0]
    client.patch(f"/api/calls/answers/{answer['id']}", json={"hr_answer": "Audited."})

    events = db.scalars(
        select(AuditEvent).where(
            AuditEvent.entity_type == "screening_answer",
            AuditEvent.entity_id == answer["id"],
            AuditEvent.action == "screening_answer.corrected",
        )
    ).all()
    assert len(events) == 1
    assert events[0].change_summary["hr_answer"]["to"] == "Audited."
    # The audit entry records that the original was preserved.
    assert "original_answer_preserved" in events[0].change_summary


def test_flagged_review_status(client, completed_call):
    answer = completed_call["answers"][0]
    body = client.patch(
        f"/api/calls/answers/{answer['id']}",
        json={"review_status": "flagged", "hr_comment": "Need to verify CTC."},
    ).json()
    assert body["review_status"] == "flagged"
    assert body["hr_comment"] == "Need to verify CTC."


def test_mark_call_reviewed(client, completed_call):
    call_id = completed_call["call"]["id"]

    response = client.post(
        f"/api/calls/{call_id}/review",
        json={"reviewed_by": "hr.local", "hr_notes": "Screening reviewed."},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["screening_review_state"] == "reviewed"
    assert body["reviewed_by"] == "hr.local"
    assert body["reviewed_at"] is not None

    application = client.get(
        f"/api/applications/{completed_call['application']['id']}"
    ).json()
    assert application["screening_review_state"] == "reviewed"


def test_answer_not_found(client):
    response = client.patch("/api/calls/answers/999999", json={"hr_answer": "x"})
    assert response.status_code == 404
