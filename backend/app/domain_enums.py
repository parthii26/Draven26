"""Domain enumerations.

Stored in the database as validated ``String`` values (never native SQL ENUM
types) so the identical schema creates on SQLite and PostgreSQL. Each enum
carries human-readable labels used by the API and the UI.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Iterable


class CandidateSource(StrEnum):
    """How the candidate entered the system."""

    MANUAL = "manual"
    EXCEL_IMPORT = "excel_import"
    REFERRAL = "referral"
    JOB_PORTAL = "job_portal"
    OTHER = "other"

    @property
    def label(self) -> str:
        return _SOURCE_LABELS[self]


_SOURCE_LABELS = {
    CandidateSource.MANUAL: "Added manually",
    CandidateSource.EXCEL_IMPORT: "Excel import",
    CandidateSource.REFERRAL: "Referral",
    CandidateSource.JOB_PORTAL: "Job portal",
    CandidateSource.OTHER: "Other",
}


class JobStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    ON_HOLD = "on_hold"
    CLOSED = "closed"

    @property
    def label(self) -> str:
        return _JOB_STATUS_LABELS[self]


_JOB_STATUS_LABELS = {
    JobStatus.DRAFT: "Draft",
    JobStatus.OPEN: "Open",
    JobStatus.ON_HOLD: "On hold",
    JobStatus.CLOSED: "Closed",
}


class EmploymentType(StrEnum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    INTERNSHIP = "internship"
    TEMPORARY = "temporary"

    @property
    def label(self) -> str:
        return _EMPLOYMENT_LABELS[self]


_EMPLOYMENT_LABELS = {
    EmploymentType.FULL_TIME: "Full time",
    EmploymentType.PART_TIME: "Part time",
    EmploymentType.CONTRACT: "Contract",
    EmploymentType.INTERNSHIP: "Internship",
    EmploymentType.TEMPORARY: "Temporary",
}


class RecruitmentStatus(StrEnum):
    """Candidate lifecycle within an application.

    Terminal / locked states are declared in ``TERMINAL_STATUSES``. ``DO_NOT_CONTACT``
    is an absolute block: no call may be initiated while it is set.
    """

    NEW = "new"
    CALL_SCHEDULED = "call_scheduled"
    CALLING = "calling"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    CALL_FAILED = "call_failed"
    CALL_BACK_REQUESTED = "call_back_requested"
    SCREENING_COMPLETED = "screening_completed"
    HR_REVIEW_PENDING = "hr_review_pending"
    SHORTLISTED = "shortlisted"
    REJECTED = "rejected"
    NOT_INTERESTED = "not_interested"
    DO_NOT_CONTACT = "do_not_contact"

    @property
    def label(self) -> str:
        return _STATUS_LABELS[self]

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_STATUSES

    @property
    def is_outcome(self) -> bool:
        """Statuses that represent a finished decision rather than progress."""
        return self in OUTCOME_STATUSES

    @property
    def blocks_calling(self) -> bool:
        return self in BLOCKING_STATUSES


_STATUS_LABELS = {
    RecruitmentStatus.NEW: "New",
    RecruitmentStatus.CALL_SCHEDULED: "Call scheduled",
    RecruitmentStatus.CALLING: "Calling",
    RecruitmentStatus.NO_ANSWER: "No answer",
    RecruitmentStatus.BUSY: "Busy",
    RecruitmentStatus.CALL_FAILED: "Call failed",
    RecruitmentStatus.CALL_BACK_REQUESTED: "Call back requested",
    RecruitmentStatus.SCREENING_COMPLETED: "Screening completed",
    RecruitmentStatus.HR_REVIEW_PENDING: "HR review pending",
    RecruitmentStatus.SHORTLISTED: "Shortlisted",
    RecruitmentStatus.REJECTED: "Rejected",
    RecruitmentStatus.NOT_INTERESTED: "Not interested",
    RecruitmentStatus.DO_NOT_CONTACT: "Do not contact",
}

#: Reached a human decision; further moves require a deliberate HR reset.
OUTCOME_STATUSES: frozenset[RecruitmentStatus] = frozenset(
    {
        RecruitmentStatus.SHORTLISTED,
        RecruitmentStatus.REJECTED,
        RecruitmentStatus.NOT_INTERESTED,
        RecruitmentStatus.DO_NOT_CONTACT,
    }
)

#: Absolute stop conditions.
TERMINAL_STATUSES: frozenset[RecruitmentStatus] = frozenset(
    {
        RecruitmentStatus.DO_NOT_CONTACT,
    }
)

#: Statuses that must prevent a screening call from starting.
BLOCKING_STATUSES: frozenset[RecruitmentStatus] = frozenset(
    {
        RecruitmentStatus.DO_NOT_CONTACT,
    }
)


class CallStatus(StrEnum):
    """Lifecycle of a screening call.

    M1 had seven states and completed the whole call inside one request. M2 adds
    the states a real asynchronous call needs: the call now outlives the HTTP
    request that started it, so every intermediate state is observable and
    persisted.

    Progression is validated by :mod:`app.services.call_lifecycle`, which allows
    forward movement only and refuses to overwrite a terminal state.
    """

    CREATED = "created"
    QUEUED = "queued"
    INITIATING = "initiating"
    RINGING = "ringing"
    ANSWERED = "answered"
    IN_PROGRESS = "in_progress"

    # ---- Terminal states ----
    COMPLETED = "completed"
    #: The run ended without failure but the provider never reported a final
    #: result (M2.5). Deliberately distinct from ``FAILED``: an incomplete run is
    #: ``unknown``, not ``failed``, and the UI must not present it as a failure.
    #: It reaches the same human-review route as ``FAILED`` because either way a
    #: human has to decide what happens next.
    INCOMPLETE = "incomplete"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED = "failed"
    CANCELLED = "cancelled"
    CALLBACK_REQUESTED = "callback_requested"
    AI_PROCESSING_WITHDRAWN = "ai_processing_withdrawn"
    NOT_INTERESTED = "not_interested"
    DO_NOT_CONTACT = "do_not_contact"

    @property
    def label(self) -> str:
        return _CALL_STATUS_LABELS[self]

    @property
    def is_final(self) -> bool:
        return self in FINAL_CALL_STATUSES

    @property
    def is_active(self) -> bool:
        """True while the call may still change state on its own."""
        return self not in FINAL_CALL_STATUSES

    @property
    def rank(self) -> int:
        """Position in the forward progression. Terminal states have no rank."""
        return _CALL_STATUS_RANK[self]


_CALL_STATUS_LABELS = {
    CallStatus.CREATED: "Created",
    CallStatus.QUEUED: "Queued",
    CallStatus.INITIATING: "Initiating",
    CallStatus.RINGING: "Ringing",
    CallStatus.ANSWERED: "Answered",
    CallStatus.IN_PROGRESS: "In progress",
    CallStatus.COMPLETED: "Completed",
    CallStatus.INCOMPLETE: "Incomplete result",
    CallStatus.NO_ANSWER: "No answer",
    CallStatus.BUSY: "Busy",
    CallStatus.FAILED: "Failed",
    CallStatus.CANCELLED: "Cancelled",
    CallStatus.CALLBACK_REQUESTED: "Callback requested",
    CallStatus.AI_PROCESSING_WITHDRAWN: "AI processing withdrawn",
    CallStatus.NOT_INTERESTED: "Not interested",
    CallStatus.DO_NOT_CONTACT: "Do not contact",
}

#: Forward progression order. Anything not listed here is terminal.
_CALL_STATUS_RANK = {
    CallStatus.CREATED: 0,
    CallStatus.QUEUED: 1,
    CallStatus.INITIATING: 2,
    CallStatus.RINGING: 3,
    CallStatus.ANSWERED: 4,
    CallStatus.IN_PROGRESS: 5,
}

#: States after which a call can never change again.
FINAL_CALL_STATUSES: frozenset[CallStatus] = frozenset(
    {
        CallStatus.COMPLETED,
        CallStatus.INCOMPLETE,
        CallStatus.NO_ANSWER,
        CallStatus.BUSY,
        CallStatus.FAILED,
        CallStatus.CANCELLED,
        CallStatus.CALLBACK_REQUESTED,
        CallStatus.AI_PROCESSING_WITHDRAWN,
        CallStatus.NOT_INTERESTED,
        CallStatus.DO_NOT_CONTACT,
    }
)

#: States reachable before the call is connected to the candidate.
PRECONNECT_CALL_STATUSES: frozenset[CallStatus] = frozenset(
    {
        CallStatus.CREATED,
        CallStatus.QUEUED,
        CallStatus.INITIATING,
        CallStatus.RINGING,
    }
)

#: States in which a candidate conversation produced (or could produce) answers.
CONVERSATION_CALL_STATUSES: frozenset[CallStatus] = frozenset(
    {CallStatus.ANSWERED, CallStatus.IN_PROGRESS}
)


class CallOutcome(StrEnum):
    """Business outcome of a call.

    Only these values ever reach ``Call.call_outcome``. Dispositions reported by
    an engine are mapped onto this closed set; an unrecognised disposition maps
    to ``PARTIAL_SCREENING`` (routes to human review, asserts nothing) rather
    than being stored verbatim.
    """

    SCREENING_COMPLETED = "screening_completed"
    CANDIDATE_NOT_INTERESTED = "candidate_not_interested"
    CALL_BACK_REQUESTED = "call_back_requested"
    PARTIAL_SCREENING = "partial_screening"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED = "failed"
    CANCELLED = "cancelled"
    AI_PROCESSING_WITHDRAWN = "ai_processing_withdrawn"
    #: The person who answered is not the candidate. Distinct from
    #: ``not_interested``: nobody refused, and the wrong person may well be
    #: willing — the call simply reached the wrong human, so no screening
    #: information may be disclosed and the record must say why it ended.
    WRONG_PERSON = "wrong_person"

    @property
    def label(self) -> str:
        return _OUTCOME_LABELS[self]

    @property
    def implies_screening_answers(self) -> bool:
        """Whether answers from this call may be shown as screening results."""
        return self in ANSWER_PRODUCING_OUTCOMES


_OUTCOME_LABELS = {
    CallOutcome.SCREENING_COMPLETED: "Screening completed",
    CallOutcome.CANDIDATE_NOT_INTERESTED: "Candidate not interested",
    CallOutcome.CALL_BACK_REQUESTED: "Call back requested",
    CallOutcome.PARTIAL_SCREENING: "Partial screening",
    CallOutcome.NO_ANSWER: "No answer",
    CallOutcome.BUSY: "Busy",
    CallOutcome.FAILED: "Call failed",
    CallOutcome.CANCELLED: "Cancelled",
    CallOutcome.AI_PROCESSING_WITHDRAWN: "AI processing withdrawn by candidate",
    CallOutcome.WRONG_PERSON: "Wrong person reached",
}

#: Outcomes that may legitimately carry screening answers into HR review.
ANSWER_PRODUCING_OUTCOMES: frozenset[CallOutcome] = frozenset(
    {
        CallOutcome.SCREENING_COMPLETED,
        CallOutcome.PARTIAL_SCREENING,
        CallOutcome.CALL_BACK_REQUESTED,
        CallOutcome.CANDIDATE_NOT_INTERESTED,
    }
)


class RecordingStatus(StrEnum):
    """Whether a recording artifact exists for a call.

    When recording permission is absent, ``NOT_PERMITTED`` is recorded and **no
    artifact is written to storage** — see ``MockDograhAdapter``.
    """

    DISABLED = "disabled"
    NOT_PERMITTED = "not_permitted"
    AVAILABLE = "available"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _RECORDING_LABELS[self]


_RECORDING_LABELS = {
    RecordingStatus.DISABLED: "Recording disabled",
    RecordingStatus.NOT_PERMITTED: "Not permitted by candidate",
    RecordingStatus.AVAILABLE: "Available",
    RecordingStatus.FAILED: "Recording failed",
}


class AiDisclosureStatus(StrEnum):
    """Whether the candidate was told they are speaking to an AI system.

    **Fail-closed (M2.5).** :attr:`UNKNOWN` exists so that a provider which
    omits or malforms the disclosure field can never be read as ``DISCLOSED``.
    Before M2.5 the normaliser defaulted a missing field to ``DISCLOSED``, which
    meant the ledger asserted an event nobody had observed. Only an explicit,
    verified disclosure signal may produce ``DISCLOSED``.
    """

    PENDING = "pending"
    DISCLOSED = "disclosed"
    ACKNOWLEDGED = "acknowledged"
    DECLINED = "declined"
    #: The engine did not tell us whether disclosure happened. Never permission
    #: to finish screening (see ``PROVEN_DISCLOSURE_STATUSES``).
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return _DISCLOSURE_LABELS[self]

    @property
    def is_proven(self) -> bool:
        """True only when disclosure is positively evidenced."""
        return self in PROVEN_DISCLOSURE_STATUSES


_DISCLOSURE_LABELS = {
    AiDisclosureStatus.PENDING: "Pending",
    AiDisclosureStatus.DISCLOSED: "Disclosed",
    AiDisclosureStatus.ACKNOWLEDGED: "Acknowledged by candidate",
    AiDisclosureStatus.DECLINED: "Declined by candidate",
    AiDisclosureStatus.UNKNOWN: "Not verified",
}


#: Disclosure states that count as evidence the candidate was told.
#: ``UNKNOWN`` and ``PENDING`` are conspicuously absent: neither proves anything,
#: so neither may be treated as permission to complete an AI screening.
PROVEN_DISCLOSURE_STATUSES: frozenset[AiDisclosureStatus] = frozenset(
    {
        AiDisclosureStatus.DISCLOSED,
        AiDisclosureStatus.ACKNOWLEDGED,
    }
)


class ReviewStatus(StrEnum):
    """HR review state of a single extracted answer."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    CORRECTED = "corrected"
    FLAGGED = "flagged"

    @property
    def label(self) -> str:
        return _REVIEW_LABELS[self]


