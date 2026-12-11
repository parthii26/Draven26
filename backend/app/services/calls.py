"""Screening call service.

This module owns the **request-time** half of a call: validating that a call may
happen, recording the consent basis, creating the call row and queueing durable
work. It deliberately does **not** run a conversation.

Why this changed in M2
----------------------
M1 ran the whole simulated conversation inside ``POST /calls/start`` because the
mock engine returns instantly. A real call takes minutes, so the request now
returns ``202 Accepted`` immediately and a separate worker (``services.worker``)
does the calling. The persistence of work in ``call_jobs`` means a call queued
before a restart is still dialled after it.

Order of operations for ``start_call``
--------------------------------------
1. Resolve the application; load candidate and job.
2. Evaluate the consent gate (``app.services.consent``). Refuse with 403 and an
   audited *reason* if contact or AI-processing permission is missing, denied or
   withdrawn, or if the candidate is marked Do Not Contact.
3. Require explicit HR acknowledgement of the AI disclosure.
4. Require at least one active screening question on the job.
5. Refuse if another call is already active for this application.
6. Snapshot the three permissions onto the call row (immutable afterwards) and
   create the call in state ``CREATED``.
7. Queue durable work and mark the call ``QUEUED``.
8. Return. Nothing waits for a conversation.

Recording is disabled for the whole of M2 (``settings.recording_enabled``), so
no call can produce an audio artifact regardless of permission. The permission
snapshot is still recorded, because the *basis* for that decision must survive.
"""



from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.adapters.base import CallEngineAdapter
from app.adapters.mock_dograh import SIMULATED_NOTICE, get_call_adapter
from app.config import settings
from app.domain_enums import (
    AiDisclosureStatus,
    CallBlockReason,
    CallJobKind,
    CallOutcome,
    CallStatus,
    PermissionStatus,
    RecordingStatus,
    RecruitmentStatus,
    ReviewStatus,
    ScreeningReviewState,
)
from app.errors import (
    ConflictError,
    ConsentError,
    NotFoundError,
    StateError,
    ValidationError,
)
from app.models import Application, Call, Candidate, Job, ScreeningAnswer, ScreeningQuestion
from app.schemas.calls import CallStartRequest
from app.schemas.candidates import StatusChangeRequest
from app.services import call_jobs as job_service, call_lifecycle
from app.services.applications import (
    _application_label,
    change_status,
    get_application,
    resolve_application,
)
from app.services.audit import record_audit
from app.services.consent import evaluate_call_eligibility, recording_message

logger = logging.getLogger("draven.calls")


# --------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------- #
def get_call(db: Session, call_id: int) -> Call:
    call = db.get(Call, call_id)
    if call is None:
        raise NotFoundError(f"Call {call_id} was not found.")
    return call


def list_calls(
    db: Session,
    *,
    candidate_id: Optional[int] = None,
    application_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[Sequence[Call], int]:
    stmt = select(Call)
    count_stmt = select(func.count()).select_from(Call)

    conditions = []
    if candidate_id is not None:
        conditions.append(Call.candidate_id == candidate_id)
    if application_id is not None:
        conditions.append(Call.application_id == application_id)

    for condition in conditions:
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)

    total = db.scalar(count_stmt) or 0
    stmt = stmt.order_by(Call.created_at.desc(), Call.id.desc()).limit(limit).offset(offset)
    return db.scalars(stmt).all(), int(total)


# --------------------------------------------------------------------- #
# Start (asynchronous)
# --------------------------------------------------------------------- #
#: Block reasons that map to the ``do_not_contact`` error code rather than the
#: generic ``consent_required`` code.
_DNC_BLOCK_REASONS = frozenset(
    {
        CallBlockReason.DO_NOT_CONTACT.value,
        CallBlockReason.APPLICATION_DO_NOT_CONTACT.value,
    }
)


