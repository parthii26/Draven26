"""M3.0.2 §3/§5 — durable consent events.

The tests that matter most here are the two crash ones. Everything else is
contract hygiene; those two assert the actual property this milestone was for:
a consent recorded before a crash is still there afterwards, and the stage that
would have followed it never ran.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine, session_scope
from app.domain_enums import (
    ConsentCaptureMethod,
    ConsentEventSource,
    ConsentEventType,
    ProcessingConsentOutcome,
)
from app.models import Call, CallDisclosure, ConsentEvent, ConsentHistoryMutationError
from app.schema import APPEND_ONLY_TRIGGERS
from app.services import consent_events as service


def _call(client, make_candidate, make_job, make_application, phone="+919911000001"):
    candidate = make_candidate(name="Ravi Kumar", phone=phone)
    job = make_job()
    application = make_application(candidate["id"], job["id"])
    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202, response.text
    return response.json()["call"]["id"], candidate["id"]


@pytest.fixture
def call_id(client, make_candidate, make_job, make_application) -> int:
    """A dialled call row, with no reconciliation applied."""
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import get_call_adapter
    from app.services.worker import CallWorker

    cid, _ = _call(client, make_candidate, make_job, make_application)
    adapter = get_call_adapter()
    real_fetch = adapter.fetch_run
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("defer"))
    try:
        CallWorker(worker_id="dial").drain()
    finally:
        adapter.fetch_run = real_fetch
    return cid


# --------------------------------------------------------------------- #
# 1. Persistence and durability
# --------------------------------------------------------------------- #
class TestPersistence:
    def test_a_grant_is_stored_and_readable_after_the_session_closes(self, call_id):
        """Durable means visible to a *different* session, not just the writer's."""
        with session_scope() as db:
            result = service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            assert result.created is True
            event_id = result.event.event_id

        # A brand-new session: nothing cached, nothing in an identity map.
        with session_scope() as fresh:
            stored = fresh.scalars(
                select(ConsentEvent).where(ConsentEvent.event_id == event_id)
            ).one()
            assert stored.call_id == call_id
            assert stored.event_type == "granted"
            assert stored.source == "simulated"
            assert stored.capture_method == "test_double"

    def test_the_event_captures_every_required_field(self, call_id):
        with session_scope() as db:
            call = db.get(Call, call_id)
            service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
                text="Yes, that is fine, please continue.",
                context={"turn_index": 4},
            )
            stored = service.events_for(db, call_id)[-1]
            assert stored.event_id
            assert stored.idempotency_key
            assert stored.call_id == call_id
            assert stored.candidate_id == call.candidate_id
            assert stored.event_type == "granted"
            assert stored.consent_outcome == "granted"
            assert stored.capture_method == "test_double"
            assert stored.source == "simulated"
            assert stored.disclosure_version
            assert stored.script_version
            assert stored.recorded_at is not None
            assert stored.context == {"turn_index": 4}

    def test_the_write_is_committed_before_admit_returns(self, call_id):
        """``admit_next_stage`` must leave nothing pending in the session."""
        with session_scope() as db:
            service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            # A second, separate connection must see the row immediately.
            with engine.connect() as other:
                count = other.execute(
                    text("SELECT COUNT(*) FROM consent_events WHERE call_id = :c"),
                    {"c": call_id},
                ).scalar_one()
            assert count == 1


# --------------------------------------------------------------------- #
# 2. Idempotency and replay
# --------------------------------------------------------------------- #
class TestIdempotency:
    def test_the_same_event_twice_is_a_duplicate_not_a_second_row(self, call_id):
        with session_scope() as db:
            first = service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            second = service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            assert first.created is True
            assert second.outcome is service.PersistOutcome.DUPLICATE
            assert second.event.id == first.event.id
            assert len(service.events_for(db, call_id)) == 1

    def test_an_explicit_event_id_is_honoured_and_deduplicated(self, call_id):
        with session_scope() as db:
            kwargs = dict(
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
                event_id="provider-evt-1",
                idempotency_key="provider-idem-1",
            )
            first = service.record_event(db, **kwargs)
            second = service.record_event(db, **kwargs)
            assert first.created is True
            assert second.outcome is service.PersistOutcome.DUPLICATE

    def test_a_conflicting_replay_is_refused(self, call_id):
        """Same key, different decision — a disagreement, not a retry."""
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
                event_id="evt-1",
                idempotency_key="idem-1",
            )
            with pytest.raises(service.ReplayedConsentEvent):
                service.record_event(
                    db,
                    call_id=call_id,
                    event_type=ConsentEventType.REFUSED,
                    consent_outcome=ProcessingConsentOutcome.DECLINED,
                    event_id="evt-1",
                    idempotency_key="idem-1",
                )

    def test_a_distinct_event_with_a_new_id_is_stored(self, call_id):
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
                event_id="evt-a",
                idempotency_key="idem-a",
            )
            second = service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.WITHDRAWN,
                consent_outcome=ProcessingConsentOutcome.WITHDRAWN,
                event_id="evt-b",
                idempotency_key="idem-b",
            )
            assert second.created is True
            assert len(service.events_for(db, call_id)) == 2