_REVIEW_LABELS = {
    ReviewStatus.PENDING: "Pending review",
    ReviewStatus.ACCEPTED: "Accepted as extracted",
    ReviewStatus.CORRECTED: "Corrected by HR",
    ReviewStatus.FLAGGED: "Flagged for follow-up",
}


class ScreeningReviewState(StrEnum):
    """Overall review state of a call's screening output."""

    NOT_STARTED = "not_started"
    IN_REVIEW = "in_review"
    REVIEWED = "reviewed"

    @property
    def label(self) -> str:
        return _SCREENING_REVIEW_LABELS[self]


_SCREENING_REVIEW_LABELS = {
    ScreeningReviewState.NOT_STARTED: "Not started",
    ScreeningReviewState.IN_REVIEW: "In review",
    ScreeningReviewState.REVIEWED: "Reviewed",
}


class PermissionStatus(StrEnum):
    """Permission field.

    ``UNKNOWN`` is a genuine, distinct state — never treat it as granted.

    ``WITHDRAWN`` is recorded when a candidate revokes AI-processing consent
    during a call. It is deliberately distinct from ``DENIED``: a withdrawal
    happened at a known point in a known call, is reversible only by an explicit
    re-grant, and must never be inferred from silence.
    """

    UNKNOWN = "unknown"
    GRANTED = "granted"
    DENIED = "denied"
    WITHDRAWN = "withdrawn"

    @property
    def label(self) -> str:
        return _PERMISSION_LABELS[self]

    @property
    def is_granted(self) -> bool:
        return self is PermissionStatus.GRANTED

    @property
    def permits_ai_call(self) -> bool:
        """Only an explicit grant permits an AI screening call."""
        return self is PermissionStatus.GRANTED


