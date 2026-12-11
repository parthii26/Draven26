"""Fast-Track §5 — the gates that must block a real call.

The requirement: "Add tests proving that missing disclosure, unknown recording
status or unavailable termination capability prevents activation."

Each test below states a hazard an operator could plausibly create, and asserts
that the gate set refuses to call it ready. The tests are written against the
verdict, not against individual predicates, so a refactor that keeps the
predicates but changes the aggregate result still fails.
"""

from __future__ import annotations

import pytest

from app.adapters.activation_gate import (
    GateStatus,
    Readiness,
    current_activation_state,
    evaluate_activation,
)

# Every gate satisfied. Individual tests remove one at a time.
FULLY_READY = dict(
    contract_demonstrated=True,
    termination_demonstrated=True,
    recording_upload_disabled=True,
    carrier_recording_disabled=True,
    kyc_complete=True,
    caller_id_owned=True,
    dlt_registered=True,
    hosted_in_india=True,
    consent_on_record=True,
    human_approved=True,
    residual_risk_accepted=True,
    audio_handling_acknowledged=True,
)


def gate(report, key):
    return next(g for g in report.gates if g.key == key)


# =========================================================================== #
# 1. The baseline is not ready, and says so
# =========================================================================== #
def test_the_current_state_is_not_ready():
    """No account, no number, no KYC, no demonstration. Nothing is inferred."""
    assert current_activation_state().verdict is Readiness.NOT_READY


def test_every_gate_starts_unmet():
    report = current_activation_state()
    assert all(g.status is not GateStatus.PASSED for g in report.gates)


def test_a_ready_verdict_never_authorises_automatic_dialling():
    """The property that stops a green light from becoming an automated dial."""
    ready = evaluate_activation(**FULLY_READY)
    assert ready.verdict is Readiness.READY_FOR_CONTROLLED_TEST_CALL
    assert ready.may_dial is False
    assert ready.to_dict()["may_dial_automatically"] is False


def test_the_fully_ready_state_is_reachable_so_the_gate_is_not_vacuous():
    """A gate that can never pass would be indistinguishable from a stub."""
    assert evaluate_activation(**FULLY_READY).blocked == ()


# =========================================================================== #
# 2. Missing disclosure blocks activation
# =========================================================================== #
def test_missing_disclosure_contract_blocks_activation():
    report = evaluate_activation(**{**FULLY_READY, "contract_demonstrated": False})
    assert report.verdict is Readiness.NOT_READY
    assert gate(report, "disclosure_contract").status is GateStatus.BLOCKED


def test_the_disclosure_gate_explains_the_provider_has_no_such_field():
    report = current_activation_state()
    detail = gate(report, "disclosure_contract").detail
    assert "no disclosure" in detail.lower() or "zero matches" in detail.lower()


def test_the_disclosure_gate_says_what_would_fix_it():
    remedy = gate(current_activation_state(), "disclosure_contract").remedy
    assert "test call" in remedy.lower()


# =========================================================================== #
# 3. Unknown recording status blocks activation
# =========================================================================== #
@pytest.mark.parametrize(
    "upload_disabled, carrier_disabled",
    [
        (False, False),  # neither verified
        (True, False),   # Dograh off, carrier unknown
        (False, True),   # carrier off, Dograh still uploading
    ],
)
def test_unknown_recording_status_blocks_activation(upload_disabled, carrier_disabled):
    report = evaluate_activation(
        **{
            **FULLY_READY,
            "recording_upload_disabled": upload_disabled,
            "carrier_recording_disabled": carrier_disabled,
        }
    )
    assert report.verdict is Readiness.NOT_READY
    assert gate(report, "recording_suppression").status is GateStatus.BLOCKED


def test_the_recording_gate_names_both_systems():
    detail = gate(current_activation_state(), "recording_suppression").detail
    assert "ENABLE_CALL_RECORDING_UPLOAD" in detail
    assert "Vobiz" in detail


def test_turning_the_upload_flag_off_is_not_enough_on_its_own():
    """Because the carrier may still record, and because of in-memory buffering."""
    report = evaluate_activation(
        **{**FULLY_READY, "carrier_recording_disabled": False}
    )
    assert report.verdict is Readiness.NOT_READY


def test_in_memory_buffering_blocks_even_when_upload_is_off():
    """The finding M2.6 did not have: the flag skips upload, not capture."""
    report = evaluate_activation(
        **{**FULLY_READY, "audio_handling_acknowledged": False}
    )
    assert report.verdict is Readiness.NOT_READY
    assert gate(report, "in_memory_audio").status is GateStatus.BLOCKED


# =========================================================================== #
# 4. Unavailable termination blocks activation
# =========================================================================== #
def test_undemonstrated_termination_prevents_a_ready_verdict():
    report = evaluate_activation(
        **{**FULLY_READY, "termination_demonstrated": False}
    )
    # Unverified, not blocked: the tool does terminate; what is unproven is that
    # the model invokes it promptly. That still prevents READY.
    assert report.verdict is Readiness.CONDITIONALLY_READY
    assert gate(report, "call_termination").status is GateStatus.UNVERIFIED


def test_the_termination_gate_records_that_draven_cannot_hang_up():
    detail = gate(current_activation_state(), "call_termination").detail
    assert "cancel()" in detail


def test_termination_is_not_blocked_because_the_tool_really_terminates():
    """Prevents the report from overstating the gap M2.6 identified."""
    detail = gate(current_activation_state(), "call_termination").detail
    assert "end_call_with_reason" in detail
    assert "CancelFrame" in detail or "EndFrame" in detail