def _block_codes_from_eligibility(candidate: Candidate, eligibility) -> list[str]:
    """Machine-readable block codes, parallel to the human-readable reasons.

    The consent service already produces sentences for HR ("Contact permission has
    not been recorded..."). The API contract exposes those, and the UI shows them
    verbatim. Codes are added alongside rather than instead, because a caller that
    needs to branch on *why* a call was blocked should not have to match on prose.
    """
    codes: list[str] = []

    if candidate.do_not_contact:
        codes.append(CallBlockReason.DO_NOT_CONTACT.value)

    contact = eligibility.contact_permission
    if contact is not PermissionStatus.GRANTED:
        codes.append(
            CallBlockReason.CONTACT_PERMISSION_DENIED.value
            if contact is PermissionStatus.DENIED
            else CallBlockReason.CONTACT_PERMISSION_MISSING.value
        )

    ai = eligibility.ai_processing_permission
    if ai is not PermissionStatus.GRANTED:
        if ai is PermissionStatus.WITHDRAWN:
            codes.append(CallBlockReason.AI_PERMISSION_WITHDRAWN.value)
        elif ai is PermissionStatus.DENIED:
            codes.append(CallBlockReason.AI_PERMISSION_DENIED.value)
        else:
            codes.append(CallBlockReason.AI_PERMISSION_MISSING.value)

    if not codes and eligibility.block_reasons:
        codes.append(CallBlockReason.APPLICATION_DO_NOT_CONTACT.value)

    return codes or [CallBlockReason.CONTACT_PERMISSION_MISSING.value]


def _raise_blocked(
    db: Session,
    *,
    candidate: Candidate,
    application: Application,
    eligibility,
    operator: str,
) -> None:
    """Record a refused call on the audit trail, then raise.

    The refusal is committed before the exception so the record survives the
    ``get_db`` rollback. A blocked call must always be explainable afterwards.
    """
    reasons = list(eligibility.block_reasons)
    codes = _block_codes_from_eligibility(candidate, eligibility)

    record_audit(
        db,
        entity_type="call",
        entity_id=0,
        action="call.blocked_by_consent",
        change_summary={
            "block_reasons": {"from": None, "to": reasons},
            "block_codes": {"from": None, "to": codes},
            "candidate_id": {"from": None, "to": candidate.id},
            "application_id": {"from": None, "to": application.id},
        },
        entity_label=candidate.full_name,
        actor=operator,
    )
    db.commit()

    raise ConsentError(
        "The screening call was blocked by the consent checks.",
        code="do_not_contact"
        if any(code in _DNC_BLOCK_REASONS for code in codes)
        else "consent_required",
        details={
            "block_reasons": reasons,
            "block_codes": codes,
            "block_reason_labels": [CallBlockReason(code).label for code in codes],
            "candidate_id": candidate.id,
            "application_id": application.id,
        },
    )


