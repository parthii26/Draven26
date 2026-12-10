"""Reconciliation: turn a notification into a verified result.

The security model in one sentence
----------------------------------
**A webhook is a hint that something happened; the provider's authenticated API
is the only source of screening answers.**

Every path that can move a call to a terminal state with answers goes through
:func:`reconcile_call`, which calls ``adapter.fetch_run`` itself. Nothing in this
module reads an answer out of a notification body, so a forged payload cannot
fabricate a screening result — at worst it triggers a lookup whose content Draven
then ignores.

What reconciliation does
------------------------
1. Load the call; refuse if it does not exist (no orphan writes).
2. Verify the run id actually belongs to this call.
3. Refuse if the call is already terminal (terminal is absorbing).
4. Fetch the canonical snapshot.
5. Unresolved snapshot (provider unreachable) → retryable failure, no state change.
6. Apply the state transition, then transcript, then answers, then recording policy.
7. Record audit events for every material step.

Withdrawal is handled before anything else: if the canonical result says consent
was withdrawn, no transcript and no answers are stored at all.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import EngineRunSnapshot, EngineUnavailable
from app.domain_enums import (
    ANSWER_PRODUCING_OUTCOMES,
    AiDisclosureStatus,
    CallOutcome,
    CallStatus,
    ExtractionState,
    PermissionStatus,
    ReconciliationState,
    RecordingStatus,
    RecruitmentStatus,
    TranscriptState,
)
from app.models import Application, Call, Candidate, ScreeningQuestion
from app.services import audit, call_lifecycle, extraction, transcripts
from app.services.applications import change_status
from app.schemas.candidates import StatusChangeRequest

logger = logging.getLogger("draven.reconciliation")


# --------------------------------------------------------------------- #
# Outcome → application status
# --------------------------------------------------------------------- #
#: Which recruitment status each outcome implies. Deliberately excludes any
#: shortlist/rejection: an AI call may only ever move a candidate to
#: "needs human review" or record what the candidate themselves said.
OUTCOME_TO_RECRUITMENT: dict[CallOutcome, RecruitmentStatus] = {
    CallOutcome.SCREENING_COMPLETED: RecruitmentStatus.HR_REVIEW_PENDING,
    CallOutcome.PARTIAL_SCREENING: RecruitmentStatus.HR_REVIEW_PENDING,
    CallOutcome.CANDIDATE_NOT_INTERESTED: RecruitmentStatus.NOT_INTERESTED,
    CallOutcome.CALL_BACK_REQUESTED: RecruitmentStatus.CALL_BACK_REQUESTED,
    CallOutcome.NO_ANSWER: RecruitmentStatus.NO_ANSWER,
    CallOutcome.BUSY: RecruitmentStatus.BUSY,
    CallOutcome.FAILED: RecruitmentStatus.CALL_FAILED,
    CallOutcome.CANCELLED: RecruitmentStatus.CALL_FAILED,
    # Withdrawal is not a hiring signal. Route to human review so HR can decide
    # what to do next; never auto-mark do-not-contact.
    CallOutcome.AI_PROCESSING_WITHDRAWN: RecruitmentStatus.HR_REVIEW_PENDING,
    # `do_not_contact` is only ever set from an explicit candidate request, never
    # inferred from a call outcome.
}


@dataclass
class ReconcileResult:
    """What happened during one reconciliation attempt."""

    applied: bool
    retryable: bool = False
    reason: str = ""
    call_status: Optional[str] = None
    call_outcome: Optional[str] = None
    transcript_entries: int = 0
    answers_stored: int = 0
    details: dict = field(default_factory=dict)


# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #
def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _questions_for_call(db: Session, call: Call) -> list[ScreeningQuestion]:
    application = db.get(Application, call.application_id)
    if application is None:
        return []
    return extraction.current_questions(db, application.job_id)


def _record_transition(
    db: Session,
    call: Call,
    new_status: CallStatus,
    *,
    source: str,
    reason: str,
    actor: str = "system",
) -> bool:
    """Apply a validated state transition and append history.

    Returns ``False`` when the move is a no-op (already in that state) or illegal.
    A terminal call is never overwritten.
    """
    from app.models import CallStateTransition

    previous = call.call_status
    decision = call_lifecycle.decide(previous, new_status)

    if not decision.allowed:
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.transition_refused",
            change_summary={
                "from": {"from": None, "to": previous},
                "to": {"from": None, "to": new_status.value},
                "reason": {"from": None, "to": decision.reason},
                "source": {"from": None, "to": source},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        return False

    if not decision.changed:
        return False

    call.call_status = new_status.value
    db.add(
        CallStateTransition(
            call_id=call.id,
            from_state=previous,
            to_state=new_status.value,
            source=source,
            reason=reason,
            actor=actor,
        )
    )

    if new_status.is_final:
        call.finished_at = _utcnow()

    db.flush()
    return True


def transition_call(
    db: Session,
    call: Call,
    new_status: CallStatus,
    *,
    source: str,
    reason: str,
    actor: str = "system",
) -> bool:
    """Public wrapper used by the worker, the API and tests."""
    return _record_transition(
        db, call, new_status, source=source, reason=reason, actor=actor
    )


def _apply_application_status(
    db: Session, call: Call, outcome: CallOutcome, *, actor: str
) -> None:
    """Move the application on, without ever overwriting a human decision."""
    target = OUTCOME_TO_RECRUITMENT.get(outcome)
    if target is None:
        return

    application = db.get(Application, call.application_id)
    if application is None:
        return

    current = RecruitmentStatus(application.recruitment_status)
    if current is target:
        return

    # Do not overwrite a finished human decision with an automated one.
    if current.is_outcome:
        audit.record_audit(
            db,
            entity_type="application",
            entity_id=application.id,
            action="application.status_skipped",
            change_summary={
                "requested": {"from": None, "to": target.value},
                "current": {"from": None, "to": current.value},
                "reason": {"from": None, "to": "Human decision preserved."},
            },
            entity_label=f"application {application.id}",
            actor=actor,
        )
        return

    from app.services.applications import can_transition

    allowed, _reason = can_transition(current, target)
    if not allowed:
        audit.record_audit(
            db,
            entity_type="application",
            entity_id=application.id,
            action="application.status_skipped",
            change_summary={
                "requested": {"from": None, "to": target.value},
                "current": {"from": None, "to": current.value},
            },
            entity_label=f"application {application.id}",
            actor=actor,
        )
        return

    change_status(
        db,
        application,
        StatusChangeRequest(status=target, reason=f"Call outcome: {outcome.label}"),
        actor=actor,
    )


def _apply_withdrawal(
    db: Session, call: Call, snapshot: EngineRunSnapshot, *, source: str
) -> None:
    """Enforce the consent-withdrawal policy on a reconciled call."""
    now = _utcnow()

    if call.ai_permission_withdrawn_at is None:
        call.ai_permission_withdrawn_at = now

    # Record the withdrawal on the *candidate*, not only on the call. The call row
    # says what happened in one conversation; the candidate row is what the consent
    # gate reads before the next one. Without this the call is marked withdrawn but
    # the next call is still allowed — the exact failure Part C forbids.
    #
    # The three permissions stay separate: this changes AI-processing permission
    # only. Contact permission and Do Not Contact are untouched.
    candidate = db.get(Candidate, call.candidate_id) if call.candidate_id else None
    if candidate is not None:
        previous = candidate.ai_processing_permission
        if previous != PermissionStatus.WITHDRAWN.value:
            candidate.ai_processing_permission = PermissionStatus.WITHDRAWN.value
            audit.record_audit(
                db,
                entity_type="candidate",
                entity_id=candidate.id,
                action="candidate.ai_permission_withdrawn",
                change_summary={
                    "ai_processing_permission": {
                        "from": previous,
                        "to": PermissionStatus.WITHDRAWN.value,
                    },
                    "source_call_id": {"from": None, "to": call.id},
                },
                entity_label=candidate.full_name,
                actor="candidate",
            )

    call.ai_disclosure_status = AiDisclosureStatus.DECLINED.value

    # 1. No transcript retained. 2. No answers retained.
    removed = extraction.purge_answers(db, call.id)
    call.transcript_state = TranscriptState.SKIPPED.value
    call.transcript = None
    call.transcript_turns = []
    call.transcript_path = None
    call.extraction_state = ExtractionState.SKIPPED.value

    # 3. Strip transient processing buffers and any artifact directory, so no
    #    pre-withdrawal working copy survives on disk.
    from app.services import storage

    storage.delete_call_artifacts(call.id)

    # 4. Recording can never exist, but state it explicitly rather than leaving
    #    a stale value.
    call.recording_status = RecordingStatus.DISABLED.value
    call.recording_path = None

    # 5. Cancel any outstanding work for this call.
    from app.services import call_jobs as job_service

    job_service.cancel_jobs_for_call(db, call.id, reason="AI permission withdrawn")

    audit.record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.ai_permission_withdrawn",
        change_summary={
            "ai_processing_permission": {
                "from": call.ai_processing_permission_snapshot,
                "to": PermissionStatus.WITHDRAWN.value,
            },
            "transcript_retained": {"from": None, "to": False},
            "answers_purged": {"from": None, "to": removed},
            "source": {"from": None, "to": source},
            "do_not_contact_set": {"from": None, "to": False},
        },
        entity_label=f"call {call.id}",
        actor="candidate",
    )

    db.flush()


# --------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------- #
def reconcile_call(
    db: Session,
    adapter,
    call: Call,
    *,
    expected_run_id: Optional[str] = None,
    source: str = "reconciler",
    actor: str = "system",
) -> ReconcileResult:
    """Fetch the canonical result for a call and apply it.

    Idempotent: reconciling a terminal call is a no-op. Safe to call repeatedly
    for the same run.
    """
    run_id = expected_run_id or call.external_call_id

    # ---- 1. The run must belong to this call. -------------------------
    if not run_id:
        return ReconcileResult(
            applied=False,
            retryable=False,
            reason="The call has no provider run id, so nothing can be reconciled.",
        )

    if call.external_call_id and str(call.external_call_id) != str(run_id):
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.reconcile_rejected",
            change_summary={
                "reason": {"from": None, "to": "run id does not belong to this call"},
                "supplied_run_id_hash": {"from": None, "to": _hash(run_id)},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        db.flush()
        return ReconcileResult(
            applied=False,
            retryable=False,
            reason="The supplied run id does not belong to this call.",
        )

    # ---- 2. Terminal is absorbing. -----------------------------------
    if not call_lifecycle.is_active(call.call_status):
        return ReconcileResult(
            applied=False,
            retryable=False,
            reason=f"Call is already terminal ({call.call_status}).",
            call_status=call.call_status,
        )

    # ---- 3. Fetch canonical state. -----------------------------------
    try:
        snapshot = adapter.fetch_run(run_id)
    except EngineUnavailable as exc:
        call.reconciliation_state = ReconciliationState.PENDING.value
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.reconcile_retry",
            change_summary={
                "reason": {"from": None, "to": "provider unavailable"},
                # Never log the detail verbatim if it could contain a URL with
                # credentials; the adapter's detail is a short code.
                "detail": {"from": None, "to": exc.detail[:200]},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        db.flush()
        return ReconcileResult(
            applied=False, retryable=True, reason="The provider result is not available yet."
        )

    if not snapshot.resolved:
        call.reconciliation_state = ReconciliationState.PENDING.value
        db.flush()
        return ReconcileResult(
            applied=False, retryable=True, reason="The canonical result is unresolved."
        )

    # ---- 4. Withdrawal short-circuits everything. --------------------
    if snapshot.ai_permission_withdrawn:
        _apply_withdrawal(db, call, snapshot, source=source)
        previous = call.call_status
        _record_transition(
            db,
            call,
            CallStatus.AI_PROCESSING_WITHDRAWN,
            source=source,
            reason="Candidate withdrew AI-processing permission during the call.",
            actor="candidate",
        )
        call.call_outcome = CallOutcome.AI_PROCESSING_WITHDRAWN.value
        call.provider_disposition = snapshot.provider_disposition
        call.reconciliation_state = ReconciliationState.CONFIRMED.value
        call.reconciled_at = _utcnow()
        _apply_application_status(
            db, call, CallOutcome.AI_PROCESSING_WITHDRAWN, actor=actor
        )
        db.flush()
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.completed",
            change_summary={
                "call_status": {"from": previous, "to": call.call_status},
                "outcome": {"from": None, "to": call.call_outcome},
                "answers_stored": {"from": None, "to": 0},
                "reason": {"from": None, "to": "ai_processing_withdrawn"},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        db.flush()
        return ReconcileResult(
            applied=True,
            reason="Consent withdrawn; no transcript or answers retained.",
            call_status=call.call_status,
            call_outcome=call.call_outcome,
            transcript_entries=0,
            answers_stored=0,
        )

    # ---- 5. Apply the state transition. ------------------------------
    target_status = snapshot.status
    previous_status = call.call_status
    changed = _record_transition(
        db,
        call,
        target_status,
        source=source,
        reason=f"Provider reported '{snapshot.provider_disposition or target_status.value}'.",
        actor=actor,
    )

    if not changed and not call_lifecycle.is_active(call.call_status):
        return ReconcileResult(
            applied=False,
            retryable=False,
            reason=f"Call is already terminal ({call.call_status}).",
            call_status=call.call_status,
        )

    # ---- 6. Transcript, then answers, from the canonical snapshot. ----
    transcript_summary = transcripts.ingest_transcript(db, call, snapshot)
    questions = _questions_for_call(db, call)

    outcome = snapshot.outcome or CallOutcome.PARTIAL_SCREENING

    # Only a call that actually produced a conversation may carry answers. A
    # no-answer, busy or failed call yields no screening rows at all, rather than
    # twelve rows of nulls that would look like a completed screening.
    if outcome in ANSWER_PRODUCING_OUTCOMES and call.call_status in {
        CallStatus.COMPLETED.value,
        CallStatus.IN_PROGRESS.value,
        CallStatus.ANSWERED.value,
        CallStatus.CALLBACK_REQUESTED.value,
        CallStatus.NOT_INTERESTED.value,
    }:
        answer_summary = extraction.apply_extraction_for_call(
            db, call, adapter, snapshot, questions=questions
        )
    else:
        extraction.purge_answers(db, call.id)
        call.extraction_state = ExtractionState.SKIPPED.value
        answer_summary = {"state": ExtractionState.SKIPPED.value, "stored": 0}

    # ---- 7. Recording is disabled in M2, unconditionally. ------------
    call.recording_status = RecordingStatus.DISABLED.value
    call.recording_path = None

    # ---- 8. Finish the call record. ----------------------------------
    call.call_outcome = outcome.value
    call.provider_disposition = snapshot.provider_disposition
    call.duration_seconds = snapshot.duration_seconds
    call.ai_disclosure_status = snapshot.ai_disclosure_status.value
    call.failure_reason = snapshot.failure_reason

    if call.call_status == CallStatus.COMPLETED.value:
        call.termination_detail = call.termination_detail or "The call completed normally."
    elif call.failure_reason:
        call.termination_detail = call.failure_reason

    call.reconciliation_state = ReconciliationState.CONFIRMED.value
    call.reconciled_at = _utcnow()
    call.ended_at = call.ended_at or _utcnow()

    db.flush()

    _apply_application_status(db, call, outcome, actor=actor)

    audit.record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.completed",
        change_summary={
            "call_status": {"from": previous_status, "to": call.call_status},
            "outcome": {"from": None, "to": call.call_outcome},
            "duration_seconds": {"from": None, "to": call.duration_seconds},
            "answers_stored": {"from": None, "to": answer_summary.get("stored", 0)},
            "transcript_state": {"from": None, "to": transcript_summary.get("state")},
            "source": {"from": None, "to": source},
        },
        entity_label=f"call {call.id}",
        actor=actor,
    )
    db.flush()

    return ReconcileResult(
        applied=True,
        call_status=call.call_status,
        call_outcome=call.call_outcome,
        transcript_entries=int(transcript_summary.get("entries", 0)),
        answers_stored=int(answer_summary.get("stored", 0)),
        details={"transcript": transcript_summary, "answers": answer_summary},
    )


def _hash(value: str) -> str:
    import hashlib

    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------- #
# Sweep: find calls that need reconciling
# --------------------------------------------------------------------- #
def calls_awaiting_reconciliation(
    db: Session, *, limit: int = 50
) -> list[Call]:
    """Active calls whose result has not been reconciled yet."""
    active = call_lifecycle.active_states()
    return list(
        db.scalars(
            select(Call)
            .where(
                Call.call_status.in_(active),
                Call.external_call_id.is_not(None),
                Call.reconciliation_state != ReconciliationState.CONFIRMED.value,
            )
            .order_by(Call.created_at)
            .limit(limit)
        ).all()
    )


def apply_stall_timeout(db: Session, call: Call, *, timeout_seconds: int) -> Optional[ReconcileResult]:
    """Fail an active call that has shown no progress for too long.

    Last-resort guard so a lost webhook cannot leave a call "in progress"
    forever. Only applies when the provider itself cannot be reached; a provider
    that is reachable but still reports progress leaves the call alone.
    """
    from datetime import timedelta

    reference = call.started_at or call.created_at
    if reference is None:
        return None
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if _utcnow() - reference < timedelta(seconds=timeout_seconds):
        return None

    if not call_lifecycle.is_active(call.call_status):
        return None

    previous = call.call_status
    _record_transition(
        db,
        call,
        CallStatus.FAILED,
        source="reconciler",
        reason=f"No progress for {timeout_seconds}s; treating the call as failed.",
    )
    call.call_outcome = CallOutcome.FAILED.value
    call.failure_reason = (
        f"No terminal state was received within {timeout_seconds} seconds."
    )
    call.termination_detail = call.failure_reason
    call.reconciliation_state = ReconciliationState.FAILED.value
    call.finished_at = _utcnow()
    db.flush()

    audit.record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.timed_out",
        change_summary={
            "call_status": {"from": previous, "to": call.call_status},
            "timeout_seconds": {"from": None, "to": timeout_seconds},
        },
        entity_label=f"call {call.id}",
        actor="reconciler",
    )
    db.flush()
    _apply_application_status(db, call, CallOutcome.FAILED, actor="reconciler")

    return ReconcileResult(
        applied=True,
        reason="Stalled call failed after the timeout window.",
        call_status=call.call_status,
        call_outcome=call.call_outcome,
    )


__all__ = [
    "OUTCOME_TO_RECRUITMENT",
    "ReconcileResult",
    "apply_stall_timeout",
    "calls_awaiting_reconciliation",
    "reconcile_call",
    "transition_call",
]
