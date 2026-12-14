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
    event as sa_event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.domain_enums import (
    AiDisclosureStatus,
    CallJobKind,
    CallJobState,
    CallStatus,
    CandidateSource,
    ConsentCaptureMethod,
    ConsentEventSource,
    ConsentEventType,
    EmploymentType,
    EventProcessingState,
    ExtractionState,
    JobStatus,
    PermissionStatus,
    ProcessingConsentOutcome,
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
    #: Per-call operational context the provider path needs but that is not part of
    #: the screening record: the consent-gate secret for a Vobiz call, the gateway
    #: transfer id, and anything else the telephony layer must remember between the
    #: dial and the DTMF webhook. JSON rather than a column per field, because this
    #: is plumbing that changes with the provider, not data an HR reader consults.
    #:
    #: **Never holds a credential or key material.** The consent-gate secret is a
    #: random per-call nonce, single-use and worthless after the call ends; it is
    #: kept here so the webhook can be authenticated against this specific call.
    provider_context: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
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
    #: The M3.0.1 disclosure and consent record. One per call, deleted with it.
    #:
    #: ``uselist=False`` on a ``unique`` foreign key rather than a
    #: ``one-to-one`` cascade marker: the constraint is on the column, which is
    #: what actually prevents a second row, so the relationship only has to
    #: describe the shape.
    disclosure: Mapped[Optional["CallDisclosure"]] = relationship(
        back_populates="call",
        cascade="all, delete-orphan",
        uselist=False,
    )

    #: Append-only consent events (M3.0.2). Ordered by insertion so an audit reads
    #: the conversation in the order it happened, which is what makes the
    #: pre-consent ordering invariant checkable from the event log alone.
    consent_events: Mapped[List["ConsentEvent"]] = relationship(
        back_populates="call",
        cascade="all, delete-orphan",
        order_by="ConsentEvent.id",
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

# ===================================================================== #
# Disclosure contract (M3.0.1)
# ===================================================================== #
#: The version of the disclosure script and consent contract this build speaks.
#:
#: Bumping it is a deliberate act: an HR reviewer reading an old call must be able
#: to see which wording the candidate actually heard, and a compliance audit needs
#: to know whether a stored grant was captured under the current obligation or an
#: earlier one. Storing the version *on the record* rather than reading a constant
#: at display time is what makes that possible — a constant would silently
#: re-label every historical call after a wording change.
DISCLOSURE_VERSION = "draven-disclosure-1.0.0"

#: Bumped whenever stage texts change. Separate from DISCLOSURE_VERSION so a
#: script change can be tracked without pretending the contract changed.
DISCLOSURE_SCRIPT_VERSION = "m3.0-stage-4"


class CallDisclosure(Base):
    """The disclosure and consent record for one call — immutable once written.

    Why a separate record rather than columns on ``Call``
    ----------------------------------------------------
    ``Call`` already carries a consent snapshot, but it is a *snapshot of the
    candidate's stored permissions at dial time*. Those columns answer "was this
    person permitted to be called?" and they are legitimately overwritten as an
    application progresses. They cannot answer the different question a compliance
    audit asks: **what exactly was this person told, in what order, and what did
    they say in reply?**

    Four concrete things the snapshot cannot express, each of which an audit
    needs:

    1. **Order.** The mandate fixes the sequence — identity disclosure, then
       processing permission, then identity confirmation, then the vacancy, then
       screening. Whether that order was followed is a property of a transcript,
       not of a permission flag.
    2. **Timing.** When permission was granted, not merely that the candidate had
       previously consented to being contacted.
    3. **How.** A spoken grant and a keypress are different evidence with different
       weight. Recording which one applies is the difference between evidence and
       an assertion.
    4. **Recording state at the time.** Recording is disabled, and the record must
       show it was unavailable *and* that no permission was inferred from the
       candidate's AI-processing grant.

    One row per call. ``UNIQUE(call_id)`` rather than an append-only log: the
    consent decision for a call is a single fact, and a second row would create
    two answers to one question. Corrections go to a new call, not a new row.

    Recording
    ---------
    ``recording_available`` is hard False and ``recording_status`` cannot be
    anything but a disabled state while the build-level switch is off. The
    ``recording_permission_inferred_from_ai`` column exists purely so that the
    forbidden inference is *visibly* False: a reviewer can check it rather than
    having to trust that nobody wrote that code.
    """

    __tablename__ = "call_disclosures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    call_id: Mapped[int] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    #: Denormalised so a disclosure can be verified against a candidate even if
    #: the call row is being read through a different path. Consent is tied to
    #: both the call and the person; storing both makes the tie checkable.
    candidate_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True, index=True
    )

    # ---- 1. AI identity disclosure --------------------------------- #
    #: The status the engine reported for the identity disclosure itself.
    disclosure_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AiDisclosureStatus.UNKNOWN.value
    )
    #: The exact words spoken. Stored verbatim rather than reconstructed from a
    #: template: the template will change, and the record must not.
    disclosure_text: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # ---- 2. AI processing permission ------------------------------- #
    consent_outcome: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=ProcessingConsentOutcome.NOT_ASKED.value,
        index=True,
    )
    #: When the candidate granted or refused. Distinct from ``captured_at``, which
    #: is when the record was written.
    consent_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    capture_method: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ConsentCaptureMethod.TEST_DOUBLE.value
    )
    #: The permission text the candidate heard.
    consent_text: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # ---- 3-5. Sequence and outcome --------------------------------- #
    #: Whether identity was confirmed, and as whom. ``None`` means it was never
    #: reached, which is different from "confirmed as not the candidate".
    identity_confirmed: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    #: True only when the vacancy was actually named to this person. Must be False
    #: for every wrong-person and refused call; asserted in the tests.
    vacancy_disclosed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: True when screening questions were asked. Requires a grant *and* a confirmed
    #: identity, and the tests check that invariant rather than the call sites.
    screening_started: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The call outcome this record accounts for, for joins without a second read.
    call_outcome: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # ---- Recording availability ------------------------------------ #
    #: Always False in this milestone: recording is disabled at build level.
    recording_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: What the call recorded about recording. Only disabled states are legal.
    recording_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=RecordingStatus.DISABLED.value
    )
    #: Structurally False. Present so the forbidden inference is auditable.
    recording_permission_inferred_from_ai: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    # ---- Versioning ------------------------------------------------ #
    disclosure_version: Mapped[str] = mapped_column(
        String(40), nullable=False, default=DISCLOSURE_VERSION
    )
    script_version: Mapped[str] = mapped_column(
        String(40), nullable=False, default=DISCLOSURE_SCRIPT_VERSION
    )
    #: Which engine produced the call. ``mock`` for every row this build writes.
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="mock")

    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    call: Mapped["Call"] = relationship(back_populates="disclosure")

    # ---- Invariants ------------------------------------------------ #
    def problems(self) -> List[str]:
        """Every way this record violates the consent contract. Empty is valid.

        Implemented as a method rather than as database CHECK constraints on
        purpose: SQLite's ``ALTER TABLE`` cannot add a constraint to an existing
        table, so a CHECK would apply on fresh databases and silently not on
        upgraded ones. A checked method behaves identically everywhere, and
        ``app/services/disclosures.py`` refuses to persist a record with problems.
        """
        found: List[str] = []
        outcome = ProcessingConsentOutcome(self.consent_outcome)
        capture = ConsentCaptureMethod(self.capture_method)

        if not self.disclosure_text.strip():
            found.append("the identity disclosure text was not recorded.")
        if not self.consent_text.strip():
            found.append("the permission-request text was not recorded.")

        # Ordering: nothing beyond stage 2 may have happened without a grant.
        if self.vacancy_disclosed and not outcome.permits_vacancy_disclosure:
            found.append(
                f"the vacancy was disclosed with consent outcome {outcome.value!r}; "
                "only an explicit grant permits naming the role."
            )
        if self.screening_started and not outcome.is_permission:
            found.append(
                f"screening started with consent outcome {outcome.value!r}; only a "
                "grant permits screening."
            )
        if self.screening_started and self.identity_confirmed is not True:
            found.append(
                "screening started without a confirmed identity, so the candidate "
                "was never established as the person on the line."
            )
        if self.vacancy_disclosed and self.identity_confirmed is not True:
            found.append(
                "the vacancy was disclosed before identity confirmation, which "
                "reveals the role to whoever answered."
            )
        if outcome is ProcessingConsentOutcome.WRONG_PERSON and self.vacancy_disclosed:
            found.append("the vacancy was disclosed to someone who is not the candidate.")

        # Permission requires a grant, and a grant requires a timestamp.
        if outcome.is_permission and self.consent_timestamp is None:
            found.append(
                "consent was granted but no consent timestamp was recorded, so the "
                "grant cannot be placed in time."
            )

        # Recording: never available, never inferred, and never a granted status.
        if self.recording_available:
            found.append(
                "recording is marked available, but it is disabled end to end in "
                "this build."
            )
        if self.recording_status == RecordingStatus.AVAILABLE.value:
            found.append(
                "recording status is 'available' while recording is disabled."
            )
        if self.recording_permission_inferred_from_ai:
            found.append(
                "recording permission was inferred from AI-processing permission. "
                "They are separate decisions and this inference is forbidden."
            )

        # A method that could claim to be real consent while simulated would make
        # every grant ambiguous, so an uninterpretable value is a problem too.
        if not isinstance(capture, ConsentCaptureMethod):
            found.append(f"capture method {self.capture_method!r} is not recognised.")
        return found

    @property
    def is_valid(self) -> bool:
        return not self.problems()

    @property
    def is_real_consent(self) -> bool:
        """Whether this record reflects a real candidate's real decision.

        False for every simulated record and for anything that is not an explicit
        grant. Aggregation that reports "candidates who consented" must filter on
        this, or the mock would inflate a compliance number.
        """
        return (
            self.consent_outcome == ProcessingConsentOutcome.GRANTED.value
            and ConsentCaptureMethod(self.capture_method).is_real
        )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<CallDisclosure call={self.call_id} outcome={self.consent_outcome!r} "
            f"version={self.disclosure_version!r}>"
        )


