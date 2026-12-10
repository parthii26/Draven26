"""Dashboard metrics must reflect database state; audit trail must be complete."""

from __future__ import annotations


def _drain_worker() -> None:
    """Run the durable queue to completion.

    M2 makes call execution asynchronous, so any test that needs a *finished*
    call must drive the worker. Kept as a tiny local helper rather than a fixture
    so the reason it is needed is visible at each call site.
    """
    from app.services.worker import CallWorker

    CallWorker().drain()


def test_dashboard_starts_at_zero(client):
    body = client.get("/api/dashboard").json()
    assert body["total_candidates"] == 0
    assert body["active_jobs"] == 0
    assert body["calls_completed"] == 0
    assert len(body["status_breakdown"]) == 13


def test_dashboard_counts_candidates_and_jobs(client, make_candidate, make_job):
    make_candidate(phone="+919000080001", email="d1@example.invalid")
    make_candidate(phone="+919000080002", email="d2@example.invalid")
    make_job(title="Open Job", status="open")
    make_job(title="Closed Job", status="closed")

    body = client.get("/api/dashboard").json()
    assert body["total_candidates"] == 2
    assert body["active_jobs"] == 1
    assert body["total_jobs"] == 2


def test_dashboard_calls_completed_counts_simulated_calls(
    client, make_candidate, make_job, make_application
):
    candidate = make_candidate(phone="+919000080003")
    job = make_job(title="Dashboard Call Job")
    application = make_application(candidate["id"], job["id"])

    client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    _drain_worker()

    body = client.get("/api/dashboard").json()
    assert body["calls_completed"] == 1
    assert body["total_calls"] == 1
    assert len(body["recent_calls"]) == 1
    assert body["recent_calls"][0]["candidate_name"] == candidate["full_name"]


def test_dashboard_reports_hr_reviews_pending(
    client, make_candidate, make_job, make_application
):
    candidate = make_candidate(phone="+919000080004")
    job = make_job(title="Review Pending Job")
    application = make_application(candidate["id"], job["id"])
    client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    _drain_worker()

    body = client.get("/api/dashboard").json()
    # A clean screening lands in HR review pending.
    assert body["hr_reviews_pending"] == 1
    assert body["screening_completed"] >= 1


def test_dashboard_counts_do_not_contact(client, make_candidate):
    candidate = make_candidate(phone="+919000080005")
    client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": True, "reason": "Requested removal."},
    )
    body = client.get("/api/dashboard").json()
    assert body["do_not_contact_count"] == 1


def test_dashboard_counts_consent_blocked(client, make_candidate):
    make_candidate(phone="+919000080006", contact_permission="unknown")
    body = client.get("/api/dashboard").json()
    assert body["blocked_by_consent"] == 1


# --------------------------------------------------------------------- #
# Audit
# --------------------------------------------------------------------- #
def test_audit_captures_full_lifecycle(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000080007")
    job = make_job(title="Audit Lifecycle Job")
    application = make_application(candidate["id"], job["id"])
    client.put(
        f"/api/candidates/{candidate['id']}/consent",
        json={"recording_permission": "denied"},
    )
    call = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    ).json()["call"]
    _drain_worker()
    answer = client.get(f"/api/calls/{call['id']}/answers").json()[0]
    client.patch(f"/api/calls/answers/{answer['id']}", json={"hr_answer": "Corrected."})

    events = client.get("/api/audit", params={"limit": 200}).json()["items"]
    actions = {event["action"] for event in events}

    assert "candidate.created" in actions
    assert "job.created" in actions
    assert "application.created" in actions
    assert "candidate.consent_updated" in actions
    # M2 renamed call.started to call.initiated (creation) and split the outcome
    # recording into call.dialled + call.completed, because a call now has a
    # queueing step and a dialling step that were not separate in M1.
    assert "call.initiated" in actions
    assert "call.dialled" in actions
    assert "call.completed" in actions
    assert "screening_answer.corrected" in actions


def test_audit_can_be_filtered_by_entity(client, make_candidate):
    candidate = make_candidate(phone="+919000080008")
    body = client.get(
        "/api/audit", params={"entity_type": "candidate", "entity_id": candidate["id"]}
    ).json()

    assert body["total"] >= 1
    for event in body["items"]:
        assert event["entity_type"] == "candidate"
        assert event["entity_id"] == candidate["id"]


def test_audit_is_newest_first(client, make_candidate):
    make_candidate(phone="+919000080009", email="order1@example.invalid")
    make_candidate(phone="+919000080010", email="order2@example.invalid")

    items = client.get("/api/audit", params={"limit": 10}).json()["items"]
    timestamps = [item["timestamp"] for item in items]
    assert timestamps == sorted(timestamps, reverse=True)
