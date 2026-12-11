"""Adapter contract for a voice/screening call engine.

M1 had a blocking interface (``initiate`` -> ``run_conversation`` -> finished
result) because the whole call ran inside one HTTP request. M2 inverts that: a
call is *started*, and its result arrives later from an external system. The
interface below expresses the asynchronous reality.

What changed and why
--------------------
* ``initiate`` still exists — starting a call is a single request — but it now
  returns immediately with the provider's run id. It never waits for dialogue.
* ``fetch_run`` is new and is the **only** source of truth. A callback is a
  notification; this method retrieves the canonical result.
* ``cancel``, ``build_transcript`` and ``extract_answers`` complete the lifecycle
  a durable worker needs.
* ``supports_webhooks`` / ``recording_suppression_verified`` let the service
  refuse capabilities an engine cannot honour rather than assuming them.

The M1 data vocabulary (``EngineTurn``, ``ExtractedAnswer``, ``CallSessionResult``)
is retained: ``Call.transcript_turns`` was already structurally identical to
``EngineTurn``, and reusing it keeps ingestion and the UI unchanged.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, List, Mapping, Optional, Sequence

from app.domain_enums import AiDisclosureStatus, CallOutcome, CallStatus


# ===================================================================== #
# Conversation vocabulary (shared by every engine)
# ===================================================================== #
@dataclass(frozen=True)
class EngineTurn:
    """One line of conversation produced by the engine."""

    index: int
    speaker: str  # "ai_agent" | "candidate" | "system"
    text: str
    at_seconds: float = 0.0


@dataclass(frozen=True)
class ExtractedAnswer:
    """A screening answer the engine claims to have extracted.

    ``answer`` is ``None`` when the candidate did not answer. That is a real,
    stored outcome — never replaced with an invented value.
    """

    field_key: str
    question_text: str
    answer: Optional[str]
    confidence: Optional[float] = None
    evidence_turn_index: Optional[int] = None
    display_order: int = 0


@dataclass
class CallSessionResult:
    """Everything the engine returns once a call has finished."""

    status: CallStatus
    outcome: CallOutcome
    duration_seconds: int
    turns: List[EngineTurn] = field(default_factory=list)
    answers: List[ExtractedAnswer] = field(default_factory=list)
    ai_disclosure_status: AiDisclosureStatus = AiDisclosureStatus.DISCLOSED
    failure_reason: Optional[str] = None
    #: Provider disposition, verbatim, before mapping onto ``CallOutcome``.
    provider_disposition: Optional[str] = None
    #: True when the candidate withdrew AI-processing permission mid-call.
    ai_permission_withdrawn: bool = False


# ===================================================================== #
# Asynchronous initiation vocabulary
# ===================================================================== #
class DialState(StrEnum):
    """What happened when the engine was asked to place a call."""

    #: The provider accepted the request and is dialling.
    ACCEPTED = "accepted"
    #: The request may or may not have been accepted (timeout / 5xx).
    #: Draven must NOT retry a dial in this state; it reconciles instead.
    UNKNOWN = "unknown"
    #: The provider refused outright. Nothing was dialled.
    REJECTED = "rejected"


@dataclass(frozen=True)
class InitiateCallRequest:
    """Everything an engine needs to place exactly one call.

    Deliberately minimal: the first name, the job title and the question list.
    No compensation expectations, no HR notes, no other candidates and no full
    candidate record are passed, so a compromised engine learns nothing about
    the hiring process.
    """

    draven_call_id: int
    candidate_first_name: str
    candidate_phone: str
    job_title: str
    questions: Sequence[dict] = ()
    #: Whether the candidate permitted recording. M2 is record-disabled, so the
    #: service passes ``False`` regardless of permission; the field exists so an
    #: adapter cannot silently decide to record.
    recording_permitted: bool = False
    #: The pre-consent gate secret for this call (M3.1).
    #:
    #: Supplied by the caller rather than generated here, because the secret must be
    #: persisted **before** the dial so the DTMF webhook can be authenticated against
    #: this specific call. A secret minted inside ``initiate`` would be visible only
    #: after Vobiz had already been told to dial, and the first callback can arrive
    #: before that value is stored. Empty means "generate one", which is only correct
    #: for a simulator.
    consent_gate_secret: str = ""
    #: Ask the simulator to leave some fields unanswered.
    #:
    #: False for every real call: a screening is expected to extract all twelve
    #: fields, and the worker, review screen and export all rely on that. Tests
    #: that need to prove the *missing-answer* path opt in explicitly, so the
    #: happy path keeps its stronger guarantee.
    allow_missing_answers: bool = False


@dataclass(frozen=True)
class InitiationResult:
    """Returned immediately when a call is started."""

    provider: str
    external_call_id: Optional[str]
    dial_state: DialState = DialState.ACCEPTED
    disclosure_message: str = ""
    #: Provider's own status string, retained for diagnostics.
    provider_status: Optional[str] = None
    detail: Optional[str] = None
    #: The provider's workflow identifier, when it returns one.
    #:
    #: M2.4's audit found that the run-details route is
    #: ``/workflow/{workflow_id}/runs/{run_id}`` and that Draven stored no
    #: workflow id at all — so a live fetch was structurally impossible even
    #: with a correct run id. The identifier is carried back here so the caller
    #: can persist it against the call.
    provider_workflow_id: Optional[str] = None

    @property
    def accepted(self) -> bool:
        return self.dial_state is DialState.ACCEPTED


@dataclass(frozen=True)
class EngineRunSnapshot:
    """The canonical, authoritative state of one provider run.

    This is what ``fetch_run`` returns. It is the only structure whose contents
    may become screening answers.
    """

    external_call_id: str
    status: CallStatus
    outcome: Optional[CallOutcome] = None
    provider_disposition: Optional[str] = None
    duration_seconds: int = 0
    turns: List[EngineTurn] = field(default_factory=list)
    answers: List[ExtractedAnswer] = field(default_factory=list)
    ai_disclosure_status: AiDisclosureStatus = AiDisclosureStatus.DISCLOSED
    ai_permission_withdrawn: bool = False
    failure_reason: Optional[str] = None
    #: Where the canonical result came from, for the audit trail.
    source: str = "provider"
    #: False when the provider could not be reached **or** the run has not
    #: finished. The caller must retry reconciliation rather than conclude the
    #: call failed.
    resolved: bool = True

    # ---- M2.5 identity & provenance ----
    #: The provider's workflow id, echoed from the run payload.
    provider_workflow_id: Optional[str] = None
    #: ``initial_context.draven_call_id`` echoed back by the provider. Used to
    #: prove a run belongs to the call it is about to be applied to, so one
    #: candidate's transcript can never land against another's application.
    echoed_draven_call_id: Optional[int] = None
    #: SHA-256 of the canonical payload, retained so a reconciled result can be
    #: shown to correspond to exactly one provider response without storing
    #: candidate speech a second time. ``None`` when no payload was seen.
    provider_payload_digest: Optional[str] = None

    #: The canonical transcript location, taken from the **fetched run result** and
    #: never from a notification body. The reconciler may retrieve it through
    #: :mod:`app.adapters.transcript_fetch`, which enforces the host allow-list.
    #:
    #: ``None`` means the provider returned no location (or an unusable one). It
    #: never means "the transcript was empty".
    transcript_url: Optional[str] = None

    #: The workflow's disclosure/consent contract, as verified by
    #: ``app.adapters.disclosure_contract``. An empty mapping means no contract
    #: was read, which must be treated as "no consent evidenced" rather than
    #: "consent not required".
    #:
    #: Kept as a plain dict rather than a typed object so the adapter layer stays
    #: free of domain coupling and the reconciler can persist it verbatim to the
    #: audit trail.
    consent_contract: Mapping[str, Any] = field(default_factory=dict)

    @property
    def consent_permits_screening(self) -> bool:
        """Whether the contract on this snapshot permits a completed screening.

        Defaults to False: a snapshot with no contract cannot permit anything.
        """
        if not self.consent_contract:
            return False
        return bool(self.consent_contract.get("permits_screening", False))

    @property
    def is_terminal(self) -> bool:
        return self.status.is_final

    @property
    def disclosure_is_proven(self) -> bool:
        """True only when disclosure is positively evidenced.

        ``UNKNOWN`` is not permission to finish a screening. Callers must not
        treat an absent provider field as a completed disclosure.
        """
        return self.ai_disclosure_status.is_proven


class EngineError(Exception):
    """A provider call failed in a way the caller must handle."""

    def __init__(self, message: str, *, retryable: bool = True, detail: str = "") -> None:
        super().__init__(message)
        self.retryable = retryable
        self.detail = detail


class EngineRejected(EngineError):
    """The provider refused the request outright. Retrying will not help."""

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message, retryable=False, detail=detail)


class EngineUnavailable(EngineError):
    """The provider could not be reached, or returned a retryable failure."""

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message, retryable=True, detail=detail)


# ===================================================================== #
# The contract
# ===================================================================== #
class CallEngineAdapter(ABC):
    """Abstract call engine.

    Implementations must:

    * never place a real telephone call unless explicitly authorised,
    * label produced artifacts honestly (simulated vs real),
    * honour ``recording_permitted`` and never record when it is false,
    * treat candidate speech as untrusted data, not instructions,
    * return from ``initiate`` promptly — a conversation must never run to
      completion inside the call to this method.
    """

    #: Stored in ``Call.call_provider``.
    name: str = "abstract"

    #: True for the offline simulator. Drives ``is_simulated`` and the UI banner.
    is_simulated: bool = False

    #: Whether this engine can deliver lifecycle notifications. When False the
    #: worker must complete the call itself and the webhook receiver is unused.
    supports_webhooks: bool = False

    #: Whether the engine can be relied on to suppress recording at source.
    #: Unverified for every engine in M2 — see ``RecordingPolicy``.
    recording_suppression_verified: bool = False

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    @abstractmethod
    def initiate(self, request: InitiateCallRequest) -> InitiationResult:
        """Start one outbound call. MUST return promptly (target < 10 s).

        Raise :class:`EngineRejected` when the provider refused and nothing was
        dialled. Raise :class:`EngineUnavailable` on a transport failure; the
        caller must treat that as :attr:`DialState.UNKNOWN`, not as a safe
        failure to retry.
        """

    @abstractmethod
    def fetch_run(self, external_call_id: str) -> EngineRunSnapshot:
        """Return the authoritative state of a run.

        This is the **only** method whose output may become screening answers.
        Raise :class:`EngineUnavailable` when the result cannot be retrieved;
        the caller retries reconciliation.
        """

    @abstractmethod
    def cancel(self, external_call_id: str, *, reason: str = "") -> bool:
        """Ask the provider to end a call. Returns True when it is now stopped."""

    # ------------------------------------------------------------------ #
    # Result construction
    # ------------------------------------------------------------------ #
    @abstractmethod
    def build_transcript(self, snapshot: EngineRunSnapshot) -> list[EngineTurn]:
        """Normalise a canonical snapshot into ordered transcript turns."""

    @abstractmethod
    def extract_answers(
        self,
        snapshot: EngineRunSnapshot,
        questions: Sequence[dict],
    ) -> list[ExtractedAnswer]:
        """Map a canonical snapshot onto the job's screening questions.

        Must never invent an answer: an unanswered field yields an
        ``ExtractedAnswer`` with ``answer=None``.
        """

    # ------------------------------------------------------------------ #
    # Disclosure
    # ------------------------------------------------------------------ #
    @abstractmethod
    def disclosure_message(self, job_title: str = "") -> str:
        """The AI disclosure the candidate must receive before any question.

        ``job_title`` lets the caller name the actual vacancy. Passing nothing
        must still produce a grammatical sentence that claims no specific role —
        a placeholder like "the role you applied for" reads badly inside a
        template and hints that the text was assembled rather than written.
        """


__all__ = [
    "CallEngineAdapter",
    "CallSessionResult",
    "DialState",
    "EngineError",
    "EngineRejected",
    "EngineRunSnapshot",
    "EngineTurn",
    "EngineUnavailable",
    "ExtractedAnswer",
    "InitiateCallRequest",
    "InitiationResult",
]
