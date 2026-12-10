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
    """Lifecycle of a screening call (simulated in M1)."""

    QUEUED = "queued"
    RINGING = "ringing"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _CALL_STATUS_LABELS[self]

    @property
    def is_final(self) -> bool:
        return self in FINAL_CALL_STATUSES


_CALL_STATUS_LABELS = {
    CallStatus.QUEUED: "Queued",
    CallStatus.RINGING: "Ringing",
    CallStatus.IN_PROGRESS: "In progress",
    CallStatus.COMPLETED: "Completed",
    CallStatus.NO_ANSWER: "No answer",
    CallStatus.BUSY: "Busy",
    CallStatus.FAILED: "Failed",
}

FINAL_CALL_STATUSES: frozenset[CallStatus] = frozenset(
    {
        CallStatus.COMPLETED,
        CallStatus.NO_ANSWER,
        CallStatus.BUSY,
        CallStatus.FAILED,
    }
)


class CallOutcome(StrEnum):
    """Business outcome of a completed simulated conversation."""

    SCREENING_COMPLETED = "screening_completed"
    CANDIDATE_NOT_INTERESTED = "candidate_not_interested"
    CALL_BACK_REQUESTED = "call_back_requested"
    PARTIAL_SCREENING = "partial_screening"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return _OUTCOME_LABELS[self]


_OUTCOME_LABELS = {
    CallOutcome.SCREENING_COMPLETED: "Screening completed",
    CallOutcome.CANDIDATE_NOT_INTERESTED: "Candidate not interested",
    CallOutcome.CALL_BACK_REQUESTED: "Call back requested",
    CallOutcome.PARTIAL_SCREENING: "Partial screening",
    CallOutcome.NO_ANSWER: "No answer",
    CallOutcome.BUSY: "Busy",
    CallOutcome.FAILED: "Call failed",
}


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
    """Whether the candidate was told they are speaking to an AI system."""

    PENDING = "pending"
    DISCLOSED = "disclosed"
    ACKNOWLEDGED = "acknowledged"
    DECLINED = "declined"

    @property
    def label(self) -> str:
        return _DISCLOSURE_LABELS[self]


_DISCLOSURE_LABELS = {
    AiDisclosureStatus.PENDING: "Pending",
    AiDisclosureStatus.DISCLOSED: "Disclosed",
    AiDisclosureStatus.ACKNOWLEDGED: "Acknowledged by candidate",
    AiDisclosureStatus.DECLINED: "Declined by candidate",
}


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
    """Three-state permission field.

    ``UNKNOWN`` is a genuine, distinct state — never treat it as granted.
    """

    UNKNOWN = "unknown"
    GRANTED = "granted"
    DENIED = "denied"

    @property
    def label(self) -> str:
        return _PERMISSION_LABELS[self]

    @property
    def is_granted(self) -> bool:
        return self is PermissionStatus.GRANTED


_PERMISSION_LABELS = {
    PermissionStatus.UNKNOWN: "Not recorded",
    PermissionStatus.GRANTED: "Granted",
    PermissionStatus.DENIED: "Denied",
}


def label_map(enum_cls: Iterable) -> dict[str, str]:
    """Return ``{value: label}`` for an enum, for API metadata endpoints."""
    return {member.value: member.label for member in enum_cls}  # type: ignore[attr-defined]
