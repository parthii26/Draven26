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

import json
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import EngineRunSnapshot, EngineUnavailable
from app.adapters.dograh_boundary import redact_payload
from app.adapters.transcript_fetch import DEFAULT_TLS_PORTS
from app.domain_enums import (
    ANSWER_PRODUCING_OUTCOMES,
    AiDisclosureStatus,
    CallOutcome,
    CallStatus,
    ExtractionState,
    ReconciliationState,
    RecordingStatus,
    RecruitmentStatus,
    ScreeningReviewState,
    TranscriptState,
)
from app.models import Application, Call, ScreeningQuestion
from app.schemas.candidates import StatusChangeRequest
from app.services import audit, call_lifecycle, extraction, transcript_retrieval, transcripts
from app.services.applications import change_status
from app.services.withdrawal import WithdrawalResult

logger = logging.getLogger("draven.reconciliation")


# --------------------------------------------------------------------- #
# Outcome → application status
# --------------------------------------------------------------------- #
#: Which recruitment status each outcome implies. Deliberately excludes any
#: shortlist/rejection: an AI call may only ever move a candidate to
#: "needs human review" or record what the candidate themselves said.
OUTCOME_TO_RECRUITMENT: dict[CallOutcome, RecruitmentStatus] = {
    CallOutcome.SCREENING_COMPLETED: RecruitmentStatus.HR_REVIEW_PENDING,
    CallOutcome.CANDIDATE_NOT_INTERESTED: RecruitmentStatus.NOT_INTERESTED,
    CallOutcome.CALL_BACK_REQUESTED: RecruitmentStatus.CALL_BACK_REQUESTED,
    CallOutcome.NO_ANSWER: RecruitmentStatus.NO_ANSWER,
    CallOutcome.BUSY: RecruitmentStatus.BUSY,
    CallOutcome.FAILED: RecruitmentStatus.CALL_FAILED,
    # An INCOMPLETE *call* (the provider never reported a usable result) is a
    # technical dead end, like a failure. An INCOMPLETE *screening* is a partial
    # screening and routes to human review via PARTIAL_SCREENING above.
    CallOutcome.PARTIAL_SCREENING: RecruitmentStatus.HR_REVIEW_PENDING,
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
    db: Session,
    call: Call,
    snapshot: EngineRunSnapshot,
    *,
    source: str,
    adapter=None,
) -> "WithdrawalResult":
    """Enforce the approved consent-withdrawal policy on a reconciled call.

    The policy itself lives in :mod:`app.services.withdrawal` so that the worker,
    the reconciler and the API all apply exactly one sequence. This wrapper only
    supplies the things reconciliation knows: the canonical snapshot and the
    adapter that may be able to stop the call at source.
    """
    from app.services.withdrawal import withdraw_ai_processing

    detail = (
        "The provider reported withdrawal, but no termination action is "
        "available for this run."
    )
    if adapter is not None and snapshot.external_call_id:
        detail = ""

    return withdraw_ai_processing(
        db,
        call,
        adapter=adapter,
        source=source,
        reason="Candidate withdrew AI-processing permission during the call.",
        termination_detail=detail,
    )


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
    transcript_fetch_enabled: bool = False,
    transcript_allowed_hosts: Sequence[str] = (),
    transcript_fetch=None,
    transcript_allowed_ports: Sequence[Optional[int]] = DEFAULT_TLS_PORTS,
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

    # ---- 3b. The run must belong to this call *and* this candidate. --
    #
    # A run-id match is not enough on its own. A misconfigured provider (or a
    # stale identifier) could return a run whose ``initial_context`` names a
    # different ``draven_call_id``. Applying it would write one candidate's
    # transcript and answers onto another candidate's application — the single
    # worst failure this system could have. The provider echoes the value Draven
    # sent, so a mismatch is conclusive and is refused, not merged.
    #
    # Checked only once the snapshot is resolved: an unfinished run carries no
    # usable content, so there is nothing to misdirect yet.
    identity_refusal = _verify_run_identity(call, snapshot)
    if identity_refusal is not None:
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.reconcile_rejected",
            change_summary={
                "reason": {"from": None, "to": identity_refusal},
                "supplied_run_id_hash": {"from": None, "to": _hash(run_id)},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        db.flush()
        return ReconcileResult(
            applied=False,
            retryable=False,
            reason=identity_refusal,
        )

    if not snapshot.resolved:
        # ``resolved is False`` after a successful fetch means the run has not
        # finished. That is *not* a failure: the provider is mid-call and Draven
        # must retry. Concluding anything here would drop a live conversation.
        call.reconciliation_state = ReconciliationState.PENDING.value
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.reconcile_pending",
            change_summary={
                "reason": {"from": None, "to": "the provider run has not finished"},
                "provider_signal": {"from": None, "to": snapshot.source[:120]},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        db.flush()
        return ReconcileResult(
            applied=False,
            retryable=True,
            reason="The provider run has not finished; it will be reconciled again.",
        )

    # ---- 4. Withdrawal short-circuits everything. --------------------
    #
    # ``withdraw_ai_processing`` owns the whole policy — erasure, cancellation,
    # the termination request, the permission record, the state transition and
    # the audit event — so that the worker and the reconciler cannot drift apart
    # on the most safety-critical path in the system.
    if snapshot.ai_permission_withdrawn:
        previous = call.call_status
        outcome = _apply_withdrawal(db, call, snapshot, source=source, adapter=adapter)
        call.provider_disposition = snapshot.provider_disposition
        call.reconciliation_state = ReconciliationState.CONFIRMED.value
        call.reconciled_at = _utcnow()
        call.duration_seconds = snapshot.duration_seconds or call.duration_seconds
        call.ai_disclosure_status = AiDisclosureStatus.DECLINED.value
        # A withdrawal is a terminal consent outcome, so it gets a record too.
        # The withdrawal path returns before the main apply, so without this the
        # one outcome that matters most for consent would be the only one with no
        # disclosure record. M3.0.2 writes the durable events first.
        _record_consent_events(db, call, snapshot)
        _persist_disclosure(db, call, snapshot)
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
                "termination_requested": {
                    "from": None,
                    "to": outcome.termination.value,
                },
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
            details={"termination": outcome.termination.value},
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
    #
    # If the canonical result offers a ``transcript_url`` and no inline turns,
    # retrieve it through the SSRF guard *before* ingestion, and ingest the turns
    # that came back. Ingestion itself is unchanged: it still takes a canonical
    # snapshot and remains idempotent, so a retried reconciliation cannot
    # duplicate a line.
    #
    # The URL comes from ``snapshot``, which the adapter built from the fetched
    # provider result. A notification body never reaches this point.
    snapshot, retrieval = _maybe_retrieve_transcript(
        snapshot,
        enabled=transcript_fetch_enabled,
        allowed_hosts=transcript_allowed_hosts,
        fetch=transcript_fetch,
        allowed_ports=transcript_allowed_ports,
    )

    transcript_summary = transcripts.ingest_transcript(db, call, snapshot)

    if retrieval.state == "failed":
        # Record why the conversation is missing. A security rejection is final;
        # a transient failure leaves the call reconcilable so the existing job
        # retry can pick it up.
        call.transcript_state = TranscriptState.FAILED.value
        if not retrieval.retryable:
            call.failure_reason = (
                "The provider's transcript location was rejected by this "
                "application's security policy."
            )
        logger.warning(
            "Call %s: transcript retrieval %s (%s)",
            call.id,
            retrieval.state,
            retrieval.detail,
        )
    questions = _questions_for_call(db, call)

    outcome = snapshot.outcome or CallOutcome.PARTIAL_SCREENING

    # ---- 6a. Disclosure gate (fail closed). --------------------------
    # A screening is only evidence if the candidate knew they were talking to an
    # AI. When the provider never told us whether disclosure happened, the
    # conversation still exists and is still worth a human read, but it must not
    # be recorded as a *completed screening* and must not be routed as a clean
    # result. Downgrade to PARTIAL_SCREENING and flag the review as blocked.
    #
    # This is deliberately a downgrade, never an upgrade: an unproven disclosure
    # can only make the outcome weaker, so a normaliser bug that returns UNKNOWN
    # cannot cause a completed screening to be silently trusted.
    disclosure_proven = snapshot.disclosure_is_proven

    # M2.7 adds a second, independent blocker beside the disclosure one: a
    # candidate may have been told they are speaking to an AI and still never
    # have granted permission for their answers to be processed. Both are
    # required, and neither may be inferred from the other. A snapshot with no
    # contract at all permits nothing.
    consent_proven = snapshot.consent_permits_screening
    if outcome is CallOutcome.SCREENING_COMPLETED and not (
        disclosure_proven and consent_proven
    ):
        outcome = CallOutcome.PARTIAL_SCREENING
        disclosure_gated = True
    else:
        disclosure_gated = False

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

    # ---- 6b. Record the disclosure gate outcome. ---------------------
    # ``screening_review_state`` is how the UI and the HR queue learn that this
    # call's answers exist but cannot be signed off yet.
    # ``blocked_reason`` is deliberately *not* reused here: it is documented as
    # "why the backend refused to dial", and a call that ran and then failed its
    # disclosure gate was not refused. The refusal lives on the API call instead
    # (``complete_review``), which keeps a historical fact out of a field HR
    # might read as "this call never happened".
    if disclosure_gated:
        call.screening_review_state = ScreeningReviewState.NOT_STARTED.value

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

    # Provenance. The digest proves *which* provider result this row came from;
    # the snapshot is a diagnostic aid only and is redacted before it is stored,
    # so a signed download URL never becomes a persisted credential.
    call.provider_payload_digest = snapshot.provider_payload_digest
    call.provider_payload_fetched_at = _utcnow()
    if call.provider_workflow_id is None and snapshot.provider_workflow_id:
        call.provider_workflow_id = snapshot.provider_workflow_id
    call.provider_payload_snapshot = _redacted_snapshot(snapshot)

    db.flush()

    # ---- Disclosure record (M3.0.1). --------------------------------- #
    #
    # Derived from the snapshot that was just applied, so the record describes
    # what the candidate actually heard rather than what the engine claimed.
    #
    # A contract violation is logged and skipped rather than raising: the call has
    # already been reconciled, and refusing to persist a record must not fail the
    # reconciliation, which would retry forever against the same snapshot. The
    # absence of a record is itself the audit signal, and it is louder than a
    # malformed one.
    #
    # M3.0.2: the durable events are written first, so the disclosure record is
    # checked *against* them rather than standing alone. The events are the primary
    # source of consent truth; the transcript-derived record is the additional
    # integrity check.
    _record_consent_events(db, call, snapshot)
    _persist_disclosure(db, call, snapshot)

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
            "ai_disclosure_status": {
                "from": None,
                "to": snapshot.ai_disclosure_status.value,
            },
            "disclosure_gated": {"from": None, "to": disclosure_gated},
        },
        entity_label=f"call {call.id}",
        actor=actor,
    )
    db.flush()

    if disclosure_gated:
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.screening_blocked",
            change_summary={
                "reason": {
                    "from": None,
                    "to": "AI disclosure was not verified; screening cannot be completed.",
                },
                "ai_disclosure_status": {
                    "from": None,
                    "to": snapshot.ai_disclosure_status.value,
                },
                "provider_outcome": {
                    "from": None,
                    "to": (snapshot.outcome or CallOutcome.PARTIAL_SCREENING).value,
                },
                "applied_outcome": {"from": None, "to": outcome.value},
            },
            entity_label=f"call {call.id}",
            actor="system",
        )
        db.flush()

    return ReconcileResult(
        applied=True,
        call_status=call.call_status,
        call_outcome=call.call_outcome,
        transcript_entries=int(transcript_summary.get("entries", 0)),
        answers_stored=int(answer_summary.get("stored", 0)),
        details={
            "transcript": transcript_summary,
            "answers": answer_summary,
            "retrieval": {
                "state": retrieval.state,
                "detail": retrieval.detail,
                "retryable": retrieval.retryable,
                "attempts": retrieval.attempts,
            },
        },
    )


