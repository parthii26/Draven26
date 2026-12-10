"""Screening call endpoints (simulated engine only in M1)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import serialise_answer, serialise_call
from app.db import get_db
from app.domain_enums import ReviewStatus
from app.schemas.calls import (
    AnswerCorrectionRequest,
    CallCompleteResponse,
    CallDetail,
    CallOut,
    CallStartRequest,
    CallStartResponse,
    RecordingStatusInfo,
    ReviewCompleteRequest,
    ScreeningAnswerOut,
    TranscriptTurn,
)
from app.schemas.common import Message, Page
from app.services import calls as service

router = APIRouter(prefix="/calls", tags=["calls"])


@router.get("", response_model=Page[CallOut], summary="List calls")
def list_calls(
    db: Session = Depends(get_db),
    candidate_id: Optional[int] = Query(default=None),
    application_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> Page[CallOut]:
    items, total = service.list_calls(
        db,
        candidate_id=candidate_id,
        application_id=application_id,
        limit=limit,
        offset=offset,
    )
    return Page[CallOut](
        items=[serialise_call(db, call) for call in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/start",
    response_model=CallStartResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a simulated screening call",
    responses={
        403: {"description": "Consent gate refused, or candidate is Do Not Contact"},
        409: {"description": "A call is already in progress"},
        422: {"description": "AI disclosure not acknowledged, or job has no questions"},
    },
)
def start_call(
    payload: CallStartRequest, db: Session = Depends(get_db)
) -> CallStartResponse:
    """Run a simulated screening call end to end.

    The consent gate is evaluated **in backend code** before any call record is
    created:

    * ``do_not_contact`` or a ``do_not_contact`` application status → **403**
    * contact permission not granted → **403**
    * AI-processing permission not granted → **403**
    * AI disclosure not acknowledged → **422**
    * no active screening questions → **409/422**

    Recording is a separate decision: when recording permission is not granted
    the call still proceeds, but **no recording artifact is created**.
    """
    call, disclosure = service.start_call(db, payload)

    data = serialise_call(db, call)
    return CallStartResponse(
        call=CallOut.model_validate(data),
        disclosure_message=disclosure,
        simulated_notice=service.simulated_notice(),
    )


@router.get("/{call_id}", response_model=CallDetail, summary="Get a call with transcript and answers")
def get_call(call_id: int, db: Session = Depends(get_db)) -> CallDetail:
    from app.services.consent import evaluate_call_eligibility

    call = service.get_call(db, call_id)
    data = serialise_call(db, call)

    answers = service.list_answers(db, call_id)
    data["answers"] = [serialise_answer(answer) for answer in answers]
    data["transcript_turns"] = [
        TranscriptTurn(**turn) for turn in (call.transcript_turns or [])
    ]

    from app.models import Application, Candidate

    candidate = db.get(Candidate, call.candidate_id)
    application = db.get(Application, call.application_id)
    if candidate is not None and application is not None:
        eligibility = evaluate_call_eligibility(
            do_not_contact=candidate.do_not_contact,
            contact_permission=candidate.contact_permission,
            ai_processing_permission=candidate.ai_processing_permission,
            recording_permission=candidate.recording_permission,
            application_status=application.recruitment_status,
        )
        data["can_start_another_call"] = eligibility.allowed
    else:
        data["can_start_another_call"] = False

    return CallDetail(**data)


@router.post(
    "/{call_id}/complete",
    response_model=CallCompleteResponse,
    summary="Complete a simulated call (no-op when already finished)",
)
def complete_call(
    call_id: int, db: Session = Depends(get_db)
) -> CallCompleteResponse:
    """Return the finished call.

    In M1 the mock engine completes synchronously inside ``POST /calls/start``,
    so this endpoint exists to make the workflow explicit and to serve clients
    that poll for completion. It is idempotent.
    """
    call = service.get_call(db, call_id)
    answers = service.list_answers(db, call_id)
    data = serialise_call(db, call)

    info = service.recording_info(call)
    return CallCompleteResponse(
        call=CallOut.model_validate(data),
        answers=[ScreeningAnswerOut.model_validate(serialise_answer(a)) for a in answers],
        simulated_notice=service.simulated_notice(),
        recording_note=info["message"],
    )


@router.get(
    "/{call_id}/transcript",
    summary="Get the simulated call transcript",
)
def get_transcript(call_id: int, db: Session = Depends(get_db)) -> dict:
    call = service.get_call(db, call_id)
    return {
        "call_id": call.id,
        "is_simulated": True,
        "simulated_notice": service.simulated_notice(),
        "call_status": call.call_status,
        "call_outcome": call.call_outcome,
        "duration_seconds": call.duration_seconds,
        "transcript": call.transcript,
        "turns": call.transcript_turns or [],
        "transcript_path": call.transcript_path,
    }


@router.get(
    "/{call_id}/recording-status",
    response_model=RecordingStatusInfo,
    summary="Explain recording availability for a call",
)
def get_recording_status(
    call_id: int, db: Session = Depends(get_db)
) -> RecordingStatusInfo:
    """State plainly whether a recording artifact exists, and why or why not."""
    call = service.get_call(db, call_id)
    return RecordingStatusInfo(**service.recording_info(call))


@router.get(
    "/{call_id}/answers",
    response_model=list[ScreeningAnswerOut],
    summary="List a call's extracted screening answers",
)
def list_answers(
    call_id: int, db: Session = Depends(get_db)
) -> list[ScreeningAnswerOut]:
    answers = service.list_answers(db, call_id)
    return [ScreeningAnswerOut.model_validate(serialise_answer(a)) for a in answers]


@router.patch(
    "/answers/{answer_id}",
    response_model=ScreeningAnswerOut,
    summary="Correct a screening answer (original answer preserved)",
)
def correct_answer(
    answer_id: int, payload: AnswerCorrectionRequest, db: Session = Depends(get_db)
) -> ScreeningAnswerOut:
    """Record HR's correction.

    ``original_answer`` cannot be modified through the API. The correction is
    stored in ``hr_answer`` alongside the untouched AI extraction, and an audit
    event is written.
    """
    answer = service.correct_answer(
        db,
        answer_id,
        hr_answer=payload.hr_answer,
        review_status=payload.review_status,
        hr_comment=payload.hr_comment,
    )
    return ScreeningAnswerOut.model_validate(serialise_answer(answer))


@router.post(
    "/{call_id}/review",
    response_model=CallOut,
    summary="Mark a call's screening as reviewed",
)
def complete_review(
    call_id: int, payload: ReviewCompleteRequest, db: Session = Depends(get_db)
) -> CallOut:
    call = service.complete_review(
        db,
        call_id,
        reviewed_by=payload.reviewed_by,
        hr_notes=payload.hr_notes,
        set_application_status=payload.set_application_status,
    )
    return CallOut.model_validate(serialise_call(db, call))
