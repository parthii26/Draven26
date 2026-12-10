"""Recording is disabled for all of M2.

The M1 version of this file asserted that a call **created a recording artifact**
when the candidate granted recording permission, and that it created none
otherwise. M2.2 changes the policy, so those tests were rewritten rather than
deleted. The change is deliberate and is recorded here so the intent survives:

*M1 behaviour* — permission alone decided whether a synthetic ``recording.json``
was written.

*M2 behaviour* — recording is disabled end to end. Even a candidate who granted
recording permission gets **no** artifact, because live recording cannot be
switched on until the provider's own source-level suppression has been
independently verified (see ``M2_VOICE_ENGINE_AUDIT.md`` §9). A permission is a
necessary condition, not a sufficient one.

Two properties must hold and are tested below:

1. No artifact is ever created, whatever the permission says.
2. The permission is still **snapshotted** on the call, because the basis for the
   decision must remain auditable after the fact.
"""

from __future__ import annotations

import pytest


def _call_for(
    client,
    make_candidate,
    make_job,
    make_application,
    *,
    recording: str,
    phone: str,
    worker=None,
) -> dict:
    """Create a call for a candidate with the given recording permission.

    Returns the **finished** call, so the tests can assert on the stored state
    rather than on the queued state.
    """
    from app.services.worker import CallWorker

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
    assert response.status_code == 202, response.text

    (worker or CallWorker()).drain()

    call_id = response.json()["call"]["id"]
    return client.get(f"/api/calls/{call_id}").json()


@pytest.mark.parametrize("permission", ["unknown", "denied", "granted"])
def test_no_recording_artifact_for_any_permission(
    client, make_candidate, make_job, make_application, permission
):
    """Recording is disabled in M2: permission alone must never produce audio.

    ``granted`` is included deliberately. It is the case that M1 treated as
    permission to record, and the case a careless change would break.
    """
    call = _call_for(
        client,
        make_candidate,
        make_job,
        make_application,
        recording=permission,
        phone=f"+9190000401{len(permission):02d}",
    )

    assert call["recording_status"] == "disabled"
    assert call["recording_path"] is None
    # The permission is still recorded — the decision must stay auditable.
    assert call["recording_permission_snapshot"] == permission
    # The call itself still happened.
    # Any legitimate terminal state. A withdrawal is included because the mock
    # engine deterministically declines for some seeds, and a withdrawal is a
    # completed call rather than a failure.
    assert call["call_status"] in {
        "completed",
        "no_answer",
        "busy",
        "call_back_requested",
        "ai_processing_withdrawn",
    }


def test_recording_permission_is_snapshotted_but_not_honoured(
    client, make_candidate, make_job, make_application
):
    """A granted permission is stored, and still produces no artifact."""
    from app.config import settings

    call = _call_for(
        client,
        make_candidate,
        make_job,
        make_application,
        recording="granted",
        phone="+919000040201",
    )

    assert settings.recording_enabled is False
    assert call["recording_permission_snapshot"] == "granted"
    assert call["recording_status"] == "disabled"
    assert call["recording_path"] is None

    directory = settings.storage_path / "calls" / f"call-{call['id']:06d}"
    if directory.exists():
        # The transcript may be written; audio must not be.
        assert not (directory / "recording.json").exists()
        assert not any(directory.glob("*.wav"))
        assert not any(directory.glob("*.mp3"))


def test_transcript_exists_without_any_recording(
    client, make_candidate, make_job, make_application
):
    """A transcript is text, not audio, and does not imply a recording."""
    from app.config import settings

    call = _call_for(
        client,
        make_candidate,
        make_job,
        make_application,
        recording="denied",
        phone="+919000040301",
    )

    assert call["transcript"]
    directory = settings.storage_path / "calls" / f"call-{call['id']:06d}"
    assert (directory / "transcript.txt").exists()
    assert not (directory / "recording.json").exists()


def test_recording_status_endpoint_explains_the_m2_policy(
    client, make_candidate, make_job, make_application
):
    call = _call_for(
        client,
        make_candidate,
        make_job,
        make_application,
        recording="denied",
        phone="+919000040401",
    )

    body = client.get(f"/api/calls/{call['id']}/recording-status").json()
    assert body["artifact_exists"] is False
    assert body["recording_status"] == "disabled"
    assert body["permitted"] is False


def test_consent_snapshot_is_immutable_after_call(
    client, make_candidate, make_job, make_application
):
    """Changing permission later must not rewrite the historical basis."""
    candidate = make_candidate(
        phone="+919000040501",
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
    assert stored["recording_status"] == "disabled"
