"""Whether Draven is allowed to place a real telephone call.

This module exists because "the adapter is implemented" and "we may dial a real
person" are different questions, and conflating them is how a system calls
someone it should not have. Every gate here was written against a verified
finding from the M2.6 and Fast-Track audits; none is speculative.

The verdict is a **conjunction**. There is no weighting, no scoring, no
"mostly ready". One unmet gate blocks the call, and the report says exactly
which one and what would satisfy it.

Three verdicts, per the product requirement:

``READY_FOR_CONTROLLED_TEST_CALL``
    Every automatable gate passed. A single manually-initiated call to a number
    the operator owns may be made after explicit human approval — this verdict
    never authorises a call by itself.

``CONDITIONALLY_READY``
    Nothing is technically unsound, but at least one gate needs a human act
    (KYC, DLT registration, a demonstrated workflow contract) before a call
    would be lawful or provable.

``NOT_READY``
    A gate that no amount of paperwork fixes is unmet: a capability the
    provider does not have, a setting that would record a caller without
    consent, or a missing disclosure contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Sequence


class GateStatus(str, Enum):
    """How a single gate stands."""

    PASSED = "passed"
    #: Needs a human act — paperwork, a payment, a recorded demonstration.
    UNVERIFIED = "unverified"
    #: Unmet and not fixable by paperwork alone.
    BLOCKED = "blocked"


class Readiness(str, Enum):
    READY_FOR_CONTROLLED_TEST_CALL = "ready_for_controlled_test_call"
    CONDITIONALLY_READY = "conditionally_ready"
    NOT_READY = "not_ready"


@dataclass(frozen=True)
class Gate:
    """One precondition for placing a real call."""

    key: str
    #: What has to be true, in the operator's language.
    requirement: str
    status: GateStatus
    #: Why it is in this state, with the evidence behind it.
    detail: str
    #: What would move it to PASSED. Empty for a gate already passed.
    remedy: str = ""

    @property
    def passed(self) -> bool:
        return self.status is GateStatus.PASSED


@dataclass(frozen=True)
class ActivationReport:
    """The full gate set and the verdict it implies."""

    gates: tuple[Gate, ...] = ()
    #: Free-text notes for the operator, e.g. why a gate is only advisory.
    notes: tuple[str, ...] = ()

    @property
    def blocked(self) -> tuple[Gate, ...]:
        return tuple(g for g in self.gates if g.status is GateStatus.BLOCKED)

    @property
    def unverified(self) -> tuple[Gate, ...]:
        return tuple(g for g in self.gates if g.status is GateStatus.UNVERIFIED)

    @property
    def verdict(self) -> Readiness:
        """Blocked wins over unverified; unverified wins over ready."""
        if self.blocked:
            return Readiness.NOT_READY
        if self.unverified:
            return Readiness.CONDITIONALLY_READY
        return Readiness.READY_FOR_CONTROLLED_TEST_CALL

    @property
    def may_dial(self) -> bool:
        """Whether an *automated* dial is permitted.

        Always False without human sign-off. The method exists so that calling
        code cannot mistake a READY verdict for permission: a test call is placed
        manually, once, by a person.
        """
        return False

    def to_dict(self) -> dict[str, object]:
        return {
            "verdict": self.verdict.value,
            "may_dial_automatically": self.may_dial,
            "blocked": [
                {"key": g.key, "requirement": g.requirement, "detail": g.detail}
                for g in self.blocked
            ],
            "unverified": [
                {
                    "key": g.key,
                    "requirement": g.requirement,
                    "detail": g.detail,
                    "remedy": g.remedy,
                }
                for g in self.unverified
            ],
            "gates": [
                {
                    "key": g.key,
                    "requirement": g.requirement,
                    "status": g.status.value,
                    "detail": g.detail,
                    "remedy": g.remedy,
                }
                for g in self.gates
            ],
            "notes": list(self.notes),
        }


# --------------------------------------------------------------------------- #
# Gate builders
# --------------------------------------------------------------------------- #
def _disclosure_gate(contract_demonstrated: bool) -> Gate:
    if contract_demonstrated:
        return Gate(
            key="disclosure_contract",
            requirement=(
                "The workflow speaks the AI-disclosure clause and records the "
                "candidate's answer in the agreed field."
            ),
            status=GateStatus.PASSED,
            detail="A recorded demonstration verified the clause is spoken.",
        )
    return Gate(
        key="disclosure_contract",
        requirement=(
            "The workflow speaks the AI-disclosure clause and records the "
            "candidate's answer in the agreed field."
        ),
        status=GateStatus.BLOCKED,
        detail=(
            "Dograh v1.53.0 has no disclosure or consent field (six-term search "
            "over the source returns zero matches). A workflow can emit one via "
            "extraction_variables plus a webhook template, but no workflow has "
            "been built or demonstrated, so every call currently resolves to "
            "UNKNOWN and no screening may be completed."
        ),
        remedy=(
            "Build the workflow with the contract fields, run one approved test "
            "call, and confirm the transcript shows the clause spoken before the "
            "first question and the field populated afterwards."
        ),
    )


def _pre_consent_processing_gate(residual_risk_accepted: bool) -> Gate:
    """The gate M2.6 did not have a name for.

    Verified from ``pipeline_builder.build_pipeline``: the processor order is
    ``transport.input() -> termination_funnel -> stt -> answer_supervisor ->
    ... -> llm_gate``. The ``llm_gate`` holds inference only; its own docstring
    says "Only inference is gated". So the candidate's speech is transcribed
    from the instant the call connects, before any consent question is answered.
    """
    if residual_risk_accepted:
        return Gate(
            key="pre_consent_processing",
            requirement=(
                "No candidate speech is transcribed or sent to a model before the "
                "candidate grants AI-processing consent."
            ),
            status=GateStatus.PASSED,
            detail=(
                "The limitation is unchanged and unavoidable in v1.53.0, but it "
                "has been explicitly accepted with counsel's sign-off rather than "
                "left unexamined. Screening evidence produced before consent must "
                "still be discarded."
            ),
        )
    return Gate(
        key="pre_consent_processing",
        requirement=(
            "No candidate speech is transcribed or sent to a model before the "
            "candidate grants AI-processing consent."
        ),
        status=GateStatus.BLOCKED,
        detail=(
            "There is no pre-consent consent collection. Dograh v1.53.0 has no "
            "IVR or DTMF node (node types are startCall, endCall, agentNode, "
            "globalNode, trigger, webhook, qa), and STT is inserted ahead of the "
            "consent gate, which gates inference only. Audio is additionally "
            "buffered in memory for the whole call regardless of the recording "
            "upload flag. Anything said before consent is therefore already "
            "processed."
        ),
        remedy=(
            "Either accept this explicitly as a documented residual risk with "
            "counsel's sign-off, or place the consent step outside Dograh (a "
            "carrier-side IVR or a screening leg) before the AI leg connects. "
            "Neither is implemented."
        ),
    )


def _termination_gate(termination_available: bool) -> Gate:
    """Withdrawal must be able to end the call — from inside the workflow.

    M2.6 concluded that withdrawal could not stop a call, because there is no
    *API* to terminate one. That was correct about the API and incomplete about
    the system: the ``end_call`` tool runs inside the pipeline and pushes a
    terminal frame to the transport, which drops the line. What remains
    unproven is the *trigger* — whether the agent invokes it promptly and
    reliably when permission is withdrawn.
    """
    if termination_available:
        return Gate(
            key="call_termination",
            requirement="A withdrawal of consent ends the call itself.",
            status=GateStatus.PASSED,
            detail="The end_call tool executes a real termination inside the pipeline.",
        )
    return Gate(
        key="call_termination",
        requirement="A withdrawal of consent ends the call itself.",
        status=GateStatus.UNVERIFIED,
        detail=(
            "The end_call tool does terminate: it sets the disposition, plays the "
            "goodbye, then calls end_call_with_reason, which queues CancelFrame or "
            "EndFrame (abort_immediately) and ends even on error. But it is "
            "invoked by the model, so prompt compliance — not transport — is the "
            "open question. Draven additionally still cannot terminate from its "
            "own side; its cancel() correctly refuses."
        ),
        remedy=(
            "Demonstrate on a test call that withdrawing permission produces an "
            "end_call_tool tag and a dropped line within a bounded time, and "
            "record the bound."
        ),
    )


def _recording_gate(
    upload_disabled: bool, carrier_recording_disabled: bool
) -> Gate:
    """Both layers must be off.

    Verified: ``ENABLE_CALL_RECORDING_UPLOAD=false`` only skips the *upload*. The
    ``CallAudioBufferProcessor`` is added to the pipeline unconditionally and
    ``register_audio_data_handler`` is registered unconditionally, so mixed,
    user and bot audio accumulate in process memory for the whole call either
    way.
    """
    if upload_disabled and carrier_recording_disabled:
        return Gate(
            key="recording_suppression",
            requirement="No recording artifact is created on either system.",
            status=GateStatus.PASSED,
            detail="Upload disabled and carrier-side recording confirmed off.",
        )
    problems = []
    if not upload_disabled:
        problems.append(
            "Dograh uploads audio, and there is no per-workflow, per-node or "
            "per-tool recording switch — only the server-wide "
            "ENABLE_CALL_RECORDING_UPLOAD flag, which defaults to true."
        )
    if not carrier_recording_disabled:
        problems.append(
            "Vobiz records per trunk or per XML <Record>; Dograh's outbound "
            "request sends no recording parameter, so the effective setting is "
            "whatever the Vobiz account or trunk does by default and has not "
            "been inspected."
        )
    return Gate(
        key="recording_suppression",
        requirement="No recording artifact is created on either system.",
        status=GateStatus.BLOCKED,
        detail=" ".join(problems),
        remedy=(
            "Set ENABLE_CALL_RECORDING_UPLOAD=false, confirm no trunk or "
            "integration has Call Recording on, then make one test call and "
            "verify every stored artifact is absent — not merely that a URL is "
            "null."
        ),
    )


def _in_memory_audio_gate(audio_handling_acknowledged: bool) -> Gate:
    if audio_handling_acknowledged:
        return Gate(
            key="in_memory_audio",
            requirement="Call audio is not retained in memory when recording is off.",
            status=GateStatus.PASSED,
            detail=(
                "In-memory buffering remains and cannot be disabled by "
                "configuration, but it is acknowledged, bounded by the call "
                "duration, and never written to storage or exposed by URL."
            ),
        )
    return Gate(
        key="in_memory_audio",
        requirement="Call audio is not retained in memory when recording is off.",
        status=GateStatus.BLOCKED,
        detail=(
            "ENABLE_CALL_RECORDING_UPLOAD=false skips the upload only. The "
            "audio buffer processor is part of the pipeline regardless, and its "
            "handler appends mixed, user and bot audio into process memory for "
            "the duration of the call. Turning the flag off is therefore not a "
            "claim that nothing was captured."
        ),
        remedy=(
            "Treat the flag as preventing stored artifacts, not in-memory "
            "buffering, and disclose that distinction. Eliminating the buffer "
            "would require a provider code change."
        ),
    )


def _telephony_eligibility_gate(
    *, kyc_complete: bool, caller_id_owned: bool, dlt_registered: bool
) -> Gate:
    if kyc_complete and caller_id_owned and dlt_registered:
        return Gate(
            key="india_eligibility",
            requirement="KYC, an owned Indian caller ID and DLT registration.",
            status=GateStatus.PASSED,
            detail="All three confirmed.",
        )
    missing = []
    if not kyc_complete:
        missing.append("Vobiz KYC is not complete")
    if not caller_id_owned:
        missing.append("no Vobiz India number is owned as caller ID")
    if not dlt_registered:
        missing.append(
            "DLT registration is not confirmed (and the call category — "
            "promotional vs service — has not been settled with the operator)"
        )
    return Gate(
        key="india_eligibility",
        requirement="KYC, an owned Indian caller ID and DLT registration.",
        status=GateStatus.UNVERIFIED,
        detail=(
            "; ".join(missing)
            + ". Vobiz rents India numbers and carries domestic routes only for "
            "India-registered businesses after KYC, and outbound calls must "
            "present a Vobiz India number as caller ID."
        ),
        remedy=(
            "Complete KYC (GST plus authorised signatory for a company; Aadhaar "
            "plus PAN for an individual), obtain an Indian number, and confirm "
            "the numbering series and DLT status with Vobiz for a recruitment "
            "use case."
        ),
    )


def _media_anchoring_gate(hosted_in_india: bool) -> Gate:
    if hosted_in_india:
        return Gate(
            key="media_anchoring",
            requirement="Call media stays inside India.",
            status=GateStatus.PASSED,
            detail="The Dograh host is in India.",
        )
    return Gate(
        key="media_anchoring",
        requirement="Call media stays inside India.",
        status=GateStatus.UNVERIFIED,
        detail=(
            "Vobiz fails any call whose media leaves India with the hangup cause "
            "'Violates Media Anchoring', and the Dograh+Draven host is not in "
            "India. This is a deployment fact, not a code defect."
        ),
        remedy="Host the backend (and Dograh) in an India region before dialling.",
    )


def _consent_to_contact_gate(consent_on_record: bool) -> Gate:
    if consent_on_record:
        return Gate(
            key="consent_to_contact",
            requirement="A documented basis for contacting this person.",
            status=GateStatus.PASSED,
            detail="Consent to be contacted about this application is on record.",
        )
    return Gate(
        key="consent_to_contact",
        requirement="A documented basis for contacting this person.",
        status=GateStatus.UNVERIFIED,
        detail=(
            "For the owner's own number this is satisfied by ownership and can be "
            "evidenced by the manual procedure. For a real candidate it would "
            "require recorded consent to be contacted about a specific "
            "application, retained with its provenance."
        ),
        remedy=(
            "For the controlled test, use the owner's number only, per the "
            "first-call procedure."
        ),
    )


def _human_approval_gate(approved: bool) -> Gate:
    if approved:
        return Gate(
            key="human_approval",
            requirement="A person explicitly approved this specific call.",
            status=GateStatus.PASSED,
            detail="Approval recorded.",
        )
    return Gate(
        key="human_approval",
        requirement="A person explicitly approved this specific call.",
        status=GateStatus.UNVERIFIED,
        detail="No approval has been given; the milestone stops before dialling.",
        remedy="Explicit approval from the system owner for one named number.",
    )


# --------------------------------------------------------------------------- #
# The gate set
# --------------------------------------------------------------------------- #
def evaluate_activation(
    *,
    contract_demonstrated: bool = False,
    termination_demonstrated: bool = False,
    recording_upload_disabled: bool = False,
    carrier_recording_disabled: bool = False,
    kyc_complete: bool = False,
    caller_id_owned: bool = False,
    dlt_registered: bool = False,
    hosted_in_india: bool = False,
    consent_on_record: bool = False,
    human_approved: bool = False,
    residual_risk_accepted: bool = False,
    audio_handling_acknowledged: bool = False,
) -> ActivationReport:
    """Evaluate every gate and return the verdict.

    Defaults are all ``False`` — the honest state of a project that has verified
    code paths but has no account, no number, no KYC and no demonstration.
    """
    gates: Sequence[Gate] = (
        _disclosure_gate(contract_demonstrated),
        _pre_consent_processing_gate(residual_risk_accepted),
        _termination_gate(termination_demonstrated),
        _recording_gate(recording_upload_disabled, carrier_recording_disabled),
        _in_memory_audio_gate(audio_handling_acknowledged),
        _telephony_eligibility_gate(
            kyc_complete=kyc_complete,
            caller_id_owned=caller_id_owned,
            dlt_registered=dlt_registered,
        ),
        _media_anchoring_gate(hosted_in_india),
        _consent_to_contact_gate(consent_on_record),
        _human_approval_gate(human_approved),
    )

    notes = [
        "A READY verdict permits one manually-initiated call after explicit "
        "human approval; it never authorises automated dialling.",
        "The verdict is a conjunction: one unmet gate blocks the call.",
    ]

    return ActivationReport(gates=tuple(gates), notes=tuple(notes))


#: Fields that must never be flipped to True by a deployment, because the
#: underlying capability has not been demonstrated. Kept as data so the gate
#: cannot silently acquire a passing default.
UNDEMONSTRATED = frozenset({"contract_demonstrated", "termination_demonstrated"})


def current_activation_state() -> ActivationReport:
    """The gates as they actually stand today, with no assumptions applied.

    Reads only the two *recording* settings an operator can legitimately attest
    to (whether they turned Dograh's upload off, and whether the Vobiz account
    records), plus the acknowledged audio limitation. Everything else — KYC, the
    caller ID, DLT, hosting region, the demonstrated workflow contract, consent
    to contact, human approval — starts unmet and can only be supplied by a
    caller who has actually done the work.

    In particular, no setting can mark ``contract_demonstrated`` or
    ``termination_demonstrated``: those require a completed test call.
    """
    from app.config import settings

    return evaluate_activation(
        recording_upload_disabled=settings.dograh_recording_upload_disabled,
        carrier_recording_disabled=settings.carrier_recording_disabled,
        audio_handling_acknowledged=settings.in_memory_audio_acknowledged,
    )


__all__ = [
    "ActivationReport",
    "Gate",
    "GateStatus",
    "Readiness",
    "current_activation_state",
    "evaluate_activation",
]