_PERMISSION_LABELS = {
    PermissionStatus.UNKNOWN: "Not recorded",
    PermissionStatus.GRANTED: "Granted",
    PermissionStatus.DENIED: "Denied",
    PermissionStatus.WITHDRAWN: "Withdrawn during call",
}


def label_map(enum_cls: Iterable) -> dict[str, str]:
    """Return ``{value: label}`` for an enum, for API metadata endpoints."""
    return {member.value: member.label for member in enum_cls}  # type: ignore[attr-defined]


# ===================================================================== #
# M2 — asynchronous call lifecycle
# ===================================================================== #
class CallJobState(StrEnum):
    """Durable work-queue state for one call.

    A job is the unit of retryable work: it survives a process restart because
    it lives in the database, not in memory.
    """

    PENDING = "pending"
    CLAIMED = "claimed"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEAD_LETTER = "dead_letter"

    @property
    def label(self) -> str:
        return _JOB_STATE_LABELS[self]

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL_JOB_STATES

    @property
    def is_claimable(self) -> bool:
        return self is CallJobState.PENDING


_JOB_STATE_LABELS = {
    CallJobState.PENDING: "Pending",
    CallJobState.CLAIMED: "Claimed",
    CallJobState.RUNNING: "Running",
    CallJobState.SUCCEEDED: "Succeeded",
    CallJobState.FAILED: "Failed",
    CallJobState.CANCELLED: "Cancelled",
    CallJobState.DEAD_LETTER: "Dead letter (retries exhausted)",
}