def _maybe_retrieve_transcript(
    snapshot: EngineRunSnapshot,
    *,
    enabled: bool,
    allowed_hosts: Sequence[str],
    fetch=None,
    allowed_ports: Sequence[Optional[int]] = DEFAULT_TLS_PORTS,
):
    """Return ``(snapshot, RetrievalOutcome)``, retrieving a transcript if needed.

    Inline turns always win: a provider that already inlined its transcript needs
    no network call, and making one anyway would be an SSRF surface bought for
    nothing.
    """
    # Note the deliberate absence of a "should we fetch?" short-circuit here.
    # An earlier version skipped whenever inline turns were absent, which meant a
    # URL that failed validation was reported as ``skipped`` rather than
    # ``failed``. The policy layer decides — it returns ``skipped`` only when there
    # genuinely was nothing to do — so a rejected URL is always a visible failure.
    outcome = transcript_retrieval.retrieve_transcript(
        snapshot,
        enabled=enabled,
        allowed_hosts=allowed_hosts,
        fetch=fetch,
        allowed_ports=allowed_ports,
    )
    if not outcome.retrieved:
        return snapshot, outcome

    # ``replace`` keeps every other field — status, disclosure, provenance — and
    # swaps only the turns. Ingesting the original snapshot would have written an
    # empty transcript while reporting success.
    return replace(snapshot, turns=list(outcome.turns)), outcome


