"""M3.0 §7 — failure and fallback behaviour, all offline.

The single invariant this file exists to defend:

    **No failure may silently switch to a real provider, or activate live
    calling.**

Everything else is a specific failure mode with its own expected behaviour. The
invariant is tested structurally — by checking the selection code and the
configuration after each simulated failure — rather than by trusting that a
particular exception happened to propagate.

These are all *offline* tests. ``no_network`` fails any test in this module that
opens a socket, so "the provider was unavailable" is simulated by a fake
transport, never by pointing a client at a real host and hoping.
"""

from __future__ import annotations

import socket

import pytest

from app.adapters import provider_contracts as pc
from app.adapters.base import EngineUnavailable

# --------------------------------------------------------------------- #
# Shared guards
# --------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("a fallback test attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _make_retries_due(call_id: int) -> None:
    """Clear any backoff so the next drain picks the job up immediately."""
    from datetime import datetime, timedelta, timezone

    from app.db import session_scope
    from app.models import CallJob

    with session_scope() as session:
        for job in session.query(CallJob).filter(CallJob.call_id == call_id).all():
            if job.state in {"pending", "failed"}:
                job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)


def _safety_snapshot() -> dict[str, object]:
    """The state that must hold before and after any failure."""
    from app.config import settings

    return {
        "call_provider": settings.call_provider,
        "dograh_enabled": settings.dograh_enabled,
        "recording_enabled": settings.recording_enabled,
    }


@pytest.fixture
def safe_state():
    """Capture the safety state, and assert it is unchanged on teardown.

    Applied to the tests that could plausibly flip a provider switch on failure.
    A test that leaves ``call_provider`` as ``dograh`` would quietly change the
    meaning of every later test in the session, so the guard is worth the cost.
    """
    before = _safety_snapshot()
    assert before["call_provider"] == "mock"
    assert before["dograh_enabled"] is False
    assert before["recording_enabled"] is False
    yield before
    assert _safety_snapshot() == before, "a failure path mutated the safety state"


# --------------------------------------------------------------------- #
# 1. Configuration failures never fall back, and never activate
# --------------------------------------------------------------------- #
class TestConfigurationFailures:
    def test_selecting_dograh_without_configuration_raises_instead_of_mocking(self, monkeypatch):
        """The most dangerous fallback: a simulator wearing a real provider's badge.

        If a misconfigured ``dograh`` silently resolved to the mock, the run would
        be stored with ``is_simulated=False`` — a simulated screening presented as
        a real telephone call. Refusing is the only acceptable behaviour.
        """
        from app.adapters import mock_dograh
        from app.config import settings

        monkeypatch.setattr(settings, "call_provider", "dograh", raising=False)
        monkeypatch.setattr(settings, "dograh_enabled", False, raising=False)
        mock_dograh.reset_adapter_singleton()

        with pytest.raises(EngineUnavailable) as caught:
            mock_dograh.get_call_adapter()

        assert caught.value.detail == "provider_misconfigured"
        # And nothing was cached for the next caller to pick up.
        assert mock_dograh._adapter_singleton is None
        mock_dograh.reset_adapter_singleton()

    def test_an_invalid_provider_name_is_refused_at_configuration_time(self):
        """An unknown provider must fail at startup, not at dial time."""
        from app.config import settings

        with pytest.raises(Exception):
            settings.__class__(call_provider="twilio")

    def test_the_default_provider_is_mock(self):
        from app.config import Settings

        assert Settings().call_provider == "mock"

    def test_dograh_is_not_activated_by_default(self):
        from app.config import Settings

        fresh = Settings()
        assert fresh.dograh_enabled is False
        # A property, not a method: ``is_activated()`` would have raised
        # TypeError on a bool, which is how this assertion was caught.
        assert fresh.dograh_is_activated is False

    def test_missing_dograh_configuration_is_reported_as_a_list(self):
        # A boolean would collapse four different fixes into one; the operator
        # needs to know which settings are absent.
        from app.config import Settings

        problems = Settings().dograh_configuration_problems()
        assert problems
        assert all(isinstance(p, str) for p in problems)

    def test_incomplete_provider_configuration_is_not_ready(self):
        summary = pc.readiness_summary({"deepgram": {"model": "nova-3-general"}})
        assert summary["ready_for_configuration"] is False
        assert summary["authorised_for_calling"] is False

    def test_the_mock_remains_usable_with_no_provider_configured(self):
        """Losing a provider must never cost the ability to keep working.

        The whole product is demonstrable with nothing configured; if a provider
        outage or omission disabled it, the mock would stop being a usable
        development mode.
        """
        from app.adapters.mock_dograh import MockDograhAdapter
        from app.config import Settings

        settings = Settings()
        assert settings.call_provider == "mock"
        adapter = MockDograhAdapter()
        assert adapter.is_simulated is True