# ===================================================================== #
# Consent events (M3.0.2)
# ===================================================================== #
class ConsentEvent(Base):
    """One consent fact, written when it happens and never rewritten.

    Why a log rather than a column
    ------------------------------
    ``call_disclosures`` holds the *summary* decision for a call. It is derived at
    reconciliation, from a finished transcript, so it suffers one fatal limitation:
    if the process dies between the consent and the screening, there is nothing to
    read — the transcript is partial and the record was never written. A live call
    would then have no evidence that consent was ever obtained, which is the worst
    possible failure for this system.

    This table is written *at the moment of the event*, inside the transaction that
    admits the next workflow stage. If the process dies immediately afterwards, the
    row is already committed and the next stage never began. That is the property
    the crash-recovery tests assert.

    Append-only, enforced rather than merely documented
    ---------------------------------------------------
    ``UPDATE`` and ``DELETE`` are refused in Python by SQLAlchemy event listeners
    and, on SQLite, by triggers. A withdrawal historically recorded as
    ``WITHDRAWN`` cannot be rewritten to ``GRANTED`` — the correction is a new
    event. On a real database the same rule would be a revoke on the application's
    role; the triggers here are the SQLite-appropriate equivalent.

    Append-only versus the withdrawal erasure
    -----------------------------------------
    The withdrawal policy deletes transcript and answer artifacts. Consent events
    are deliberately *not* deleted: the fact that the candidate withdrew is the
    justification for the erasure, so destroying the justification would make the
    erasure unauditable. Only content is erased, never the consent record. This is
    called out because "withdrawal means delete everything" is the intuitive
    reading, and it is wrong here.

    What cannot happen
    ------------------
    No row in this table can authorise a real call. Every event carries a
    ``source``, and only ``EXTERNALLY_VERIFIED`` may ever authorise one — a value
    no code path in this build produces. ``assurance`` is likewise stored per row
    so a simulated grant cannot be re-read as a verified one.
    """

    __tablename__ = "consent_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    #: The writer's identifier for this event. ``UNIQUE`` makes the write
    #: idempotent: a retried delivery collides on the constraint instead of
    #: appending a second identical fact.
    event_id: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)

    #: A second, independent idempotency guard, so a caller that regenerates its
    #: ``event_id`` on retry still cannot double-write.
    idempotency_key: Mapped[str] = mapped_column(
        String(120), nullable=False, unique=True, index=True
    )

    call_id: Mapped[int] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: Denormalised so a mismatch between the call's candidate and the event's
    #: candidate is detectable without a join, which is what the mismatch tests
    #: exercise.
    candidate_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True, index=True
    )

    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    consent_outcome: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ProcessingConsentOutcome.NOT_ASKED.value
    )

    #: How the decision was captured. Only ``test_double`` in this build.
    capture_method: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ConsentCaptureMethod.TEST_DOUBLE.value
    )
    #: Where the event came from, as an assurance classification. Only simulated
    #: values appear in this build; see :class:`ConsentEventSource`.
    source: Mapped[str] = mapped_column(
        String(24), nullable=False, default=ConsentEventSource.SIMULATED.value
    )

    #: What the candidate heard, verbatim, for this specific event.
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    disclosure_version: Mapped[str] = mapped_column(
        String(40), nullable=False, default=DISCLOSURE_VERSION
    )
    script_version: Mapped[str] = mapped_column(
        String(40), nullable=False, default=DISCLOSURE_SCRIPT_VERSION
    )

    #: When the event happened at the provider. ``None`` when the writer has no
    #: clock to offer — which is honest for the mock — and distinct from
    #: ``recorded_at``, which is when Draven wrote it.
    occurred_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    #: Free-form audit context: turn index, provider, batch id, anything the reader
    #: needs. Never candidate speech beyond the ``text`` field above, and never
    #: key material or a credential.
    context: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    call: Mapped["Call"] = relationship(back_populates="consent_events")

    #: Column ``default=`` applies at INSERT, so a freshly constructed object would
    #: read as invalid until flushed. These are set on construction instead, so
    #: ``problems()`` answers truthfully the moment the event exists — which matters
    #: because the service validates before writing.
    _CONSTRUCTION_DEFAULTS = {
        "consent_outcome": ProcessingConsentOutcome.NOT_ASKED.value,
        "capture_method": ConsentCaptureMethod.TEST_DOUBLE.value,
        "source": ConsentEventSource.SIMULATED.value,
        "text": "",
        "disclosure_version": DISCLOSURE_VERSION,
        "script_version": DISCLOSURE_SCRIPT_VERSION,
    }

    def __init__(self, **kwargs: Any) -> None:
        for field_name, value in self._CONSTRUCTION_DEFAULTS.items():
            kwargs.setdefault(field_name, value)
        kwargs.setdefault("context", {})
        super().__init__(**kwargs)

    # ---- Invariants ------------------------------------------------ #
    def problems(self) -> List[str]:
        """Everything wrong with this event, as an empty-means-valid list.

        Same method-not-CHECK-constraint reasoning as
        :meth:`CallDisclosure.problems`: SQLite cannot add a constraint to an
        existing table, and an upgraded database would then silently skip it.
        """
        problems: List[str] = []

        try:
            event_type = ConsentEventType(self.event_type)
        except ValueError:
            problems.append(f"unrecognised event type {self.event_type!r}")
            event_type = None

        try:
            outcome = ProcessingConsentOutcome(self.consent_outcome)
        except ValueError:
            problems.append(f"unrecognised consent outcome {self.consent_outcome!r}")
            outcome = None

        try:
            capture = ConsentCaptureMethod(self.capture_method)
        except ValueError:
            problems.append(f"unrecognised capture method {self.capture_method!r}")
            capture = None

        try:
            source = ConsentEventSource(self.source)
        except ValueError:
            problems.append(f"unrecognised consent source {self.source!r}")
            source = None

        if not (self.event_id or "").strip():
            problems.append("the event has no event_id, so it could not be de-duplicated")
        if not (self.idempotency_key or "").strip():
            problems.append("the event has no idempotency key")
        if not (self.disclosure_version or "").strip():
            problems.append("the event records no disclosure version")

        # A decision event must name the decision it records.
        if event_type is not None and outcome is not None:
            expected = _EXPECTED_OUTCOME_FOR_EVENT.get(event_type)
            if expected is not None and outcome is not expected:
                problems.append(
                    f"event {event_type.value} must record outcome "
                    f"{expected.value}, not {outcome.value}"
                )

        # A grant with no matching capture method would be uninterpretable.
        if (
            event_type in {ConsentEventType.GRANTED, ConsentEventType.IDENTITY_CONFIRMED}
            and capture is None
        ):
            problems.append("a decision event has no usable capture method")

        # The rule the whole milestone rests on: simulated never authorises real.
        if (
            source is not None
            and source.is_simulated
            and event_type is ConsentEventType.GRANTED
            and source.may_authorise_real_calling
        ):  # pragma: no cover - structurally unreachable, asserted anyway
            problems.append("a simulated event may not authorise real calling")

        # Screening may not precede a grant. Checkable only within this row; the
        # cross-row order is enforced by the service, which sees the whole log.
        if (
            event_type is ConsentEventType.SCREENING_STARTED
            and outcome is ProcessingConsentOutcome.NOT_ASKED
        ):
            problems.append("screening started with no consent outcome recorded")

        return problems

    @property
    def is_valid(self) -> bool:
        return not self.problems()

    @property
    def may_authorise_real_calling(self) -> bool:
        """Belt and braces: the model itself answers, not just the service.

        False for every row this build can write. Present so a future caller cannot
        infer authority from the mere presence of a ``GRANTED`` row.
        """
        try:
            source = ConsentEventSource(self.source)
        except ValueError:
            return False
        try:
            event_type = ConsentEventType(self.event_type)
        except ValueError:
            return False
        return source.may_authorise_real_calling and event_type.permits_processing

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<ConsentEvent {self.event_id} call={self.call_id} "
            f"{self.event_type}/{self.consent_outcome} source={self.source}>"
        )


