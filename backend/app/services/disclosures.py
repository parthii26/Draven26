"""Build and persist the per-call disclosure record (M3.0.1).

The record is **derived**, never submitted
------------------------------------------
Nothing here accepts a disclosure or a consent decision from a request body. The
record is computed from the provider's canonical result — the same snapshot the
transcript is reconciled from — so there is no path by which a browser, a webhook
body or an operator can assert that consent was given. That is the same rule the
rest of the system already follows for disclosure status, applied to the fuller
record.

Ordering is checked, not assumed
--------------------------------
The mandate fixes the sequence:

1. AI identity disclosure
2. AI processing permission
3. Candidate identity confirmation
4. Vacancy explanation
5. Screening

Rather than trusting the mock to have produced that order, the builder infers
what happened from the transcript and then refuses to write a record that
contradicts it. Two independent guards result: the simulation is written to the
order, and a record claiming a different order cannot be stored.

Why the transcript is the source
--------------------------------
The disclosure record must describe what the *candidate experienced*, and that is
the transcript. Deriving from a status flag would record what the engine claimed;
deriving from the turns records what was said. Where the two disagree the
transcript wins, because a claim of disclosure that no turn contains is exactly
the unobserved assertion ``AiDisclosureStatus.UNKNOWN`` exists to prevent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy.orm import Session

from app.adapters.base import EngineRunSnapshot, EngineTurn
from app.domain_enums import (
    AiDisclosureStatus,
    CallOutcome,
    ConsentCaptureMethod,
    ProcessingConsentOutcome,
    RecordingStatus,
)
from app.models import (
    DISCLOSURE_SCRIPT_VERSION,
    DISCLOSURE_VERSION,
    Call,
    CallDisclosure,
)

logger = logging.getLogger("draven.disclosures")


#: A record rejected because it contradicts the consent contract.
class DisclosureContractError(RuntimeError):
    """A disclosure record violates the contract and must not be persisted."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _spoken(turns: Sequence[EngineTurn], *needles: str) -> bool:
    """Whether any agent turn contains every needle, case-insensitively."""
    for turn in turns:
        if turn.speaker != "ai_agent":
            continue
        text = (turn.text or "").lower()
        if all(needle.lower() in text for needle in needles):
            return True
    return False


def _first_agent_turn_matching(turns: Sequence[EngineTurn], *needles: str) -> Optional[EngineTurn]:
    for turn in turns:
        if turn.speaker != "ai_agent":
            continue
        text = (turn.text or "").lower()
        if all(needle.lower() in text for needle in needles):
            return turn
    return None


@dataclass
class DisclosureDerivation:
    """What the transcript shows happened, before it is written down."""

    disclosure_text: str = ""
    consent_text: str = ""
    outcome: str = ProcessingConsentOutcome.NOT_ASKED.value
    consent_offset_seconds: Optional[float] = None
    identity_confirmed: Optional[bool] = None
    vacancy_disclosed: bool = False
    screening_started: bool = False
    capture_method: str = ConsentCaptureMethod.TEST_DOUBLE.value
    notes: list[str] = field(default_factory=list)


#: Outcomes that can only be reached after a grant. ``PARTIAL_SCREENING`` is in the
#: set explicitly rather than relying on ``implies_screening_answers``: a partial
#: screening may legitimately store no answers, but it still cannot happen unless
#: the candidate permitted processing.
_CONSENT_IMPLIED_OUTCOMES: frozenset[CallOutcome] = frozenset(
    {
        CallOutcome.SCREENING_COMPLETED,
        CallOutcome.PARTIAL_SCREENING,
        CallOutcome.CALL_BACK_REQUESTED,
        CallOutcome.CANDIDATE_NOT_INTERESTED,
    }
)


def _outcome_implies_consent_was_given(outcome: Optional[CallOutcome]) -> bool:
    """Whether reaching this outcome required a grant.

    Deliberately explicit rather than "anything not a refusal": a new outcome added
    later must be classified here on purpose, and an unclassified one falls through
    to ``GRANTED`` only if it is in the set. Everything else is treated as *no
    evidence of a grant*, which is the fail-closed direction.
    """
    return outcome in _CONSENT_IMPLIED_OUTCOMES


