"""Shared schema building blocks."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ORMModel(BaseModel):
    """Base for schemas read directly from ORM objects."""

    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):
    """Simple offset/limit page envelope."""

    items: List[T]
    total: int
    limit: int
    offset: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total


class Message(BaseModel):
    """Generic acknowledgement payload."""

    message: str
    details: Optional[dict[str, Any]] = None


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Optional[Any] = None


class ErrorResponse(BaseModel):
    """Documented error envelope returned by every failing endpoint."""

    error: ErrorDetail


class HealthResponse(BaseModel):
    status: str
    app_name: str
    version: str
    environment: str
    database: str
    schema_version: int
    call_provider: str
    simulated_calls_only: bool
    authentication: str
    #: Whether the deployment may place a real call, and why not.
    #:
    #: Always populated so an operator cannot mistake a running instance for one
    #: that is cleared to dial. ``verdict`` is one of ``ready_for_controlled_test_call``,
    #: ``conditionally_ready`` or ``not_ready``; ``may_dial_automatically`` is
    #: always false, because a test call is placed by a person.
    call_readiness: dict = Field(default_factory=dict)
    timestamp: datetime


class EnumOption(BaseModel):
    value: str
    label: str


class MetadataResponse(BaseModel):
    """Enum vocabulary for the frontend — keeps labels in one place."""

    recruitment_statuses: List[EnumOption]
    job_statuses: List[EnumOption]
    employment_types: List[EnumOption]
    candidate_sources: List[EnumOption]
    call_statuses: List[EnumOption]
    call_outcomes: List[EnumOption]
    permission_statuses: List[EnumOption]
    review_statuses: List[EnumOption]
    recording_statuses: List[EnumOption]
    ai_disclosure_statuses: List[EnumOption]
    screening_review_states: List[EnumOption]
    default_screening_fields: List[EnumOption]

    # ---- M2 conversation facts, sourced from the single script definition ----
    disclosure_text: str = Field(
        default="",
        description=(
            "The exact AI disclosure the agent delivers. The UI must show this "
            "text rather than its own paraphrase, so HR acknowledges what the "
            "candidate will actually hear."
        ),
    )
    script_version: str = ""
    recording_enabled: bool = False
    provider_recording_suppression_verified: bool = False


class AuditEventOut(ORMModel):
    id: int
    entity_type: str
    entity_id: int
    action: str
    change_summary: dict[str, Any] = Field(default_factory=dict)
    entity_label: Optional[str] = None
    actor: str
    timestamp: datetime