def start_call(
    db: Session,
    payload: CallStartRequest,
    *,
    adapter: Optional[CallEngineAdapter] = None,
    enqueue: bool = True,
) -> tuple[Call, str]:
    """Create a screening call and queue it. Returns immediately.

    Returns ``(call, disclosure_message)`` where ``call`` is in ``QUEUED`` and has
    no transcript yet. The conversation is produced later by the worker.

    ``enqueue=False`` creates the call without queueing work, which lets tests
    drive the queue by hand.
    """
    engine = adapter or get_call_adapter()

    application = resolve_application(
        db,
        application_id=payload.application_id,
        candidate_id=payload.candidate_id,
        job_id=payload.job_id,
    )
    candidate = db.get(Candidate, application.candidate_id)
    job = db.get(Job, application.job_id)
    if candidate is None or job is None:
        raise NotFoundError("The application references a missing candidate or job.")

    # --- 1. Consent gate (backend-enforced) ---
    eligibility = evaluate_call_eligibility(
        do_not_contact=candidate.do_not_contact,
        contact_permission=candidate.contact_permission,
        ai_processing_permission=candidate.ai_processing_permission,
        recording_permission=candidate.recording_permission,
        application_status=application.recruitment_status,
    )
    if not eligibility.allowed:
        _raise_blocked(
            db,
            candidate=candidate,
            application=application,
            eligibility=eligibility,
            operator=payload.hr_operator,
        )

    # --- 2. AI disclosure acknowledgement ---
    if not payload.ai_disclosure_acknowledged:
        raise ValidationError(
            "The AI disclosure step must be acknowledged before a screening "
            "call can start. Confirm that the candidate will be told they are "
            "speaking to an AI system.",
            details={"required_field": "ai_disclosure_acknowledged"},
        )

    # --- 3. Job must have active screening questions ---
    questions = db.scalars(
        select(ScreeningQuestion)
        .where(
            ScreeningQuestion.job_id == job.id,
            ScreeningQuestion.is_active.is_(True),
        )
        .order_by(ScreeningQuestion.display_order, ScreeningQuestion.id)
    ).all()
    if not questions:
        raise StateError(
            f"'{job.title}' has no active screening questions. Configure at "
            "least one question before starting a call.",
            details={"job_id": job.id},
        )

    # --- 4. Refuse if a call is already active for this application ---
    running = db.scalars(
        select(Call).where(
            Call.application_id == application.id,
            Call.call_status.in_(call_lifecycle.active_states()),
        )
    ).first()
    if running is not None:
        raise ConflictError(
            f"Call #{running.id} is already active for this application.",
            details={"active_call_id": running.id, "active_call_status": running.call_status},
        )

    # --- 5. Create the call and snapshot permissions ---
    # Recording is disabled for all of M2. The candidate's permission is still
    # snapshotted below (recording_permission_snapshot) because that is the basis
    # for the decision and must stay auditable — but no boolean named
    # `recording_permitted` is computed, because nothing consulted it. A variable
    # that reads like a safety gate and is never checked is worse than none.
    now = datetime.now(timezone.utc)

    call = Call(
        candidate_id=candidate.id,
        application_id=application.id,
        call_provider=engine.name,
        call_status=CallStatus.CREATED.value,
        started_at=now,
        ai_disclosure_status="pending",
        contact_permission_snapshot=eligibility.contact_permission.value,
        ai_processing_permission_snapshot=eligibility.ai_processing_permission.value,
        recording_permission_snapshot=eligibility.recording_permission.value,
        recording_status=RecordingStatus.DISABLED.value,
        screening_review_state=ScreeningReviewState.NOT_STARTED.value,
        is_simulated=bool(getattr(engine, "is_simulated", True)),
        attempts=0,
        termination_detail=None,
    )
    db.add(call)
    db.flush()

    record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.initiated",
        change_summary={
            "call_provider": {"from": None, "to": engine.name},
            "simulated": {"from": None, "to": call.is_simulated},
            "call_status": {"from": None, "to": call.call_status},
            "contact_permission": {"from": None, "to": eligibility.contact_permission.value},
            "ai_processing_permission": {
                "from": None,
                "to": eligibility.ai_processing_permission.value,
            },
            "recording_permission": {"from": None, "to": eligibility.recording_permission.value},
            "recording_enabled": {"from": None, "to": settings.recording_enabled},
            "question_count": {"from": None, "to": len(questions)},
        },
        entity_label=_application_label(db, application),
        actor=payload.hr_operator,
    )

    # Move the application into "Calling".
    current_status = RecruitmentStatus(application.recruitment_status)
    if (
        current_status is not RecruitmentStatus.CALLING
        and RecruitmentStatus.CALLING in _allowed_from(current_status)
    ):
        change_status(
            db,
            application,
            StatusChangeRequest(status=RecruitmentStatus.CALLING),
            actor=payload.hr_operator,
        )

    # --- 6. Queue durable work. The request ends here. ---
    call_lifecycle.require(call.call_status, CallStatus.QUEUED)
    call.call_status = CallStatus.QUEUED.value
    if enqueue:
        job_service.enqueue_call_job(db, call.id, kind=CallJobKind.DIAL)
    db.flush()

    disclosure = engine.disclosure_message(job.title)
    logger.info(
        "Call %s queued for application %s (provider=%s, questions=%s)",
        call.id,
        application.id,
        engine.name,
        len(questions),
    )
    return call, disclosure


def _allowed_from(status: RecruitmentStatus) -> frozenset[RecruitmentStatus]:
    from app.services.applications import ALLOWED_TRANSITIONS

    return ALLOWED_TRANSITIONS.get(status, frozenset())


#: Outcome → application status now lives in ``services.reconciliation``, which
#: is the only place a finished call is applied. Keeping a second copy here is
#: how the two paths would silently disagree.


