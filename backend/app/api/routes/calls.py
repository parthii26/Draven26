"""Screening call endpoints (simulated engine only in M1)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import serialise_answer, serialise_call
from app.config import settings
from app.db import get_db
from app.domain_enums import CallJobKind
from app.models import CallEvent
from app.schemas.calls import (
    AnswerCorrectionRequest,
    CallCancelRequest,
    CallCompleteResponse,
    CallDetail,
    CallOut,
    CallReconcileResponse,
    CallReplayResponse,
    CallStartRequest,
    CallStartResponse,
    RecordingStatusInfo,
    ReviewCompleteRequest,
    ScreeningAnswerOut,
    TranscriptTurn,
)
from app.schemas.common import Page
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
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a screening call (returns before the call happens)",
    responses={
        202: {"description": "The call is queued. Poll GET /calls/{id} for progress."},
        403: {"description": "Consent gate refused, or candidate is Do Not Contact"},
        409: {"description": "A call is already active, or the job has no questions"},
        422: {"description": "AI disclosure not acknowledged"},
    },
)
def start_call(
    payload: CallStartRequest, db: Session = Depends(get_db)
) -> CallStartResponse:
    """Create a screening call and queue it. **This returns immediately.**

    M1 ran the whole conversation inside this request because the mock engine
    was instantaneous. A real call lasts minutes, so the request now only does
    the parts that must happen before a call can exist:

    1. the consent gate, evaluated in backend code;
    2. the HR acknowledgement of the AI disclosure;
    3. a durable queue entry that survives a restart.

    The call is returned in status ``queued`` with no transcript. Poll
    ``GET /calls/{id}`` (or, in the UI, the call detail page) until it finishes.

    The consent gate refuses with **403** when ``do_not_contact`` is set, or when
    contact or AI-processing permission is not granted. An unacknowledged
    disclosure is **422**. A job with no active questions is **409**.

    Recording is disabled for all of M2, so no call can create an audio artifact
    whatever the candidate's recording permission says.
    """
    call, disclosure = service.start_call(db, payload)

    data = serialise_call(db, call)
    return CallStartResponse(
        call=CallOut.model_validate(data),
        disclosure_message=disclosure,
        simulated_notice=service.simulated_notice(),
        queued=True,
        poll_url=f"/calls/{call.id}",
    )


def _detail(db: Session, call_id: int) -> dict:
    """Build the full call detail payload (status, transcript, answers, consent).

    Extracted so the detail endpoint and the cancel/reconcile routes cannot drift
    apart — a cancel response that omitted the transcript, for example, would be a
    different shape from a plain GET for no reason.
    """
    from app.services.consent import evaluate_call_eligibility

    call = service.get_call(db, call_id)
    data = serialise_call(db, call)

    answers = service.list_answers(db, call_id)
    data["answers"] = [serialise_answer(answer) for answer in answers]
    data["transcript_turns"] = [
        TranscriptTurn(
            index=turn.get("index", position),
            turn_index=turn.get("turn_index", turn.get("index", position)),
            speaker=turn.get("speaker", "system"),
            text=turn.get("text", ""),
            at_seconds=float(turn.get("at_seconds") or 0.0),
        )
        for position, turn in enumerate(call.transcript_turns or [])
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

    # Read-only disclosure record. ``None`` when the call predates M3.0.1 rather
    # than a synthesised default, because a fabricated record would assert a
    # consent event nobody observed.
    from app.services import disclosures as disclosure_service

    record = disclosure_service.disclosure_for(db, call_id)
    data["disclosure"] = disclosure_service.serialise_disclosure(record)

    # The durable consent event log, read-only, derived from the events rather than
    # from the transcript (M3.0.2). ``missing`` is reported honestly when no event
    # exists, and no route accepts an event from a client.
    from app.services import consent_events as consent_event_service

    data["consent"] = consent_event_service.summary_for(db, call_id)

    return data


@router.get(
    "/{call_id}", response_model=CallDetail, summary="Get a call with transcript and answers"
)
def get_call(call_id: int, db: Session = Depends(get_db)) -> CallDetail:
    """Return everything the HR review screen needs for one call."""
    return CallDetail(**_detail(db, call_id))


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


@router.post(
    "/{call_id}/cancel",
    response_model=CallDetail,
    summary="Cancel an active call",
    responses={409: {"description": "The call has already finished"}},
)
def cancel_call(
    call_id: int, payload: CallCancelRequest, db: Session = Depends(get_db)
) -> CallDetail:
    """Cancel an active call and stop any pending work.

    Queued jobs are cancelled *before* the provider is asked to stop, so a worker
    cannot dial a call that HR has just cancelled. Cancelling a finished call is
    refused with **409** rather than silently ignored.
    """
    service.cancel_call(db, call_id, reason=payload.reason, actor=payload.actor)
    db.commit()
    return CallDetail(**_detail(db, call_id))


@router.post(
    "/{call_id}/reconcile",
    response_model=CallReconcileResponse,
    summary="Fetch the canonical provider result now",
)
def reconcile_call(call_id: int, db: Session = Depends(get_db)) -> CallReconcileResponse:
    """Force a reconciliation pass for one call.

    This is what the worker does automatically; exposing it lets HR recover a
    call whose notification never arrived, and lets an operator re-fetch after a
    transient provider failure. It cannot be used to *invent* a result: the
    outcome always comes from the provider's authenticated API.
    """
    from app.adapters.mock_dograh import get_call_adapter
    from app.services import reconciliation

    call = service.get_call(db, call_id)
    result = reconciliation.reconcile_call(
        db,
        get_call_adapter(),
        call,
        source="manual",
        actor="local-hr-user",
        transcript_fetch_enabled=settings.transcript_fetch_enabled,
        transcript_allowed_hosts=settings.transcript_allowed_hosts,
    )
    db.commit()
    return CallReconcileResponse(
        call_id=call_id,
        applied=result.applied,
        reason=result.reason,
        retryable=result.retryable,
        simulated_notice=service.simulated_notice(),
    )


@router.post(
    "/{call_id}/replay-webhooks",
    response_model=CallReplayResponse,
    summary="Replay stored notifications for a call",
)
def replay_webhooks(call_id: int, db: Session = Depends(get_db)) -> CallReplayResponse:
    """Re-queue reconciliation for every stored notification on a call.

    Used to demonstrate replay protection: replaying the same deliveries twice
    cannot change the outcome, because the first pass already applied it and
    terminal states absorb later events.
    """
    from app.services import call_jobs as job_service

    call = service.get_call(db, call_id)
    events = list(
        db.query(CallEvent)
        .filter(CallEvent.call_id == call.id)
        .order_by(CallEvent.id)
        .all()
    )

    queued = 0
    duplicates = 0
    for event in events:
        if event.processing_state in {"duplicate", "rejected"}:
            duplicates += 1
            continue
        job_service.enqueue_call_job(db, call.id, kind=CallJobKind.RECONCILE)
        queued += 1

    db.commit()
    return CallReplayResponse(
        call_id=call_id,
        events_seen=len(events),
        events_queued=queued,
        duplicates_skipped=duplicates,
        simulated_notice=service.simulated_notice(),
    )