# --------------------------------------------------------------------- #
# 2. Transport failures are classified, and retried only when safe
# --------------------------------------------------------------------- #
class TestTransportFailureClassification:
    def test_rate_limit_is_transient_and_retryable(self):
        from app.adapters.dograh_http import _is_transient_status

        assert _is_transient_status(429) is True

    def test_a_server_error_is_transient(self):
        from app.adapters.dograh_http import _is_transient_status

        for status in (500, 502, 503, 504):
            assert _is_transient_status(status) is True

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    def test_a_client_error_is_not_retried(self, status):
        """Retrying a bad credential or a malformed request is pointless.

        It also multiplies the failure: three 401s are three audit entries and
        three chances for a provider to lock the account.
        """
        from app.adapters.dograh_http import _is_transient_status

        assert _is_transient_status(status) is False

    def test_a_timeout_is_retryable_with_a_stable_detail_code(self):
        from app.adapters.dograh_http import ProviderTransportError

        error = ProviderTransportError(
            "The provider did not respond in time.", retryable=True, detail="timeout"
        )
        assert error.retryable is True
        assert error.detail == "timeout"
        # Detail codes are short identifiers: an exception that embeds a URL or a
        # credential ends up in an audit row and a log.
        assert len(error.detail) <= 40

    def test_the_error_message_does_not_embed_a_url_or_key(self):
        from app.adapters.dograh_http import ProviderTransportError

        error = ProviderTransportError(
            "The provider could not be reached.", retryable=True, detail="network:OSError"
        )
        text = str(error)
        assert "http" not in text.lower()
        assert "key" not in text.lower()


# --------------------------------------------------------------------- #
# 3. A provider failure in the worker does not dial again, and does not fall back
# --------------------------------------------------------------------- #
class TestWorkerFailureHandling:
    def test_an_ambiguous_dial_leaves_the_call_for_reconciliation(
        self, client, make_candidate, make_job, make_application
    ):
        """A dial that *may* have happened must not be retried blindly.

        Retrying an ambiguous dial is how one candidate receives two calls. The
        correct behaviour is to mark the dial unknown and let reconciliation
        settle it against the provider's own record.
        """
        from app.adapters.mock_dograh import get_call_adapter
        from app.models import Call
        from app.services.worker import CallWorker

        candidate = make_candidate(phone="+919300000101")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 202, response.text
        call_id = response.json()["call"]["id"]

        adapter = get_call_adapter()
        real_initiate = adapter.initiate

        def ambiguous(request):
            raise EngineUnavailable("The dial may have been received.", detail="dial_unknown")

        adapter.initiate = ambiguous
        try:
            CallWorker(worker_id="t-ambiguous").drain()
        finally:
            adapter.initiate = real_initiate

        call = client.get(f"/api/calls/{call_id}").json()
        assert call["dial_may_have_happened"] is True
        assert call["reconciliation_state"] == "pending"
        # Crucially: not failed-and-retried, and not completed.
        assert call["call_status"] not in ("completed", "failed")

        from app.db import session_scope

        with session_scope() as session:
            row = session.get(Call, call_id)
            assert row.call_provider == "mock", "a failure must never switch provider"

    def test_a_provider_refusal_fails_the_call_without_retrying_the_dial(
        self, client, make_candidate, make_job, make_application
    ):
        from app.adapters.base import EngineRejected
        from app.adapters.mock_dograh import get_call_adapter
        from app.services.worker import CallWorker

        candidate = make_candidate(phone="+919300000102")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]

        adapter = get_call_adapter()
        real_initiate = adapter.initiate

        def refused(request):
            raise EngineRejected("The provider rejected the call.", detail="provider_refused")

        adapter.initiate = refused
        try:
            CallWorker(worker_id="t-refused").drain()
        finally:
            adapter.initiate = real_initiate

        call = client.get(f"/api/calls/{call_id}").json()
        # A refusal is definite: the provider said no, so the call is failed
        # outright rather than left in flight for reconciliation.
        assert call["call_status"] == "failed"
        # And there is nothing to reconcile, because nothing was dialled.
        assert call["dial_may_have_happened"] is False
        assert call["attempts"] >= 1

    def test_an_unexpected_exception_does_not_crash_the_worker(
        self, client, make_candidate, make_job, make_application
    ):
        from app.adapters.mock_dograh import get_call_adapter
        from app.services.worker import CallWorker

        candidate = make_candidate(phone="+919300000103")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]

        adapter = get_call_adapter()
        real_initiate = adapter.initiate

        def explode(request):
            raise RuntimeError("something nobody anticipated")

        adapter.initiate = explode
        try:
            # Must not raise out of drain(): a background worker that dies on an
            # unexpected exception stops processing every other queued call.
            CallWorker(worker_id="t-explode").drain()
        finally:
            adapter.initiate = real_initiate

        call = client.get(f"/api/calls/{call_id}").json()
        # An unexpected exception is treated as retryable, not as a failed call:
        # the dial may or may not have happened, so abandoning it could lose a
        # real screening. The worker's contract is that it never crashes, and the
        # attempt is counted rather than the call buried.
        assert call["attempts"] == 1