# --------------------------------------------------------------------- #
# Cancel
# --------------------------------------------------------------------- #
def cancel_call(
    db: Session,
    call_id: int,
    *,
    reason: str = "Cancelled by the recruitment team.",
    actor: str = "local-hr-user",
    adapter: Optional[CallEngineAdapter] = None,
) -> Call:
    """Cancel an active call.

    Cancelling is a *request*: the provider is asked to stop, outstanding work is
    cancelled so the worker cannot dial it later, and the call is moved to a
    terminal state. Cancelling a finished call is refused rather than silently
    ignored, so the UI can tell HR the truth.
    """
    call = get_call(db, call_id)

    if not call_lifecycle.is_active(call.call_status):
        raise StateError(
            f"Call #{call.id} has already finished ({call.call_status}) and "
            "cannot be cancelled.",
            details={"call_status": call.call_status},
        )

    previous = call.call_status

    # Stop any queued or in-flight work first: otherwise a worker could claim the
    # job and dial after the cancellation.
    cancelled_jobs = job_service.cancel_jobs_for_call(db, call.id, reason=reason)

    # Ask the provider to stop, if a call was ever placed.
    provider_stopped = True
    if call.external_call_id:
        engine = adapter or get_call_adapter()
        try:
            provider_stopped = bool(
                engine.cancel(call.external_call_id, reason=reason)
            )
        except Exception:  # pragma: no cover - defensive
            logger.exception("Provider could not cancel call %s", call.id)
            provider_stopped = False

    call_lifecycle.require(call.call_status, CallStatus.CANCELLED)
    call.call_status = CallStatus.CANCELLED.value
    call.call_outcome = CallOutcome.CANCELLED.value
    call.finished_at = datetime.now(timezone.utc)
    call.termination_detail = reason
    call.failure_reason = None

    from app.models import CallStateTransition

    db.add(
        CallStateTransition(
            call_id=call.id,
            from_state=previous,
            to_state=CallStatus.CANCELLED.value,
            source="hr",
            reason=reason,
            actor=actor,
        )
    )

    record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.cancelled",
        change_summary={
            "call_status": {"from": previous, "to": call.call_status},
            "reason": {"from": None, "to": reason},
            "jobs_cancelled": {"from": None, "to": cancelled_jobs},
            "provider_stopped": {"from": None, "to": provider_stopped},
        },
        entity_label=f"call {call.id}",
        actor=actor,
    )
    db.flush()
    logger.info("Call %s cancelled: %s", call.id, reason)
    return call


# --------------------------------------------------------------------- #
# Answer correction and review
# --------------------------------------------------------------------- #
def get_answer(db: Session, answer_id: int) -> ScreeningAnswer:
    answer = db.get(ScreeningAnswer, answer_id)
    if answer is None:
        raise NotFoundError(f"Screening answer {answer_id} was not found.")
    return answer


def list_answers(db: Session, call_id: int) -> Sequence[ScreeningAnswer]:
    get_call(db, call_id)
    return db.scalars(
        select(ScreeningAnswer)
        .where(ScreeningAnswer.call_id == call_id)
        .order_by(ScreeningAnswer.display_order, ScreeningAnswer.id)
    ).all()


def correct_answer(
    db: Session,
    answer_id: int,
    *,
    hr_answer: Optional[str],
    review_status: Optional[ReviewStatus] = None,
    hr_comment: Optional[str] = None,
    actor: str = "local-hr-user",
) -> ScreeningAnswer:
    """Apply an HR correction, preserving ``original_answer`` exactly.

    ``original_answer`` is never assigned here. If a caller attempts to change
    it through the API, the schema rejects the field before reaching this code.
    """
    answer = get_answer(db, answer_id)
    before_answer = answer.hr_answer
    before_status = answer.review_status

    answer.hr_answer = hr_answer
    if review_status is not None:
        answer.review_status = review_status.value
    elif hr_answer is not None:
        answer.review_status = ReviewStatus.CORRECTED.value
    else:
        answer.review_status = ReviewStatus.PENDING.value

    if hr_comment is not None:
        answer.hr_comment = hr_comment

    if hr_answer is not None:
        answer.corrected_at = datetime.now(timezone.utc)

    record_audit(
        db,
        entity_type="screening_answer",
        entity_id=answer.id,
        action="screening_answer.corrected",
        change_summary={
            "hr_answer": {"from": before_answer, "to": answer.hr_answer},
            "review_status": {"from": before_status, "to": answer.review_status},
            "original_answer_preserved": {"from": None, "to": answer.original_answer},
        },
        entity_label=answer.field_key,
        actor=actor,
    )
    db.flush()
    return answer


