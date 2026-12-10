"""SQLAlchemy ORM models.

Dialect-neutral by design: JSON columns use ``sqlalchemy.JSON``, enum-like
columns are validated ``String``, and no SQLite-specific types or DDL are used.
The identical models create cleanly on SQLite (M1) and PostgreSQL (later).

Entity relationships
--------------------
::

    jobs ──1:N──> screening_questions
      │
      └──1:N──> applications <──N:1── candidates
                     │                  │
                     └──1:N──> calls <──┘
                                  │
                                  └──1:N──> screening_answers

    audit_events  — append-only, references any entity by (type, id)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.domain_enums import (
    AiDisclosureStatus,
    CallOutcome,
    CallStatus,
    CandidateSource,
    EmploymentType,
    JobStatus,
    PermissionStatus,
    RecordingStatus,
    RecruitmentStatus,
    ReviewStatus,
    ScreeningReviewState,
)


def utcnow() -> datetime:
    """Timezone-aware UTC now. Stored as UTC on every backend."""
    return datetime.now(timezone.utc)


class TimestampMixin:
    """Adds created/updated timestamps to a model."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


# ===================================================================== #
# Candidates
# ===================================================================== #
class Candidate(TimestampMixin, Base):
    """A person who may be screened for one or more jobs.

    Duplicate prevention uses two *normalised* keys — ``normalized_phone`` and
    ``normalized_email`` — each carrying a unique constraint. Normalisation and
    collision handling live in ``app.services.candidates``.
    """

    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ---------- Identity ----------
    full_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    phone_number: Mapped[str] = mapped_column(String(40), nullable=False)
    normalized_phone: Mapped[str] = mapped_column(
        String(32), nullable=False, unique=True, index=True
    )
    email: Mapped[Optional[str]] = mapped_column(String(254), nullable=True)
    normalized_email: Mapped[Optional[str]] = mapped_column(
        String(254), nullable=True, unique=True, index=True
    )

    # ---------- Profile ----------
    current_location: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    total_experience_years: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )
    relevant_experience_years: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )
    skills: Mapped[List[str]] = mapped_column(JSON, default=list, nullable=False)
    resume_file_name: Mapped[Optional[str]] = mapped_column(String(260), nullable=True)
    resume_file_path: Mapped[Optional[str]] = mapped_column(String(600), nullable=True)
    candidate_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default=CandidateSource.MANUAL.value
    )

    # ---------- Permissions (three-state; UNKNOWN is never "granted") ----------
    contact_permission: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )
    ai_processing_permission: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )
    recording_permission: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )
    permission_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    permission_recorded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ---------- Absolute blocks ----------
    do_not_contact: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    do_not_contact_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    do_not_contact_set_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ---------- Relationships ----------
    applications: Mapped[List["Application"]] = relationship(
        back_populates="candidate", cascade="all, delete-orphan", lazy="selectin"
    )
    calls: Mapped[List["Call"]] = relationship(
        back_populates="candidate", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_candidates_name_phone", "full_name", "normalized_phone"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Candidate id={self.id} name={self.full_name!r}>"


# ===================================================================== #
# Jobs
# ===================================================================== #
class Job(TimestampMixin, Base):
    """A vacancy that candidates can be screened against."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    title: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    department: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    required_skills: Mapped[List[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    required_experience_years: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True
    )
    location: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    employment_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default=EmploymentType.FULL_TIME.value
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=JobStatus.OPEN.value, index=True
    )

    # ---------- Relationships ----------
    screening_questions: Mapped[List["ScreeningQuestion"]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="ScreeningQuestion.display_order",
        lazy="selectin",
    )
    applications: Mapped[List["Application"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Job id={self.id} title={self.title!r}>"


# ===================================================================== #
# Screening questions
# ===================================================================== #
class ScreeningQuestion(TimestampMixin, Base):
    """A configurable screening question belonging to exactly one job.

    Questions are never shared between jobs: each vacancy defines its own set.
    """

    __tablename__ = "screening_questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    field_key: Mapped[str] = mapped_column(String(80), nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, index=True
    )
    help_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    job: Mapped["Job"] = relationship(back_populates="screening_questions")
    answers: Mapped[List["ScreeningAnswer"]] = relationship(back_populates="question")

    __table_args__ = (
        UniqueConstraint("job_id", "field_key", name="uq_screening_questions_job_key"),
        Index("ix_screening_questions_job_order", "job_id", "display_order"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ScreeningQuestion id={self.id} job={self.job_id} key={self.field_key!r}>"


# ===================================================================== #
# Applications
# ===================================================================== #
class Application(TimestampMixin, Base):
    """Links a candidate to a job and carries the recruitment status."""

    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    candidate_id: Mapped[int] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )

    recruitment_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=RecruitmentStatus.NEW.value, index=True
    )
    hr_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    #: Mirrors the latest call's review state for fast dashboard queries.
    screening_review_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ScreeningReviewState.NOT_STARTED.value
    )

    status_changed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    candidate: Mapped["Candidate"] = relationship(back_populates="applications")
    job: Mapped["Job"] = relationship(back_populates="applications")
    calls: Mapped[List["Call"]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="Call.id",
    )

    __table_args__ = (
        UniqueConstraint(
            "candidate_id", "job_id", name="uq_applications_candidate_job"
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<Application id={self.id} cand={self.candidate_id} "
            f"job={self.job_id} status={self.recruitment_status!r}>"
        )


# ===================================================================== #
# Calls
# ===================================================================== #
class Call(TimestampMixin, Base):
    """One screening call attempt.

    M1 populates this exclusively through ``MockDograhAdapter``; the
    ``call_provider`` column records which engine produced it so a future real
    integration is distinguishable in the data.

    Consent snapshots are captured **at call initiation** and never rewritten
    afterwards, so the recorded basis for a call cannot be retroactively altered
    by a later permission change.
    """

    __tablename__ = "calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    candidate_id: Mapped[int] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, index=True
    )
    application_id: Mapped[int] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # ---------- Provider ----------
    call_provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="mock"
    )
    #: Provider-side run id. In M1 the mock engine writes a synthetic
    #: ``mock-<timestamp>-<seed>`` value; a real provider writes its own id.
    external_call_id: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    # ---------- Lifecycle ----------
    call_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=CallStatus.QUEUED.value, index=True
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    duration_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    call_outcome: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # ---------- Consent snapshot (immutable after insert) ----------
    ai_disclosure_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AiDisclosureStatus.PENDING.value
    )
    contact_permission_snapshot: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )
    ai_processing_permission_snapshot: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )
    recording_permission_snapshot: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )

    # ---------- Recording ----------
    recording_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=RecordingStatus.DISABLED.value
    )
    recording_path: Mapped[Optional[str]] = mapped_column(String(600), nullable=True)

    # ---------- Transcript ----------
    transcript: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    transcript_path: Mapped[Optional[str]] = mapped_column(String(600), nullable=True)
    #: Structured transcript: [{"index", "speaker", "text", "at_seconds"}].
    transcript_turns: Mapped[List[dict]] = mapped_column(
        JSON, default=list, nullable=False
    )

    # ---------- Review ----------
    screening_review_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ScreeningReviewState.NOT_STARTED.value
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    #: Prominent, non-removable marker so a call can never be mistaken for real.
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    hr_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    candidate: Mapped["Candidate"] = relationship(back_populates="calls")
    application: Mapped["Application"] = relationship(back_populates="calls")
    answers: Mapped[List["ScreeningAnswer"]] = relationship(
        back_populates="call",
        cascade="all, delete-orphan",
        order_by="ScreeningAnswer.display_order",
    )

    __table_args__ = (Index("ix_calls_app_status", "application_id", "call_status"),)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Call id={self.id} status={self.call_status!r} simulated={self.is_simulated}>"


# ===================================================================== #
# Screening answers
# ===================================================================== #
class ScreeningAnswer(Base):
    """A single extracted screening answer, with HR correction preserved alongside.

    ``original_answer`` is **write-once**. HR corrections go to ``hr_answer``;
    the original extraction is never overwritten or deleted. Enforced in the
    service layer and asserted by the test suite.
    """

    __tablename__ = "screening_answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    call_id: Mapped[int] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("screening_questions.id", ondelete="SET NULL"), nullable=True
    )

    #: Question snapshot, so answers remain readable if the question is edited.
    field_key: Mapped[str] = mapped_column(String(80), nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    #: The AI extraction as produced. Never mutated after insert.
    original_answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    #: HR's correction, when provided.
    hr_answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    #: Human-readable pointer into the transcript, e.g. "turn 7".
    evidence_reference: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence_turn_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    review_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ReviewStatus.PENDING.value, index=True
    )
    hr_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    corrected_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    call: Mapped["Call"] = relationship(back_populates="answers")
    question: Mapped[Optional["ScreeningQuestion"]] = relationship(
        back_populates="answers"
    )

    __table_args__ = (
        UniqueConstraint("call_id", "field_key", name="uq_screening_answers_call_key"),
    )

    @property
    def effective_answer(self) -> Optional[str]:
        """HR's answer when present, otherwise the original extraction."""
        return self.hr_answer if self.hr_answer is not None else self.original_answer

    @property
    def is_corrected(self) -> bool:
        return self.hr_answer is not None

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ScreeningAnswer id={self.id} call={self.call_id} key={self.field_key!r}>"


# ===================================================================== #
# Audit events
# ===================================================================== #
class AuditEvent(Base):
    """Append-only audit trail.

    Written for every material state change: candidate create/update, consent
    change, do-not-contact toggle, status transition, call start/finish, answer
    correction, import, export.
    """

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    entity_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(60), nullable=False, index=True)

    #: {"field": {"from": ..., "to": ...}} for updates; free-form for others.
    change_summary: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    #: Denormalised context for readability in the UI.
    entity_label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    actor: Mapped[str] = mapped_column(
        String(120), nullable=False, default="local-hr-user"
    )

    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    __table_args__ = (
        Index("ix_audit_entity", "entity_type", "entity_id", "timestamp"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AuditEvent {self.entity_type}:{self.entity_id} {self.action}>"
