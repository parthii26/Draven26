"""The contract a Dograh workflow must satisfy before Draven may screen anyone.

Dograh has no disclosure or consent concept of its own (verified: six-term search
over the v1.53.0 tree returns zero matches). The signal therefore has to be
*created* by whoever authors the workflow, using the two mechanisms Dograh does
provide:

* ``agentNode.extraction_variables`` — ``[{name, type, prompt}]`` with types
  ``string`` / ``number`` / ``boolean``, written to
  ``gathered_context.extracted_variables`` during the call.
* the ``webhook`` node's free-form ``payload_template``, which can reference
  ``{{gathered_context.<anything>}}``.

This module fixes the names and the vocabulary so that a workflow author, the
adapter, and the activation gate cannot drift apart. A field rename in the
workflow would otherwise silently degrade to "absent", which fails closed — but
slowly and confusingly, one screening at a time.

**What this module cannot do.** It can verify that a payload *carries* a
well-formed claim. It cannot verify that the claim is true: an
``extraction_variables`` value is produced by an LLM from the transcript. A
workflow that always reports ``disclosure_acknowledged`` would satisfy every
check here and still be lying. That is why the activation gate demands a
*demonstrated* contract (a recorded test call whose transcript shows the
disclosure being spoken and answered) rather than merely a well-formed one.

Field naming follows the existing M2.5 boundary helpers in
:mod:`app.adapters.dograh_boundary`, which already read ``ai_disclosure_status``
and ``ai_permission_withdrawn`` from ``gathered_context``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional

from app.domain_enums import AiDisclosureStatus

# --------------------------------------------------------------------------- #
# Field names — the wire contract
# --------------------------------------------------------------------------- #
#: Words the agent must say, verbatim, before anything else. Kept here rather
#: than in the workflow JSON alone so a test can assert the two agree.
DISCLOSURE_CLAUSE = (
    "This call is from {company}, and I am an AI assistant, not a human. "
    "This call is about the {job_title} role you applied for. "
    "Would you like to continue?"
)

#: Second, separate question. Consent to be screened is not consent to be
#: recorded, and §9 keeps recording disabled regardless of the answer here.
CONSENT_CLAUSE = (
    "May I ask you a few questions about your experience for this role, "
    "and use your answers to assess your application?"
)

#: Where the workflow writes the disclosure outcome.
FIELD_DISCLOSURE_STATUS = "ai_disclosure_status"
#: Where the workflow writes the AI-processing consent outcome.
FIELD_CONSENT_STATUS = "ai_processing_consent"
#: Withdrawal of consent mid-call. Read by the existing M2.5 withdrawal logic.
FIELD_WITHDRAWAL = "ai_permission_withdrawn"
#: Why the call ended, as the agent understood it.
FIELD_END_REASON = "end_reason"

#: Which extraction variable produces each field, and its declared type. A
#: mismatch between this and the workflow JSON is a contract violation.
EXTRACTION_VARIABLES: Mapping[str, str] = {
    FIELD_DISCLOSURE_STATUS: "string",
    FIELD_CONSENT_STATUS: "string",
    FIELD_WITHDRAWAL: "boolean",
    FIELD_END_REASON: "string",
}

#: The only values a workflow may report for disclosure. Anything else is
#: treated as malformed, which fails closed to UNKNOWN.
ALLOWED_DISCLOSURE_VALUES = frozenset(
    {"disclosed", "acknowledged", "declined", "refused", "unknown"}
)

#: The only values a workflow may report for AI-processing consent. Deliberately
#: distinct from the disclosure vocabulary: a candidate can be told they are
#: speaking to an AI and still refuse to have their answers processed.
ALLOWED_CONSENT_VALUES = frozenset(
    {"granted", "declined", "withdrawn", "unknown"}
)


class ConsentStatus(str, Enum):
    """AI-processing consent, as reported by the workflow.

    ``UNKNOWN`` is the default for every failure mode: absent field, malformed
    value, provider error. It never means "assume granted".
    """

    GRANTED = "granted"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"
    UNKNOWN = "unknown"

    @property
    def permits_processing(self) -> bool:
        """Only an explicit grant permits screening. Everything else blocks."""
        return self is ConsentStatus.GRANTED

    @property
    def is_terminal_refusal(self) -> bool:
        return self in (ConsentStatus.DECLINED, ConsentStatus.WITHDRAWN)


@dataclass(frozen=True)
class ContractVerification:
    """The result of reading a workflow's consent contract out of a payload."""

    disclosure: AiDisclosureStatus
    consent: ConsentStatus
    withdrawn: bool
    #: Contract fields that were present but unusable.
    malformed: tuple[str, ...] = ()
    #: Contract fields that were absent entirely.
    missing: tuple[str, ...] = ()
    end_reason: Optional[str] = None

    @property
    def disclosure_is_proven(self) -> bool:
        return self.disclosure.is_proven

    @property
    def contract_is_complete(self) -> bool:
        """Every required field was present and well-formed."""
        return not self.malformed and not self.missing

    @property
    def permits_screening(self) -> bool:
        """Both halves of the gate, and neither may be inferred.

        Screening needs proof the candidate was told this is an AI **and**
        an explicit grant to process their answers. A call that satisfied one
        and not the other produced no usable evidence.
        """
        return (
            self.disclosure_is_proven
            and self.consent.permits_processing
            and not self.withdrawn
        )

    def to_dict(self) -> dict[str, Any]:
        """A JSON-safe view for the audit trail. Contains no candidate speech."""
        return {
            "disclosure": self.disclosure.value,
            "consent": self.consent.value,
            "withdrawn": self.withdrawn,
            "disclosure_proven": self.disclosure_is_proven,
            "permits_screening": self.permits_screening,
            "contract_complete": self.contract_is_complete,
            "malformed": list(self.malformed),
            "missing": list(self.missing),
            "end_reason": self.end_reason,
        }


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _contract_source(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Merge the places a workflow's output can land.

    ``gathered_context`` is the documented home, but an ``extraction_variables``
    result nests one level deeper under ``extracted_variables``, and older
    fixtures write at the top level. All three are read, most-specific first.
    """
    gathered = _mapping(payload.get("gathered_context"))
    extracted = _mapping(gathered.get("extracted_variables"))
    merged: dict[str, Any] = {}
    for source in (payload, gathered, extracted):
        merged.update(source)
    return merged


def _read_disclosure(source: Mapping[str, Any]) -> tuple[AiDisclosureStatus, bool, bool]:
    """Return ``(status, present, well_formed)`` for the disclosure field."""
    raw = source.get(FIELD_DISCLOSURE_STATUS)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return AiDisclosureStatus.UNKNOWN, False, True

    if isinstance(raw, bool):
        # A bare True is a weak claim: it can raise the state to DISCLOSED but
        # never to ACKNOWLEDGED, because it says nothing about the candidate
        # responding. This matches determine_disclosure's existing rule.
        return (
            (AiDisclosureStatus.DISCLOSED if raw else AiDisclosureStatus.UNKNOWN),
            True,
            True,
        )

    if not isinstance(raw, str):
        return AiDisclosureStatus.UNKNOWN, True, False

    token = raw.strip().lower()
    if token not in ALLOWED_DISCLOSURE_VALUES:
        return AiDisclosureStatus.UNKNOWN, True, False

    mapping = {
        "disclosed": AiDisclosureStatus.DISCLOSED,
        "acknowledged": AiDisclosureStatus.ACKNOWLEDGED,
        "declined": AiDisclosureStatus.DECLINED,
        "refused": AiDisclosureStatus.DECLINED,
        "unknown": AiDisclosureStatus.UNKNOWN,
    }
    return mapping[token], True, True


def _read_consent(source: Mapping[str, Any]) -> tuple[ConsentStatus, bool, bool]:
    """Return ``(status, present, well_formed)`` for the consent field."""
    raw = source.get(FIELD_CONSENT_STATUS)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return ConsentStatus.UNKNOWN, False, True

    if isinstance(raw, bool):
        # A boolean is not in the declared vocabulary, but treating an explicit
        # True as a grant is the least surprising reading for an author who used
        # ``type: boolean``. False stays UNKNOWN rather than DECLINED: silence
        # is not a refusal, and a refusal must be stated to stop a call.
        return (
            (ConsentStatus.GRANTED if raw else ConsentStatus.UNKNOWN),
            True,
            True,
        )

    if not isinstance(raw, str):
        return ConsentStatus.UNKNOWN, True, False

    token = raw.strip().lower()
    if token not in ALLOWED_CONSENT_VALUES:
        return ConsentStatus.UNKNOWN, True, False

    return ConsentStatus(token), True, True


def _read_withdrawn(source: Mapping[str, Any]) -> tuple[bool, bool]:
    """``(withdrawn, well_formed)``. Only an explicit boolean ``True`` counts."""
    raw = source.get(FIELD_WITHDRAWAL)
    if raw is None:
        return False, True
    if isinstance(raw, bool):
        return raw, True
    if isinstance(raw, str):
        token = raw.strip().lower()
        if token in ("true", "yes", "1"):
            return True, True
        if token in ("false", "no", "0", ""):
            return False, True
    return False, False


def verify_contract(payload: Mapping[str, Any]) -> ContractVerification:
    """Read and validate a workflow's disclosure/consent contract.

    Fails closed in every direction: an absent field, a malformed value, or an
    explicit unknown all resolve to something that does not permit screening.
    The one thing this never does is *infer* consent from silence.
    """
    source = _contract_source(payload)

    disclosure, disclosure_present, disclosure_ok = _read_disclosure(source)
    consent, consent_present, consent_ok = _read_consent(source)
    withdrawn, withdrawal_ok = _read_withdrawn(source)

    malformed: list[str] = []
    missing: list[str] = []
    if not disclosure_present:
        missing.append(FIELD_DISCLOSURE_STATUS)
    elif not disclosure_ok:
        malformed.append(FIELD_DISCLOSURE_STATUS)
    if not consent_present:
        missing.append(FIELD_CONSENT_STATUS)
    elif not consent_ok:
        malformed.append(FIELD_CONSENT_STATUS)
    if not withdrawal_ok:
        malformed.append(FIELD_WITHDRAWAL)

    # A withdrawal outranks whatever the consent field says, mirroring the M2.5
    # rule that a revocation recorded mid-call is the fact that must not be lost.
    if withdrawn:
        consent = ConsentStatus.WITHDRAWN

    end_reason = source.get(FIELD_END_REASON)
    return ContractVerification(
        disclosure=disclosure,
        consent=consent,
        withdrawn=withdrawn,
        malformed=tuple(malformed),
        missing=tuple(missing),
        end_reason=end_reason if isinstance(end_reason, str) else None,
    )


__all__ = [
    "ALLOWED_CONSENT_VALUES",
    "ALLOWED_DISCLOSURE_VALUES",
    "CONSENT_CLAUSE",
    "ConsentStatus",
    "ContractVerification",
    "DISCLOSURE_CLAUSE",
    "EXTRACTION_VARIABLES",
    "FIELD_CONSENT_STATUS",
    "FIELD_DISCLOSURE_STATUS",
    "FIELD_END_REASON",
    "FIELD_WITHDRAWAL",
    "verify_contract",
]