# --------------------------------------------------------------------- #
# 3. Mismatch and validation
# --------------------------------------------------------------------- #
class TestMismatchIsRefused:
    def test_an_event_for_another_candidate_is_refused(
        self, client, make_candidate, make_job, make_application, call_id
    ):
        other = make_candidate(
            name="Someone Else", phone="+919911000099", email="someone.else@e.invalid"
        )
        with session_scope() as db:
            with pytest.raises(service.ConsentEventError, match="belongs to candidate"):
                service.record_event(
                    db,
                    call_id=call_id,
                    candidate_id=other["id"],
                    event_type=ConsentEventType.GRANTED,
                    consent_outcome=ProcessingConsentOutcome.GRANTED,
                )
            assert service.events_for(db, call_id) == []

    def test_an_event_for_a_missing_call_is_refused(self):
        with session_scope() as db:
            with pytest.raises(service.ConsentEventError, match="does not exist"):
                service.record_event(
                    db,
                    call_id=999_999,
                    event_type=ConsentEventType.GRANTED,
                    consent_outcome=ProcessingConsentOutcome.GRANTED,
                )

    def test_an_event_naming_the_wrong_candidate_is_refused(self, call_id):
        """A candidate id that is not the call's candidate is refused.

        The mismatch check fires before the null check, which is the right order: an
        event naming candidate 0 is not "missing a candidate", it is naming the
        wrong one, and the message should say so.
        """
        with session_scope() as db:
            with pytest.raises(service.ConsentEventError, match="belongs to candidate"):
                service.record_event(
                    db,
                    call_id=call_id,
                    event_type=ConsentEventType.GRANTED,
                    consent_outcome=ProcessingConsentOutcome.GRANTED,
                    candidate_id=0,
                    idempotency_key="no-candidate",
                )

    def test_a_contradictory_event_is_refused(self, call_id):
        """A ``GRANTED`` event cannot record a decline."""
        with session_scope() as db:
            with pytest.raises(service.ConsentEventError, match="must record outcome"):
                service.record_event(
                    db,
                    call_id=call_id,
                    event_type=ConsentEventType.GRANTED,
                    consent_outcome=ProcessingConsentOutcome.DECLINED,
                )


# --------------------------------------------------------------------- #
# 4. Append-only
# --------------------------------------------------------------------- #
class TestAppendOnly:
    def test_the_orm_refuses_an_update(self, call_id):
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
        with SessionLocal() as db:
            stored = db.scalars(select(ConsentEvent)).first()
            stored.consent_outcome = ProcessingConsentOutcome.WITHDRAWN.value
            with pytest.raises(ConsentHistoryMutationError):
                db.commit()

    def test_the_orm_refuses_a_delete(self, call_id):
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
        with SessionLocal() as db:
            stored = db.scalars(select(ConsentEvent)).first()
            db.delete(stored)
            with pytest.raises(ConsentHistoryMutationError):
                db.commit()

    def test_the_database_refuses_a_raw_update(self, call_id):
        """The guarantee must survive a caller that bypasses the ORM entirely."""
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
        with engine.connect() as connection:
            with pytest.raises(Exception) as excinfo:
                connection.execute(text("UPDATE consent_events SET consent_outcome = 'withdrawn'"))
            assert "append-only" in str(excinfo.value)

    def test_the_database_refuses_a_raw_delete(self, call_id):
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
        with engine.connect() as connection:
            with pytest.raises(Exception) as excinfo:
                connection.execute(text("DELETE FROM consent_events"))
            assert "append-only" in str(excinfo.value)

    def test_the_triggers_exist_after_migration(self):
        with engine.connect() as connection:
            names = {
                row[0]
                for row in connection.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                )
            }
        for name, _ in APPEND_ONLY_TRIGGERS:
            assert name in names

    def test_only_schema_purges_events(self):
        """Nothing in ``app.services`` may bypass the guard.

        The one sanctioned purge exists for the down-migration and the test
        fixture. An application module calling it would be able to erase consent
        history through a function whose name looks administrative.
        """
        from pathlib import Path

        app_dir = Path(__file__).resolve().parents[1] / "app"
        offenders = [
            str(p.relative_to(app_dir))
            for p in app_dir.rglob("*.py")
            if p.name != "schema.py" and "purge_consent_events" in p.read_text()
        ]
        assert offenders == [], offenders


