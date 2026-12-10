"""Recording artifacts are created only when recording permission is granted."""

from __future__ import annotations

import pytest


def _call_for(client, make_candidate, make_job, make_application, *, recording: str, phone: str):
    candidate = make_candidate(
        phone=phone,
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission=recording,
    )
    job = make_job(title=f"Recording Test {phone}")
    application = make_application(candidate["id"], job["id"])

    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 201, response.text
    return response.json()["call"]


def test_no_recording_when_permission_unknown(
    client, make_candidate, make_job, make_application
):
    call = _call_for(
        client, make_candidate, make_job, make_application,
        recording="unknown", phone="+919000040001",
    )

    assert call["recording_status"] == "not_permitted"
    assert call["recording_path"] is None
    assert call["recording_permission_snapshot"] == "unknown"
    # The call itself still happened.
    assert call["call_status"] == "completed"


def test_no_recording_when_permission_denied(
    client, make_candidate, make_job, make_application
):
    call = _call_for(
        client, make_candidate, make_job, make_application,
        recording="denied", phone="+919000040002",
    )

    assert call["recording_status"] == "not_permitted"
    assert call["recording_path"] is None


def test_no_artifact_file_written_without_permission(
    client, make_candidate, make_job, make_application
):
    from app.config import settings

    call = _call_for(
        client, make_candidate, make_job, make_application,
        recording="denied", phone="+919000040003",
    )

    directory = settings.storage_path / "calls" / f"call-{call['id']:06d}"
    # The transcript exists, but no recording artifact does.
    assert (directory / "transcript.txt").exists()
    assert not (directory / "recording.json").exists()


def test_recording_created_when_permission_granted(
    client, make_candidate, make_job, make_application
):
    from app.config import settings

    call = _call_for(
        client, make_candidate, make_job, make_application,
        recording="granted", phone="+919000040004",
    )

    assert call["recording_status"] == "available"
    assert call["recording_path"] is not None

    path = settings.storage_path.parent / call["recording_path"]
    assert path.exists()


def test_recording_status_endpoint_explains_refusal(
    client, make_candidate, make_job, make_application
):
    call = _call_for(
        client, make_candidate, make_job, make_application,
        recording="denied", phone="+919000040005",
    )

    body = client.get(f"/api/calls/{call['id']}/recording-status").json()
    assert body["artifact_exists"] is False
    assert body["recording_status"] == "not_permitted"
    assert "declined recording permission" in body["message"]


def test_consent_snapshot_is_immutable_after_call(
    client, make_candidate, make_job, make_application
):
    """Changing permission later must not rewrite the historical basis."""
    candidate = make_candidate(
        phone="+919000040006",
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="denied",
    )
    job = make_job(title="Snapshot Test Job")
    application = make_application(candidate["id"], job["id"])

    call = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    ).json()["call"]
    assert call["recording_permission_snapshot"] == "denied"

    # Grant recording permission afterwards.
    client.put(
        f"/api/candidates/{candidate['id']}/consent",
        json={"recording_permission": "granted"},
    )

    stored = client.get(f"/api/calls/{call['id']}").json()
    assert stored["recording_permission_snapshot"] == "denied"
    assert stored["recording_status"] == "not_permitted"