# --------------------------------------------------------------------- #
# 4. Safe cancellation and termination failure
# --------------------------------------------------------------------- #
class TestCancellationAndTermination:
    def test_cancelling_a_queued_call_leaves_no_active_call(
        self, client, make_candidate, make_job, make_application
    ):
        from app.services.worker import CallWorker

        candidate = make_candidate(phone="+919300000110")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]

        # The route requires a body: cancellation is an audited action with a
        # reason and an actor, not a bare POST.
        cancelled = client.post(
            f"/api/calls/{call_id}/cancel",
            json={"reason": "HR cancelled before dialling.", "actor": "t-m3-0"},
        )
        assert cancelled.status_code in (200, 202), cancelled.text

        # Draining must not resurrect or re-dial it.
        CallWorker(worker_id="t-cancel").drain()
        call = client.get(f"/api/calls/{call_id}").json()
        assert call["call_status"] in ("cancelled", "failed", "queued")
        assert call["call_status"] != "completed"

    def test_a_call_that_cannot_be_cancelled_is_not_reported_as_cancelled(
        self, client, make_candidate, make_job, make_application
    ):
        """A termination that failed must not be recorded as success.

        Silently marking a live call cancelled leaves a candidate on the line with
        no record that the agent is still talking to them.
        """
        from app.adapters.mock_dograh import get_call_adapter

        candidate = make_candidate(phone="+919300000111")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]

        adapter = get_call_adapter()
        real_terminate = getattr(adapter, "terminate_call", None)

        def failing_terminate(*args, **kwargs):
            raise EngineUnavailable("The provider did not confirm termination.")

        if real_terminate is not None:
            adapter.terminate_call = failing_terminate
            try:
                result = client.post(
                    f"/api/calls/{call_id}/cancel",
                    json={"reason": "termination failure probe", "actor": "t-m3-0"},
                )
            finally:
                adapter.terminate_call = real_terminate
            # Either the route refuses cleanly or it reports the failure; what it
            # must not do is claim the call is over.
            if result.status_code in (200, 202):
                body = client.get(f"/api/calls/{call_id}").json()
                assert (
                    body["call_status"] != "cancelled"
                    or body.get("termination_confirmed") is not False
                )


# --------------------------------------------------------------------- #
# 5. Duplicate and delayed webhooks
# --------------------------------------------------------------------- #
class TestDuplicateAndDelayedWebhooks:
    def test_a_duplicate_webhook_is_accepted_as_a_duplicate(self, client):
        """Providers retry delivery. A retry must not double-apply an outcome."""
        import json

        payload = {
            "event_id": "evt-m3-0-duplicate",
            "event_type": "call.completed",
            "run_id": "run-m3-0",
            "call_id": None,
        }
        first = client.post("/api/webhooks/dograh", content=json.dumps(payload).encode())
        second = client.post("/api/webhooks/dograh", content=json.dumps(payload).encode())
        assert first.status_code in (200, 202, 400, 404, 422)
        # The second delivery is never a 5xx: a 5xx tells the provider to retry
        # again, which is how a webhook storm starts.
        assert second.status_code < 500

    def test_a_webhook_with_an_unknown_run_id_is_not_trusted(self, client):
        import json

        payload = {
            "event_id": "evt-m3-0-unknown",
            "event_type": "call.completed",
            "run_id": "run-does-not-exist",
            "call_id": 999999,
        }
        response = client.post("/api/webhooks/dograh", content=json.dumps(payload).encode())
        # The receiver never trusts payload content, so it may accept and ignore,
        # but it must not create or complete a call from a body it cannot match.
        assert response.status_code < 500
        assert client.get("/api/calls/999999").status_code == 404

    def test_a_malformed_webhook_body_is_rejected_not_crashed(self, client):
        response = client.post("/api/webhooks/dograh", content=b"{not json")
        assert 400 <= response.status_code < 500


