"""The integration boundary for a future external IVR/DTMF consent gate.

Status: **defined, not implemented, and not reachable.** No live path calls this.
It exists so that the pre-consent blocker has a concrete shape to close against,
rather than a paragraph in a report saying "put a gate in front".

The problem it is shaped around
-------------------------------
Dograh v1.53.0 builds `[transport.input(), termination_funnel, stt, ...]`. STT is
the third processor and there is no insertion point before it, so on the current
stack the first thing a candidate says is transcribed whether or not they have
consented. The real fix is not a patch to that pipeline: it is to keep the carrier
media stream away from Dograh until consent has been collected and verified
somewhere that never involves an LLM or a speech-to-text service.

That "somewhere" is the external gate. Its shape, in order:

1. The carrier connects the call to the **gate**, not to Dograh.
2. The gate plays a fixed, pre-recorded prompt. No LLM, no TTS synthesis, no STT.
3. The candidate presses a key. DTMF is decoded by the gate.
4. The gate posts a **signed** consent event to Draven.
5. Only then does Draven release the call to Dograh.

Every one of those is a requirement this module encodes, and each is a way the
design can be wrong in a way that looks fine.

Why signed events, and what the signature is for
------------------------------------------------
A consent event is not self-authenticating. Anyone able to reach an endpoint could
otherwise POST `{"consent": "granted", "call_id": 12}` and unblock a screening that
the candidate refused. The signature binds the event to the gate's key, so a forged
event fails verification.

The signature does **not** prove the candidate consented — nothing in software can.
It proves the gate said so. That distinction is why ``assurance`` is a separate
field and why the default is ``UNVERIFIED``.

Replay is a separate attack from forgery
----------------------------------------
A captured valid event replayed against a *different* call is a forgery the
signature cannot catch, because the signature is valid. Three things are therefore
bound into the signed material: the call, the candidate, and the event id. An event
for call 12 cannot be applied to call 13, and the same event id cannot be applied
twice. ``nonce`` is bound as well so a legitimate retry is distinguishable from a
replay.

Fail-closed defaults
--------------------
* Unknown or missing signature secret: every event is rejected.
* No configured gate: ``gate_available()`` is False and no call can be released.
* An event for a different call or candidate: rejected.
* A terminal or non-active call: rejected.
* Anything unparseable: rejected.

There is no branch in which an unverified event releases a call.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Iterable, Optional

logger = logging.getLogger("draven.consent_gate")

#: The signature scheme. Versioned so a future change cannot be silently replayed
#: against an implementation that interprets the material differently.
SIGNATURE_SCHEME = "draven-consent-gate-hmac-sha256-v1"

#: How long a signed event is accepted after it was minted. A consent event is
#: valid for one call at one moment; accepting an old one would let a stale
#: "granted" answer a later question nobody asked.
MAX_EVENT_AGE_SECONDS = 120

#: Number of past event ids retained per call for replay detection. A call needs
#: at most a handful (prompt replay attempts), so a small window is ample and
#: bounds memory.
_REPLAY_WINDOW = 32


class ConsentGateError(RuntimeError):
    """A consent event could not be accepted. Never carries the shared secret."""


class GateAssurance(StrEnum):
    """How strongly a consent event is established.

    Deliberately ordered from weakest to strongest. Only ``EXTERNALLY_VERIFIED``
    may release a call, and no code path produces it today: the gate it would need
    does not exist.
    """

    #: Nothing is known. The default, and the value on every event this build can
    #: currently construct.
    UNVERIFIED = "unverified"
    #: A signed event from a gate, but the gate itself has not been independently
    #: verified (its prompt wording, its DTMF handling, that it never transcribes).
    GATE_SIGNED = "gate_signed"
    #: A signed event from a gate whose behaviour has been independently verified.
    #: Reserved: requires evidence this milestone cannot produce.
    EXTERNALLY_VERIFIED = "externally_verified"

    @property
    def may_release_call(self) -> bool:
        """Whether this assurance is enough to hand the call to Dograh."""
        return self is GateAssurance.EXTERNALLY_VERIFIED


class ConsentDecision(StrEnum):
    """What the gate heard the candidate do."""

    GRANTED = "granted"
    #: The candidate pressed the "no" key.
    REFUSED = "refused"
    #: No key within the window.
    TIMED_OUT = "timed_out"
    #: A key the prompt does not define.
    INVALID_INPUT = "invalid_input"

    @property
    def is_grant(self) -> bool:
        return self is ConsentDecision.GRANTED

    @property
    def requires_termination(self) -> bool:
        """Whether the call must be ended without screening.

        Every non-grant. A timeout is not a grant, an invalid key is not a grant,
        and neither may be read as one.
        """
        return not self.is_grant


@dataclass(frozen=True)
class ConsentEvent:
    """One signed decision from the external gate.

    All of ``call_id``, ``candidate_id``, ``event_id`` and ``nonce`` are bound into
    the signature, so the event cannot be moved to another call or re-applied.
    """

    event_id: str
    call_id: int
    candidate_id: int
    decision: ConsentDecision
    assurance: GateAssurance
    issued_at: datetime
    nonce: str
    #: The fixed prompt text the candidate heard. Recorded because a consent record
    #: that cannot say what the candidate was asked is not evidence.
    prompt_text: str = ""
    signature: str = ""

    def canonical_material(self) -> bytes:
        """The exact bytes that are signed.

        Field order and separator are fixed and documented here rather than
        derived from ``repr`` or dict ordering, so the signing and verifying sides
        cannot disagree by accident — and so a change to this method is a visible
        protocol change rather than a silent mismatch.
        """
        return "\x1f".join(
            [
                SIGNATURE_SCHEME,
                self.event_id,
                str(self.call_id),
                str(self.candidate_id),
                self.decision.value,
                self.assurance.value,
                self.issued_at.astimezone(timezone.utc).isoformat(),
                self.nonce,
            ]
        ).encode("utf-8")


@dataclass(frozen=True)
class GateResult:
    """The outcome of verifying one event."""

    accepted: bool
    reason: str
    releases_call: bool = False

    @classmethod
    def reject(cls, reason: str) -> "GateResult":
        return cls(accepted=False, reason=reason, releases_call=False)


class ConsentGateBoundary:
    """Verifies consent events. **Not wired into any live path.**

    Constructed only by tests today. ``available`` is False unless a secret is
    supplied, so an application that has not configured a gate cannot verify
    anything and cannot release a call.
    """

    def __init__(
        self,
        secret: str = "",
        *,
        max_event_age_seconds: int = MAX_EVENT_AGE_SECONDS,
        now: Optional[datetime] = None,
    ) -> None:
        self._secret = (secret or "").encode("utf-8")
        self._max_age = max_event_age_seconds
        self._now = now
        #: event ids seen per call, for replay detection.
        self._seen: dict[int, list[str]] = {}

    @property
    def available(self) -> bool:
        """Whether a gate is configured.

        False without a secret. This is the switch that keeps the boundary inert:
        an unconfigured gate verifies nothing and releases nothing.
        """
        return bool(self._secret)

    def _clock(self) -> datetime:
        return self._now if self._now is not None else datetime.now(timezone.utc)

    def sign(self, event: ConsentEvent, secret: str = "") -> str:
        """Produce the signature for an event. Test-facing.

        Lives here rather than in a helper so signing and verification share one
        canonicalisation; two implementations is how a protocol drifts.
        """
        key = (secret or "").encode("utf-8") or self._secret
        if not key:
            raise ConsentGateError("no shared secret is configured, so nothing can be signed.")
        return hmac.new(key, event.canonical_material(), hashlib.sha256).hexdigest()

    def verify(
        self,
        event: ConsentEvent,
        *,
        expected_call_id: int,
        expected_candidate_id: int,
    ) -> GateResult:
        """Verify one event against the call it claims to be about.

        Ordered so the cheapest and most decisive checks run first, and so no
        branch can return ``accepted`` without every check having passed.
        """
        if not self.available:
            return GateResult.reject(
                "no consent gate is configured, so no consent event can be accepted."
            )

        # 1. Signature. Covers the call, candidate, decision, assurance and time.
        expected = self.sign(event)
        if not hmac.compare_digest(expected, event.signature or ""):
            return GateResult.reject("the consent event signature is not valid.")

        # 2. It must be about this call and this candidate. Bound into the
        #    signature, and checked again here so a caller cannot pass a valid
        #    event for another call and have it applied.
        if event.call_id != expected_call_id:
            return GateResult.reject("the consent event is for a different call.")
        if event.candidate_id != expected_candidate_id:
            return GateResult.reject("the consent event is for a different candidate.")

        # 3. Freshness. A stale event is a replayed one in all but intent.
        now = self._clock()
        age = (now - event.issued_at.astimezone(timezone.utc)).total_seconds()
        if age > self._max_age:
            return GateResult.reject(
                f"the consent event is {int(age)}s old, beyond the {self._max_age}s window."
            )
        if age < -self._max_age:
            # A future timestamp is not more trustworthy; it usually means a clock
            # is wrong, and a wrong clock is not a basis for releasing a call.
            return GateResult.reject("the consent event is timestamped in the future.")

        # 4. Replay. Checked after the signature so an attacker cannot fill the
        #    seen-set with forged ids; checked before the decision is applied.
        seen = self._seen.setdefault(event.call_id, [])
        if event.event_id in seen:
            return GateResult.reject("the consent event has already been applied.")
        seen.append(event.event_id)
        if len(seen) > _REPLAY_WINDOW:
            del seen[:-_REPLAY_WINDOW]

        # 5. The decision. A refusal, a timeout or an invalid key is *accepted* as
        #    a well-formed event — it is genuine information — but it never
        #    releases the call.
        if not event.decision.is_grant:
            return GateResult(
                accepted=True,
                reason=(
                    f"the gate reported {event.decision.value!r}; the call must be "
                    "terminated without screening."
                ),
                releases_call=False,
            )

        # 6. Assurance. A grant from an unverified gate is information, not
        #    authority. This is the check that stays False until the external gate
        #    has been independently verified, which is the current state.
        if not event.assurance.may_release_call:
            return GateResult(
                accepted=True,
                reason=(
                    f"the grant is signed but its assurance is {event.assurance.value!r}. "
                    "Only an independently verified gate may release a call to the "
                    "AI pipeline, and none has been verified."
                ),
                releases_call=False,
            )

        return GateResult(
            accepted=True,
            reason="the grant is signed and comes from an independently verified gate.",
            releases_call=True,
        )


# --------------------------------------------------------------------- #
# The integration contract, as data
# --------------------------------------------------------------------- #
@dataclass(frozen=True)
class GateRequirement:
    """One thing the external gate must establish before this boundary is used."""

    key: str
    requirement: str
    why: str
    #: Who has to produce the evidence. Never "Draven" for the gate's own
    #: behaviour: Draven cannot verify a system it does not operate.
    owner: str


#: What must be true before the gate is trusted. Recorded rather than implemented,
#: because implementing a gate in this milestone would be the speculative Vobiz
#: work the mandate forbids.
GATE_REQUIREMENTS: tuple[GateRequirement, ...] = (
    GateRequirement(
        key="no_stt_before_consent",
        requirement=(
            "Caller audio reaches no STT, no LLM and no recorder before consent is verified."
        ),
        why=(
            "This is the blocker. If the gate forwards media to Dograh before it has "
            "a decision, nothing has changed."
        ),
        owner="external gate provider, verified independently",
    ),
    GateRequirement(
        key="fixed_prompt",
        requirement="The prompt is fixed and served without an LLM or TTS synthesis.",
        why=(
            "A synthesised prompt is itself processing, and its content could drift "
            "from the disclosure contract under model change."
        ),
        owner="external gate provider",
    ),
    GateRequirement(
        key="dtmf_decode",
        requirement="DTMF is decoded on the gate, not by Dograh.",
        why=(
            "Dograh v1.53.0-1.54.0 have no DTMF handler on the Vobiz/Plivo media path; the "
            "digits are not available there at all."
        ),
        owner="external gate provider",
    ),
    GateRequirement(
        key="signed_event",
        requirement=(
            "The decision arrives as an HMAC-signed event bound to the call, the "
            "candidate and a single-use event id."
        ),
        why="An unsigned event is an unauthenticated claim that anyone could POST.",
        owner="external gate provider; Draven verifies",
    ),
    GateRequirement(
        key="safe_termination",
        requirement=(
            "Refusal, timeout and invalid input terminate the call without opening the AI pipeline."
        ),
        why=(
            "The dangerous default is to proceed on timeout because it is easier to "
            "demo. A timeout is not a grant."
        ),
        owner="external gate provider; Draven verifies the outcome",
    ),
    GateRequirement(
        key="independent_verification",
        requirement=(
            "An independent observer confirms the gate's behaviour on a real call, "
            "including that no pre-consent audio reaches any transcription service."
        ),
        why=(
            "The gate's own logs asserting this are not evidence; the whole point is "
            "that the claim is about something outside Draven."
        ),
        owner="external confirmation",
    ),
)


def gate_status(secret: str = "") -> dict[str, object]:
    """Report whether a gate is configured, and what is still required.

    ``configured`` is False in this build. ``ready`` is always False: the last
    requirement is independent verification, which cannot be satisfied by
    configuration.
    """
    boundary = ConsentGateBoundary(secret)
    unresolved = [r.key for r in GATE_REQUIREMENTS]
    return {
        "configured": boundary.available,
        "ready": False,
        "signature_scheme": SIGNATURE_SCHEME,
        "max_event_age_seconds": MAX_EVENT_AGE_SECONDS,
        "unresolved_requirements": unresolved,
        "requirements": [
            {"key": r.key, "requirement": r.requirement, "why": r.why, "owner": r.owner}
            for r in GATE_REQUIREMENTS
        ],
        # Stated as a field so no consumer can read this dict and conclude the
        # pre-consent blocker is closed.
        "pre_consent_blocker_closed": False,
    }


def known_event_ids(boundary: ConsentGateBoundary, call_id: int) -> Iterable[str]:
    """Event ids already applied for a call. Diagnostics only."""
    return tuple(boundary._seen.get(call_id, ()))


__all__ = [
    "ConsentDecision",
    "ConsentEvent",
    "ConsentGateBoundary",
    "ConsentGateError",
    "GATE_REQUIREMENTS",
    "GateAssurance",
    "GateRequirement",
    "GateResult",
    "MAX_EVENT_AGE_SECONDS",
    "SIGNATURE_SCHEME",
    "gate_status",
    "known_event_ids",
]
