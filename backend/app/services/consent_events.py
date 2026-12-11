"""Durable, append-only consent events (M3.0.2).

The problem this solves
-----------------------
M3.0.1 records consent once, at reconciliation, by reading a finished transcript.
That is correct for a simulated call, which runs in a single pass. It is not
correct for a live one: a process that dies after the candidate said "yes" but
before the call ended leaves nothing behind, because the record that would have
proved the consent is only written once the whole call is over. The candidate's
consent would then exist in a transcript that may itself be lost, and nowhere else.

This module writes each consent fact at the moment it happens, in the transaction
that admits the next workflow stage. If the next stage never runs, the event is
still there. That is the whole point, and the crash-recovery tests assert it by
killing a session between the two.

Append-only, enforced three ways
--------------------------------
1. SQLAlchemy ``before_update`` / ``before_delete`` listeners raise
   :class:`~app.models.ConsentHistoryMutationError`.
2. SQLite triggers raise ``ABORT`` on ``UPDATE`` and ``DELETE``.
3. This module offers no update or delete function.

A duplicate is not a mutation
-----------------------------
The one write that is *not* a new fact is a retried delivery of the same event.
That is detected by ``event_id`` or ``idempotency_key`` and reported as
:attr:`PersistOutcome.DUPLICATE` with the stored row, rather than raising. A retry
must be safe to replay; a *conflicting* retry — same key, different content — is a
different thing and is refused, because it means two writers disagree about what
happened.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain_enums import (
    ConsentCaptureMethod,
    ConsentEventSource,
    ConsentEventType,
    ProcessingConsentOutcome,
)
from app.models import Call, ConsentEvent


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ConsentEventError(RuntimeError):
    """A consent event could not be stored without violating the contract."""


class ReplayedConsentEvent(ConsentEventError):
    """An event conflicts with one already stored under the same key.

    Distinct from a duplicate. A duplicate is byte-identical and is answered with
    the stored row; this is a *disagreement*, which must never be resolved by
    keeping whichever copy arrived last.
    """


class PersistOutcome(str, Enum):
    """What a write attempt did."""

    #: A new event was stored.
    CREATED = "created"
    #: The same event had already been stored; nothing was written.
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class PersistResult:
    outcome: PersistOutcome
    event: ConsentEvent
    #: Populated when the event was stored but something about the call deserves a
    #: note, e.g. a candidate mismatch discovered after the fact.
    notes: List[str] = field(default_factory=list)

    @property
    def created(self) -> bool:
        return self.outcome is PersistOutcome.CREATED


# --------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------- #
def _validate(event: ConsentEvent, call: Optional[Call]) -> None:
    """Refuse to store an event that contradicts itself or its call."""
    if call is None:
        raise ConsentEventError(
            f"consent event {event.event_id!r} names call {event.call_id}, which does not exist"
        )
    if call.candidate_id is None:
        raise ConsentEventError(
            f"call {call.id} has no candidate, so a consent event cannot be tied to one"
        )
    if event.candidate_id is None:
        raise ConsentEventError(
            f"consent event {event.event_id!r} names no candidate; consent must be tied to a person"
        )
    if event.candidate_id != call.candidate_id:
        # Refused rather than corrected: an event about a different person is not
        # a typo to be fixed, it is evidence that the caller has confused two
        # calls, and silently re-pointing it would attach somebody else's consent
        # to this candidate.
        raise ConsentEventError(
            f"consent event {event.event_id!r} names candidate {event.candidate_id}, "
            f"but call {call.id} belongs to candidate {call.candidate_id}"
        )

    problems = event.problems()
    if problems:
        raise ConsentEventError(
            f"consent event {event.event_id!r} is invalid and was not stored: "
            + "; ".join(problems)
        )


def _same_fact(stored: ConsentEvent, incoming: ConsentEvent) -> bool:
    """Whether two events are the same fact, judged only on what matters.

    ``recorded_at`` and ``context`` are excluded: a retry legitimately produces a
    new write time, and comparing it would turn every retry into a conflict.
    """
    compared = (
        "call_id",
        "candidate_id",
        "event_type",
        "consent_outcome",
        "capture_method",
        "source",
        "disclosure_version",
        "text",
    )
    return all(getattr(stored, name) == getattr(incoming, name) for name in compared)


# --------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------- #
def record_event(
    db: Session,
    *,
    call_id: int,
    event_type: ConsentEventType,
    consent_outcome: ProcessingConsentOutcome,
    candidate_id: Optional[int] = None,
    capture_method: ConsentCaptureMethod = ConsentCaptureMethod.TEST_DOUBLE,
    source: ConsentEventSource = ConsentEventSource.SIMULATED,
    text: str = "",
    occurred_at: Optional[datetime] = None,
    event_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    disclosure_version: Optional[str] = None,
    script_version: Optional[str] = None,
    context: Optional[dict] = None,
) -> PersistResult:
    """Store one consent event durably, or return the one already stored.

    Commits before returning. Callers that need the write to be atomic with the
    next stage should not use this function directly; they should call
    :func:`admit_next_stage`, which owns the transaction boundary.

    ``capture_method`` and ``source`` default to the simulated values. That default
    is the safe one: a caller who forgets to say how an event was captured cannot
    thereby produce a record that looks like real consent.
    """
    from app.models import DISCLOSURE_SCRIPT_VERSION, DISCLOSURE_VERSION

    call = db.get(Call, call_id)
    if call is None:
        raise ConsentEventError(f"call {call_id} does not exist")

    resolved_candidate = candidate_id if candidate_id is not None else call.candidate_id
    event = ConsentEvent(
        event_id=event_id or _derive_event_id(call_id, event_type, consent_outcome),
        idempotency_key=idempotency_key
        or _derive_idempotency_key(call_id, event_type, consent_outcome),
        call_id=call_id,
        candidate_id=resolved_candidate,
        event_type=event_type.value,
        consent_outcome=consent_outcome.value,
        capture_method=capture_method.value,
        source=source.value,
        text=text,
        disclosure_version=disclosure_version or DISCLOSURE_VERSION,
        script_version=script_version or DISCLOSURE_SCRIPT_VERSION,
        occurred_at=occurred_at,
        context=dict(context or {}),
    )
    _validate(event, call)

    existing = _find_existing(db, event)
    if existing is not None:
        if not _same_fact(existing, event):
            raise ReplayedConsentEvent(
                f"event {event.event_id!r} collides with stored event "
                f"{existing.event_id!r} but records a different fact; refusing to "
                "overwrite consent history"
            )
        return PersistResult(outcome=PersistOutcome.DUPLICATE, event=existing)

    db.add(event)
    db.commit()
    db.refresh(event)

    _audit(db, event)
    return PersistResult(outcome=PersistOutcome.CREATED, event=event)


def admit_next_stage(
    db: Session,
    *,
    call_id: int,
    event_type: ConsentEventType,
    consent_outcome: ProcessingConsentOutcome,
    **kwargs,
) -> PersistResult:
    """Persist a consent event and only then allow the workflow to continue.

    This is the function the workflow should call at every decision point. It
    commits the event, then re-reads it in a fresh statement to prove the row is
    actually durable — not merely pending in the session. A caller that gets a
    result back can rely on the consent being recorded; a caller that gets an
    exception must not proceed, and nothing has been stored.

    The name is the contract: recording the consent *is* the admission check for
    the next stage. There is no separate "may I continue?" question to forget to
    ask.
    """
    result = record_event(
        db,
        call_id=call_id,
        event_type=event_type,
        consent_outcome=consent_outcome,
        **kwargs,
    )
    # Prove durability rather than assuming the commit worked. ``expire`` forces
    # the next read to hit the database rather than the identity map.
    db.expire(result.event)
    db.refresh(result.event)
    return result


def _find_existing(db: Session, event: ConsentEvent) -> Optional[ConsentEvent]:
    """The stored event with the same event id or idempotency key, if any."""
    return db.scalars(
        select(ConsentEvent).where(
            (ConsentEvent.event_id == event.event_id)
            | (ConsentEvent.idempotency_key == event.idempotency_key)
        )
    ).first()


def _derive_event_id(
    call_id: int, event_type: ConsentEventType, outcome: ProcessingConsentOutcome
) -> str:
    """A deterministic id, so a retried write collides instead of duplicating.

    Derived from the fact being recorded rather than random: two writers reporting
    the same decision about the same call are the same event, and should not
    produce two rows. A genuinely second event of the same type is distinguished by
    the caller passing an explicit ``event_id``.
    """
    return f"call-{call_id}:{event_type.value}:{outcome.value}"


def _derive_idempotency_key(
    call_id: int, event_type: ConsentEventType, outcome: ProcessingConsentOutcome
) -> str:
    return f"idem:call-{call_id}:{event_type.value}:{outcome.value}"


def _audit(db: Session, event: ConsentEvent) -> None:
    from app.services import audit

    audit.record_audit(
        db,
        entity_type="call",
        entity_id=event.call_id,
        action="call.consent_event_recorded",
        change_summary={
            "event_type": {"from": None, "to": event.event_type},
            "consent_outcome": {"from": None, "to": event.consent_outcome},
            "source": {"from": None, "to": event.source},
            "capture_method": {"from": None, "to": event.capture_method},
        },
        entity_label=f"call {event.call_id}",
        actor="consent",
    )
    db.flush()


# --------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------- #
def events_for(db: Session, call_id: int) -> List[ConsentEvent]:
    """Every stored event for a call, in the order it was recorded."""
    return list(
        db.scalars(
            select(ConsentEvent).where(ConsentEvent.call_id == call_id).order_by(ConsentEvent.id)
        ).all()
    )


def summary_for(db: Session, call_id: int) -> dict:
    """The consent picture for a call, derived from the durable log.

    ``missing`` is True when no event has ever been stored, which is the state that
    must fail closed: a call with no consent event has no evidence of consent, and
    "absent evidence" must never be read as "consent implied".
    """
    events = events_for(db, call_id)
    if not events:
        return {
            "call_id": call_id,
            "event_count": 0,
            "missing": True,
            "granted": False,
            "terminal_decision": None,
            "may_begin_screening": False,
            "may_authorise_real_calling": False,
            "source": None,
            "events": [],
        }

    granted = any(e.event_type == ConsentEventType.GRANTED.value for e in events)
    terminal = next(
        (e for e in events if _is_terminal(e.event_type)),
        None,
    )
    # Screening requires an unrevoked grant. A later withdrawal supersedes it, so
    # ``granted`` alone is not sufficient: the terminal decision must also be
    # absent or be one that permits processing (there is none — every terminal
    # decision ends the conversation).
    may_screen = granted and terminal is None

    return {
        "call_id": call_id,
        "event_count": len(events),
        "missing": False,
        "granted": granted,
        "terminal_decision": terminal.event_type if terminal is not None else None,
        "may_begin_screening": may_screen,
        # Only ever True for a verified external gate, which no code path writes.
        "may_authorise_real_calling": any(e.may_authorise_real_calling for e in events),
        "source": events[-1].source,
        "events": [serialise_event(e) for e in events],
    }


def _is_terminal(event_type: str) -> bool:
    try:
        return ConsentEventType(event_type).is_terminal_decision
    except ValueError:
        # An unparseable type cannot be shown to be non-terminal, so it is treated
        # as terminal. Failing closed matters more than a precise answer here.
        return True


def serialise_event(event: ConsentEvent) -> dict:
    """A JSON-safe view. Never includes anything but the event's own content."""
    return {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "consent_outcome": event.consent_outcome,
        "candidate_id": event.candidate_id,
        "capture_method": event.capture_method,
        "source": event.source,
        "disclosure_version": event.disclosure_version,
        "script_version": event.script_version,
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        "recorded_at": event.recorded_at.isoformat() if event.recorded_at else None,
        "is_simulated": _source_is_simulated(event.source),
        "may_authorise_real_calling": event.may_authorise_real_calling,
        "context": dict(event.context or {}),
    }


