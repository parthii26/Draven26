"""Health, metadata and schema tests."""

from __future__ import annotations


def test_health_reports_ok_and_simulation(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()

    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["schema_version"] >= 1
    assert body["call_provider"] == "mock"
    # The API must never claim real calling capability in M1.
    assert body["simulated_calls_only"] is True
    assert "disabled" in body["authentication"]


def test_root_endpoint_states_limitations(client):
    body = client.get("/").json()
    assert body["simulated_calls_only"] is True
    assert "disabled" in body["authentication"]


def test_metadata_returns_all_status_vocabulary(client):
    body = client.get("/api/metadata").json()

    statuses = {item["value"] for item in body["recruitment_statuses"]}
    expected = {
        "new",
        "call_scheduled",
        "calling",
        "no_answer",
        "busy",
        "call_failed",
        "call_back_requested",
        "screening_completed",
        "hr_review_pending",
        "shortlisted",
        "rejected",
        "not_interested",
        "do_not_contact",
    }
    assert expected == statuses

    # M2 adds "withdrawn": a candidate can revoke AI processing mid-conversation,
    # and that is a distinct state from "never granted" or "denied".
    perms = {item["value"] for item in body["permission_statuses"]}
    assert perms == {"unknown", "granted", "denied", "withdrawn"}

    # The twelve standard screening fields must be offered.
    assert len(body["default_screening_fields"]) == 12


def test_schema_tables_exist(db):
    from app.schema import table_names

    tables = set(table_names())
    for expected in (
        "candidates",
        "jobs",
        "screening_questions",
        "applications",
        "calls",
        "screening_answers",
        "audit_events",
        "schema_version",
    ):
        assert expected in tables, f"missing table {expected}"
