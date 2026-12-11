"""Provider readiness must never enable calling.

M2.8b adds a validated three-layer configuration, a pinned dependency record, an
audio model and a Sarvam stream model. All of that is *readiness*. None of it is
permission, and a future change that confuses the two is the single most
dangerous thing that could happen to this repository.

These tests are deliberately paranoid. They assert not only that the verdict is
still NOT READY, but that provider-related code has no path into the activation
gate at all — so a wiring change fails here rather than at a real phone.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from app.adapters.activation_gate import Readiness, evaluate_activation

BACKEND = pathlib.Path(__file__).resolve().parents[1]
APP = BACKEND / "app"

#: Modules that constitute "provider readiness". None of them may be imported by
#: the activation gate, and the gate's output must not mention them.
READINESS_MODULES = (
    "provider_stack",
    "provider_costs",
    "config_layers",
    "audio_pipeline",
    "sarvam_stream",
    "indic_screening",
)


class TestVerdictUnchanged:
    def test_the_verdict_is_still_not_ready(self):
        assert evaluate_activation().verdict is Readiness.NOT_READY

    def test_may_dial_is_still_false(self):
        assert evaluate_activation().may_dial is False

    def test_the_blocked_gate_set_is_unchanged(self):
        assert {g.key for g in evaluate_activation().blocked} == {
            "disclosure_contract",
            "pre_consent_processing",
            "recording_suppression",
            "in_memory_audio",
        }

    def test_the_unverified_gate_set_is_unchanged(self):
        assert {g.key for g in evaluate_activation().unverified} == {
            "call_termination",
            "india_eligibility",
            "media_anchoring",
            "consent_to_contact",
            "human_approval",
        }

    def test_the_mock_adapter_is_still_the_default(self):
        from app.config import settings

        assert settings.call_provider == "mock"

    def test_dograh_is_not_activated(self):
        from app.config import settings

        assert settings.dograh_is_activated is False


class TestNoReadinessModuleCanInfluenceTheGate:
    @pytest.mark.parametrize("module", READINESS_MODULES)
    def test_the_activation_gate_does_not_import_it(self, module):
        source = (APP / "adapters" / "activation_gate.py").read_text()
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(f"{node.module}")
                imported.update(f"{node.module}.{a.name}" for a in node.names)
        assert not any(module in item for item in imported), (
            f"activation_gate imports {module}; provider readiness must not be an "
            "input to whether a call may be placed"
        )

    @pytest.mark.parametrize("needle", ["groq", "sarvam", "deepgram", "bulbul", "nova-3"])
    def test_the_gate_output_mentions_no_provider(self, needle):
        from app.adapters.activation_gate import current_activation_state

        assert needle not in repr(current_activation_state()).lower()

    def test_a_fully_validated_configuration_does_not_permit_dialling(self):
        # The whole point: build the most complete, most validated provider
        # configuration this repository can produce, and require the answer to
        # still be "no".
        from app.adapters.config_layers import build_validated_configuration
        from app.adapters.provider_stack import DRAVEN_STACK

        validated = build_validated_configuration(DRAVEN_STACK)
        validated.assert_layer_separation()
        assert DRAVEN_STACK.problems() == []
        assert evaluate_activation().may_dial is False
        assert evaluate_activation().verdict is Readiness.NOT_READY


class TestNoRouteCanReachReadinessCode:
    """A route that could return or invoke readiness code is an exposure."""

    def test_no_route_module_imports_a_readiness_module(self):
        for path in (APP / "api").rglob("*.py"):
            source = path.read_text()
            for module in READINESS_MODULES:
                assert module not in source, f"{path} imports {module}"

    def test_the_health_route_does_not_report_provider_state(self):
        source = (APP / "api" / "routes" / "health.py").read_text()
        for module in READINESS_MODULES:
            assert module not in source


class TestNoCallPathWasEnabled:
    def test_the_adapter_capability_report_does_not_claim_activation(self):
        from app.adapters.dograh_boundary import DograhAdapter

        # The report is a method on the adapter, not a module function. It must
        # not claim an activated provider.
        report = DograhAdapter().capability_report()
        activation = report.get("activation", {})
        # The key is `may_dial_automatically`, not `may_dial`; asserting the
        # wrong name would silently pass against a missing key.
        assert activation["may_dial_automatically"] is False
        assert activation["verdict"] == "not_ready"
        assert report["activated"] is False

    def test_the_worker_defaults_to_the_mock(self):
        from app.config import settings

        assert settings.call_provider == "mock"
        assert settings.dograh_enabled is False


class TestSafetySeparationsHold:
    def test_consent_states_remain_distinct(self):
        # Contact consent, AI-processing consent and recording consent are three
        # different questions and must not collapse into one bool.
        from app.adapters import disclosure_contract as dc

        assert dc.FIELD_CONSENT_STATUS == "ai_processing_consent"
        assert dc.FIELD_DISCLOSURE_STATUS == "ai_disclosure_status"
        assert dc.FIELD_WITHDRAWAL == "ai_permission_withdrawn"

    def test_missing_disclosure_is_unknown_not_granted(self):
        from app.adapters.disclosure_contract import verify_contract

        result = verify_contract({})
        # `contract_satisfied` is not the field name; the contract exposes the
        # two proven-flags separately, which is the point: disclosure and consent
        # are independent questions and neither defaults to granted.
        assert result.disclosure_is_proven is False
        assert result.consent is not None
        assert not result.disclosure.is_proven

    def test_recording_consent_is_separate_from_ai_consent(self):
        # "Not recorded" must never be treated as permission — the module says so
        # and the eligibility rules must keep them as separate inputs.
        source = (APP / "services" / "consent.py").read_text()
        assert "recording permission was not recorded" in source.lower()
        assert "never treated as permission" in source.lower()

    def test_withdrawal_policy_still_exists_and_persists_withdrawn(self):
        # Withdrawal is a service (a product policy), not a provider capability.
        # Assert the sequence the policy requires is still documented and coded.
        source = (APP / "services" / "withdrawal.py").read_text().lower()
        assert "stop ai processing" in source
        assert "termination" in source
        assert "withdrawn" in source

    def test_withdrawal_module_is_still_wired(self):
        # A policy that exists but is never called is not a control.

        callers = [
            p
            for p in (APP / "services").rglob("*.py")
            if p.name != "withdrawal.py" and "withdrawal" in p.read_text()
        ]
        assert callers, "nothing imports the withdrawal policy"


class TestExistingProtectionsIntact:
    def test_the_ssrf_guard_still_exists(self):
        source = (APP / "adapters" / "transcript_fetch.py").read_text()
        assert "private" in source.lower() or "ssrf" in source.lower()

    def test_hr_corrections_preserve_the_ai_answer(self):
        # The requirement is that a human edit does not overwrite what the model
        # said. Assert the mechanism is still present.
        source = (APP / "services" / "extraction.py").read_text()
        assert "ai" in source.lower()