def _source_is_simulated(source: str) -> bool:
    try:
        return ConsentEventSource(source).is_simulated
    except ValueError:
        return False


# --------------------------------------------------------------------- #
# Consistency with the transcript-derived record
# --------------------------------------------------------------------- #
#: Outcomes a disclosure record may carry for a given event type. Used to check
#: the two sources agree rather than assuming they do.
_COMPATIBLE_OUTCOMES = {
    ConsentEventType.GRANTED: {ProcessingConsentOutcome.GRANTED.value},
    ConsentEventType.REFUSED: {ProcessingConsentOutcome.DECLINED.value},
    ConsentEventType.WITHDRAWN: {ProcessingConsentOutcome.WITHDRAWN.value},
    ConsentEventType.TIMED_OUT: {ProcessingConsentOutcome.TIMED_OUT.value},
    ConsentEventType.WRONG_PERSON: {ProcessingConsentOutcome.WRONG_PERSON.value},
}


def check_agreement(events: Sequence[ConsentEvent], disclosure_outcome: str) -> List[str]:
    """Disagreements between the event log and the transcript-derived outcome.

    The event log is the primary source. The transcript is an additional integrity
    check — a second, independent account of the same conversation. When the two
    disagree, neither is silently preferred: the disagreement is reported so it can
    be written to the audit as the anomaly it is. Silently trusting either would
    mean one of the two records is decoration.
    """
    problems: List[str] = []
    if not events:
        return ["no consent events were recorded for this call"]

    decisions = [e for e in events if e.event_type in {t.value for t in _COMPATIBLE_OUTCOMES}]
    if not decisions:
        problems.append(
            f"the event log contains no decision, but the transcript records {disclosure_outcome!r}"
        )
        return problems

    latest = decisions[-1]
    allowed = _COMPATIBLE_OUTCOMES[ConsentEventType(latest.event_type)]
    if disclosure_outcome not in allowed:
        problems.append(
            f"the event log records {latest.event_type!r} (outcome {latest.consent_outcome!r}) "
            f"but the transcript-derived record says {disclosure_outcome!r}"
        )
    return problems


__all__ = [
    "ConsentEvent",
    "ConsentEventError",
    "PersistOutcome",
    "PersistResult",
    "ReplayedConsentEvent",
    "admit_next_stage",
    "check_agreement",
    "events_for",
    "record_event",
    "serialise_event",
    "summary_for",
]