_TERMINAL_JOB_STATES: frozenset[CallJobState] = frozenset(
    {
        CallJobState.SUCCEEDED,
        CallJobState.FAILED,
        CallJobState.CANCELLED,
        CallJobState.DEAD_LETTER,
    }
)


class CallJobKind(StrEnum):
    """What a queued job is for."""

    #: Dial the candidate and drive the conversation to completion.
    DIAL = "dial"
    #: Re-fetch the canonical provider result after a lost or failed webhook.
    RECONCILE = "reconcile"

    @property
    def label(self) -> str:
        return self.value


class EventProcessingState(StrEnum):
    """How far one inbound webhook notification has been processed."""

    #: Stored, not yet reconciled against the canonical provider result.
    RECEIVED = "received"
    #: Fetching the canonical result from the provider.
    RECONCILING = "reconciling"
    #: Canonical result fetched and applied.
    PROCESSED = "processed"
    #: A duplicate of an already-processed notification. Retained, never applied.
    DUPLICATE = "duplicate"
    #: No matching Draven call, or the run does not belong to it.
    REJECTED = "rejected"
    #: Processing failed; retryable.
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _EVENT_STATE_LABELS[self]

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL_EVENT_STATES


_EVENT_STATE_LABELS = {
    EventProcessingState.RECEIVED: "Received",
    EventProcessingState.RECONCILING: "Reconciling",
    EventProcessingState.PROCESSED: "Processed",
    EventProcessingState.DUPLICATE: "Duplicate (ignored)",
    EventProcessingState.REJECTED: "Rejected",
    EventProcessingState.FAILED: "Failed",
}