# --------------------------------------------------------------------- #
# 5. Crash recovery — the property this milestone exists for
# --------------------------------------------------------------------- #
class TestCrashRecovery:
    def test_consent_survives_a_crash_immediately_after_persistence(self, call_id):
        """Simulate the process dying between consent and screening.

        The writer session is closed without further work — no reconciliation, no
        disclosure record — then a new session reads whether the consent exists.
        Before M3.0.2 it would not have, because the only record was written at
        reconciliation.
        """
        # Stage: consent captured. This is the last thing the process did.
        with session_scope() as db:
            service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
                text="Yes, that is fine, please continue.",
            )
        # ... process dies here. Nothing else runs.

        with session_scope() as after_restart:
            summary = service.summary_for(after_restart, call_id)
            assert summary["missing"] is False
            assert summary["granted"] is True
            assert summary["event_count"] == 1
            assert summary["may_begin_screening"] is True
            # No disclosure record was written, because reconciliation never ran.
            assert (
                after_restart.scalars(
                    select(CallDisclosure).where(CallDisclosure.call_id == call_id)
                ).first()
                is None
            )

    def test_the_call_is_still_recoverable_and_screening_never_started(self, call_id):
        """The crash leaves the call where recovery can find it.

        The event proves the consent; the absence of a screening event proves the
        stage that would have followed it did not run. Both are checked, because a
        recovery that assumed screening had started would skip the gate.
        """
        from app.services.worker import recover_after_restart

        with session_scope() as db:
            service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )

        # The crash took the worker with it, so any job it held is gone. Without
        # this the call still has an outstanding retry and recovery correctly
        # leaves it alone — a different situation from a stranded call.
        from app.models import CallJob

        with session_scope() as db:
            for job in db.scalars(select(CallJob).where(CallJob.call_id == call_id)).all():
                if job.state in {"pending", "claimed", "running", "failed"}:
                    job.state = "cancelled"
            db.flush()

        with session_scope() as db:
            reclaimed = recover_after_restart(db)
            assert call_id in reclaimed["call_ids"]

            types = [e.event_type for e in service.events_for(db, call_id)]
            assert types == ["granted"]
            assert "screening_started" not in types

    def test_a_crash_before_consent_leaves_no_grant(self, call_id):
        """The mirror image: a crash before the consent is *not* a grant.

        An absent event must read as absent consent, never as implied permission.
        """
        with session_scope() as db:
            summary = service.summary_for(db, call_id)
            assert summary["missing"] is True
            assert summary["granted"] is False
            assert summary["may_begin_screening"] is False
            assert summary["may_authorise_real_calling"] is False

    def test_replaying_the_consent_after_restart_does_not_duplicate(self, call_id):
        """A recovered process re-recording the consent must be safe."""
        with session_scope() as db:
            service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
        with session_scope() as db:
            replay = service.admit_next_stage(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            assert replay.outcome is service.PersistOutcome.DUPLICATE
            assert len(service.events_for(db, call_id)) == 1


# --------------------------------------------------------------------- #
# 6. A grant never authorises a real call
# --------------------------------------------------------------------- #
class TestSimulatedGrantsAuthoriseNothing:
    def test_a_simulated_grant_cannot_authorise_real_calling(self, call_id):
        with session_scope() as db:
            event = service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            ).event
            assert event.may_authorise_real_calling is False
            assert service.summary_for(db, call_id)["may_authorise_real_calling"] is False

    def test_even_an_engine_reported_grant_authorises_nothing(self, call_id):
        """A transcript is the engine's account, not a verified consent event."""
        with session_scope() as db:
            event = service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
                source=ConsentEventSource.ENGINE_REPORTED,
                capture_method=ConsentCaptureMethod.SPOKEN,
            ).event
            assert event.may_authorise_real_calling is False

    def test_only_an_externally_verified_source_could_authorise(self):
        assert ConsentEventSource.EXTERNALLY_VERIFIED.may_authorise_real_calling is True
        for source in (
            ConsentEventSource.SIMULATED,
            ConsentEventSource.TEST_HARNESS,
            ConsentEventSource.ENGINE_REPORTED,
        ):
            assert source.may_authorise_real_calling is False

    def test_only_the_dtmf_gate_may_write_an_externally_verified_event(self):
        """Exactly one module may produce the value that authorises real calling.

        M3.0.2 asserted *nobody* could, because no gate existed. M3.1 builds the real
        DTMF gate, so the value now has a legitimate producer — and the invariant
        moves rather than disappearing: it must come from that one module and nowhere
        else. A second producer anywhere in the package would mean a pathway to
        "verified consent" that is not the verified gate.
        """
        from pathlib import Path

        app_dir = Path(__file__).resolve().parents[1] / "app"
        allowed = {"domain_enums.py", "consent_gate_vobiz.py"}
        offenders = [
            str(p.relative_to(app_dir))
            for p in app_dir.rglob("*.py")
            if "ConsentEventSource.EXTERNALLY_VERIFIED" in p.read_text()
            and p.name not in allowed
        ]
        assert offenders == [], offenders

    def test_the_gate_only_writes_it_after_a_real_dtmf_decision(self):
        """The producer must be the gate, and the gate must be provider-gated.

        Two conditions, both required, so the single producer cannot be repurposed as
        a way to mint verified consent for a simulated call.
        """
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[1] / "app/services/consent_gate_vobiz.py"
        ).read_text()
        # It refuses any call whose provider is not 'vobiz'.
        assert '"vobiz"' in source and "call.call_provider" in source
        # And the capture method is DTMF, never a simulated or spoken grant.
        assert "ConsentCaptureMethod.DTMF" in source
        assert "ConsentCaptureMethod.TEST_DOUBLE" not in source

    def test_the_defaults_are_the_safe_ones(self, call_id):
        """A caller who specifies nothing gets a simulated event, not a real one."""
        with session_scope() as db:
            event = service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            ).event
            assert event.source == ConsentEventSource.SIMULATED.value
            assert event.capture_method == ConsentCaptureMethod.TEST_DOUBLE.value


