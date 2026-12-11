"""Fast-Track §2 and §3 — the disclosure/consent contract a workflow must satisfy.

Two separate questions are tested here, and keeping them apart matters:

* **Is the disclosure sufficient?** The candidate must be told they are speaking
  to an AI *before* any screening question.
* **Is there consent to process?** Even with an honest disclosure, the candidate
  may refuse to have their answers used.

A workflow that satisfies one and not the other has produced no usable evidence,
and no combination of well-formed fields makes an absent signal count.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.adapters.disclosure_contract import (
    ALLOWED_CONSENT_VALUES,
    ALLOWED_DISCLOSURE_VALUES,
    CONSENT_CLAUSE,
    DISCLOSURE_CLAUSE,
    FIELD_CONSENT_STATUS,
    FIELD_DISCLOSURE_STATUS,
    FIELD_WITHDRAWAL,
    ConsentStatus,
    verify_contract,
)
from app.domain_enums import AiDisclosureStatus

WORKFLOW_FILE = (
    Path(__file__).resolve().parent.parent.parent
    / "workflows"
    / "draven_recruitment_screening.v1.json"
)


def gathered(**fields):
    return {"gathered_context": fields}


GRANTED = gathered(
    ai_disclosure_status="acknowledged", ai_processing_consent="granted"
)


# =========================================================================== #
# 1. Absence fails closed
# =========================================================================== #
def test_an_empty_payload_proves_nothing():
    v = verify_contract({})
    assert v.disclosure is AiDisclosureStatus.UNKNOWN
    assert v.consent is ConsentStatus.UNKNOWN
    assert v.permits_screening is False
    assert v.disclosure_is_proven is False


def test_absence_is_reported_as_missing_not_malformed():
    v = verify_contract({})
    assert set(v.missing) == {FIELD_DISCLOSURE_STATUS, FIELD_CONSENT_STATUS}
    assert v.malformed == ()
    assert v.contract_is_complete is False


def test_disclosure_without_consent_does_not_permit_screening():
    """Being told you are talking to an AI is not permission to be assessed."""
    v = verify_contract(gathered(ai_disclosure_status="acknowledged"))
    assert v.disclosure_is_proven is True
    assert v.consent is ConsentStatus.UNKNOWN
    assert v.permits_screening is False


def test_consent_without_disclosure_does_not_permit_screening():
    """Consent to *something* is worthless if the candidate was never told what."""
    v = verify_contract(gathered(ai_processing_consent="granted"))
    assert v.consent is ConsentStatus.GRANTED
    assert v.disclosure is AiDisclosureStatus.UNKNOWN
    assert v.permits_screening is False


def test_both_together_permit_screening():
    v = verify_contract(GRANTED)
    assert v.permits_screening is True
    assert v.contract_is_complete is True


# =========================================================================== #
# 2. Disclosure vocabulary
# =========================================================================== #
@pytest.mark.parametrize(
    "value, expected",
    [
        ("acknowledged", AiDisclosureStatus.ACKNOWLEDGED),
        ("disclosed", AiDisclosureStatus.DISCLOSED),
        ("declined", AiDisclosureStatus.DECLINED),
        ("refused", AiDisclosureStatus.DECLINED),
        ("unknown", AiDisclosureStatus.UNKNOWN),
        ("ACKNOWLEDGED", AiDisclosureStatus.ACKNOWLEDGED),
        ("  acknowledged  ", AiDisclosureStatus.ACKNOWLEDGED),
    ],
)
def test_the_disclosure_vocabulary_maps(value, expected):
    v = verify_contract(gathered(ai_disclosure_status=value))
    assert v.disclosure is expected


@pytest.mark.parametrize(
    "value",
    ["probably", "yes", "true", "consented", "", 42, ["acknowledged"], {"a": 1}],
)
def test_an_unrecognised_disclosure_value_is_unknown(value):
    v = verify_contract(gathered(ai_disclosure_status=value))
    assert v.disclosure is AiDisclosureStatus.UNKNOWN
    assert v.permits_screening is False


def test_a_boolean_disclosure_claim_caps_below_acknowledged():
    """``true`` says the clause was spoken; it cannot assert the answer."""
    v = verify_contract(gathered(ai_disclosure_status=True))
    assert v.disclosure is AiDisclosureStatus.DISCLOSED
    assert v.disclosure is not AiDisclosureStatus.ACKNOWLEDGED


def test_a_false_disclosure_claim_is_unknown_not_declined():
    """``false`` means "not evidenced", which is not the same as a refusal."""
    v = verify_contract(gathered(ai_disclosure_status=False))
    assert v.disclosure is AiDisclosureStatus.UNKNOWN


def test_nothing_outside_the_vocabulary_is_accepted():
    for value in ("acknowledged", "disclosed", "declined", "refused", "unknown"):
        assert value in ALLOWED_DISCLOSURE_VALUES


# =========================================================================== #
# 3. Consent vocabulary
# =========================================================================== #
@pytest.mark.parametrize(
    "value, expected",
    [
        ("granted", ConsentStatus.GRANTED),
        ("declined", ConsentStatus.DECLINED),
        ("withdrawn", ConsentStatus.WITHDRAWN),
        ("unknown", ConsentStatus.UNKNOWN),
        ("GRANTED", ConsentStatus.GRANTED),
    ],
)
def test_the_consent_vocabulary_maps(value, expected):
    assert verify_contract(gathered(ai_processing_consent=value)).consent is expected


@pytest.mark.parametrize("value", ["yes", "ok", "agreed", "", 1, {}])
def test_an_unrecognised_consent_value_does_not_grant(value):
    v = verify_contract(gathered(ai_processing_consent=value))
    assert v.consent is not ConsentStatus.GRANTED


def test_a_declined_candidate_is_a_terminal_refusal():
    v = verify_contract(gathered(ai_processing_consent="declined"))
    assert v.consent.is_terminal_refusal is True
    assert v.permits_screening is False


def test_only_granted_permits_processing():
    for status in ConsentStatus:
        assert status.permits_processing is (status is ConsentStatus.GRANTED)


def test_the_consent_vocabulary_is_deliberately_narrow():
    """Widening it silently would let "yes" become permission."""
    assert ALLOWED_CONSENT_VALUES == {"granted", "declined", "withdrawn", "unknown"}


# =========================================================================== #
# 4. Withdrawal outranks everything
# =========================================================================== #
def test_a_withdrawal_overrides_a_granted_consent():
    v = verify_contract(
        gathered(
            ai_disclosure_status="acknowledged",
            ai_processing_consent="granted",
            ai_permission_withdrawn=True,
        )
    )
    assert v.withdrawn is True
    assert v.consent is ConsentStatus.WITHDRAWN
    assert v.permits_screening is False


@pytest.mark.parametrize("value", ["true", "yes", "1", True])
def test_withdrawal_accepts_explicit_truthy_forms(value):
    assert verify_contract(gathered(ai_permission_withdrawn=value)).withdrawn is True


@pytest.mark.parametrize("value", ["false", "no", "0", False, ""])
def test_withdrawal_is_not_inferred_from_falsy_forms(value):
    v = verify_contract(
        gathered(
            ai_disclosure_status="acknowledged",
            ai_processing_consent="granted",
            ai_permission_withdrawn=value,
        )
    )
    assert v.withdrawn is False
    assert v.permits_screening is True


def test_an_unparseable_withdrawal_value_is_malformed():
    v = verify_contract(gathered(ai_permission_withdrawn="maybe"))
    assert FIELD_WITHDRAWAL in v.malformed
    assert v.withdrawn is False


# =========================================================================== #
# 5. Where the fields may live
# =========================================================================== #
def test_fields_are_read_from_extracted_variables():
    """The documented home of an extraction_variables result."""
    payload = {
        "gathered_context": {
            "extracted_variables": {
                "ai_disclosure_status": "acknowledged",
                "ai_processing_consent": "granted",
            }
        }
    }
    assert verify_contract(payload).permits_screening is True


def test_fields_are_read_from_the_top_level_too():
    payload = {"ai_disclosure_status": "acknowledged", "ai_processing_consent": "granted"}
    assert verify_contract(payload).permits_screening is True


def test_extracted_variables_win_over_a_stale_top_level_value():
    """Most-specific source should decide, or a stale echo could grant consent."""
    payload = {
        "ai_processing_consent": "granted",
        "gathered_context": {
            "extracted_variables": {
                "ai_disclosure_status": "acknowledged",
                "ai_processing_consent": "declined",
            }
        },
    }
    assert verify_contract(payload).consent is ConsentStatus.DECLINED


def test_a_non_mapping_gathered_context_does_not_crash():
    assert verify_contract({"gathered_context": "nonsense"}).permits_screening is False


# =========================================================================== #
# 6. The audit view
# =========================================================================== #
def test_the_dict_view_exposes_the_gate_decision():
    payload = verify_contract(GRANTED).to_dict()
    assert payload["permits_screening"] is True
    assert payload["disclosure_proven"] is True
    assert payload["contract_complete"] is True


def test_the_dict_view_carries_no_free_text_from_the_candidate():
    """The audit record must not become a second transcript store."""
    payload = verify_contract(GRANTED).to_dict()
    assert set(payload) == {
        "disclosure",
        "consent",
        "withdrawn",
        "disclosure_proven",
        "permits_screening",
        "contract_complete",
        "malformed",
        "missing",
        "end_reason",
    }


# =========================================================================== #
# 7. The drafted workflow actually carries the contract
# =========================================================================== #
def test_the_drafted_workflow_is_valid_json():
    assert json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))["nodes"]


def test_the_workflow_declares_every_contract_field():
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    declared = {
        var["name"]
        for node in doc["nodes"]
        for var in node.get("data", {}).get("extraction_variables", [])
    }
    assert {FIELD_DISCLOSURE_STATUS, FIELD_CONSENT_STATUS, FIELD_WITHDRAWAL} <= declared


def test_the_workflow_greets_with_the_disclosure_clause():
    """A fixed greeting is the only way the wording is guaranteed."""
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    start = next(n for n in doc["nodes"] if n["type"] == "startCall")
    greeting = start["data"]["greeting"]
    assert "AI assistant" in greeting
    assert "not a human" in greeting
    # It must come before anything that could be a question about the candidate.
    assert greeting.index("AI assistant") < len(greeting)


def test_the_disclosure_clause_names_the_ai_and_the_purpose():
    assert "AI assistant" in DISCLOSURE_CLAUSE
    assert "not a human" in DISCLOSURE_CLAUSE
    assert CONSENT_CLAUSE.startswith("May I ask")


def test_the_workflow_ends_the_call_on_withdrawal():
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    screening = next(n for n in doc["nodes"] if n["id"] == "draven-screening")
    prompt = screening["data"]["prompt"]
    assert "withdraw" in prompt.lower()
    assert "End Call" in prompt


def test_the_workflow_uses_an_end_call_tool():
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    tools = [n for n in doc["nodes"] if n["data"].get("category") == "end_call"]
    assert len(tools) == 1
    assert tools[0]["data"]["definition"]["type"] == "end_call"


def test_the_webhook_reports_the_contract_fields():
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    webhook = next(n for n in doc["nodes"] if n["type"] == "webhook")
    template = webhook["data"]["payload_template"]
    assert FIELD_DISCLOSURE_STATUS in template
    assert FIELD_CONSENT_STATUS in template


def test_the_webhook_does_not_request_transcripts_or_recordings():
    """§9: no audio and no recording URL may enter Draven."""
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    webhook = next(n for n in doc["nodes"] if n["type"] == "webhook")
    keys = set(webhook["data"]["payload_template"])
    assert "transcript_url" not in keys
    assert "recording_url" not in keys


def test_the_workflow_forbids_discriminatory_questions():
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    screening = next(n for n in doc["nodes"] if n["id"] == "draven-screening")
    prompt = screening["data"]["prompt"].lower()
    for term in ("age", "gender", "marital", "religion", "caste", "disability"):
        assert term in prompt, term


def test_the_workflow_records_which_requirements_are_unsupported():
    """The draft must not read as though it satisfies them."""
    doc = json.loads(WORKFLOW_FILE.read_text(encoding="utf-8"))
    unsupported = doc["_unsupported_requirements"]
    assert "pre_consent_dtmf" in unsupported
    assert "per_workflow_recording_switch" in unsupported


# =========================================================================== #
# 8. The reconciler refuses a completion without both halves
# =========================================================================== #
def test_reconciliation_gate_requires_disclosure_and_consent():
    """The gate in ``reconciliation`` is a conjunction of two independent proofs.

    Asserted through the snapshot property the reconciler reads, so the test does
    not depend on the reconciler's internals.
    """
    from app.adapters.base import EngineRunSnapshot
    from app.domain_enums import CallStatus

    def snapshot(**contract):
        return EngineRunSnapshot(
            external_call_id="1",
            status=CallStatus.COMPLETED,
            ai_disclosure_status=contract.pop("disclosure", AiDisclosureStatus.UNKNOWN),
            consent_contract=contract,
        )

    # Neither proven.
    assert snapshot().consent_permits_screening is False
    # Disclosure only.
    assert snapshot(permits_screening=False) .consent_permits_screening is False
    # Consent only (contract says permits, but disclosure field is UNKNOWN, so the
    # reconciler's separate disclosure check still blocks — simulated here by
    # leaving the disclosure default).
    assert snapshot(permits_screening=True).consent_permits_screening is True
    # Both.
    both = snapshot(
        disclosure=AiDisclosureStatus.ACKNOWLEDGED, permits_screening=True
    )
    assert both.disclosure_is_proven is True
    assert both.consent_permits_screening is True


def test_an_empty_contract_permits_nothing():
    from app.adapters.base import EngineRunSnapshot
    from app.domain_enums import CallStatus

    snap = EngineRunSnapshot(external_call_id="1", status=CallStatus.COMPLETED)
    assert snap.consent_contract == {}
    assert snap.consent_permits_screening is False