_TERMINAL_EVENT_STATES: frozenset[EventProcessingState] = frozenset(
    {
        EventProcessingState.PROCESSED,
        EventProcessingState.DUPLICATE,
        EventProcessingState.REJECTED,
    }
)


class TranscriptState(StrEnum):
    """Ingestion state of a call's transcript."""

    PENDING = "pending"
    INGESTED = "ingested"
    EMPTY = "empty"
    #: Not ingested on purpose — e.g. AI processing was withdrawn.
    SKIPPED = "skipped"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _TRANSCRIPT_STATE_LABELS[self]


_TRANSCRIPT_STATE_LABELS = {
    TranscriptState.PENDING: "Pending",
    TranscriptState.INGESTED: "Ingested",
    TranscriptState.EMPTY: "Empty (no dialogue)",
    TranscriptState.SKIPPED: "Skipped",
    TranscriptState.FAILED: "Failed",
}


class ExtractionState(StrEnum):
    """Whether screening answers have been extracted for a call."""

    PENDING = "pending"
    EXTRACTED = "extracted"
    #: Extraction withheld by design (withdrawal, or no conductor dialogue).
    SKIPPED = "skipped"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _EXTRACTION_STATE_LABELS[self]


_EXTRACTION_STATE_LABELS = {
    ExtractionState.PENDING: "Pending",
    ExtractionState.EXTRACTED: "Extracted",
    ExtractionState.SKIPPED: "Not extracted",
    ExtractionState.FAILED: "Failed",
}


