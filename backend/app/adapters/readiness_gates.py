"""The unresolved readiness gates, in the form a report and a test can share.

Why this module exists
----------------------
The M3.0 report stated that "the four gate items still `UNVERIFIED`" remained.
That number is wrong: the gate set contains **five** UNVERIFIED items and four
BLOCKED ones. The miscount happened because the prose was written by hand while the
gate set was computed elsewhere, and nothing compared the two.

A hand-maintained count in a report is exactly the kind of claim that drifts, so the
count is now derived from the gate set at runtime and the report quotes it. This
module adds the detail a compliance reader needs — owner, acceptance criteria — as
data, keyed by the gate keys that ``activation_gate`` already defines.

The five, confirmed by reading ``evaluate_activation()`` rather than by memory:

=====================  ============================================================
key                    requirement
=====================  ============================================================
call_termination       A withdrawal of consent ends the call itself.
india_eligibility      KYC, an owned Indian caller ID and DLT registration.
media_anchoring        Call media stays inside India.
consent_to_contact     A documented basis for contacting this person.
human_approval         A person explicitly approved this specific call.
=====================  ============================================================

Nothing here can mark a gate verified. ``status`` is read from the gate set, so there
is no second source of truth to disagree with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional

#: Who has to produce the missing evidence.
OWNER_DRAVEN = "Draven"
OWNER_DOGRAH = "Dograh"
OWNER_VOBIZ = "Vobiz"
OWNER_EXTERNAL = "external confirmation"


@dataclass(frozen=True)
class GateDetail:
    """The acceptance criteria a gate needs before it stops being UNVERIFIED.

    Deliberately separate from :class:`app.adapters.activation_gate.Gate`, which
    holds *what the system currently knows*. This holds *what would settle it*, and
    who owes it. Merging the two would let a criterion be confused with evidence.
    """

    key: str
    owner: str
    missing_evidence: str
    acceptance_criteria: str
    #: What a reader should conclude right now. Never "probably fine".
    current_reading: str


GATE_DETAILS: Mapping[str, GateDetail] = {
    "call_termination": GateDetail(
        key="call_termination",
        owner=OWNER_DOGRAH,
        missing_evidence=(
            "Demonstration on a real call that withdrawing permission produces an "
            "end_call_tool tag and a dropped line within a bounded time."
        ),
        acceptance_criteria=(
            "Two things are shown on one observed call: (a) the withdrawal is "
            "detected from the canonical result, and (b) the line drops within the "
            "recorded bound, evidenced by the provider's own call record rather than "
            "by the agent's promise. Draven's own cancel() correctly refuses, so "
            "termination is the engine's responsibility alone."
        ),
        current_reading=(
            "The end_call tool does terminate when the model invokes it, but it is "
            "invoked by the model — prompt compliance, not transport. Draven cannot "
            "terminate from its side."
        ),
    ),
    "india_eligibility": GateDetail(
        key="india_eligibility",
        owner=f"{OWNER_VOBIZ} and {OWNER_EXTERNAL}",
        missing_evidence=(
            "Completed KYC, an owned Indian caller ID, confirmed DLT registration, "
            "and a settled call category (promotional vs service)."
        ),
        acceptance_criteria=(
            "Written confirmation from Vobiz that this account may lawfully place "
            "outbound calls for a recruitment use case, naming the permitted number "
            "type and route, plus the KYC and DLT status on that account. A "
            "self-attested belief that an individual account can dial does not meet "
            "this bar."
        ),
        current_reading=(
            "Unresolved. No account, no number, no KYC, no DLT. See the compliance "
            "registry in provider_contracts for the six recorded questions."
        ),
    ),
    "media_anchoring": GateDetail(
        key="media_anchoring",
        owner=f"{OWNER_DRAVEN} (deployment) and {OWNER_VOBIZ}",
        missing_evidence=(
            "The backend and Dograh hosted in an India region, with the routing confirmed by Vobiz."
        ),
        acceptance_criteria=(
            "A call placed from an India-hosted deployment completes without a "
            "'Violates Media Anchoring' hangup cause, and the hosting region is "
            "recorded against the deployment."
        ),
        current_reading=(
            "Unresolved, and a deployment fact rather than a code defect. Vobiz "
            "fails any call whose media leaves India."
        ),
    ),
    "consent_to_contact": GateDetail(
        key="consent_to_contact",
        owner=OWNER_DRAVEN,
        missing_evidence=(
            "For a real candidate: recorded consent to be contacted about a specific "
            "application, retained with its provenance."
        ),
        acceptance_criteria=(
            "A stored basis for contacting this specific person about this specific "
            "application, retrievable at the moment of dialling. For a controlled "
            "test the owner's own number satisfies it by ownership; for a candidate "
            "it requires a recorded consent event with provenance."
        ),
        current_reading=(
            "Satisfiable for the owner's own number by ownership. Not satisfied for "
            "any real candidate."
        ),
    ),
    "human_approval": GateDetail(
        key="human_approval",
        owner=f"{OWNER_EXTERNAL} (the system owner)",
        missing_evidence=("Explicit approval for one named number for one specific call."),
        acceptance_criteria=(
            "A named approver authorises one call to one number, and that approval is "
            "recorded before the dial. Blanket approval, or approval inferred from a "
            "milestone plan, does not meet this bar."
        ),
        current_reading="Unresolved. No approval has been given; this milestone stops before dialling.",
    ),
}


def unresolved_gates() -> list[dict[str, object]]:
    """Every UNVERIFIED gate, with its detail and its live status.

    The status comes from ``evaluate_activation()``, so this cannot drift from the
    gate set. A gate that gains detail here but becomes VERIFIED upstream simply
    stops appearing.
    """
    from app.adapters.activation_gate import evaluate_activation

    report = evaluate_activation()
    out: list[dict[str, object]] = []
    for gate in report.unverified:
        detail: Optional[GateDetail] = GATE_DETAILS.get(gate.key)
        out.append(
            {
                "key": gate.key,
                "status": gate.status.value,
                "requirement": gate.requirement,
                "current_evidence": gate.detail,
                "remedy_recorded": gate.remedy,
                "owner": detail.owner if detail else "unassigned",
                "missing_evidence": detail.missing_evidence if detail else "",
                "acceptance_criteria": detail.acceptance_criteria if detail else "",
                "current_reading": detail.current_reading if detail else "",
            }
        )
    return out


def blocked_gates() -> list[dict[str, object]]:
    """Every BLOCKED gate, for completeness in the same report."""
    from app.adapters.activation_gate import evaluate_activation

    report = evaluate_activation()
    return [
        {
            "key": gate.key,
            "status": gate.status.value,
            "requirement": gate.requirement,
            "current_evidence": gate.detail,
            "remedy_recorded": gate.remedy,
        }
        for gate in report.blocked
    ]


def readiness_snapshot() -> dict[str, object]:
    """The whole gate picture, with counts computed rather than asserted."""
    from app.adapters.activation_gate import evaluate_activation

    report = evaluate_activation()
    unverified = unresolved_gates()
    blocked = blocked_gates()
    return {
        "verdict": report.verdict.value,
        "may_dial": report.may_dial,
        "unverified_count": len(unverified),
        "blocked_count": len(blocked),
        "unverified": unverified,
        "blocked": blocked,
        # Named as a field so a report cannot quote a stale hand-count again.
        "counts_are_derived": True,
    }


__all__ = [
    "GATE_DETAILS",
    "GateDetail",
    "OWNER_DOGRAH",
    "OWNER_DRAVEN",
    "OWNER_EXTERNAL",
    "OWNER_VOBIZ",
    "blocked_gates",
    "readiness_snapshot",
    "unresolved_gates",
]
