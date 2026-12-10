"""Screening call service.

Orchestrates a simulated call end to end and is the **only** place that writes
``Call`` and ``ScreeningAnswer`` rows.

Consent enforcement happens here, in backend code, before any call row is
created. A frontend that hides a button is not a control; this is.

Order of operations for ``start_call``
-------------------------------------
1. Resolve the application; load candidate and job.
2. Evaluate the consent gate (``app.services.consent``). Refuse with 403 if
   contact or AI-processing permission is missing/denied, or if the candidate
   is marked Do Not Contact.
3. Require explicit HR acknowledgement of the AI disclosure.
4. Require at least one active screening question on the job.
5. Snapshot the three permissions onto the call row (immutable afterwards).
6. Create the call, run the engine, persist transcript, and extract answers.
7. Create a recording artifact **only** if recording permission was GRANTED.

Running the conversation is done in the same request for M1: calls are fast and
deterministic. A real engine would move step 6 to a background task; the adapter
boundary already isolates that change.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.adapters.base import CallEngineAdapter
from app.adapters.mock_dograh import SIMULATED_NOTICE, get_call_adapter
from app.domain_enums import (
    CallOutcome,
    CallStatus,
    PermissionStatus,
    RecruitmentStatus,
    RecordingStatus,
    ReviewStatus,
    ScreeningReviewState,
)
from app.errors import (
    ConflictError,
    ConsentError,
    NotFoundError,
    ProviderError,
    StateError,
    ValidationError,
)
from app.models import Application, Call, Candidate, Job, ScreeningAnswer, ScreeningQuestion
from app.schemas.calls import CallStartRequest
from app.services import storage
from app.services.applications import (
    _application_label,
    change_status,
    get_application,
    resolve_application,
)
from app.services.audit import record_audit
from app.services.consent import evaluate_call_eligibility, recording_message
from app.schemas.candidates import StatusChangeRequest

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
# Start
# --------------------------------------------------------------------- #
def start_call(
    db: Session,
    payload: CallStartRequest,
    *,
    adapter: Optional[CallEngineAdapter] = None,
) -> tuple[Call, str]:
    """Start (and, in M1, immediately complete) a simulated screening call.

    Returns the persisted call plus the AI disclosure text that was delivered.
    """
    engine = adapter or get_call_adapter()

    if engine.name != "mock":
        raise ProviderError(
            "Only the simulated call engine is available in M1.",
            details={"provider": engine.name},
        )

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
        record_audit(
            db,
            entity_type="call",
            entity_id=0,
            action="call.blocked_by_consent",
            change_summary={"block_reasons": {"from": None, "to": eligibility.block_reasons}},
            entity_label=candidate.full_name,
            actor=payload.hr_operator,
        )
        # Commit before raising: get_db() rolls back on any exception, so an
        # uncommitted refusal record would be silently discarded. The refusal
        # must survive the 403 it describes.
        db.commit()
        # Do Not Contact is a distinct, unambiguous refusal.
        code = "do_not_contact" if candidate.do_not_contact else "consent_required"
        raise ConsentError(
            "The screening call was blocked by the consent checks.",
            code=code,
            details={
                "block_reasons": eligibility.block_reasons,
                "candidate_id": candidate.id,
                "application_id": application.id,
            },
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

    # --- 4. Refuse if a call is already in progress for this application ---
    running = db.scalars(
        select(Call).where(
            Call.application_id == application.id,
            Call.call_status.in_(
                [CallStatus.QUEUED.value, CallStatus.RINGING.value, CallStatus.IN_PROGRESS.value]
            ),
        )
    ).first()
    if running is not None:
        raise ConflictError(
            f"Call #{running.id} is already in progress for this application.",
            details={"active_call_id": running.id},
        )

    # --- 5. Create the call and snapshot permissions ---
    recording_permitted = eligibility.recording_allowed
    now = datetime.now(timezone.utc)

    call = Call(
        candidate_id=candidate.id,
        application_id=application.id,
        call_provider=engine.name,
        call_status=CallStatus.RINGING.value,
        started_at=now,
        ai_disclosure_status="disclosed",
        contact_permission_snapshot=eligibility.contact_permission.value,
        ai_processing_permission_snapshot=eligibility.ai_processing_permission.value,
        recording_permission_snapshot=eligibility.recording_permission.value,
        recording_status=(
            RecordingStatus.DISABLED.value
            if recording_permitted
            else RecordingStatus.NOT_PERMITTED.value
        ),
        screening_review_state=ScreeningReviewState.NOT_STARTED.value,
        is_simulated=True,
    )
    db.add(call)
    db.flush()

    record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.started",
        change_summary={
            "call_provider": {"from": None, "to": engine.name},
            "simulated": {"from": None, "to": True},
            "contact_permission": {"from": None, "to": eligibility.contact_permission.value},
            "recording_permission": {"from": None, "to": eligibility.recording_permission.value},
        },
        entity_label=_application_label(db, application),
        actor=payload.hr_operator,
    )

    # Move the application into "Calling".
    current_status = RecruitmentStatus(application.recruitment_status)
    if current_status is not RecruitmentStatus.CALLING:
        if RecruitmentStatus.CALLING in _allowed_from(current_status):
            change_status(
                db,
                application,
                StatusChangeRequest(status=RecruitmentStatus.CALLING),
                actor=payload.hr_operator,
            )

    # --- 6. Run the engine ---
    try:
        initiation = engine.initiate(
            candidate_name=candidate.full_name,
            candidate_phone=candidate.phone_number,
            job_title=job.title,
            recording_permitted=recording_permitted,
        )
        call.external_call_id = initiation.external_call_id
        call.call_status = CallStatus.IN_PROGRESS.value

        result = engine.run_conversation(
            external_call_id=initiation.external_call_id or f"mock-{call.id}",
            questions=[
                {
                    "field_key": q.field_key,
                    "question_text": q.question_text,
                    "display_order": q.display_order,
                }
                for q in questions
            ],
            candidate_name=candidate.full_name,
            job_title=job.title,
            step_delay_seconds=0.0,
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Simulated call engine failed for call %s", call.id)
        call.call_status = CallStatus.FAILED.value
        call.call_outcome = CallOutcome.FAILED.value
        call.ended_at = datetime.now(timezone.utc)
        call.duration_seconds = 0
        record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.failed",
            change_summary={"error": {"from": None, "to": str(exc)[:500]}},
            entity_label=candidate.full_name,
            actor=payload.hr_operator,
        )
        db.flush()
        raise ProviderError(
            "The simulated call engine failed. The call has been recorded as "
            "failed.",
            details={"call_id": call.id},
        ) from exc

    # --- 7. Persist transcript ---
    turns_payload = [
        {
            "index": turn.index,
            "speaker": turn.speaker,
            "text": turn.text,
            "at_seconds": turn.at_seconds,
        }
        for turn in result.turns
    ]
    transcript_text = result.transcript_text

    try:
        txt_path, json_path = storage.write_transcript(
            call.id, transcript_text, turns_payload
        )
        call.transcript_path = txt_path
    except OSError:
        logger.warning("Could not write transcript file for call %s", call.id)
        call.transcript_path = None

    call.transcript = transcript_text
    call.transcript_turns = turns_payload
    call.call_status = result.status.value
    call.call_outcome = result.outcome.value
    call.ended_at = datetime.now(timezone.utc)
    call.duration_seconds = result.duration_seconds
    call.ai_disclosure_status = result.ai_disclosure_status.value

    # --- 8. Recording artifact strictly gated on permission ---
    if recording_permitted:
        artifact_writer = getattr(engine, "recording_artifact_payload", None)
        payload_data = (
            artifact_writer(
                call_id=call.id,
                external_call_id=call.external_call_id or "",
                duration_seconds=result.duration_seconds,
            )
            if callable(artifact_writer)
            else None
        )
        if payload_data is not None:
            try:
                call.recording_path = storage.write_recording_placeholder(
                    call.id, payload_data
                )
                call.recording_status = RecordingStatus.AVAILABLE.value
            except OSError:
                logger.warning("Could not write recording placeholder for call %s", call.id)
                call.recording_status = RecordingStatus.FAILED.value
    else:
        # Explicitly no artifact. Nothing is written to storage.
        call.recording_status = RecordingStatus.NOT_PERMITTED.value
        call.recording_path = None
        logger.info(
            "Call %s: recording not permitted, no artifact written (candidate %s)",
            call.id,
            candidate.id,
        )

    # --- 9. Persist extracted answers ---
    for extracted in result.answers:
        question = next(
            (q for q in questions if q.field_key == extracted.field_key), None
        )
        db.add(
            ScreeningAnswer(
                call_id=call.id,
                question_id=question.id if question else None,
                field_key=extracted.field_key,
                question_text=extracted.question_text,
                display_order=extracted.display_order,
                original_answer=extracted.answer,
                hr_answer=None,
                confidence=extracted.confidence,
                evidence_reference=(
                    f"Transcript turn {extracted.evidence_turn_index}"
                    if extracted.evidence_turn_index is not None
                    else None
                ),
                evidence_turn_index=extracted.evidence_turn_index,
                review_status=ReviewStatus.PENDING.value,
            )
        )

    # --- 10. Move the application on, based on the outcome ---
    _apply_outcome_status(db, application, result.outcome, actor=payload.hr_operator)

    record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.completed",
        change_summary={
            "call_status": {"from": CallStatus.IN_PROGRESS.value, "to": result.status.value},
            "outcome": {"from": None, "to": result.outcome.value},
            "duration_seconds": {"from": None, "to": result.duration_seconds},
            "recording_status": {"from": None, "to": call.recording_status},
            "answer_count": {"from": None, "to": len(result.answers)},
        },
        entity_label=candidate.full_name,
        actor=payload.hr_operator,
    )

    db.flush()
    return call, initiation.disclosure_message


def _allowed_from(status: RecruitmentStatus) -> frozenset[RecruitmentStatus]:
    from app.services.applications import ALLOWED_TRANSITIONS

    return ALLOWED_TRANSITIONS.get(status, frozenset())


def _apply_outcome_status(
    db: Session,
    application: Application,
    outcome: CallOutcome,
    *,
    actor: str,
) -> None:
    """Move the application to the status implied by the call outcome."""
    mapping = {
        CallOutcome.SCREENING_COMPLETED: RecruitmentStatus.HR_REVIEW_PENDING,
        CallOutcome.PARTIAL_SCREENING: RecruitmentStatus.HR_REVIEW_PENDING,
        CallOutcome.CANDIDATE_NOT_INTERESTED: RecruitmentStatus.NOT_INTERESTED,
        CallOutcome.CALL_BACK_REQUESTED: RecruitmentStatus.CALL_BACK_REQUESTED,
        CallOutcome.NO_ANSWER: RecruitmentStatus.NO_ANSWER,
        CallOutcome.BUSY: RecruitmentStatus.BUSY,
        CallOutcome.FAILED: RecruitmentStatus.CALL_FAILED,
    }
    target = mapping.get(outcome)
    if target is None:
        return

    current = RecruitmentStatus(application.recruitment_status)
    if current is target:
        return
    from app.services.applications import can_transition

    allowed, _reason = can_transition(current, target)
    if not allowed:
        # Record the intent rather than forcing an illegal transition.
        record_audit(
            db,
            entity_type="application",
            entity_id=application.id,
            action="application.status_skipped",
            change_summary={
                "requested": {"from": None, "to": target.value},
                "current": {"from": None, "to": current.value},
            },
            entity_label=_application_label(db, application),
            actor=actor,
        )
        return

    change_status(db, application, StatusChangeRequest(status=target, reason=f"Call outcome: {outcome.label}"), actor=actor)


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
    """Never-ambiguous recording statement for the UI."""
    artifact_exists = call.recording_status == RecordingStatus.AVAILABLE.value
    return {
        "call_id": call.id,
        "recording_status": call.recording_status,
        "recording_permission_snapshot": call.recording_permission_snapshot,
        "artifact_exists": artifact_exists,
        "message": recording_message(call.recording_permission_snapshot, artifact_exists),
        "status_options": [status.value for status in RecordingStatus],
    }


def simulated_notice() -> str:
    return SIMULATED_NOTICE