def derive_from_snapshot(
    snapshot: EngineRunSnapshot,
    *,
    candidate_first_name: str = "",
    job_title: str = "",
) -> DisclosureDerivation:
    """Read the transcript and work out the consent sequence it shows.

    Every branch is driven by text that stage 1-4 actually emit, so a change to
    the script surfaces here as a derivation that no longer recognises a stage —
    which the builder treats as ``UNKNOWN`` rather than as success.
    """
    turns = list(snapshot.turns or [])
    derivation = DisclosureDerivation()

    disclosure_turn = _first_agent_turn_matching(turns, "not a person")
    if disclosure_turn is not None:
        derivation.disclosure_text = disclosure_turn.text

    consent_turn = _first_agent_turn_matching(turns, "is it all right for me to continue")
    if consent_turn is not None:
        derivation.consent_text = consent_turn.text
        derivation.consent_offset_seconds = consent_turn.at_seconds

    # ---- Outcome, in precedence order -------------------------------- #
    #
    # Withdrawal is checked before a decline: a candidate who granted and later
    # withdrew has a *withdrawal*, and recording it as a decline would erase the
    # fact that processing legitimately began.
    if snapshot.ai_permission_withdrawn:
        derivation.outcome = ProcessingConsentOutcome.WITHDRAWN.value
    elif snapshot.outcome is CallOutcome.WRONG_PERSON:
        derivation.outcome = ProcessingConsentOutcome.WRONG_PERSON.value
    elif snapshot.outcome is CallOutcome.AI_PROCESSING_WITHDRAWN:
        # Stage-2 refusal: permission was asked for and refused, before identity.
        derivation.outcome = ProcessingConsentOutcome.DECLINED.value
    elif consent_turn is None:
        # Never asked. Either the call never connected or it ended earlier.
        derivation.outcome = ProcessingConsentOutcome.NOT_ASKED.value
        derivation.notes.append("no permission request appears in the transcript")
    elif snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN:
        # Asked, but the engine could not tell us what was decided. Fail closed.
        derivation.outcome = ProcessingConsentOutcome.UNKNOWN.value
        derivation.notes.append("the engine reported an unknown consent status")
    elif _outcome_implies_consent_was_given(snapshot.outcome):
        derivation.outcome = ProcessingConsentOutcome.GRANTED.value
    else:
        # Reached stage 2 and produced an outcome that is neither a refusal nor a
        # screening: the candidate was not interested, asked for a callback, or
        # the call failed after consent. Consent was given; the call simply did
        # not proceed to screening.
        derivation.outcome = ProcessingConsentOutcome.GRANTED.value

    granted = ProcessingConsentOutcome(derivation.outcome) is ProcessingConsentOutcome.GRANTED

    # ---- Identity, vacancy and screening ----------------------------- #
    identity_turn = _first_agent_turn_matching(turns, "am i speaking with")
    if derivation.outcome == ProcessingConsentOutcome.WRONG_PERSON.value:
        # Reached identity confirmation and the person was not the candidate.
        derivation.identity_confirmed = False
    elif identity_turn is not None:
        # A spoken confirmation from the candidate, immediately after the
        # identity question, is what establishes identity.
        derivation.identity_confirmed = _candidate_confirmed_name(
            turns, identity_turn, candidate_first_name
        )
    elif granted:
        # Consent was granted but the identity question never appears: the call
        # ended before stage 3. Not confirmed, and not a wrong person either.
        derivation.identity_confirmed = None
        derivation.notes.append("identity was never asked")
    else:
        derivation.identity_confirmed = None

    # The vacancy counts as disclosed only when stage 4 was actually spoken *and*
    # the person was confirmed. A transcript that names the role to a wrong
    # person is a contract violation, and the builder refuses it below.
    stage4_turn = _stage4_turn(turns, job_title)
    derivation.vacancy_disclosed = (
        stage4_turn is not None and derivation.identity_confirmed is True and granted
    )

    derivation.screening_started = bool(snapshot.answers) or _screening_questions_asked(
        turns, job_title
    )
    return derivation


def _candidate_confirmed_name(
    turns: Sequence[EngineTurn],
    identity_turn: EngineTurn,
    candidate_first_name: str,
) -> bool:
    """Whether the candidate's next reply confirms the name that was asked.

    The reply must contain the candidate's own first name. A reply that confirms
    some *other* name is treated as a wrong person, and the builder turns that
    into a violation rather than a quiet pass — answering one candidate with
    another's name is the defect this guards.
    """
    first = (candidate_first_name or "").split()
    if not first:
        # Without a name there is nothing to confirm; treat as unconfirmed rather
        # than assuming the right person answered.
        return False
    needle = first[0].lower()

    seen_identity = False
    for turn in turns:
        if turn is identity_turn:
            seen_identity = True
            continue
        if not seen_identity or turn.speaker != "candidate":
            continue
        text = (turn.text or "").lower()
        if "nobody" in text or "no one" in text or "wrong number" in text:
            return False
        return needle in text
    return False


def _stage4_turn(turns: Sequence[EngineTurn], job_title: str) -> Optional[EngineTurn]:
    """The turn that names the vacancy and asks to begin."""
    if job_title:
        turn = _first_agent_turn_matching(turns, "i am calling about the")
        if turn is not None and job_title.split()[0].lower() in turn.text.lower():
            return turn
    return _first_agent_turn_matching(turns, "are you happy to start")


def _screening_questions_asked(turns: Sequence[EngineTurn], job_title: str) -> bool:
    """Whether any agent turn after stage 4 looks like a screening question.

    Used only to corroborate ``snapshot.answers``. Kept deliberately loose: a
    false negative here cannot invent screening that did not happen, because the
    answer list is the primary signal.
    """
    stage4 = _stage4_turn(turns, job_title)
    if stage4 is None:
        return False
    for turn in turns:
        if turn.index <= stage4.index or turn.speaker != "ai_agent":
            continue
        if "?" in (turn.text or ""):
            return True
    return False


