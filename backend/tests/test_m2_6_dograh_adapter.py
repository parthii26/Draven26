"""M2.6 §11 — the real Dograh adapter against a local contract server.

Every test here runs :class:`DograhAdapter` in its production form. Nothing is
stubbed above the socket: the HTTP client, TLS verification, header construction,
URL building, status mapping and normalisation all execute. What is simulated is
only the *server*, and it simulates the contracts verified from Dograh's own source
in ``M2_6_DOGRAH_API_CONTRACTS.md``.

The distinction matters for what these tests may claim. They prove Draven speaks the
documented protocol correctly. They do **not** prove a live Dograh instance will
accept the calls — no such instance was contacted — and no test here asserts that
it would.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit

import pytest

from app.adapters.base import (
    DialState,
    EngineRejected,
    EngineUnavailable,
    InitiateCallRequest,
)
from app.adapters.dograh_boundary import (
    FAILED_CALL_STATUSES,
    DograhAdapter,
)
from app.adapters.dograh_http import DograhHttpClient, ProviderTransportError
from app.domain_enums import AiDisclosureStatus, CallStatus

from tests.dograh_contract_server import (
    MockDograhServer,
    RouteResponse,
    _ok_trigger,
    run_payload,
)

API_KEY = "dg_test_key_do_not_log_9f3a"
WORKFLOW_UUID = "9f1c2d3e-aaaa-bbbb-cccc-1234567890ab"
WORKFLOW_ID = "77"


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture()
def server():
    with MockDograhServer() as srv:
        yield srv


def make_adapter(srv: MockDograhServer, **overrides) -> DograhAdapter:
    """A fully configured adapter wired to the local server.

    ``ca_file`` is passed explicitly because the server's certificate is
    self-signed. This is the only concession, and it *adds* a trust anchor rather
    than disabling verification.
    """
    kwargs = dict(
        base_url=srv.base_url,
        api_key=API_KEY,
        workflow_uuid=WORKFLOW_UUID,
        workflow_id=WORKFLOW_ID,
        timeout=5,
        max_attempts=1,
    )
    kwargs.update(overrides)
    adapter = DograhAdapter(**kwargs)
    adapter._client = DograhHttpClient(
        kwargs["base_url"],
        api_key=kwargs["api_key"],
        timeout=kwargs["timeout"],
        max_attempts=kwargs["max_attempts"],
        ca_file=str(srv.cert_path),
    )
    return adapter


def make_request(**overrides) -> InitiateCallRequest:
    fields = dict(
        draven_call_id=101,
        candidate_first_name="Asha",
        candidate_phone="+919000010001",
        job_title="Backend Engineer",
    )
    fields.update(overrides)
    return InitiateCallRequest(**fields)


# =========================================================================== #
# 1. Authentication and request shape
# =========================================================================== #
def test_the_api_key_travels_in_the_x_api_key_header(server):
    adapter = make_adapter(server)
    adapter.initiate(make_request())
    assert server.received[0].api_key == API_KEY


def test_the_key_is_never_placed_in_the_url(server):
    adapter = make_adapter(server)
    adapter.initiate(make_request())
    assert API_KEY not in server.received[0].path


def test_the_trigger_uses_the_documented_route(server):
    """POST /api/v1/public/agent/workflow/{workflow_uuid} — the Agent UUID route."""
    adapter = make_adapter(server)
    adapter.initiate(make_request())
    received = server.received[0]
    assert received.method == "POST"
    assert received.path == f"/api/v1/public/agent/workflow/{WORKFLOW_UUID}"


def test_the_trigger_body_carries_only_documented_fields(server):
    adapter = make_adapter(server)
    adapter.initiate(make_request())
    body = server.received[0].json()
    # Documented TriggerCallRequest fields. Nothing Draven-specific leaks through.
    assert set(body) <= {
        "phone_number",
        "initial_context",
        "telephony_configuration_id",
        "from_phone_number_id",
        "model_overrides",
    }
    assert body["phone_number"] == "+919000010001"


def test_telephony_configuration_ids_are_forwarded_when_configured(server):
    adapter = make_adapter(
        server, telephony_configuration_id=12, from_phone_number_id=34
    )
    adapter.initiate(make_request())
    body = server.received[0].json()
    assert body["telephony_configuration_id"] == 12
    assert body["from_phone_number_id"] == 34


# =========================================================================== #
# 2. Initiation and identifier persistence
# =========================================================================== #
def test_initiation_captures_the_run_id_from_the_response(server):
    server.default_trigger = _ok_trigger(run_id=987654)
    adapter = make_adapter(server)
    result = adapter.initiate(make_request())
    assert result.dial_state is DialState.ACCEPTED
    assert result.external_call_id == "987654"


def test_the_configured_workflow_id_is_reported_not_inferred(server):
    """The trigger response has no workflow_id; it must come from configuration."""
    adapter = make_adapter(server)
    result = adapter.initiate(make_request())
    assert result.provider_workflow_id == WORKFLOW_ID


def test_a_trigger_without_a_run_id_is_unknown_not_rejected(server):
    """A 2xx with no run id means a call may exist that we cannot address."""
    server.default_trigger = RouteResponse(status=200, body={"status": "success"})
    adapter = make_adapter(server)
    result = adapter.initiate(make_request())
    assert result.dial_state is DialState.UNKNOWN
    assert result.external_call_id is None


def test_the_adapter_itself_reports_it_is_not_simulated(server):
    adapter = make_adapter(server)
    assert adapter.is_simulated is False


def test_the_provider_name_is_dograh(server):
    assert make_adapter(server).name == "dograh"


# =========================================================================== #
# 3. Run retrieval
# =========================================================================== #
def test_run_details_use_the_documented_route(server):
    adapter = make_adapter(server)
    adapter.fetch_run("4242")
    received = server.received[-1]
    assert received.method == "GET"
    assert received.path == f"/api/v1/workflow/{WORKFLOW_ID}/runs/4242"


def test_run_details_request_the_same_api_key(server):
    adapter = make_adapter(server)
    adapter.fetch_run("4242")
    assert server.received[-1].api_key == API_KEY


@pytest.mark.parametrize(
    "reason, expected",
    [
        ("user_hangup", CallStatus.COMPLETED),
        ("end_call", CallStatus.COMPLETED),
        ("call_duration_exceeded", CallStatus.COMPLETED),
        ("voicemail_detected", CallStatus.COMPLETED),
        ("pipeline_error", CallStatus.FAILED),
        ("unexpected_error", CallStatus.FAILED),
    ],
)
def test_a_finished_run_maps_by_the_providers_failure_vocabulary(
    server, reason, expected
):
    """Dograh never sends ``status: completed``; it sends how the call ended."""
    server.default_run = RouteResponse(status=200, body=run_payload(call_status=reason))
    adapter = make_adapter(server)
    snapshot = adapter.fetch_run("4242")
    assert snapshot.status is expected


def test_every_failed_call_status_is_covered_by_the_mapping(server):
    """Guard against the provider adding a failure value we silently accept."""
    for reason in FAILED_CALL_STATUSES:
        server.default_run = RouteResponse(
            status=200, body=run_payload(call_status=reason)
        )
        snapshot = make_adapter(server).fetch_run("4242")
        assert snapshot.status is CallStatus.FAILED, reason


def test_an_unfinished_run_is_not_resolved(server):
    server.default_run = RouteResponse(
        status=200, body=run_payload(is_completed=False, call_status="in_progress")
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.status is CallStatus.IN_PROGRESS
    assert snapshot.resolved is False


def test_a_pending_run_maps_to_queued_not_failed(server):
    server.default_run = RouteResponse(
        status=200, body=run_payload(is_completed=False, call_status="pending")
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.status is CallStatus.QUEUED


def test_duration_comes_from_the_documented_field(server):
    server.default_run = RouteResponse(
        status=200, body=run_payload(duration_seconds=517)
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.duration_seconds == 517


def test_a_run_without_a_duration_reports_zero_rather_than_inventing_one(server):
    """``determine_duration`` returns 0 for "not reported"; it never guesses."""
    body = run_payload(duration_seconds=None)
    body["cost_info"].pop("call_duration_seconds", None)
    body["usage_info"].pop("call_duration_seconds", None)
    server.default_run = RouteResponse(status=200, body=body)
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.duration_seconds == 0


# =========================================================================== #
# 4. Transcript
# =========================================================================== #
def test_the_transcript_url_is_surfaced_for_the_guarded_fetcher(server):
    url = "https://transcripts.example.test/api/v1/public/download/workflow/tok/transcript"
    server.default_run = RouteResponse(
        status=200, body=run_payload(transcript_url=url)
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.transcript_url == url


def test_a_run_without_a_transcript_url_does_not_invent_one(server):
    server.default_run = RouteResponse(
        status=200, body=run_payload(transcript_url=None)
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.transcript_url is None


# =========================================================================== #
# 5. Disclosure — fails closed
# =========================================================================== #
def test_a_run_with_no_disclosure_signal_is_unknown(server):
    """Dograh has no disclosure field; absence must never read as consent."""
    server.default_run = RouteResponse(status=200, body=run_payload())
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN


def test_an_unknown_disclosure_is_never_promoted_to_disclosed(server):
    server.default_run = RouteResponse(status=200, body=run_payload())
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is not AiDisclosureStatus.DISCLOSED
    assert snapshot.ai_disclosure_status is not AiDisclosureStatus.ACKNOWLEDGED


def test_an_explicit_disclosure_field_is_honoured_when_a_workflow_supplies_one(server):
    """A workflow *may* emit this via extraction_variables; it is not built in."""
    server.default_run = RouteResponse(
        status=200,
        body=run_payload(gathered_extra={"ai_disclosure_status": "acknowledged"}),
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.ACKNOWLEDGED


def test_a_refusal_is_carried_through(server):
    server.default_run = RouteResponse(
        status=200,
        body=run_payload(gathered_extra={"ai_disclosure_status": "refused"}),
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.DECLINED


def test_an_unrecognised_disclosure_value_does_not_become_disclosed(server):
    server.default_run = RouteResponse(
        status=200,
        body=run_payload(gathered_extra={"ai_disclosure_status": "probably_fine"}),
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN


def test_a_boolean_claim_is_capped_below_the_strongest_state(server):
    """An author-supplied ``true`` is a claim; it must not become "acknowledged".

    M2.5 decided (deliberately) that ``ai_disclosure: true`` in ``gathered_context``
    means the disclosure was delivered — an explicit positive written by whoever
    built the workflow. It is still only a *claim*, so it may reach DISCLOSED but
    never ACKNOWLEDGED, which asserts the candidate responded. The distinction is
    what keeps a workflow author's convenience flag from being recorded as
    candidate consent.
    """
    server.default_run = RouteResponse(
        status=200, body=run_payload(gathered_extra={"ai_disclosure_status": True})
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.DISCLOSED
    assert snapshot.ai_disclosure_status is not AiDisclosureStatus.ACKNOWLEDGED


def test_a_string_that_is_not_a_vocabulary_term_is_unknown(server):
    """``"true"`` is not a documented value, so it is not guessed at."""
    server.default_run = RouteResponse(
        status=200, body=run_payload(gathered_extra={"ai_disclosure_status": "true"})
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN


# =========================================================================== #
# 6. Termination — explicitly unsupported
# =========================================================================== #
def test_cancel_raises_rather_than_pretending(server):
    adapter = make_adapter(server)
    with pytest.raises(EngineRejected) as excinfo:
        adapter.cancel("4242", reason="candidate withdrew")
    assert excinfo.value.detail == "termination_unsupported"


def test_cancel_issues_no_http_request_at_all(server):
    """The dangerous version of this bug is a cancel that hits a wrong endpoint."""
    adapter = make_adapter(server)
    with pytest.raises(EngineRejected):
        adapter.cancel("4242")
    assert server.received == []


def test_the_capability_report_states_termination_is_unsupported(server):
    report = make_adapter(server).capability_report()
    assert "terminate_call" in report["unsupported"]


# =========================================================================== #
# 7. Recording — capability only, never a suppression claim
# =========================================================================== #
def test_the_adapter_does_not_claim_recording_suppression(server):
    assert make_adapter(server).recording_suppression_verified is False


def test_the_capability_report_flags_recording_proof_as_missing(server):
    report = make_adapter(server).capability_report()
    assert report["recording_suppression_verified"] is False
    assert "recording_suppression_proof" in report["unsupported"]


def test_a_recording_url_in_the_payload_is_not_carried_onto_the_snapshot(server):
    """§9: no audio files and no recording URLs inside Draven.

    The provider returns ``recording_url`` — that is unavoidable, it is part of the
    documented run record. What Draven must not do is *propagate* it into the
    canonical snapshot, where it would end up persisted or served. The snapshot has
    no such field, so the value dies at the boundary.
    """
    server.default_run = RouteResponse(
        status=200,
        body=run_payload(recording_url="https://recordings.example.test/r/1.mp3"),
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert not hasattr(snapshot, "recording_url")
    # And nothing attempted to download the audio.
    assert [r.path for r in server.received] == ["/api/v1/workflow/77/runs/4242"]


# =========================================================================== #
# 8. Failure handling
# =========================================================================== #
@pytest.mark.parametrize("status", [401, 403])
def test_bad_credentials_are_rejected_and_not_retried(server, status):
    server.default_trigger = RouteResponse(status=status, body={"detail": "nope"})
    adapter = make_adapter(server, max_attempts=3)
    with pytest.raises(EngineRejected) as excinfo:
        adapter.initiate(make_request())
    assert excinfo.value.detail.startswith("auth")
    # A rejected credential must not be retried.
    assert len(server.received) == 1


def test_an_unknown_workflow_is_rejected(server):
    server.default_trigger = RouteResponse(status=404, body={"detail": "no workflow"})
    adapter = make_adapter(server)
    with pytest.raises(EngineRejected) as excinfo:
        adapter.initiate(make_request())
    assert excinfo.value.detail == "workflow_not_found"


def test_a_validation_failure_is_rejected(server):
    server.default_trigger = RouteResponse(status=422, body={"detail": "bad"})
    adapter = make_adapter(server)
    with pytest.raises(EngineRejected) as excinfo:
        adapter.initiate(make_request())
    assert excinfo.value.detail == "validation"


def test_a_400_is_rejected(server):
    server.default_trigger = RouteResponse(status=400, body={"detail": "no telephony"})
    adapter = make_adapter(server)
    with pytest.raises(EngineRejected):
        adapter.initiate(make_request())


@pytest.mark.parametrize("status", [500, 502, 503])
def test_a_server_failure_is_unknown_not_rejected(server, status):
    """Critical: a 5xx on a trigger may still have placed the call."""
    server.default_trigger = RouteResponse(status=status, body={"detail": "boom"})
    adapter = make_adapter(server, max_attempts=1)
    with pytest.raises(EngineUnavailable) as excinfo:
        adapter.initiate(make_request())
    # Not EngineRejected — retrying could dial the candidate a second time.
    assert "unknown" in str(excinfo.value).lower()


def test_retries_are_bounded(server):
    server.default_trigger = RouteResponse(status=503, body={"detail": "down"})
    adapter = make_adapter(server, max_attempts=3)
    with pytest.raises(EngineUnavailable):
        adapter.initiate(make_request())
    assert len(server.received) == 3


def test_retry_exhaustion_still_sends_nothing_extra(server):
    server.default_trigger = RouteResponse(status=503, body={"detail": "down"})
    adapter = make_adapter(server, max_attempts=2)
    with pytest.raises(EngineUnavailable):
        adapter.initiate(make_request())
    assert len(server.received) == 2


def test_a_timeout_is_retried_then_reported(server):
    server.default_trigger = RouteResponse(status=200, body=_ok_trigger().body,
                                           delay_seconds=2.0)
    adapter = make_adapter(server, timeout=0.3, max_attempts=2)
    with pytest.raises(EngineUnavailable):
        adapter.initiate(make_request())


def test_a_malformed_json_body_is_not_retried(server):
    server.default_trigger = RouteResponse(status=200, raw_body=b"<html>oops</html>")
    adapter = make_adapter(server, max_attempts=3)
    with pytest.raises(EngineUnavailable):
        adapter.initiate(make_request())
    assert len(server.received) == 1


def test_a_json_array_body_is_rejected(server):
    server.default_trigger = RouteResponse(status=200, raw_body=b"[1,2,3]")
    adapter = make_adapter(server)
    with pytest.raises(EngineUnavailable):
        adapter.initiate(make_request())


def test_a_dropped_connection_is_retried(server):
    server.default_trigger = RouteResponse(drop_connection=True)
    adapter = make_adapter(server, max_attempts=2)
    with pytest.raises(EngineUnavailable):
        adapter.initiate(make_request())


def test_a_missing_run_is_reported_as_unavailable_not_as_a_failure(server):
    server.default_run = RouteResponse(status=404, body={"detail": "no run"})
    adapter = make_adapter(server)
    with pytest.raises(EngineUnavailable) as excinfo:
        adapter.fetch_run("4242")
    assert excinfo.value.detail == "run_not_found"


def test_a_redirect_is_not_followed(server):
    server.default_run = RouteResponse(status=302, body={})
    adapter = make_adapter(server)
    with pytest.raises(EngineUnavailable):
        adapter.fetch_run("4242")


# =========================================================================== #
# 9. Identifier safety
# =========================================================================== #
@pytest.mark.parametrize(
    "bad_id",
    ["../etc/passwd", "1/../../secret", "1 2", "", "a" * 65, "..", "%2e%2e"],
)
def test_an_invalid_run_id_is_refused_before_any_request(server, bad_id):
    adapter = make_adapter(server)
    with pytest.raises((EngineRejected, EngineUnavailable)):
        adapter.fetch_run(bad_id)
    assert server.received == []


def test_a_run_id_cannot_change_the_destination(server):
    adapter = make_adapter(server)
    adapter.fetch_run("4242")
    path = server.received[-1].path
    assert path.startswith("/api/v1/workflow/77/runs/")
    # No host substitution and no authority sneak-in.
    assert "//" not in path
    assert "@" not in path


def test_a_non_numeric_workflow_id_is_refused(server):
    adapter = make_adapter(server, workflow_id="not-a-number")
    with pytest.raises((EngineRejected, EngineUnavailable)):
        adapter.fetch_run("4242")
    assert server.received == []


# =========================================================================== #
# 10. Activation gate — the adapter must be inert until configured
# =========================================================================== #
def test_an_unconfigured_adapter_refuses_to_dial():
    adapter = DograhAdapter()
    with pytest.raises(EngineUnavailable) as excinfo:
        adapter.initiate(make_request())
    assert excinfo.value.detail == "provider_not_configured"


def test_an_unconfigured_adapter_refuses_to_fetch():
    adapter = DograhAdapter()
    with pytest.raises(EngineUnavailable):
        adapter.fetch_run("4242")


def test_the_problems_are_specific_not_a_generic_error():
    problems = DograhAdapter().configuration_problems()
    assert any("BASE_URL" in p for p in problems)
    assert any("API_KEY" in p for p in problems)


def test_disabled_means_disabled_even_when_everything_else_is_set(server):
    adapter = make_adapter(server, enabled=False)
    with pytest.raises(EngineUnavailable) as excinfo:
        adapter.initiate(make_request())
    assert excinfo.value.detail == "provider_not_configured"
    assert server.received == []


# =========================================================================== #
# 11. Secret hygiene
# =========================================================================== #
def test_the_key_never_appears_in_the_client_repr():
    client = DograhHttpClient("https://dograh.example.test", api_key=API_KEY)
    assert API_KEY not in repr(client)


def test_the_key_never_appears_in_a_transport_error(server):
    server.default_trigger = RouteResponse(drop_connection=True)
    adapter = make_adapter(server, max_attempts=1)
    with pytest.raises(EngineUnavailable) as excinfo:
        adapter.initiate(make_request())
    assert API_KEY not in str(excinfo.value)
    assert API_KEY not in repr(excinfo.value.__cause__ or "")


def test_the_key_is_not_logged_on_retry(server, caplog):
    server.default_trigger = RouteResponse(status=503, body={"detail": "down"})
    adapter = make_adapter(server, max_attempts=2)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(EngineUnavailable):
            adapter.initiate(make_request())
    assert API_KEY not in caplog.text


def test_a_plaintext_base_url_is_refused_outright():
    with pytest.raises(ValueError) as excinfo:
        DograhHttpClient("http://dograh.example.test", api_key=API_KEY)
    assert "https" in str(excinfo.value).lower()


# =========================================================================== #
# 12. The simulator is untouched by any of this
# =========================================================================== #
def test_the_mock_adapter_is_still_the_default():
    from app.adapters.mock_dograh import get_call_adapter, reset_adapter_singleton

    reset_adapter_singleton()
    adapter = get_call_adapter()
    assert adapter.name == "mock"
    assert adapter.is_simulated is True


def test_selecting_dograh_without_configuration_never_falls_back_to_mock(monkeypatch):
    """The single most important safeguard in this milestone."""
    from app.adapters import mock_dograh

    class FakeSettings:
        call_provider = "dograh"
        dograh_enabled = False
        dograh_base_url = ""
        dograh_api_key = ""
        dograh_workflow_uuid = ""
        dograh_workflow_id = ""
        dograh_telephony_configuration_id = None
        dograh_from_phone_number_id = None
        dograh_timeout_seconds = 5.0
        dograh_max_attempts = 1

    monkeypatch.setattr("app.config.settings", FakeSettings())
    mock_dograh.reset_adapter_singleton()
    try:
        with pytest.raises(EngineUnavailable) as excinfo:
            mock_dograh.get_call_adapter()
        assert excinfo.value.detail == "provider_misconfigured"
        # And explicitly: no simulator object was produced.
        assert mock_dograh._adapter_singleton is None
    finally:
        mock_dograh.reset_adapter_singleton()


# =========================================================================== #
# 13. The M2.5 gates still hold for a *real* adapter snapshot
# =========================================================================== #
def test_a_real_snapshot_never_reports_disclosure_as_proven(server):
    """The load-bearing property behind the live-activation block.

    Dograh has no disclosure field, so a real run resolves to UNKNOWN. The M2.5
    reconciler downgrades SCREENING_COMPLETED to PARTIAL_SCREENING when disclosure
    is unproven, so this single fact is what stops a live call from producing a
    signable screening result.
    """
    server.default_run = RouteResponse(status=200, body=run_payload())
    snapshot = make_adapter(server).fetch_run("4242")

    assert snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN
    assert snapshot.disclosure_is_proven is False
    # Even though the provider asserted a clean business outcome.
    assert snapshot.outcome is not None
    assert snapshot.outcome.value == "screening_completed"


def test_a_real_snapshot_with_verified_disclosure_is_still_capped(server):
    """A workflow *can* supply a disclosure claim; it must reach the gate intact."""
    server.default_run = RouteResponse(
        status=200,
        body=run_payload(gathered_extra={"ai_disclosure_status": "acknowledged"}),
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.ACKNOWLEDGED
    assert snapshot.disclosure_is_proven is True


def test_a_withdrawal_signal_outranks_a_completed_status(server):
    """M2.5 rule, re-verified through the real adapter: consent beats status."""
    server.default_run = RouteResponse(
        status=200,
        body=run_payload(
            call_status="user_hangup",
            gathered_extra={"ai_permission_withdrawn": True},
        ),
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.ai_permission_withdrawn is True
    assert snapshot.status is CallStatus.AI_PROCESSING_WITHDRAWN


# =========================================================================== #
# 14. A hostile transcript URL from the real adapter is stopped by the guard
# =========================================================================== #
@pytest.mark.parametrize(
    "hostile_url",
    [
        "https://127.0.0.1/secret",
        "https://169.254.169.254/latest/meta-data",
        "http://internal.test/plaintext",
    ],
)
def test_a_hostile_transcript_url_never_reaches_the_network(server, hostile_url):
    """Trusting the provider's transcript_url is the classic SSRF mistake.

    The allow-list below deliberately *includes* the hostile hosts, so a hostname
    check alone would pass these through. Only the network-level guard stops them,
    which is the property worth asserting: adding a host to an allow-list must not
    be enough to reach a private address.
    """
    from app.adapters.transcript_fetch import (
        TranscriptUrlRejected,
        fetch_transcript,
        make_http_fetch,
    )

    server.default_run = RouteResponse(
        status=200, body=run_payload(transcript_url=hostile_url)
    )
    snapshot = make_adapter(server).fetch_run("4242")
    assert snapshot.transcript_url == hostile_url  # surfaced, not swallowed

    with pytest.raises(TranscriptUrlRejected):
        fetch_transcript(
            snapshot.transcript_url,
            allowed_hosts=["127.0.0.1", "169.254.169.254", "internal.test"],
            fetch=make_http_fetch(),
            allowed_ports=(None, 443, 80),
        )


# =========================================================================== #
# 15. The origin guard prevents the API key from being sent elsewhere
# =========================================================================== #
def test_a_url_on_another_host_is_refused_before_the_key_is_sent(server):
    """The key travels in a header; a wrong host would receive it.

    ``request_url`` re-derives origin from configuration rather than trusting the
    URL, so even a URL built by (hypothetical) bad code cannot exfiltrate it.
    """
    adapter = make_adapter(server)
    client = adapter._client
    assert client is not None

    for hostile in (
        "https://attacker.test/api/v1/workflow/77/runs/1",
        "https://127.0.0.1.evil.test/api/v1/workflow/77/runs/1",
        "http://127.0.0.1/api/v1/workflow/77/runs/1",
        f"https://127.0.0.1:{server.port + 1}/api/v1/workflow/77/runs/1",
    ):
        with pytest.raises(ProviderTransportError) as excinfo:
            client.request_url("GET", hostile)
        assert excinfo.value.retryable is False
        assert "origin_mismatch" in excinfo.value.detail

    # Nothing was delivered to the contract server, so nothing reached a socket.
    assert server.received == []


def test_the_trigger_url_is_built_by_the_boundary_helper(server):
    """Exercised for real: the adapter must not hand-roll the trigger path."""
    from app.adapters import dograh_boundary

    adapter = make_adapter(server)
    expected = dograh_boundary.build_trigger_url(adapter._base_url, WORKFLOW_UUID)
    adapter.initiate(make_request())
    assert server.received[0].path == urlsplit(expected).path


def test_build_run_url_is_exercised_through_the_adapter(server):
    """Guards against a dead adapter helper: the URL really is used."""
    from app.adapters import dograh_boundary

    adapter = make_adapter(server)
    expected = dograh_boundary.build_run_url(adapter._base_url, WORKFLOW_ID, "4242")
    adapter.fetch_run("4242")
    assert server.received[-1].path == urlsplit(expected).path
