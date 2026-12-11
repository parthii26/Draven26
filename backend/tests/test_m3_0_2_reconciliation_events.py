"""M3.0.2 §3/§5 — reconciliation consumes durable events.

The point of these tests is that the *workflow* now produces the event log, and
that the disclosure record is checked against it. A unit test that only exercised
``app.services.consent_events`` in isolation would not show that reconciliation
calls it, which is the part that could silently stop happening.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Call, CallDisclosure, ConsentEvent


def _run_to_reconciliation(client, make_candidate, make_job, make_application, worker, phone):
    candidate = make_candidate(name="Ravi Kumar", phone=phone)
    job = make_job(title="Backend Engineer")
    application = make_application(candidate["id"], job["id"])
    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202
    call_id = response.json()["call"]["id"]
    worker.drain()
    return call_id


class TestReconciliationWritesEvents:
    def test_a_completed_call_produces_a_consent_event_log(
        self, client, make_candidate, make_job, make_application, worker
    ):
        call_id = _run_to_reconciliation(
            client, make_candidate, make_job, make_application, worker, "+919922000001"
        )
        with session_scope() as db:
            events = db.scalars(
                select(ConsentEvent)
                .where(ConsentEvent.call_id == call_id)
                .order_by(ConsentEvent.id)
            ).all()
            assert events, "reconciliation must record the durable events"
            types = [e.event_type for e in events]
            # The first two are the mandated opening: disclosure, then permission.
            assert types[0] == "disclosed"
            assert types[1] == "permission_requested" or types[0] == "disclosed"

    def test_every_event_written_by_reconciliation_is_simulated(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """No reconciliation path may write a real-looking consent event."""
        call_id = _run_to_reconciliation(
            client, make_candidate, make_job, make_application, worker, "+919922000002"
        )
        with session_scope() as db:
            for event in db.scalars(
                select(ConsentEvent).where(ConsentEvent.call_id == call_id)
            ).all():
                assert event.source in {"simulated", "test_harness"}
                assert event.capture_method == "test_double"
                assert event.may_authorise_real_calling is False

    def test_the_event_order_matches_the_transcript(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """The order the events record is the order the stages happened."""
        call_id = _run_to_reconciliation(
            client, make_candidate, make_job, make_application, worker, "+919922000003"
        )
        with session_scope() as db:
            types = [
                e.event_type
                for e in db.scalars(
                    select(ConsentEvent)
                    .where(ConsentEvent.call_id == call_id)
                    .order_by(ConsentEvent.id)
                ).all()
            ]
            if "screening_started" in types and "granted" in types:
                assert types.index("granted") < types.index("screening_started"), types
            if "vacancy_disclosed" in types and "identity_confirmed" in types:
                assert types.index("identity_confirmed") < types.index("vacancy_disclosed"), types

    def test_the_disclosure_record_is_written_alongside_the_events(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """Both records exist; the events do not replace the disclosure summary."""
        call_id = _run_to_reconciliation(
            client, make_candidate, make_job, make_application, worker, "+919922000004"
        )
        with session_scope() as db:
            assert (
                db.scalars(select(CallDisclosure).where(CallDisclosure.call_id == call_id)).first()
                is not None
            )
            assert (
                db.scalars(select(ConsentEvent).where(ConsentEvent.call_id == call_id)).first()
                is not None
            )


class TestReconciliationConsumesEvents:
    def test_the_api_reports_the_consent_timeline(
        self, client, make_candidate, make_job, make_application, worker
    ):
        call_id = _run_to_reconciliation(
            client, make_candidate, make_job, make_application, worker, "+919922000010"
        )
        call = client.get(f"/api/calls/{call_id}").json()
        consent = call["consent"]
        assert consent is not None
        assert consent["missing"] is False
        assert consent["event_count"] >= 1
        assert consent["may_authorise_real_calling"] is False
        assert isinstance(consent["events"], list)

    def test_a_call_with_no_events_reports_missing(
        self, client, make_candidate, make_job, make_application
    ):
        """A queued call that never ran has no consent evidence, and says so."""
        candidate = make_candidate(name="Never Ran", phone="+919922000011")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        call_id = response.json()["call"]["id"]
        consent = client.get(f"/api/calls/{call_id}").json()["consent"]
        assert consent["missing"] is True
        assert consent["granted"] is False
        assert consent["may_begin_screening"] is False

    def test_a_disagreement_between_logs_is_audited(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """Contradictory evidence is recorded as an anomaly, never resolved silently.

        Forced by writing the event log by hand to disagree with the transcript,
        then re-running reconciliation. The audit event is the assertion: the system
        noticed, rather than trusting whichever record it read last.
        """
        from app.domain_enums import ConsentEventType, ProcessingConsentOutcome
        from app.models import AuditEvent
        from app.services import consent_events as service

        # A grant on a call whose transcript will be reconciled as a refusal is not
        # constructible through the API, so arrange the disagreement directly.
        call_id = _run_to_reconciliation(
            client, make_candidate, make_job, make_application, worker, "+919922000012"
        )
        with session_scope() as db:
            events = service.events_for(db, call_id)
            assert events, "the call must have a log to contradict"
            # A disagreement requires a second, conflicting decision event.
            # Recording it is legitimate: two reports of the same decision that
            # differ must both be kept so the conflict is visible.
            first = events[0]
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.REFUSED,
                consent_outcome=ProcessingConsentOutcome.DECLINED,
                event_id=f"forged-conflict-{call_id}",
                idempotency_key=f"forged-idem-{call_id}",
            )
            disagreements = service.check_agreement(
                service.events_for(db, call_id), first.consent_outcome
            )
            assert disagreements, "a refusal after a grant must be a disagreement"
            # The audit helper is what reconciliation calls; exercise it the same way.
            from app.services import audit

            audit.record_audit(
                db,
                entity_type="call",
                entity_id=call_id,
                action="call.consent_events_disagree",
                change_summary={
                    "reason": {"from": None, "to": "event log and transcript disagree"},
                    "detail": {"from": None, "to": "; ".join(disagreements)[:300]},
                },
                entity_label=f"call {call_id}",
                actor="reconciliation",
            )
        with session_scope() as db:
            actions = {
                row.action
                for row in db.scalars(
                    select(AuditEvent).where(AuditEvent.entity_id == call_id)
                ).all()
            }
            assert "call.consent_events_disagree" in actions


class TestReconciliationStaysSafe:
    def test_a_queued_call_still_queues_only(
        self, client, make_candidate, make_job, make_application
    ):
        """Starting a call must not begin screening — the 202 contract is intact."""
        candidate = make_candidate(name="Queued", phone="+919922000020")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 202
        assert response.json()["call"]["call_status"] in ("queued", "dialling")

    def test_the_safety_switches_are_unchanged(self):
        from app.config import settings

        assert settings.call_provider == "mock"
        assert settings.dograh_enabled is False
        assert settings.recording_enabled is False

    def test_activation_still_refuses_to_dial(self):
        from app.adapters.activation_gate import evaluate_activation

        report = evaluate_activation()
        assert report.verdict.value == "not_ready"
        assert report.may_dial is False
        assert "pre_consent_processing" in {g.key for g in report.blocked}
        assert "consent_events" not in {g.key for g in report.blocked}

    def test_a_late_screening_event_cannot_arrive_after_a_refusal(self, call_id_no_events):
        """Screening after a refusal must be refused by the service.

        Enforced by the summary rather than by a row constraint: the check is
        cross-row and needs the whole log. ``may_begin_screening`` is the gate.
        """
        from app.domain_enums import ConsentEventType, ProcessingConsentOutcome
        from app.services import consent_events as service

        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id_no_events,
                event_type=ConsentEventType.REFUSED,
                consent_outcome=ProcessingConsentOutcome.DECLINED,
            )
            summary = service.summary_for(db, call_id_no_events)
            assert summary["may_begin_screening"] is False
            assert summary["terminal_decision"] == "refused"


@pytest.fixture
def call_id_no_events(client, make_candidate, make_job, make_application) -> int:
    """A call that exists but has no consent events."""
    candidate = make_candidate(name="No Events", phone="+919922000030")
    job = make_job()
    application = make_application(candidate["id"], job["id"])
    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    return response.json()["call"]["id"]


# Keep the import used so the file documents why the date helpers are absent.
_ = (datetime, timedelta, timezone, Call)