def complete_review(
    db: Session,
    call_id: int,
    *,
    reviewed_by: str,
    hr_notes: Optional[str] = None,
    set_application_status: Optional[str] = None,
    actor: str = "local-hr-user",
) -> Call:
    """Mark a call's screening output as reviewed."""
    call = get_call(db, call_id)
    if call.call_status != CallStatus.COMPLETED.value:
        raise StateError(
            "Only a completed call can be marked as reviewed.",
            details={"call_status": call.call_status},
        )

    # ---- Disclosure gate (fail closed, M2.5) -------------------------
    # HR may not sign off a screening whose AI disclosure was never proven. The
    # answers are still visible and still editable; what is refused is the
    # assertion that this was a valid, disclosed AI screening. Without this a
    # provider that simply omitted the disclosure field would produce a
    # fully-approved screening of a candidate who may never have been told.
    disclosure = AiDisclosureStatus(call.ai_disclosure_status)
    if not disclosure.is_proven:
        raise StateError(
            "AI disclosure was not verified for this call, so its screening "
            "cannot be completed.",
            details={
                "call_id": call.id,
                "ai_disclosure_status": disclosure.value,
                "required_any_of": [
                    AiDisclosureStatus.DISCLOSED.value,
                    AiDisclosureStatus.ACKNOWLEDGED.value,
                ],
                "blocked_reason": "disclosure_unverified",
            },
        )

    previous = call.screening_review_state
    call.screening_review_state = ScreeningReviewState.REVIEWED.value
    call.reviewed_at = datetime.now(timezone.utc)
    call.reviewed_by = reviewed_by

    if hr_notes is not None:
        call.hr_notes = hr_notes

    application = get_application(db, call.application_id)
    application.screening_review_state = ScreeningReviewState.REVIEWED.value

    record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.review_completed",
        change_summary={
            "screening_review_state": {"from": previous, "to": call.screening_review_state},
            "reviewed_by": {"from": None, "to": reviewed_by},
            "ai_disclosure_status": {"from": None, "to": disclosure.value},
        },

        entity_label=f"call {call.id}",
        actor=actor,
    )

    if set_application_status:
        try:
            target = RecruitmentStatus(set_application_status)
        except ValueError as exc:
            raise ValidationError(
                f"'{set_application_status}' is not a valid recruitment status."
            ) from exc
        change_status(db, application, StatusChangeRequest(status=target), actor=actor)

    db.flush()
    return call


# --------------------------------------------------------------------- #
# Presentation helpers
# --------------------------------------------------------------------- #
def call_view(db: Session, call: Call) -> dict[str, Any]:
    """Flatten a call for API output."""
    candidate = db.get(Candidate, call.candidate_id)
    application = db.get(Application, call.application_id)
    job = db.get(Job, application.job_id) if application else None

    answers = db.scalars(
        select(ScreeningAnswer).where(ScreeningAnswer.call_id == call.id)
    ).all()
    corrected = sum(1 for a in answers if a.hr_answer is not None)

    return {
        "call": call,
        "candidate_name": candidate.full_name if candidate else None,
        "job_title": job.title if job else None,
        "answer_count": len(answers),
        "corrected_answer_count": corrected,
    }


def recording_info(call: Call) -> dict[str, Any]:
    """Never-ambiguous recording statement for the UI.

    In M2 ``recording_status`` is always ``disabled`` and ``artifact_exists`` is
    always false. ``permitted`` reports what the *candidate* allowed, because the
    UI must be able to say "permitted, but recording is switched off in this
    build" rather than implying that a granted permission produced audio. Those
    are different facts and conflating them is how a product ends up claiming a
    recording exists when it does not.
    """
    artifact_exists = call.recording_status == RecordingStatus.AVAILABLE.value
    permitted = call.recording_permission_snapshot == PermissionStatus.GRANTED.value

    if settings.recording_enabled:  # pragma: no cover - guarded off in M2
        message = recording_message(call.recording_permission_snapshot, artifact_exists)
    elif permitted:
        message = (
            "The candidate permitted recording, but recording is disabled in this "
            "build. No audio was captured, stored or transmitted."
        )
    else:
        message = (
            "No recording exists. The candidate did not grant recording permission, "
            "and recording is disabled in this build."
        )

    return {
        "call_id": call.id,
        "recording_status": call.recording_status,
        "recording_permission_snapshot": call.recording_permission_snapshot,
        "artifact_exists": artifact_exists,
        "permitted": permitted,
        "recording_enabled": settings.recording_enabled,
        "provider_suppression_verified": settings.provider_recording_suppression_verified,
        "message": message,
        "status_options": [status.value for status in RecordingStatus],
    }


def simulated_notice() -> str:
    return SIMULATED_NOTICE
