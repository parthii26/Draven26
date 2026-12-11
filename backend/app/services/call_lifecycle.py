"""Call lifecycle state machine.

Single authority for whether a call may move from one state to another.

Why a separate module
---------------------
Two independent code paths change call state: the background worker (dialling,
running the conversation) and the reconciler (applying a provider result long
after the fact). Both must agree on what is legal, and neither may resurrect a
finished call. Putting the rules here means the worker, the reconciler, the
webhook receiver and the API all share one table.

Guarantees
----------
1. **Forward only.** A call can move to a later point in the progression, or to
   any terminal state *from an active state*. It can never move backwards.
2. **Terminal is absorbing.** Once a call is in a final state, *no* transition is
   permitted. A duplicate or delayed event cannot overwrite a real outcome.
3. **Idempotent.** Moving to the state a call is already in is always allowed and
   is reported as ``changed=False``, so callers can re-apply the same event
   safely without inventing a spurious audit entry.
4. **Explicit reasons.** A refused transition raises :class:`InvalidTransition`
   carrying the current state, the requested state and why, which the reconciler
   turns into an audit event rather than a 500.

States not yet observed
-----------------------
This table was written against five states that no real execution has produced:
``dialling`` beyond a simulated run, ``connected``, ``in_progress``, ``no_answer``
and ``failed``. They are defined because the provider contracts name them and the
reconciler must know what to do if one arrives, but the mock complete in one pass
and never passes through the intermediate connected states.

M3.0.1 adds disclosure to this picture *without* changing it: the record is derived
at reconciliation from a finished transcript, so it is written once at the end and
never transitions. That is adequate for a simulated workflow and is **not** adequate
for a live one, where the disclosure must be persisted at the moment consent is
given — if the process dies mid-call, a record derived only at the end is lost. This
is recorded as an open item in ``M3_0_1_SECURITY_CONSENT_CLOSURE_REPORT.md`` rather
than fixed here, because the live path it protects is blocked.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain_enums import (
    FINAL_CALL_STATUSES,
    PRECONNECT_CALL_STATUSES,
    CallStatus,
)


class InvalidTransition(Exception):
    """A call was asked to change state in a way the lifecycle forbids."""

    def __init__(self, current: CallStatus, requested: CallStatus, reason: str) -> None:
        self.current = current
        self.requested = requested
        self.reason = reason
        super().__init__(
            f"Cannot move call from '{current.value}' to '{requested.value}': {reason}"
        )


@dataclass(frozen=True)
class TransitionDecision:
    """Outcome of asking whether a transition is legal."""

    allowed: bool
    #: False when the call is already in the requested state (a no-op).
    changed: bool
    reason: str = ""

    @property
    def is_noop(self) -> bool:
        return self.allowed and not self.changed


def _as_status(value: object) -> CallStatus | None:
    """Coerce a stored string to ``CallStatus``; ``None`` if unrecognised."""
    if isinstance(value, CallStatus):
        return value
    try:
        return CallStatus(str(value))
    except ValueError:
        return None


def decide(current: object, requested: CallStatus | str) -> TransitionDecision:
    """Return whether ``current`` may become ``requested``.

    Never raises; use :func:`require` when a refusal should raise.
    """
    current_status = _as_status(current)
    requested_status = _as_status(requested)

    if requested_status is None:
        return TransitionDecision(
            allowed=False, changed=False, reason=f"Unknown target state '{requested}'."
        )

    if current_status is None:
        # An unreadable stored state must not be silently overwritten.
        return TransitionDecision(
            allowed=False,
            changed=False,
            reason=f"Stored call state '{current}' is not a recognised state.",
        )

    # Same state: idempotent no-op. Checked BEFORE the terminal guard so that
    # replaying a completion event for a completed call is a harmless no-op
    # rather than an error.
    if current_status is requested_status:
        return TransitionDecision(allowed=True, changed=False, reason="Already in this state.")

    # Terminal is absorbing.
    if current_status in FINAL_CALL_STATUSES:
        return TransitionDecision(
            allowed=False,
            changed=False,
            reason=(
                f"'{current_status.value}' is a terminal state; "
                "it cannot be overwritten by a later or duplicate event."
            ),
        )

    # Forward progression only.
    if requested_status in FINAL_CALL_STATUSES:
        # A call that has not yet been dialled cannot "complete". Allowing it would
        # let a stray duplicate event or a mis-wired reconciler mark a queued call
        # as finished, which would silently skip the conversation altogether.
        #
        # ``incomplete`` is in the same group: it is the other outcome that
        # implies a conversation happened, so a never-dialled call can reach
        # neither. ``failed`` is deliberately *not* restricted — an unreachable
        # provider must still be able to fail a queued call eventually.
        if current_status in PRECONNECT_CALL_STATUSES and requested_status in {
            CallStatus.COMPLETED,
            CallStatus.INCOMPLETE,
        }:
            return TransitionDecision(
                allowed=False,
                changed=False,
                reason=(
                    f"'{current_status.value}' has not been connected, so it cannot "
                    f"reach '{requested_status.value}'."
                ),
            )
        return TransitionDecision(allowed=True, changed=True, reason="Moving to a terminal state.")

    if requested_status.rank <= current_status.rank:
        return TransitionDecision(
            allowed=False,
            changed=False,
            reason=(
                f"'{requested_status.value}' is not later than "
                f"'{current_status.value}'; call states only move forward."
            ),
        )

    return TransitionDecision(allowed=True, changed=True, reason="Allowed forward transition.")


def require(current: object, requested: CallStatus | str) -> TransitionDecision:
    """Like :func:`decide`, but raises :class:`InvalidTransition` on refusal."""
    decision = decide(current, requested)
    if not decision.allowed:
        raise InvalidTransition(
            _as_status(current) or CallStatus.CREATED,
            _as_status(requested) or CallStatus.CREATED,
            decision.reason,
        )
    return decision


def is_active(value: object) -> bool:
    """True when the call may still change state by itself."""
    status = _as_status(value)
    return status is not None and status not in FINAL_CALL_STATUSES


def active_states() -> list[str]:
    """Stored values of every non-terminal state, for SQL ``IN`` clauses."""
    return [status.value for status in CallStatus if status not in FINAL_CALL_STATUSES]


__all__ = [
    "InvalidTransition",
    "TransitionDecision",
    "active_states",
    "decide",
    "is_active",
    "require",
]