# --------------------------------------------------------------------- #
# 7. Missing or contradictory evidence fails closed
# --------------------------------------------------------------------- #
class TestFailsClosed:
    def test_a_call_with_no_events_may_not_begin_screening(self, call_id):
        with session_scope() as db:
            assert service.summary_for(db, call_id)["may_begin_screening"] is False

    def test_a_grant_followed_by_a_withdrawal_may_not_screen(self, call_id):
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.WITHDRAWN,
                consent_outcome=ProcessingConsentOutcome.WITHDRAWN,
            )
            summary = service.summary_for(db, call_id)
            assert summary["granted"] is True  # a grant did happen
            assert summary["may_begin_screening"] is False  # but it was revoked
            assert summary["terminal_decision"] == "withdrawn"

    @pytest.mark.parametrize(
        "event_type,outcome",
        [
            (ConsentEventType.REFUSED, ProcessingConsentOutcome.DECLINED),
            (ConsentEventType.TIMED_OUT, ProcessingConsentOutcome.TIMED_OUT),
            (ConsentEventType.WRONG_PERSON, ProcessingConsentOutcome.WRONG_PERSON),
        ],
    )
    def test_a_terminal_non_grant_blocks_screening(self, call_id, event_type, outcome):
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=event_type,
                consent_outcome=outcome,
            )
            summary = service.summary_for(db, call_id)
            assert summary["granted"] is False
            assert summary["may_begin_screening"] is False
            assert summary["terminal_decision"] == event_type.value

    def test_the_event_log_and_the_transcript_must_agree(self, call_id):
        """The transcript check is an *additional* integrity check on the events.

        A disagreement is reported, not resolved: preferring one silently would
        make the other decoration.
        """
        with session_scope() as db:
            service.record_event(
                db,
                call_id=call_id,
                event_type=ConsentEventType.GRANTED,
                consent_outcome=ProcessingConsentOutcome.GRANTED,
            )
            events = service.events_for(db, call_id)
            assert service.check_agreement(events, "granted") == []
            disagreements = service.check_agreement(events, "declined")
            assert disagreements
            assert "granted" in disagreements[0]

    def test_a_call_with_no_events_disagrees_with_any_outcome(self):
        assert service.check_agreement([], "granted")
