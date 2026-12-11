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
    CallJobKind,
    CallJobState,
    CallOutcome,
    CallStatus,
    CandidateSource,
    EmploymentType,
    EventProcessingState,
    ExtractionState,
    JobStatus,
    PermissionStatus,
    ReconciliationState,
    RecordingStatus,
    RecruitmentStatus,
    ReviewStatus,
    ScreeningReviewState,
    TranscriptState,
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

    # ---------- Asynchronous execution (M2) ----------
    #: Set when the *backend* refused to dial. Independent of outcome, because a
    #: refused call never had a conversation to have an outcome.
    blocked_reason: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    #: When the call reached its final state. Distinct from ``ended_at``, which
    #: describes the carrier call, because a blocked or withdrawn call may never
    #: have been connected.
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: True when retries were exhausted rather than the call finishing naturally.
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    #: How many times the worker tried to dial before giving up.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Why the call stopped, in a form the UI can explain. Populated for every
    #: terminal state so HR never sees a bare status.
    termination_detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # ---------- Reconciliation against the provider ----------
    reconciliation_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ReconciliationState.NOT_NEEDED.value
    )
    reconciled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Provider disposition exactly as reported, before mapping onto CallOutcome.
    provider_disposition: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)

    # ---------- Consent withdrawal (M2) ----------
    #: When the candidate withdrew AI-processing permission mid-call.
    ai_permission_withdrawn_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ---------- Dial safety (M2) ----------
    #: True when a dial attempt ended without a confirmed outcome, so the provider
    #: may already be ringing the candidate. A retry must reconcile rather than
    #: dial again: calling someone twice is a real harm and is invisible in logs.
    dial_may_have_happened: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    # ---------- Processing state ----------
    transcript_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=TranscriptState.PENDING.value
    )
    extraction_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ExtractionState.PENDING.value
    )

    # ---------- Provider identity & provenance (M2.5) ----------
    #: The provider's workflow id, stored at dial time.
    #:
    #: The documented run-details route is
    #: ``/api/v1/workflow/{workflow_id}/runs/{run_id}``. ``external_call_id``
    #: alone cannot address it, so without this column a live reconciliation is
    #: structurally impossible — which is what M2.4 found.
    provider_workflow_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    #: SHA-256 of the canonical provider payload the result was derived from.
    #: Lets an HR reviewer see that a stored screening corresponds to exactly one
    #: provider response, without keeping a second copy of candidate speech.
    provider_payload_digest: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True
    )
    #: A **redacted** copy of the canonical payload, kept for troubleshooting.
    #: Redaction strips tokens, keys, secrets and signed download URLs; the field
    #: is documented as diagnostic, never as a source of truth, and is never read
    #: back into the screening pipeline.
    provider_payload_snapshot: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    provider_payload_fetched_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    candidate: Mapped["Candidate"] = relationship(back_populates="calls")
    application: Mapped["Application"] = relationship(back_populates="calls")
    answers: Mapped[List["ScreeningAnswer"]] = relationship(
        back_populates="call",
        cascade="all, delete-orphan",
        order_by="ScreeningAnswer.display_order",
    )

    #: Durable work items for this call (dial, reconcile).
    jobs: Mapped[List["CallJob"]] = relationship(
        back_populates="call", cascade="all, delete-orphan", order_by="CallJob.id"
    )
    #: Lifecycle history — append-only record of every accepted state change.
    state_transitions: Mapped[List["CallStateTransition"]] = relationship(
        back_populates="call",
        cascade="all, delete-orphan",
        order_by="CallStateTransition.id",
    )
    #: Inbound provider notifications, retained for dedupe and forensics.
    events: Mapped[List["CallEvent"]] = relationship(
        back_populates="call", cascade="all, delete-orphan", order_by="CallEvent.id"
    )
    #: Normalised transcript lines, one row per turn.
    transcript_entries: Mapped[List["TranscriptEntry"]] = relationship(
        back_populates="call",
        cascade="all, delete-orphan",
        order_by="TranscriptEntry.turn_index",
    )

    __table_args__ = (
        Index("ix_calls_app_status", "application_id", "call_status"),
        # The reconciler scans for calls that are still active but old.
        Index("ix_calls_status_created", "call_status", "created_at"),
        # Fast lookup of a call by its provider run id during reconciliation.
        Index("ix_calls_external_id", "external_call_id"),
    )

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