def _record_consent_events(db: Session, call, snapshot: EngineRunSnapshot) -> None:
    """Write the durable consent events this call's transcript evidences.

    M3.0.2 replaces the M3.0.1 assumption that a finished transcript is the sole
    source of consent truth. Those events are the primary record; the transcript
    check in :func:`_persist_disclosure` is now an *additional* integrity check on
    them.

    Failure is logged and audited, never raised, for the same reason the disclosure
    write is: reconciliation has already happened, and raising would retry a
    snapshot that can never succeed. A call with no events is reported as missing
    consent by ``consent_events.summary_for``, which fails closed.

    Everything written here is ``SIMULATED``, because ``capture_method`` is
    ``TEST_DOUBLE``. There is no branch producing a real capture method, so no event
    this function writes can authorise real calling.
    """
    from app.domain_enums import (
        ConsentCaptureMethod,
        ConsentEventSource,
        ConsentEventType,
        ProcessingConsentOutcome,
    )
    from app.services import consent_events, disclosures

    derivation = disclosures.derive_from_snapshot(
        snapshot,
        candidate_first_name=_candidate_first_name(db, call),
        job_title=_vacancy_title(db, call),
    )

    # One real bug lived here: the DISCLOSED event originally carried
    # ``snapshot.ai_disclosure_status`` as its consent outcome, and "disclosed" is
    # not a member of ``ProcessingConsentOutcome``, so every reconciliation failed
    # with "not a valid ProcessingConsentOutcome". A disclosure is not a decision,
    # so it carries the call's overall outcome rather than one of its own.
    overall = derivation.outcome
    plan: list[tuple[ConsentEventType, str, str]] = []
    if derivation.disclosure_text:
        plan.append((ConsentEventType.DISCLOSED, overall, derivation.disclosure_text))
    if derivation.consent_text:
        plan.append(
            (ConsentEventType.PERMISSION_REQUESTED, overall, derivation.consent_text)
        )

    outcome_event = _event_for_outcome(overall)
    if outcome_event is not None:
        plan.append((outcome_event, overall, derivation.consent_text))
    if derivation.identity_confirmed is True:
        plan.append((ConsentEventType.IDENTITY_CONFIRMED, overall, ""))
    elif derivation.identity_confirmed is False:
        plan.append((ConsentEventType.WRONG_PERSON, "wrong_person", ""))
    if derivation.vacancy_disclosed:
        plan.append((ConsentEventType.VACANCY_DISCLOSED, overall, ""))
    if derivation.screening_started:
        plan.append((ConsentEventType.SCREENING_STARTED, overall, ""))

    for event_type, outcome, text in plan:
        try:
            consent_events.record_event(
                db,
                call_id=call.id,
                event_type=event_type,
                consent_outcome=ProcessingConsentOutcome(outcome),
                text=text,
                capture_method=ConsentCaptureMethod.TEST_DOUBLE,
                source=ConsentEventSource.SIMULATED,
                context={
                    "provider": call.call_provider or "mock",
                    "written_by": "reconciliation",
                },
            )
        except consent_events.ConsentEventError as exc:
            audit.record_audit(
                db,
                entity_type="call",
                entity_id=call.id,
                action="call.consent_event_rejected",
                change_summary={
                    "reason": {"from": None, "to": "the event was not stored"},
                    "detail": {"from": None, "to": str(exc)[:300]},
                    "event_type": {"from": None, "to": event_type.value},
                },
                entity_label=f"call {call.id}",
                actor="reconciliation",
            )
            db.flush()