class CallBlockReason(StrEnum):
    """Why a call was refused before any dialling happened.

    Stored on the audit trail (and surfaced to HR) so a blocked call always has
    a stated reason rather than a bare error code.
    """

    DO_NOT_CONTACT = "do_not_contact"
    APPLICATION_DO_NOT_CONTACT = "application_do_not_contact"
    CONTACT_PERMISSION_MISSING = "contact_permission_missing"
    CONTACT_PERMISSION_DENIED = "contact_permission_denied"
    AI_PERMISSION_MISSING = "ai_permission_missing"
    AI_PERMISSION_DENIED = "ai_permission_denied"
    AI_PERMISSION_WITHDRAWN = "ai_permission_withdrawn"
    DISCLOSURE_NOT_ACKNOWLEDGED = "disclosure_not_acknowledged"
    NO_SCREENING_QUESTIONS = "no_screening_questions"
    CALL_ALREADY_ACTIVE = "call_already_active"

    @property
    def label(self) -> str:
        return _BLOCK_REASON_LABELS[self]


_BLOCK_REASON_LABELS = {
    CallBlockReason.DO_NOT_CONTACT: "Candidate is marked Do Not Contact",
    CallBlockReason.APPLICATION_DO_NOT_CONTACT: "Application is marked Do Not Contact",
    CallBlockReason.CONTACT_PERMISSION_MISSING: "Contact permission not recorded",
    CallBlockReason.CONTACT_PERMISSION_DENIED: "Candidate declined contact",
    CallBlockReason.AI_PERMISSION_MISSING: "AI-processing permission not recorded",
    CallBlockReason.AI_PERMISSION_DENIED: "Candidate declined AI processing",
    CallBlockReason.AI_PERMISSION_WITHDRAWN: "Candidate withdrew AI-processing permission",
    CallBlockReason.DISCLOSURE_NOT_ACKNOWLEDGED: "AI disclosure not acknowledged by HR",
    CallBlockReason.NO_SCREENING_QUESTIONS: "Job has no active screening questions",
    CallBlockReason.CALL_ALREADY_ACTIVE: "A call is already active for this application",
}


class ReconciliationState(StrEnum):
    """Reconciliation status of one Draven call against the provider."""

    NOT_NEEDED = "not_needed"
    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _RECONCILIATION_LABELS[self]


_RECONCILIATION_LABELS = {
    ReconciliationState.NOT_NEEDED: "Not required",
    ReconciliationState.PENDING: "Awaiting reconciliation",
    ReconciliationState.CONFIRMED: "Confirmed against provider",
    ReconciliationState.FAILED: "Reconciliation failed",
}


# ===================================================================== #
# Disclosure contract (M3.0.1)
# ===================================================================== #
class ConsentCaptureMethod(StrEnum):
    """How the candidate's processing consent was captured.

    The distinction is load-bearing, not cosmetic. ``SPOKEN`` means an engine
    listened and reported a grant; ``DTMF`` means a keypress on a fixed prompt;
    ``TEST_DOUBLE`` means this was simulated. Storing which one applies prevents a
    simulated grant being read as a real one — the failure mode the whole M3.0.1
    consent contract exists to rule out.
    """

    #: Spoken on the call and reported by the engine. What the mock models, and
    #: what a real Dograh call would produce.
    SPOKEN = "spoken"
    #: A keypress on a fixed non-LLM prompt. Requires the external gate that does
    #: not exist yet; no code path can produce this today.
    DTMF = "dtmf"
    #: Simulated. Never evidence that a real candidate was asked anything.
    TEST_DOUBLE = "test_double"

    @property
    def label(self) -> str:
        return _CAPTURE_METHOD_LABELS[self]

    @property
    def is_real(self) -> bool:
        """Whether this method could reflect a real candidate's decision.

        ``TEST_DOUBLE`` is excluded on purpose: it exists so the mock can record
        that a grant was simulated, and nothing may aggregate it as real consent.
        """
        return self is not ConsentCaptureMethod.TEST_DOUBLE


_CAPTURE_METHOD_LABELS = {
    ConsentCaptureMethod.SPOKEN: "Spoken on the call",
    ConsentCaptureMethod.DTMF: "Keypress on a fixed prompt",
    ConsentCaptureMethod.TEST_DOUBLE: "Simulated (test double)",
}


