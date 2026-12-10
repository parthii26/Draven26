"""Consent gate tests.

These are the most important tests in the suite: they prove that consent and
do-not-contact rules are enforced by the backend, not by the UI.
"""

from __future__ import annotations

import pytest


def _start_call(client, application_id: int, acknowledged: bool = True):
    return client.post(
        "/api/calls/start",
        json={
            "application_id": application_id,
            "ai_disclosure_acknowledged": acknowledged,
        },
    )


# --------------------------------------------------------------------- #
# Contact permission
# --------------------------------------------------------------------- #
def test_call_blocked_when_contact_permission_unknown(client, make_candidate, make_job, make_application):
    candidate = make_candidate(
        phone="+919000010001",
        contact_permission="unknown",
    )
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    response = _start_call(client, application["id"])

    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] in {"consent_required", "do_not_contact"}
    assert any(
        "Contact permission has not been recorded" in reason
        for reason in error["details"]["block_reasons"]
    )


def test_call_blocked_when_contact_permission_denied(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000010002", contact_permission="denied")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    response = _start_call(client, application["id"])
    assert response.status_code == 403
    assert any(
        "declined permission to be contacted" in reason
        for reason in response.json()["error"]["details"]["block_reasons"]
    )


def test_call_blocked_when_ai_processing_permission_missing(
    client, make_candidate, make_job, make_application
):
    candidate = make_candidate(phone="+919000010003", ai_processing_permission="unknown")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    response = _start_call(client, application["id"])
    assert response.status_code == 403
    assert any(
        "AI processing permission has not been recorded" in reason
        for reason in response.json()["error"]["details"]["block_reasons"]
    )


def test_no_call_row_is_created_when_blocked(client, make_candidate, make_job, make_application, db):
    from sqlalchemy import func, select

    from app.models import Call

    candidate = make_candidate(phone="+919000010004", contact_permission="denied")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    _start_call(client, application["id"])

    count = db.scalar(select(func.count()).select_from(Call)) or 0
    assert count == 0


# --------------------------------------------------------------------- #
# Do Not Contact
# --------------------------------------------------------------------- #
def test_call_blocked_by_do_not_contact_flag(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000010005")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": True, "reason": "Candidate asked not to be called."},
    )

    response = _start_call(client, application["id"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "do_not_contact"


def test_do_not_contact_blocks_even_with_all_permissions_granted(
    client, make_candidate, make_job, make_application
):
    """An opt-out overrides granted consent — it is absolute."""
    candidate = make_candidate(
        phone="+919000010006",
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="granted",
    )
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": True, "reason": "Opted out."},
    )

    response = _start_call(client, application["id"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "do_not_contact"


def test_clearing_do_not_contact_reallows_calls(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000010007")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": True, "reason": "Temporary hold."},
    )
    assert _start_call(client, application["id"]).status_code == 403

    client.put(
        f"/api/candidates/{candidate['id']}/do-not-contact",
        json={"do_not_contact": False},
    )
    response = _start_call(client, application["id"])
    assert response.status_code == 202


# --------------------------------------------------------------------- #
# Disclosure and messaging
# --------------------------------------------------------------------- #
def test_call_blocked_without_ai_disclosure_acknowledgement(
    client, make_candidate, make_job, make_application
):
    candidate = make_candidate(phone="+919000010008")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    response = _start_call(client, application["id"], acknowledged=False)
    assert response.status_code == 422
    assert response.json()["error"]["details"]["required_field"] == "ai_disclosure_acknowledged"


def test_blocked_call_is_audited(client, make_candidate, make_job, make_application, db):
    from sqlalchemy import select

    from app.models import AuditEvent

    candidate = make_candidate(phone="+919000010009", contact_permission="denied")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    _start_call(client, application["id"])

    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "call.blocked_by_consent")
    ).all()
    assert len(events) == 1


# --------------------------------------------------------------------- #
# Recording permission is independent of contact permission
# --------------------------------------------------------------------- #
def test_recording_permission_is_independent_of_contact_permission(client, make_candidate):
    """Granting contact permission must not imply recording permission."""
    candidate = make_candidate(
        phone="+919000010010",
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="unknown",
    )
    assert candidate["contact_permission"] == "granted"
    assert candidate["recording_permission"] == "unknown"


def test_consent_update_changes_each_permission_independently(client, make_candidate):
    candidate = make_candidate(phone="+919000010011")

    response = client.put(
        f"/api/candidates/{candidate['id']}/consent",
        json={"recording_permission": "granted"},
    )
    assert response.status_code == 200
    body = response.json()

    assert body["recording_permission"] == "granted"
    # The other two must be untouched.
    assert body["contact_permission"] == "granted"
    assert body["ai_processing_permission"] == "granted"


def test_consent_change_is_audited(client, make_candidate, db):
    from sqlalchemy import select

    from app.models import AuditEvent

    candidate = make_candidate(phone="+919000010012", recording_permission="unknown")
    client.put(
        f"/api/candidates/{candidate['id']}/consent",
        json={"recording_permission": "denied", "permission_notes": "Declined recording."},
    )

    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "candidate.consent_updated")
    ).all()
    assert len(events) == 1
    assert "recording_permission" in events[0].change_summary