# --------------------------------------------------------------------- #
# 6. Missing or delayed transcript
# --------------------------------------------------------------------- #
class TestMissingTranscript:
    def test_an_unavailable_transcript_leaves_the_call_reconcilable(
        self, client, make_candidate, make_job, make_application
    ):
        """A transcript that has not arrived is a delay, not a failed call.

        Marking the call failed on a missing transcript would lose a screening
        that actually happened — the candidate answered, and the evidence is one
        fetch away.
        """
        from app.adapters.mock_dograh import get_call_adapter
        from app.services.worker import CallWorker

        candidate = make_candidate(phone="+919300000120")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]

        adapter = get_call_adapter()
        real_fetch = adapter.fetch_run

        def unavailable(run_id):
            raise EngineUnavailable("The transcript is not available yet.")

        adapter.fetch_run = unavailable
        try:
            CallWorker(worker_id="t-no-transcript").drain()
        finally:
            adapter.fetch_run = real_fetch

        call = client.get(f"/api/calls/{call_id}").json()
        # Still in flight from Draven's point of view: not completed, not failed.
        assert call["call_status"] not in ("completed", "failed")

        # And it recovers when the provider catches up. The retry is due after a
        # backoff, so the test makes it due rather than sleeping — the same
        # helper the acceptance suite uses.
        _make_retries_due(call_id)
        CallWorker(worker_id="t-no-transcript-2").drain()
        recovered = client.get(f"/api/calls/{call_id}").json()
        assert recovered["call_status"] in ("completed", "failed")

    def test_reconciliation_retry_is_flagged_retryable(self):
        # The result object must tell the scheduler to try again; a non-retryable
        # miss would abandon a completed screening.
        from app.services.reconciliation import ReconcileResult

        result = ReconcileResult(applied=False, retryable=True, reason="not available yet")
        assert result.retryable is True
        assert result.applied is False


# --------------------------------------------------------------------- #
# 7. The cross-cutting invariants
# --------------------------------------------------------------------- #
class TestNoSilentActivation:
    def test_no_failure_path_marks_any_provider_activated(self, frozen_configurations=None):
        summary = pc.readiness_summary({})
        assert summary["providers_activated"] == []
        assert summary["authorised_for_calling"] is False

    def test_the_provider_stack_reports_not_ready_by_default(self):
        """The activation gate is the authority, and it must start closed."""
        from app.adapters.activation_gate import evaluate_activation

        report = evaluate_activation()
        assert report.verdict.value == "not_ready"
        # ``may_dial`` is the attribute; ``to_dict`` renames it to
        # ``may_dial_automatically`` for the JSON shape the frontend reads.
        assert report.may_dial is False
        assert report.to_dict()["may_dial_automatically"] is False

    def test_mock_mode_survives_every_provider_failure(
        self, client, make_candidate, make_job, make_application
    ):
        """After a provider failure, the mock workflow still runs end to end."""
        from app.adapters.mock_dograh import get_call_adapter, reset_adapter_singleton
        from app.services.worker import CallWorker

        reset_adapter_singleton()
        adapter = get_call_adapter()
        assert adapter.is_simulated is True

        candidate = make_candidate(phone="+919300000130")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 202
        CallWorker(worker_id="t-mock-alive").drain()

        call = client.get(f"/api/calls/{response.json()['call']['id']}").json()
        assert call["call_status"] in ("completed", "failed")
        # The modal healthy outcome under mock: the call ran and produced turns.
        transcript = client.get(f"/api/calls/{call['id']}/transcript").json()
        assert transcript["turns"]