class ProcessingConsentOutcome(StrEnum):
    """What the candidate decided about AI processing.

    Superset of the disclosure statuses, because consent has terminal states that
    are not disclosure states: a call can time out before anyone says anything, or
    reach the wrong person. Both must be recordable, and neither is a refusal —
    collapsing them into "not declined" would lose the reason the call ended.
    """

    #: Reached the candidate; they granted permission.
    GRANTED = "granted"
    #: Reached the candidate; they declined. Terminal.
    DECLINED = "declined"
    #: Permission was granted earlier and withdrawn mid-call. Terminal.
    WITHDRAWN = "withdrawn"
    #: Identity confirmed as someone other than the candidate. Terminal, and
    #: distinct from a refusal: nobody refused anything.
    WRONG_PERSON = "wrong_person"
    #: No answer to the permission request within the bounded window. Terminal.
    TIMED_OUT = "timed_out"
    #: Never asked — the call did not connect, or ended before stage 2.
    NOT_ASKED = "not_asked"
    #: Asked, but no interpretable answer. Treated as *not* consent.
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return _CONSENT_OUTCOME_LABELS[self]

    @property
    def is_permission(self) -> bool:
        """Whether this outcome permits screening to proceed.

        Only an explicit grant. Every other value — including ``UNKNOWN`` and
        ``NOT_ASKED`` — is not permission, which is the fail-closed direction.
        """
        return self is ProcessingConsentOutcome.GRANTED

    @property
    def is_terminal_refusal(self) -> bool:
        """Whether the call must end without screening.

        ``NOT_ASKED`` is excluded: it is an absence of a decision, not a decision
        to refuse, and treating it as a refusal would misreport an unanswered call.
        """
        return self in _REFUSAL_OUTCOMES

    @property
    def permits_vacancy_disclosure(self) -> bool:
        """Whether the vacancy may be named.

        Only after a grant. This is the ordering rule from M3.0 §3 expressed as a
        property of the outcome, so it cannot be applied inconsistently at a call
        site: a ``WRONG_PERSON`` outcome must never disclose the role.
        """
        return self is ProcessingConsentOutcome.GRANTED


_CONSENT_OUTCOME_LABELS = {
    ProcessingConsentOutcome.GRANTED: "AI processing permission granted",
    ProcessingConsentOutcome.DECLINED: "AI processing permission declined",
    ProcessingConsentOutcome.WITHDRAWN: "AI processing permission withdrawn",
    ProcessingConsentOutcome.WRONG_PERSON: "Wrong person reached",
    ProcessingConsentOutcome.TIMED_OUT: "No response to the permission request",
    ProcessingConsentOutcome.NOT_ASKED: "Permission not requested",
    ProcessingConsentOutcome.UNKNOWN: "Consent outcome unknown",
}

_REFUSAL_OUTCOMES: frozenset[ProcessingConsentOutcome] = frozenset(
    {
        ProcessingConsentOutcome.DECLINED,
        ProcessingConsentOutcome.WITHDRAWN,
        ProcessingConsentOutcome.WRONG_PERSON,
        ProcessingConsentOutcome.TIMED_OUT,
    }
)