def _event_for_outcome(outcome: str):
    """The event that records a terminal consent outcome, if it is one."""
    from app.domain_enums import ConsentEventType, ProcessingConsentOutcome

    try:
        resolved = ProcessingConsentOutcome(outcome)
    except ValueError:
        return None
    return {
        ProcessingConsentOutcome.GRANTED: ConsentEventType.GRANTED,
        ProcessingConsentOutcome.DECLINED: ConsentEventType.REFUSED,
        ProcessingConsentOutcome.WITHDRAWN: ConsentEventType.WITHDRAWN,
        ProcessingConsentOutcome.TIMED_OUT: ConsentEventType.TIMED_OUT,
        ProcessingConsentOutcome.WRONG_PERSON: ConsentEventType.WRONG_PERSON,
    }.get(resolved)


def _candidate_first_name(db: Session, call) -> str:
    from app.models import Candidate

    candidate = db.get(Candidate, call.candidate_id) if call.candidate_id else None
    if candidate is not None and (candidate.full_name or "").strip():
        return candidate.full_name.split()[0]
    return ""


def _vacancy_title(db: Session, call) -> str:
    from app.models import Job as Vacancy

    vacancy = db.get(Vacancy, call.application.job_id) if call.application else None
    return vacancy.title if vacancy is not None else ""


