"""Call, transcript and screening-answer schemas."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.domain_enums import RecordingStatus, ReviewStatus
from app.schemas.common import ORMModel
from app.utils.normalization import clean_text


class TranscriptTurn(BaseModel):
    """One line of a simulated conversation."""

    index: int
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

    created_at: datetime
    updated_at: datetime

    # Denormalised context for the UI.
    candidate_name: Optional[str] = None
    job_title: Optional[str] = None
    answer_count: int = 0
    corrected_answer_count: int = 0


class CallDetail(CallOut):
    transcript_turns: List[TranscriptTurn] = Field(default_factory=list)
    answers: List[ScreeningAnswerOut] = Field(default_factory=list)
    can_start_another_call: bool = False


class CallStartResponse(BaseModel):
    """Returned when a simulated call is created."""

    call: CallOut
    disclosure_message: str = Field(
        ...,
        description="Text HR must confirm was delivered to the candidate at the start.",
    )
    simulated_notice: str


class CallCompleteResponse(BaseModel):
    call: CallOut
    answers: List[ScreeningAnswerOut] = Field(default_factory=list)
    simulated_notice: str
    recording_note: str = Field(
        ...,
        description="Explains whether a recording artifact was created and why.",
    )


class ReviewCompleteRequest(BaseModel):
    reviewed_by: str = Field(default="local-hr-user", max_length=120)
    hr_notes: Optional[str] = Field(default=None, max_length=4000)
    set_application_status: Optional[str] = Field(
        default=None,
        description="Optionally move the application to a new status on review.",
    )


class RecordingStatusInfo(BaseModel):
    """Never-ambiguous statement of recording availability for a call."""

    call_id: int
    recording_status: str
    recording_permission_snapshot: str
    artifact_exists: bool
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
