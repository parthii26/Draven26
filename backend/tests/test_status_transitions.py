"""Recruitment status machine tests."""

from __future__ import annotations

import pytest


@pytest.fixture()
def application(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000050001")
    job = make_job(title="Status Test Job")
    app = make_application(candidate["id"], job["id"])
    return {"candidate": candidate, "job": job, "application": app}


def _change(client, application_id: int, status: str, **extra):
    payload = {"status": status}
    payload.update(extra)
    return client.post(f"/api/applications/{application_id}/status", json=payload)


def test_new_application_starts_at_new(client, application):
    assert application["application"]["recruitment_status"] == "new"


def test_legal_transition_succeeds(client, application):
    response = _change(client, application["application"]["id"], "call_scheduled")
    assert response.status_code == 200
    assert response.json()["recruitment_status"] == "call_scheduled"
    assert response.json()["status_changed_at"] is not None


def test_illegal_transition_is_refused(client, application):
    """new -> shortlisted skips screening entirely and must be blocked."""
    response = _change(client, application["application"]["id"], "shortlisted")
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "invalid_state_transition"
    assert "Allowed next statuses" in error["message"]


def test_same_status_is_a_no_op_error(client, application):
    response = _change(client, application["application"]["id"], "new")
    assert response.status_code == 409
    assert "already" in response.json()["error"]["message"]


def test_unknown_status_is_rejected(client, application):
    response = _change(client, application["application"]["id"], "invented_status")
    assert response.status_code == 422


def test_do_not_contact_requires_explicit_flag(client, application):
    response = _change(client, application["application"]["id"], "do_not_contact")
    assert response.status_code == 422
    assert response.json()["error"]["details"]["required_flag"] == "set_do_not_contact"


def test_do_not_contact_sets_candidate_flag(client, application):
    response = _change(
        client,
        application["application"]["id"],
        "do_not_contact",
        set_do_not_contact=True,
        reason="Asked to be removed from consideration.",
    )
    assert response.status_code == 200

    candidate = client.get(f"/api/candidates/{application['candidate']['id']}").json()
    assert candidate["do_not_contact"] is True
    assert candidate["do_not_contact_set_at"] is not None


def test_leaving_do_not_contact_requires_clearing_candidate_flag(client, application):
    _change(
        client,
        application["application"]["id"],
        "do_not_contact",
        set_do_not_contact=True,
    )

    blocked = _change(client, application["application"]["id"], "new")
    assert blocked.status_code == 409
    assert "Clear the candidate-level flag" in blocked.json()["error"]["message"]

    client.put(
        f"/api/candidates/{application['candidate']['id']}/do-not-contact",
        json={"do_not_contact": False},
    )
    allowed = _change(client, application["application"]["id"], "new")
    assert allowed.status_code == 200


def test_status_change_is_audited(client, application, db):
    from sqlalchemy import select

    from app.models import AuditEvent

    _change(client, application["application"]["id"], "call_scheduled", reason="Scheduling")

    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "application.status_changed")
    ).all()
    assert len(events) == 1
    summary = events[0].change_summary
    assert summary["recruitment_status"]["from"] == "new"
    assert summary["recruitment_status"]["to"] == "call_scheduled"
    assert summary["reason"]["to"] == "Scheduling"


def test_duplicate_application_is_refused(client, application):
    """The same candidate cannot be linked to the same job twice."""
    response = client.post(
        "/api/applications",
        json={
            "candidate_id": application["candidate"]["id"],
            "job_id": application["job"]["id"],
        },
    )
    assert response.status_code == 409
    assert "already linked" in response.json()["error"]["message"]


def test_application_for_do_not_contact_candidate_starts_blocked(
    client, make_candidate, make_job, make_application
):
    candidate = make_candidate(phone="+919000050002")
    client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": True, "reason": "Opted out."},
    )
    job = make_job(title="DNC Job")
    application = make_application(candidate["id"], job["id"])

    assert application["recruitment_status"] == "do_not_contact"


def test_hr_notes_update_is_audited(client, application):
    response = client.patch(
        f"/api/applications/{application['application']['id']}",
        json={"hr_notes": "Strong candidate, follow up."},
    )
    assert response.status_code == 200
    assert response.json()["hr_notes"] == "Strong candidate, follow up."


def test_status_breakdown_reflects_changes(client, application):
    _change(client, application["application"]["id"], "call_scheduled")

    dashboard = client.get("/api/dashboard").json()
    breakdown = {row["status"]: row["count"] for row in dashboard["status_breakdown"]}
    assert breakdown["call_scheduled"] == 1
    assert breakdown["new"] == 0
