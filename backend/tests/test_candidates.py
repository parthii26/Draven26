"""Candidate CRUD, duplicate detection and validation tests."""

from __future__ import annotations


def test_create_and_get_candidate(client, make_candidate):
    created = make_candidate(name="Asha Rao", phone="+919000001111")

    assert created["id"] > 0
    assert created["full_name"] == "Asha Rao"
    assert created["skills"] == ["Python", "SQL"]

    fetched = client.get(f"/api/candidates/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["full_name"] == "Asha Rao"


def test_default_permissions_are_unknown_not_granted(client):
    """Creating a candidate must never assume consent."""
    response = client.post(
        "/api/candidates",
        json={"full_name": "No Consent", "phone_number": "+919000002222"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["contact_permission"] == "unknown"
    assert body["ai_processing_permission"] == "unknown"
    assert body["recording_permission"] == "unknown"
    assert body["permission_recorded_at"] is None


def test_duplicate_phone_is_rejected_with_existing_record(client, make_candidate):
    first = make_candidate(phone="+919000003333", email="first@example.invalid")

    response = client.post(
        "/api/candidates",
        json={
            "full_name": "Different Name",
            "phone_number": "9000003333",  # same number, different formatting
            "email": "other@example.invalid",
        },
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "duplicate_candidate"
    assert error["details"]["existing_candidate"]["id"] == first["id"]


def test_duplicate_email_is_rejected(client, make_candidate):
    first = make_candidate(phone="+919000004444", email="dup@example.invalid")

    response = client.post(
        "/api/candidates",
        json={
            "full_name": "Another",
            "phone_number": "+919000004445",
            "email": "DUP@Example.invalid",  # case-insensitive match
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["details"]["existing_candidate"]["id"] == first["id"]


def test_existing_candidate_is_never_overwritten_by_create(client, make_candidate):
    first = make_candidate(name="Original Name", phone="+919000005555")

    client.post(
        "/api/candidates",
        json={"full_name": "Overwrite Attempt", "phone_number": "+919000005555"},
    )

    stored = client.get(f"/api/candidates/{first['id']}").json()
    assert stored["full_name"] == "Original Name"


def test_update_candidate_changes_fields_and_rejects_duplicate_phone(
    client, make_candidate
):
    one = make_candidate(name="One", phone="+919000006666", email="one@example.invalid")
    # Created but never referenced by name: its existence is the point, because
    # the duplicate check below must not collide with *it*.
    make_candidate(name="Two", phone="+919000007777", email="two@example.invalid")

    ok = client.patch(f"/api/candidates/{one['id']}", json={"full_name": "One Updated"})
    assert ok.status_code == 200
    assert ok.json()["full_name"] == "One Updated"

    clash = client.patch(
        f"/api/candidates/{one['id']}", json={"phone_number": "+919000007777"}
    )
    assert clash.status_code == 409


def test_invalid_phone_is_rejected(client):
    response = client.post(
        "/api/candidates", json={"full_name": "Bad Phone", "phone_number": "123"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_invalid_email_is_rejected(client):
    response = client.post(
        "/api/candidates",
        json={
            "full_name": "Bad Email",
            "phone_number": "+919000008888",
            "email": "not-an-email",
        },
    )
    assert response.status_code == 422


def test_candidate_not_found_returns_404(client):
    response = client.get("/api/candidates/99999")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_list_candidates_search_filters(client, make_candidate):
    make_candidate(name="Searchable Person", phone="+919000009999", email="find@example.invalid")
    make_candidate(name="Other Person", phone="+919000001010", email="other@example.invalid")

    body = client.get("/api/candidates", params={"search": "searchable"}).json()
    assert body["total"] == 1
    assert body["items"][0]["full_name"] == "Searchable Person"


def test_audit_event_recorded_on_create(client, make_candidate, db):
    from sqlalchemy import select

    from app.models import AuditEvent

    candidate = make_candidate(phone="+919000001111")
    events = db.scalars(
        select(AuditEvent).where(
            AuditEvent.entity_type == "candidate",
            AuditEvent.entity_id == candidate["id"],
            AuditEvent.action == "candidate.created",
        )
    ).all()
    assert len(events) == 1