# =========================================================================== #
# 5. Pre-consent processing blocks activation
# =========================================================================== #
def test_pre_consent_processing_blocks_activation():
    report = evaluate_activation(**{**FULLY_READY, "residual_risk_accepted": False})
    assert report.verdict is Readiness.NOT_READY
    assert gate(report, "pre_consent_processing").status is GateStatus.BLOCKED


def test_the_pre_consent_gate_cites_the_verified_pipeline_order():
    detail = gate(current_activation_state(), "pre_consent_processing").detail
    assert "STT" in detail
    assert "inference" in detail.lower() or "gate" in detail.lower()


# =========================================================================== #
# 6. Commercial and legal prerequisites
# =========================================================================== #
def test_missing_kyc_prevents_a_ready_verdict():
    report = evaluate_activation(**{**FULLY_READY, "kyc_complete": False})
    assert report.verdict is Readiness.CONDITIONALLY_READY


def test_a_non_indian_host_prevents_a_ready_verdict():
    """Media anchoring is a deployment fact, and it fails the call if wrong."""
    report = evaluate_activation(**{**FULLY_READY, "hosted_in_india": False})
    assert report.verdict is Readiness.CONDITIONALLY_READY
    assert gate(report, "media_anchoring").status is GateStatus.UNVERIFIED


def test_missing_human_approval_prevents_a_ready_verdict():
    report = evaluate_activation(**{**FULLY_READY, "human_approved": False})
    assert report.verdict is Readiness.CONDITIONALLY_READY


def test_missing_consent_to_contact_prevents_a_ready_verdict():
    report = evaluate_activation(**{**FULLY_READY, "consent_on_record": False})
    assert report.verdict is Readiness.CONDITIONALLY_READY


# =========================================================================== #
# 7. The aggregate rules
# =========================================================================== #
def test_blocked_outranks_unverified():
    report = evaluate_activation(
        **{
            **FULLY_READY,
            "contract_demonstrated": False,   # blocked
            "kyc_complete": False,            # unverified
        }
    )
    assert report.verdict is Readiness.NOT_READY


def test_unverified_outranks_still_not_ready():
    report = evaluate_activation(**{**FULLY_READY, "kyc_complete": False})
    assert report.verdict is Readiness.CONDITIONALLY_READY
    assert report.blocked == ()
    assert len(report.unverified) == 1


def test_the_dict_form_carries_the_verdict_and_the_hazards():
    payload = current_activation_state().to_dict()
    assert payload["verdict"] == "not_ready"
    assert payload["may_dial_automatically"] is False
    assert {g["key"] for g in payload["blocked"]} >= {
        "disclosure_contract",
        "recording_suppression",
    }


def test_the_health_endpoint_publishes_the_verdict():
    """An operator must be able to see the verdict without reading code."""
    from fastapi.testclient import TestClient

    from app.main import app

    body = TestClient(app).get("/api/health").json()
    readiness = body["call_readiness"]
    assert readiness["verdict"] == "not_ready"
    assert readiness["may_dial_automatically"] is False
    # And the pre-existing safety flag is untouched.
    assert body["simulated_calls_only"] is True


# =========================================================================== #
# 8. No gate can be flipped by configuration alone
# =========================================================================== #
def test_no_environment_setting_can_mark_the_deployment_ready(monkeypatch):
    """The verdict is computed from verified capability, not from an env var.

    If a future change adds a ``CALL_READY=true`` override, this test is the one
    that should catch it: nothing in the settings can influence the gate set.
    """
    monkeypatch.setenv("CALL_READY", "true")
    monkeypatch.setenv("SKIP_ACTIVATION_GATES", "1")
    monkeypatch.setenv("DOGRAH_ENABLED", "true")
    monkeypatch.setenv("CALL_PROVIDER", "dograh")

    report = current_activation_state()
    assert report.verdict is Readiness.NOT_READY


# =========================================================================== #
# 9. Settings can attest recording facts, but cannot fake a demonstration
# =========================================================================== #
def test_recording_settings_clear_the_recording_gates(monkeypatch):
    """An operator who really turned recording off should see those gates pass."""
    from app.adapters import activation_gate

    class Fake:
        dograh_recording_upload_disabled = True
        carrier_recording_disabled = True
        in_memory_audio_acknowledged = True

    monkeypatch.setattr("app.config.settings", Fake())
    report = activation_gate.current_activation_state()
    keys = {g.key for g in report.blocked}
    assert "recording_suppression" not in keys
    assert "in_memory_audio" not in keys
    # And the verdict is unchanged, because the real blockers remain.
    assert report.verdict is Readiness.NOT_READY


def test_no_setting_can_mark_the_workflow_contract_demonstrated(monkeypatch):
    """A demonstration requires a call. A variable must never stand in for one."""
    from app.adapters import activation_gate

    class Fake:
        dograh_recording_upload_disabled = True
        carrier_recording_disabled = True
        in_memory_audio_acknowledged = True

    monkeypatch.setattr("app.config.settings", Fake())
    monkeypatch.setenv("DOGRAH_CONTRACT_DEMONSTRATED", "true")
    monkeypatch.setenv("TERMINATION_DEMONSTRATED", "true")

    report = activation_gate.current_activation_state()
    assert gate(report, "disclosure_contract").status is GateStatus.BLOCKED


def test_the_undemonstrated_fields_are_declared():
    from app.adapters.activation_gate import UNDEMONSTRATED

    assert "contract_demonstrated" in UNDEMONSTRATED
    assert "termination_demonstrated" in UNDEMONSTRATED