def _persist_disclosure(db: Session, call, snapshot: EngineRunSnapshot) -> None:
    """Write the M3.0.1 disclosure record for a reconciled call.

    Failure is logged, never raised. Reconciliation has already happened by the
    time this runs; raising would fail an already-applied result and have the
    reconciler retry the same snapshot indefinitely. A missing record is an honest
    "we could not record it", and it is audited.
    """
    from app.models import Candidate, Job as Vacancy
    from app.services import disclosures

    candidate = db.get(Candidate, call.candidate_id) if call.candidate_id else None
    vacancy = db.get(Vacancy, call.application.job_id) if call.application else None
    first_name = ""
    if candidate is not None and (candidate.full_name or "").strip():
        first_name = candidate.full_name.split()[0]

    try:
        record = disclosures.build_disclosure(
            db,
            call,
            snapshot,
            candidate_first_name=first_name,
            job_title=vacancy.title if vacancy is not None else "",
            # This build only simulates calls, so the capture method is a test
            # double. Passing SPOKEN here would let a simulated grant read as real.
            capture_method=disclosures.ConsentCaptureMethod.TEST_DOUBLE,
            provider=call.call_provider or "mock",
        )
    except disclosures.DisclosureContractError as exc:
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.disclosure_contract_violated",
            change_summary={
                "reason": {"from": None, "to": "disclosure contract violation"},
                # The message names the invariant, never candidate speech.
                "detail": {"from": None, "to": str(exc)[:300]},
            },
            entity_label=f"call {call.id}",
            actor="reconciliation",
        )
        db.flush()
        return

    # M3.0.2: the record is an *additional* check on the durable events, not the
    # sole source of truth. A disagreement between the two logs is audited rather
    # than resolved by preferring one — silently trusting either would make the
    # other decoration.
    from app.services import consent_events as consent_event_service

    disagreements = consent_event_service.check_agreement(
        consent_event_service.events_for(db, call.id), record.consent_outcome
    )
    if disagreements:
        audit.record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.consent_events_disagree",
            change_summary={
                "reason": {"from": None, "to": "event log and transcript disagree"},
                "detail": {"from": None, "to": "; ".join(disagreements)[:300]},
            },
            entity_label=f"call {call.id}",
            actor="reconciliation",
        )

    audit.record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.disclosure_recorded",
        change_summary={
            "consent_outcome": {"from": None, "to": record.consent_outcome},
            "capture_method": {"from": None, "to": record.capture_method},
            "disclosure_version": {"from": None, "to": record.disclosure_version},
            "vacancy_disclosed": {"from": None, "to": record.vacancy_disclosed},
            "screening_started": {"from": None, "to": record.screening_started},
        },
        entity_label=f"call {call.id}",
        actor="reconciliation",
    )


