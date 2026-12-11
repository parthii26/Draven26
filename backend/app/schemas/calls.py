"""Call, transcript and screening-answer schemas."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.domain_enums import RecordingStatus, ReviewStatus
from app.schemas.common import ORMModel
from app.utils.normalization import clean_text


class TranscriptTurn(BaseModel):
    """One line of a simulated conversation.

    ``turn_index`` is the stable evidence reference stored on each screening
    answer, so an answer can be traced to the exact line it came from. ``index`` is
    kept as the M1 name for the same value; both are emitted so older clients keep
    working and new ones can rely on the reference that persists in the database.
    """

    index: int
    turn_index: Optional[int] = None
    speaker: str = Field(..., description="'ai_agent' | 'candidate' | 'system'")
    text: str
    at_seconds: float = 0.0


class CallStartRequest(BaseModel):
    """Start a simulated screening call.

    The backend re-checks every consent gate; the flags here are HR's explicit
    acknowledgements for this attempt and are not trusted as permission grants.
    """

    application_id: Optional[int] = Field(
        default=None,
        gt=0,
        description="Application to screen. Required unless candidate_id and job_id are given.",
    )
    candidate_id: Optional[int] = Field(default=None, gt=0)
    job_id: Optional[int] = Field(default=None, gt=0)

    ai_disclosure_acknowledged: bool = Field(
        default=False,
        description=(
            "HR confirms the AI disclosure step will be delivered at the start "
            "of the call. Required — a screening call cannot begin without it."
        ),
    )
    hr_operator: str = Field(default="local-hr-user", max_length=120)


class CallCompleteRequest(BaseModel):
    """Complete a running simulated call."""

    outcome_override: Optional[str] = Field(
        default=None,
        description="Force a specific outcome instead of the simulated one.",
    )
    hr_notes: Optional[str] = Field(default=None, max_length=4000)


class ScreeningAnswerOut(ORMModel):
    id: int
    call_id: int
    question_id: Optional[int] = None
    field_key: str
    question_text: str
    display_order: int

    original_answer: Optional[str] = None
    hr_answer: Optional[str] = None
    effective_answer: Optional[str] = None
    is_corrected: bool = False

    confidence: Optional[float] = None
    evidence_reference: Optional[str] = None
    evidence_turn_index: Optional[int] = None
    review_status: str
    hr_comment: Optional[str] = None

    corrected_at: Optional[datetime] = None
    updated_at: datetime


class AnswerCorrectionRequest(BaseModel):
    """HR correction of a single extracted answer.

    ``original_answer`` is deliberately absent: it cannot be set or changed
    through the API. It is written once when the call completes.
    """

    hr_answer: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Corrected answer. Send null to clear a previous correction.",
    )
    review_status: Optional[ReviewStatus] = None
    hr_comment: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("hr_answer", "hr_comment")
    @classmethod
    def _clean(cls, value: Optional[str]) -> Optional[str]:
        return clean_text(value)


class CallOut(ORMModel):
    id: int
    candidate_id: int
    application_id: int
    call_provider: str
    external_call_id: Optional[str] = None

    call_status: str
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None
    call_outcome: Optional[str] = None

    ai_disclosure_status: str
    contact_permission_snapshot: str
    ai_processing_permission_snapshot: str
    recording_permission_snapshot: str

    recording_status: str
    recording_path: Optional[str] = None

    transcript: Optional[str] = None
    transcript_path: Optional[str] = None

    screening_review_state: str
    reviewed_at: Optional[datetime] = None
    reviewed_by: Optional[str] = None

    is_simulated: bool
    hr_notes: Optional[str] = None

    # ---- M2 async lifecycle (read-only observability) ----
    reconciliation_state: Optional[str] = Field(
        default=None,
        description="'pending' until the provider's canonical result has been applied.",
    )
    reconciled_at: Optional[datetime] = None
    provider_disposition: Optional[str] = None
    failure_reason: Optional[str] = None
    termination_detail: Optional[str] = None
    ai_permission_withdrawn_at: Optional[datetime] = None
    blocked_reason: Optional[str] = None
    attempts: int = 0

    # ---- M2.5 provider identity & provenance (read-only) ----
    provider_workflow_id: Optional[str] = Field(
        default=None,
        description=(
            "The provider's workflow id, stored at dial time. Required to "
            "address the documented run-details route "
            "(/workflow/{workflow_id}/runs/{run_id})."
        ),
    )
    provider_payload_digest: Optional[str] = Field(
        default=None,
        description=(
            "SHA-256 of the canonical provider payload this result was derived "
            "from. Proves a stored screening corresponds to exactly one provider "
            "response."
        ),
    )
    provider_payload_fetched_at: Optional[datetime] = None
    dial_may_have_happened: bool = Field(
        default=False,
        description=(
            "A dial attempt ended without a confirmed outcome. The call will be "
            "reconciled rather than re-dialled."
        ),
    )

    created_at: datetime
    updated_at: datetime

    # Denormalised context for the UI.
    candidate_name: Optional[str] = None
    job_title: Optional[str] = None
    answer_count: int = 0
    corrected_answer_count: int = 0


class DisclosureSequence(BaseModel):
    """Which of the five mandated stages were actually reached.

    Reported as observed rather than as required: ``identity_confirmed`` is
    ``None`` when stage 3 was never reached, which is different from ``False``
    (reached, and the person was not the candidate).
    """

    identity_disclosed: bool = False
    processing_permission_asked: bool = False
    identity_confirmed: Optional[bool] = None
    vacancy_disclosed: bool = False
    screening_started: bool = False


class DisclosureRecording(BaseModel):
    """Recording state at the time of the call.

    ``available`` is always False in this build. ``permission_inferred_from_ai``
    is reported so a reviewer can see the forbidden inference was not made,
    rather than having to trust that nobody wrote it.
    """

    available: bool = False
    status: str = "disabled"
    permission_inferred_from_ai: bool = False


class CallDisclosureOut(BaseModel):
    """The versioned M3.0.1 disclosure and consent record, read-only.

    ``None`` on the call detail when a call predates this record — an absent
    record is reported as absent, never synthesised.
    """

    disclosure_version: str
    script_version: str
    provider: str
    ai_identity: dict
    ai_processing_permission: dict
    sequence: DisclosureSequence
    recording: DisclosureRecording
    is_real_consent: bool = False
    captured_at: Optional[str] = None


class ConsentEventOut(BaseModel):
    """One durable consent fact, read-only (M3.0.2).

    ``may_authorise_real_calling`` is always False in this build, and is present so
    a consumer can read the answer rather than infer it from
    ``event_type == "granted"``. A grant from a simulated source authorises
    nothing.
    """

    event_id: str
    event_type: str
    consent_outcome: str
    candidate_id: Optional[int] = None
    capture_method: str
    source: str
    disclosure_version: str
    script_version: str
    occurred_at: Optional[str] = None
    recorded_at: Optional[str] = None
    is_simulated: bool = True
    may_authorise_real_calling: bool = False
    context: dict = Field(default_factory=dict)


class ConsentTimeline(BaseModel):
    """The consent picture as the durable event log reports it.

    ``missing`` means no event was ever stored — which is *not* the same as
    "consent was not needed". A call with no events has no evidence of consent and
    must be treated as having none.
    """

    event_count: int = 0
    missing: bool = True
    granted: bool = False
    terminal_decision: Optional[str] = None
    may_begin_screening: bool = False
    may_authorise_real_calling: bool = False
    source: Optional[str] = None
    events: List[ConsentEventOut] = Field(default_factory=list)


class CallDetail(CallOut):
    transcript_turns: List[TranscriptTurn] = Field(default_factory=list)
    answers: List[ScreeningAnswerOut] = Field(default_factory=list)
    can_start_another_call: bool = False
    #: Read-only. There is no endpoint that accepts one of these back.
    disclosure: Optional[CallDisclosureOut] = None
    #: The durable consent event log, read-only (M3.0.2). There is no route that
    #: writes to it: events are recorded by the workflow, never submitted by a
    #: client. ``None`` when the request did not ask for it, so the default call
    #: detail stays the same size.
    consent: Optional[ConsentTimeline] = None


class CallStartResponse(BaseModel):
    """Returned when a call is **queued** (HTTP 202), not when it finishes.

    ``call.call_status`` is ``queued`` and ``call.transcript`` is empty here. The
    conversation has not happened yet — that is the point of the asynchronous
    redesign. Clients must poll ``poll_url`` rather than assume a result.
    """

    call: CallOut
    disclosure_message: str = Field(
        ...,
        description="Text HR must confirm was delivered to the candidate at the start.",
    )
    simulated_notice: str
    queued: bool = Field(
        default=True,
        description="Always true: the call has been durably queued, not executed.",
    )
    poll_url: str = Field(
        default="",
        description="Relative URL to poll for progress, e.g. '/calls/12'.",
    )


class CallCompleteResponse(BaseModel):
    call: CallOut
    answers: List[ScreeningAnswerOut] = Field(default_factory=list)
    simulated_notice: str
    recording_note: str = Field(
        ...,
        description="Explains whether a recording artifact was created and why.",
    )


class CallCancelRequest(BaseModel):
    reason: str = Field(
        default="Cancelled by the recruitment team.",
        max_length=500,
        description="Recorded on the call and in the audit trail.",
    )
    actor: str = Field(default="local-hr-user", max_length=120)


class CallReconcileResponse(BaseModel):
    """Result of forcing a reconciliation pass for one call."""

    call_id: int
    applied: bool
    reason: str
    retryable: bool = False
    simulated_notice: str


class CallReplayResponse(BaseModel):
    """Result of replaying stored webhook deliveries for one call."""

    call_id: int
    events_seen: int
    events_queued: int
    duplicates_skipped: int
    simulated_notice: str


class ReviewCompleteRequest(BaseModel):
    reviewed_by: str = Field(default="local-hr-user", max_length=120)
    hr_notes: Optional[str] = Field(default=None, max_length=4000)
    set_application_status: Optional[str] = Field(
        default=None,
        description="Optionally move the application to a new status on review.",
    )


class RecordingStatusInfo(BaseModel):
    """Never-ambiguous statement of recording availability for a call.

    ``permitted`` and ``artifact_exists`` are separate fields on purpose. In M2
    ``permitted`` may be true while ``artifact_exists`` is always false, because
    recording is switched off at the build level. The UI needs both facts to
    explain the situation instead of implying audio exists.
    """

    call_id: int
    recording_status: str
    recording_permission_snapshot: str
    artifact_exists: bool
    permitted: bool = False
    recording_enabled: bool = False
    provider_suppression_verified: bool = False
    message: str
    status_options: List[str] = Field(default_factory=list)


__all__ = [
    "AnswerCorrectionRequest",
    "CallCompleteRequest",
    "CallCompleteResponse",
    "CallDetail",
    "CallOut",
    "CallStartRequest",
    "CallStartResponse",
    "RecordingStatusInfo",
    "ReviewCompleteRequest",
    "ScreeningAnswerOut",
    "TranscriptTurn",
    "RecordingStatus",
]