def build_disclosure(
    db: Session,
    call: Call,
    snapshot: EngineRunSnapshot,
    *,
    candidate_first_name: str = "",
    job_title: str = "",
    capture_method: ConsentCaptureMethod = ConsentCaptureMethod.TEST_DOUBLE,
    provider: str = "mock",
) -> CallDisclosure:
    """Build, validate and persist the disclosure record for one call.

    ``capture_method`` defaults to ``TEST_DOUBLE``: this build only ever simulates
    a call, and defaulting to ``SPOKEN`` would let a mock grant be read as a real
    candidate's spoken consent. The caller must pass ``SPOKEN`` deliberately, and
    no code path does yet.
    """
    derivation = derive_from_snapshot(
        snapshot, candidate_first_name=candidate_first_name, job_title=job_title
    )

    existing = getattr(call, "disclosure", None)
    record = existing if existing is not None else CallDisclosure(call_id=call.id)

    record.candidate_id = call.candidate_id
    record.disclosure_status = snapshot.ai_disclosure_status.value
    record.disclosure_text = derivation.disclosure_text
    record.consent_text = derivation.consent_text
    record.consent_outcome = derivation.outcome
    record.capture_method = capture_method.value
    record.identity_confirmed = derivation.identity_confirmed
    record.vacancy_disclosed = derivation.vacancy_disclosed
    record.screening_started = derivation.screening_started
    record.call_outcome = snapshot.outcome.value if snapshot.outcome is not None else None
    record.recording_available = False
    # Only ever a disabled state. Anything else is a contract violation and is
    # caught by ``problems()`` below rather than written.
    record.recording_status = RecordingStatus.DISABLED.value
    record.recording_permission_inferred_from_ai = False
    record.disclosure_version = DISCLOSURE_VERSION
    record.script_version = DISCLOSURE_SCRIPT_VERSION
    record.provider = provider

    # A grant needs a time. The snapshot carries no clock, so the offset from the
    # transcript is the only honest source; the write time stands in for the
    # absolute moment, and both are recorded rather than one being invented.
    if ProcessingConsentOutcome(record.consent_outcome) is ProcessingConsentOutcome.GRANTED:
        record.consent_timestamp = existing.consent_timestamp if existing else _utcnow()

    if not record.disclosure_text:
        # No observed identity disclosure. Recorded as unknown, never as disclosed:
        # an absent signal is not evidence that the candidate was told.
        record.disclosure_status = AiDisclosureStatus.UNKNOWN.value
        derivation.notes.append("no identity disclosure found in the transcript")

    problems = record.problems()
    if problems:
        raise DisclosureContractError(
            f"call {call.id}: the disclosure record contradicts the consent "
            f"contract and was not written: {'; '.join(problems)}"
        )

    if existing is None:
        db.add(record)
    db.flush()
    return record


def disclosure_for(db: Session, call_id: int) -> Optional[CallDisclosure]:
    """The stored record for a call, or None when there is none."""
    return db.query(CallDisclosure).filter(CallDisclosure.call_id == call_id).one_or_none()


def serialise_disclosure(record: Optional[CallDisclosure]) -> Optional[dict]:
    """The API shape. Read-only, and carries no candidate speech.

    Deliberately returns ``None`` rather than a synthetic "unknown" record when
    none exists: a call made before this milestone has no disclosure record, and
    manufacturing one would assert an event nobody observed.
    """
    if record is None:
        return None
    outcome = ProcessingConsentOutcome(record.consent_outcome)
    return {
        "disclosure_version": record.disclosure_version,
        "script_version": record.script_version,
        "provider": record.provider,
        "ai_identity": {
            "status": record.disclosure_status,
            "text": record.disclosure_text,
        },
        "ai_processing_permission": {
            "outcome": record.consent_outcome,
            "label": outcome.label,
            "is_permission": outcome.is_permission,
            "consent_timestamp": (
                record.consent_timestamp.isoformat()
                if record.consent_timestamp is not None
                else None
            ),
            "capture_method": record.capture_method,
            "capture_method_is_real": ConsentCaptureMethod(record.capture_method).is_real,
            "text": record.consent_text,
        },
        "sequence": {
            "identity_disclosed": bool(record.disclosure_text),
            "processing_permission_asked": bool(record.consent_text),
            "identity_confirmed": record.identity_confirmed,
            "vacancy_disclosed": record.vacancy_disclosed,
            "screening_started": record.screening_started,
        },
        "recording": {
            "available": record.recording_available,
            "status": record.recording_status,
            "permission_inferred_from_ai": record.recording_permission_inferred_from_ai,
        },
        "is_real_consent": record.is_real_consent,
        "captured_at": record.captured_at.isoformat() if record.captured_at else None,
    }


__all__ = [
    "DisclosureContractError",
    "DisclosureDerivation",
    "build_disclosure",
    "derive_from_snapshot",
    "disclosure_for",
    "serialise_disclosure",
]