def _redacted_snapshot(snapshot: EngineRunSnapshot) -> Optional[str]:
    """A small, redacted, JSON-encoded record of what the provider returned.

    Deliberately excludes transcript turns and answers: those are already stored
    in their own tables, and duplicating candidate speech into a diagnostic blob
    would double the places a withdrawal has to erase.
    """
    if not snapshot.provider_payload_digest and snapshot.source.startswith("mock"):
        # The mock has no provider payload worth keeping.
        pass
    summary = {
        "source": snapshot.source,
        "status": snapshot.status.value,
        "outcome": snapshot.outcome.value if snapshot.outcome else None,
        "provider_disposition": snapshot.provider_disposition,
        "duration_seconds": snapshot.duration_seconds,
        "ai_disclosure_status": snapshot.ai_disclosure_status.value,
        "ai_permission_withdrawn": snapshot.ai_permission_withdrawn,
        "failure_reason": snapshot.failure_reason,
        "provider_workflow_id": snapshot.provider_workflow_id,
        "echoed_draven_call_id": snapshot.echoed_draven_call_id,
        "payload_digest": snapshot.provider_payload_digest,
        "turn_count": len(snapshot.turns),
        "answer_count": len(snapshot.answers),
        "recording_available": False,
        "resolved": snapshot.resolved,
    }
    try:
        return json.dumps(redact_payload(summary), sort_keys=True)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None


def _verify_run_identity(call: Call, snapshot: EngineRunSnapshot) -> Optional[str]:
    """Return a refusal reason when the run provably belongs to someone else.

    Two checks, both conservative:

    * if the provider echoed a ``draven_call_id``, it must be *this* call;
    * if the call already stores a workflow id and the run reports a different
      one, the run came from another workflow.

    An **absent** echo is not a refusal. Dograh's documented payload does contain
    ``initial_context``, but a future provider may not echo it, and refusing every
    call on that basis would be worse than the risk it removes. The check is a
    corroboration when evidence exists, not a requirement.
    """
    echoed = snapshot.echoed_draven_call_id
    if echoed is not None and call.id is not None and int(echoed) != int(call.id):
        return (
            "The provider run belongs to a different call; its echoed "
            "draven_call_id does not match this call."
        )

    stored_workflow = getattr(call, "provider_workflow_id", None)
    reported_workflow = snapshot.provider_workflow_id
    if (
        stored_workflow
        and reported_workflow
        and str(stored_workflow) != str(reported_workflow)
    ):
        return (
            "The provider run belongs to a different workflow than the one this "
            "call was dialled with."
        )

    return None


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