#: The outcome each decision event must carry. ``None`` means the event is not a
#: decision and may carry any outcome (an identity confirmation, for instance,
#: happens before the permission is asked).
_EXPECTED_OUTCOME_FOR_EVENT = {
    ConsentEventType.GRANTED: ProcessingConsentOutcome.GRANTED,
    ConsentEventType.REFUSED: ProcessingConsentOutcome.DECLINED,
    ConsentEventType.WITHDRAWN: ProcessingConsentOutcome.WITHDRAWN,
    ConsentEventType.TIMED_OUT: ProcessingConsentOutcome.TIMED_OUT,
    ConsentEventType.WRONG_PERSON: ProcessingConsentOutcome.WRONG_PERSON,
}


# --------------------------------------------------------------------- #
# Append-only enforcement
# --------------------------------------------------------------------- #
#: Raised when something tries to rewrite consent history.
class ConsentHistoryMutationError(RuntimeError):
    """A stored consent event was about to be changed or removed.

    Consent history is evidence. A withdrawal recorded as ``WITHDRAWN`` must not be
    silently convertible to ``GRANTED``, so mutation is refused at the ORM layer
    rather than guarded by convention. The correction for a wrong event is a new
    event that supersedes it, which keeps both visible.
    """


def _refuse_consent_history_mutation(mapper, connection, target) -> None:
    raise ConsentHistoryMutationError(
        "consent events are append-only; a correction must be recorded as a new event"
    )


sa_event.listen(ConsentEvent, "before_update", _refuse_consent_history_mutation)
sa_event.listen(ConsentEvent, "before_delete", _refuse_consent_history_mutation)


class ProviderCredential(TimestampMixin, Base):
    """An encrypted provider credential, stored server-side (M3.2).

    Only the ciphertext is ever stored. ``ciphertext`` is a Fernet token produced by
    :class:`app.security.credentials.CredentialCipher`; the plaintext exists only in the
    request that set it and in the process that uses it. There is no column for the
    plaintext, no unencrypted cache, and no getter that returns it to a caller outside
    the server.

    ``key_version`` records which key encrypted the value so a rotation can tell what
    still needs re-encrypting. ``hint`` is a deliberately non-reversible description
    ("set 2026-12-11, 39 characters, begins 'AIza'") so an operator can recognise which
    key is installed without the UI being able to read it back.
    """

    __tablename__ = "provider_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    hint: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    __table_args__ = (
        UniqueConstraint("provider", "name", name="uq_provider_credentials_provider_name"),
    )

    def __repr__(self) -> str:  # pragma: no cover - never render the ciphertext
        return f"<ProviderCredential {self.provider}/{self.name}>"