# ===================================================================== #
# Consent events (M3.0.2)
# ===================================================================== #
class ConsentEventType(StrEnum):
    """What happened, as an append-only fact.

    These are *events*, not states. ``GRANTED`` means "a grant was captured at
    this moment", which is different from the disclosure record's
    ``consent_outcome`` field: that field is the single summary decision for a
    call, this is the thing that happened. Both exist because an audit needs the
    summary and the lab needs the sequence.

    Why each one exists
    -------------------
    The M3.0.1 record is derived at reconciliation from a finished transcript, so
    it can only describe the *outcome* of a call. An event is written when it
    happens, so it survives a crash between consent and screening — which is the
    gap this milestone closes.
    """

    #: The AI identity disclosure was spoken. Recorded separately from the
    #: permission request because they are different obligations with different
    #: text, and an audit must be able to show the first preceded the second.
    DISCLOSED = "disclosed"
    #: The AI processing permission was requested, with the exact wording.
    PERMISSION_REQUESTED = "permission_requested"
    #: Processing permission granted.
    GRANTED = "granted"
    #: Processing permission refused. Terminal.
    REFUSED = "refused"
    #: A grant was withdrawn within the call. Terminal.
    WITHDRAWN = "withdrawn"
    #: The permission request timed out with no answer. Terminal.
    TIMED_OUT = "timed_out"
    #: The input could not be interpreted. Treated as *not* consent. Terminal.
    INVALID_INPUT = "invalid_input"
    #: Identity was confirmed as someone other than the candidate. Terminal.
    WRONG_PERSON = "wrong_person"
    #: Identity was confirmed as the candidate.
    IDENTITY_CONFIRMED = "identity_confirmed"
    #: The vacancy was named to a confirmed candidate.
    VACANCY_DISCLOSED = "vacancy_disclosed"
    #: Screening questions began. Only legal after a grant and a confirmed identity.
    SCREENING_STARTED = "screening_started"

    @property
    def is_terminal_decision(self) -> bool:
        """Whether this event ends the consent conversation.

        A terminal decision means the workflow must not advance to the next stage
        on this call. Used by the gate that decides whether screening may begin.
        """
        return self in _TERMINAL_CONSENT_EVENTS

    @property
    def permits_processing(self) -> bool:
        """Whether this event on its own authorises processing to continue.

        Only ``GRANTED``. Deliberately strict: ``IDENTITY_CONFIRMED`` proves who is
        speaking, not that they agreed to be processed.
        """
        return self is ConsentEventType.GRANTED


_TERMINAL_CONSENT_EVENTS = frozenset(
    {
        ConsentEventType.REFUSED,
        ConsentEventType.WITHDRAWN,
        ConsentEventType.TIMED_OUT,
        ConsentEventType.INVALID_INPUT,
        ConsentEventType.WRONG_PERSON,
    }
)


class ConsentEventSource(StrEnum):
    """Where a consent event came from, as an assurance classification.

    This is the field that prevents a simulated event authorising a real call. It
    is deliberately *not* the same vocabulary as ``GateAssurance`` in the external
    gate boundary, which classifies a gate. This one classifies the writer, and
    only two of the four values can ever appear in this build.
    """

    #: The in-process mock engine. Every event this build writes.
    SIMULATED = "simulated"
    #: A test wrote it directly. Still simulated, named separately so a fixture
    #: cannot be mistaken for even a plausible mock run.
    TEST_HARNESS = "test_harness"
    #: A real engine reported it on a real call. No code path produces this today.
    ENGINE_REPORTED = "engine_reported"
    #: An external DTMF/IVR gate whose identity was independently verified.
    #:
    #: **Now reachable (M3.1), and only through one path.** The Vobiz consent gate
    #: receives the DTMF digit on a server endpoint authenticated by a per-call
    #: secret, validates it against the digit the fixed prompt asked for, and
    #: persists the event before any audio may reach the conversation engine. That
    #: is the "independently trusted and authorised" source the whole architecture
    #: was waiting for. It is still gated: the call must be Vobiz-backed and
    #: ``activation_gate`` must permit dialling, which it does not while the
    #: pre-consent blocker is open.
    EXTERNALLY_VERIFIED = "externally_verified"

    @property
    def is_simulated(self) -> bool:
        return self in {ConsentEventSource.SIMULATED, ConsentEventSource.TEST_HARNESS}

    @property
    def may_authorise_real_calling(self) -> bool:
        """Only a verified external gate may.

        ``ENGINE_REPORTED`` is excluded on purpose: a transcript is the engine's
        account of a conversation, not a verified consent event, and treating it as
        authority is the assumption the pre-consent blocker exists to prevent.
        """
        return self is ConsentEventSource.EXTERNALLY_VERIFIED


_CONSENT_EVENT_SOURCE_LABELS = {
    ConsentEventSource.SIMULATED: "Simulated by the mock engine",
    ConsentEventSource.TEST_HARNESS: "Written by a test harness",
    ConsentEventSource.ENGINE_REPORTED: "Reported by a hearing engine",
    ConsentEventSource.EXTERNALLY_VERIFIED: "Externally verified gate",
}