# ===================================================================== #
# M2 — durable asynchronous execution
# ===================================================================== #
class CallJob(Base):
    """One unit of durable, retryable background work for a call.

    Why the database and not ``BackgroundTasks``
    --------------------------------------------
    ``BackgroundTasks`` runs inside the web process and is lost when it stops.
    A job row survives a restart, a crash, a redeploy and a machine reboot, and
    it is visible to HR ("this call is still queued because attempts=2").

    Claiming uses a single conditional ``UPDATE ... WHERE state='pending'``, so
    two workers can never pick up the same job: the loser's update matches zero
    rows and it moves on. No external broker, no extra dependency.
    """

    __tablename__ = "call_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    call_id: Mapped[int] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )

    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default=CallJobKind.DIAL.value
    )
    state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=CallJobState.PENDING.value, index=True
    )

    #: When the job may next be attempted. Doubles as ``run_after`` for backoff.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)

    #: Identifies the worker holding the claim; used to detect a stale claim
    #: left behind by a crashed process.
    locked_by: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    locked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    call: Mapped["Call"] = relationship(back_populates="jobs")

    __table_args__ = (
        Index("ix_call_jobs_claim", "state", "available_at"),
        # One dial job per call: re-queueing must not create a second dialler.
        Index("ix_call_jobs_call_kind", "call_id", "kind", unique=True),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<CallJob id={self.id} call={self.call_id} {self.kind} {self.state}>"


class CallStateTransition(Base):
    """Append-only history of accepted call state changes.

    ``Call.call_status`` is the current state; this table is how it got there.
    HR needs the trail ("it rang, was answered, then the candidate withdrew
    consent") and the reconciler needs it to prove it did not overwrite anything.
    """

    __tablename__ = "call_state_transitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    call_id: Mapped[int] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )

    from_state: Mapped[str] = mapped_column(String(24), nullable=False)
    to_state: Mapped[str] = mapped_column(String(24), nullable=False)
    #: Who or what caused it: ``hr``, ``worker``, ``webhook``, ``reconciler``.
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="worker")
    #: Human-readable explanation shown in the call timeline.
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    actor: Mapped[str] = mapped_column(String(120), nullable=False, default="system")

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    call: Mapped["Call"] = relationship(back_populates="state_transitions")

    __table_args__ = (Index("ix_call_transitions_call_time", "call_id", "occurred_at"),)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<CallStateTransition call={self.call_id} {self.from_state}->{self.to_state}>"


class CallEvent(Base):
    """One inbound provider notification, retained for dedupe and forensics.

    The webhook body is **never** trusted as the source of screening answers. It
    is stored here as evidence of what was received, and a separate reconciliation
    step fetches the canonical provider result.

    Deduplication is enforced by the database: ``UNIQUE(provider, event_key)``.
    A replayed delivery hits the constraint and is recorded as ``DUPLICATE``
    rather than applied twice.
    """

    __tablename__ = "call_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    #: Nullable: a notification for an unknown run is still retained, rejected,
    #: and auditable rather than silently dropped.
    call_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=True, index=True
    )

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Stable identity of this notification: provider run id + event type.
    event_key: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False, default="unknown")

    #: SHA-256 of the raw body, so a replay of *different* content under the same
    #: key is detectable.
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Whether the shared-secret header was valid. Never implies trust in content.
    signature_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Where the notification came from, for the audit trail (no PII).
    source_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    processing_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default=EventProcessingState.RECEIVED.value
    )
    processing_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: The raw body, retained verbatim for forensics. Contains no data Draven
    #: treats as authoritative.
    raw_body: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    call: Mapped[Optional["Call"]] = relationship(back_populates="events")

    __table_args__ = (
        UniqueConstraint("provider", "event_key", name="uq_call_events_provider_key"),
        Index("ix_call_events_state", "processing_state", "received_at"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<CallEvent id={self.id} key={self.event_key!r} {self.processing_state}>"


class TranscriptEntry(Base):
    """One normalised line of a call transcript.

    Promoted from the JSON array on ``Call.transcript_turns`` into rows so that
    ordering, duplicate prevention and per-turn evidence references are enforced
    by the database rather than by list position in a blob.

    ``UNIQUE(call_id, turn_index)`` is what makes ingestion idempotent: replaying
    the same canonical transcript cannot create a second copy of any line.
    """

    __tablename__ = "transcript_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    call_id: Mapped[int] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )

    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    #: ``ai_agent`` | ``candidate`` | ``system``
    speaker: Mapped[str] = mapped_column(String(20), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    #: Offset from the start of the call, in seconds.
    at_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    #: True when the line is agent speech that was actually rendered to audio.
    is_agent_speech: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    call: Mapped["Call"] = relationship(back_populates="transcript_entries")

    __table_args__ = (
        UniqueConstraint("call_id", "turn_index", name="uq_transcript_call_turn"),
        Index("ix_transcript_call_order", "call_id", "turn_index"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<TranscriptEntry call={self.call_id} turn={self.turn_index} {self.speaker}>"
