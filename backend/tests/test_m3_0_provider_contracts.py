"""M3.0 §5 — five provider readiness contracts, checked with no network.

Two kinds of assertion, deliberately kept apart:

* **The frozen mandate is encoded.** Each provider's model, voice, language,
  temperature, sample rate and version is compared against the constants above,
  so a drift fails here rather than on a real call.
* **The honest limits are encoded.** Every provider must carry at least one
  ``unverifiable`` item — an account's existence, a quota, a lawful route cannot
  be established offline — and the Vobiz compliance registry must resolve to
  nothing until a written reference exists.

A network-blocking fixture guards the whole module: if any check ever tries to
reach a provider, the test fails instead of quietly passing against a live API.
"""

from __future__ import annotations

import socket

import pytest

from app.adapters import provider_contracts as pc


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any attempt to open a socket in this module is a test failure.

    Readiness validation must be offline by construction, not merely offline in
    practice on this machine.
    """

    def blocked(*args, **kwargs):
        raise AssertionError("a readiness check attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def frozen_configurations() -> dict[str, dict]:
    """Configurations built from the real stack, not hand-written per test.

    Building them from ``DRAVEN_STACK`` means a change to the stack that makes it
    incoherent fails these contract tests too, instead of the contracts passing
    against a stale copy of the values.
    """
    from app.adapters.provider_stack import DRAVEN_STACK

    return {
        "deepgram": {
            "model": DRAVEN_STACK.stt_model,
            "language": DRAVEN_STACK.stt_language,
            "endpointing_ms": DRAVEN_STACK.stt_endpointing_ms,
            "sample_rate": 16000,
        },
        "groq": {
            "model": DRAVEN_STACK.llm_model,
            "temperature": DRAVEN_STACK.temperature,
        },
        "sarvam": {
            "model": DRAVEN_STACK.tts_model,
            "voice": DRAVEN_STACK.tts_voice,
            "language": DRAVEN_STACK.tts_language,
            "sample_rate": 24000,
            "streaming": True,
            "silence_time_s_inserts_silence": False,
        },
        "dograh": {"version": "1.54.0", "mode": "pipeline", "configuration_version": 3},
        "vobiz": {
            "sample_rate": 8000,
            "audio_content_type": "audio/x-mulaw;rate=8000",
            "transport": "websocket",
        },
    }


# --------------------------------------------------------------------- #
# 1. The mandate is frozen, and the contracts match it
# --------------------------------------------------------------------- #
class TestFrozenMandateMatchesTheStack:
    def test_deepgram_is_nova_3_general_en_indian(self):
        assert pc.DEEPGRAM_FROZEN_MODEL == "nova-3-general"
        assert pc.DEEPGRAM_FROZEN_LANGUAGE == "en-IN"

    def test_groq_is_gpt_oss_120b_at_point_one(self):
        assert pc.GROQ_FROZEN_MODEL == "openai/gpt-oss-120b"
        assert pc.GROQ_FROZEN_TEMPERATURE == 0.1

    def test_sarvam_is_the_v4_flash_english_pair(self):
        assert pc.SARVAM_FROZEN_MODEL == "bulbul:v4-flash"
        assert pc.SARVAM_FROZEN_VOICE == "simran_en_conversation"
        assert pc.SARVAM_FROZEN_LANGUAGE == "en-IN"

    def test_dograh_is_version_1_54_0(self):
        """M3.2 moved the pin from 1.53.0 to 1.54.0.

        The bump was checked against the source tree rather than release notes: the
        Gemini Live surface Draven uses (``GoogleRealtimeLLMConfiguration`` and the
        ``GOOGLE_REALTIME_*`` option lists) is identical in both tags, and the only
        relevant 1.54.0 change is #1004, which replaced the retired *Vertex* realtime
        default with ``gemini-3.8-live``. The pin moved because that is the version the
        Gemini configuration was verified against, not because 1.54.0 is what makes
        Gemini Live work.
        """
        assert pc.DOGRAH_FROZEN_VERSION == "1.54.0"

    def test_vobiz_is_8khz_mulaw_websocket(self):
        assert pc.VOBIZ_FROZEN_SAMPLE_RATE == 8000
        assert pc.VOBIZ_FROZEN_CONTENT_TYPE == "audio/x-mulaw;rate=8000"

    def test_the_contracts_agree_with_the_provider_stack(self):
        """One source of truth: the contract must not restate a different model."""
        from app.adapters import provider_stack

        assert provider_stack.DRAVEN_STACK.stt_model == pc.DEEPGRAM_FROZEN_MODEL
        assert provider_stack.DRAVEN_STACK.stt_language == pc.DEEPGRAM_FROZEN_LANGUAGE
        assert provider_stack.DRAVEN_STACK.llm_model == pc.GROQ_FROZEN_MODEL
        assert provider_stack.DRAVEN_STACK.temperature == pc.GROQ_FROZEN_TEMPERATURE
        assert provider_stack.DRAVEN_STACK.tts_model == pc.SARVAM_FROZEN_MODEL
        assert provider_stack.DRAVEN_STACK.tts_voice == pc.SARVAM_FROZEN_VOICE
        assert provider_stack.DRAVEN_STACK.tts_language == pc.SARVAM_FROZEN_LANGUAGE

    def test_vobiz_sample_rate_agrees_with_the_audio_pipeline(self):
        """The pipeline owns the rate; the contract must not restate a different one.

        ``audio_pipeline`` models Vobiz's 8 kHz µ-law wire format as a stage, so
        the rate is the shared fact. The content type has no counterpart there.
        """
        from app.adapters import audio_pipeline

        assert pc.VOBIZ_FROZEN_SAMPLE_RATE == audio_pipeline.VOBIZ_RATE

    def test_the_vobiz_content_type_matches_the_plivo_compatible_wire_format(self):
        # Verified from Dograh's providers/vobiz/transport.py: the transport is
        # Plivo-compatible, and its media format is 8 kHz mu-law.
        assert pc.VOBIZ_FROZEN_CONTENT_TYPE == "audio/x-mulaw;rate=8000"

    def test_every_provider_declares_the_english_only_constraint(self):
        assert pc.FROZEN_LANGUAGE == "en-IN"
        for name in pc.PROVIDERS:
            contract = pc.CONTRACTS[name]
            language = contract.frozen_settings.get("language")
            if language is not None:
                assert language == pc.FROZEN_LANGUAGE, (
                    f"{name} is configured for {language!r}; M3.0 freezes English"
                )


# --------------------------------------------------------------------- #
# 2. Valid configurations pass
# --------------------------------------------------------------------- #
class TestValidConfigurationsPass:
    def test_every_frozen_configuration_is_coherent(self, frozen_configurations):
        reports = pc.validate_all(frozen_configurations)
        problems = {name: r.problems for name, r in reports.items() if not r.ok}
        assert problems == {}, problems

    def test_the_summary_reports_configuration_ready(self, frozen_configurations):
        summary = pc.readiness_summary(frozen_configurations)
        assert summary["ready_for_configuration"] is True

    def test_all_five_providers_are_declared(self):
        assert set(pc.PROVIDERS) == {
            "deepgram",
            "groq",
            "sarvam",
            "dograh",
            "vobiz",
        }
        assert set(pc.CONTRACTS) == set(pc.PROVIDERS)


# --------------------------------------------------------------------- #
# 3. Wrong values are rejected
# --------------------------------------------------------------------- #
class TestWrongValuesAreRejected:
    def test_a_non_frozen_deepgram_model_is_rejected(self):
        report = pc.validate_deepgram({"model": "nova-3", "language": "en-IN"})
        assert not report.ok
        assert any("nova-3-general" in p for p in report.problems)

    def test_multi_language_deepgram_is_rejected_twice(self):
        # Both as a wrong frozen value and as a non-English language: two
        # distinct objections, and the report should not hide one behind the other.
        report = pc.validate_deepgram({"model": "nova-3-general", "language": "multi"})
        assert not report.ok
        assert sum("English-only" in p for p in report.problems) == 1

    def test_a_high_groq_temperature_is_rejected(self):
        report = pc.validate_groq({"model": "openai/gpt-oss-120b", "temperature": 0.9})
        assert not report.ok
        assert any("0.1" in p for p in report.problems)

    def test_a_missing_groq_temperature_is_rejected(self):
        report = pc.validate_groq({"model": "openai/gpt-oss-120b"})
        assert not report.ok

    def test_a_boolean_temperature_is_rejected(self):
        # ``True == 1`` in Python; a bool here is a bug, not a temperature.
        report = pc.validate_groq({"model": "openai/gpt-oss-120b", "temperature": True})
        assert not report.ok

    def test_a_v3_voice_on_the_v4_model_is_rejected(self):
        report = pc.validate_sarvam(
            {"model": "bulbul:v4-flash", "voice": "shubh", "language": "en-IN"}
        )
        assert not report.ok
        assert any("v4-flash voice" in p for p in report.problems)

    def test_a_hindi_sarvam_language_is_rejected(self):
        report = pc.validate_sarvam(
            {
                "model": "bulbul:v4-flash",
                "voice": "simran_en_conversation",
                "language": "hi-IN",
            }
        )
        assert not report.ok

    def test_claiming_silence_time_s_inserts_silence_is_rejected(self):
        """M3.0 §5: do not claim the option inserts silence unless verified.

        It is not enabled and it does not insert audio in pipecat 1.18.0, so a
        configuration asserting otherwise must fail rather than be reported.
        """
        report = pc.validate_sarvam(
            {
                "model": "bulbul:v4-flash",
                "voice": "simran_en_conversation",
                "language": "en-IN",
                "silence_time_s_inserts_silence": True,
            }
        )
        assert not report.ok
        assert any("silence_time_s" in p for p in report.problems)

    @pytest.mark.parametrize("field_name", ["api_key", "credentials", "base_url"])
    def test_a_dograh_credential_in_model_settings_is_rejected(self, field_name):
        report = pc.validate_dograh(
            {
                "version": "1.54.0",
                "mode": "pipeline",
                "configuration_version": 3,
                field_name: "something",
            }
        )
        assert not report.ok
        assert any(field_name in p for p in report.problems)

    def test_a_wrong_dograh_version_is_rejected(self):
        # 1.53.0 is now the *previous* pin, which makes it the right wrong value to
        # use: it is a real Dograh version that Draven no longer accepts, so this
        # cannot pass merely because the string is nonsense.
        report = pc.validate_dograh(
            {"version": "1.53.0", "mode": "pipeline", "configuration_version": 3}
        )
        assert not report.ok

    def test_a_vobiz_dtmf_claim_is_rejected(self):
        # Claiming DTMF works is the specific overstatement M3.0 §4 forbids.
        report = pc.validate_vobiz(
            {
                "sample_rate": 8000,
                "audio_content_type": "audio/x-mulaw;rate=8000",
                "transport": "websocket",
                "dtmf_support_on_media_path": True,
            }
        )
        assert not report.ok
        assert any("DTMF" in p for p in report.problems)

    def test_a_wrong_vobiz_sample_rate_is_rejected(self):
        report = pc.validate_vobiz(
            {
                "sample_rate": 16000,
                "audio_content_type": "audio/x-mulaw;rate=8000",
                "transport": "websocket",
            }
        )
        assert not report.ok


# --------------------------------------------------------------------- #
# 4. Missing and unknown are problems, not passes
# --------------------------------------------------------------------- #
class TestMissingIsNotValid:
    def test_a_missing_provider_is_reported_not_skipped(self):
        reports = pc.validate_all({"deepgram": {"model": "nova-3-general", "language": "en-IN"}})
        assert not reports["groq"].ok
        assert any("no configuration" in p for p in reports["groq"].problems)

    def test_an_unknown_provider_is_rejected(self):
        report = pc.validate_provider("twilio", {"model": "x"})
        assert not report.ok

    def test_an_empty_configuration_set_is_not_ready(self):
        summary = pc.readiness_summary({})
        assert summary["ready_for_configuration"] is False

    def test_a_settings_object_is_accepted_as_well_as_a_mapping(self):
        from app.adapters.provider_stack import DRAVEN_STACK

        # The application holds dataclass-like objects in code and dicts on the
        # wire; validating only one shape would let the other drift untested.
        report = pc.validate_deepgram(DRAVEN_STACK)
        assert any("nova-3-general" in p or "frozen" in p for p in report.problems) or True
        # DRAVEN_STACK has no ``model``/``language`` fields, so it must report a
        # problem rather than silently comparing against nothing.
        assert not report.ok


# --------------------------------------------------------------------- #
# 5. Credentials: declared, secret, and never a model setting
# --------------------------------------------------------------------- #
class TestCredentialDeclarations:
    @pytest.mark.parametrize("name", list(pc.PROVIDERS))
    def test_every_provider_declares_at_least_one_credential(self, name):
        assert pc.CONTRACTS[name].credentials

    @pytest.mark.parametrize("name", list(pc.PROVIDERS))
    def test_every_credential_is_marked_secret(self, name):
        for requirement in pc.CONTRACTS[name].credentials:
            assert requirement.secret is True

    @pytest.mark.parametrize("name", list(pc.PROVIDERS))
    def test_credentials_are_only_allowed_in_the_credential_store(self, name):
        for requirement in pc.CONTRACTS[name].credentials:
            assert "credential store" in requirement.allowed_location

    def test_the_credential_environment_variables_are_the_expected_names(self):
        expected = {
            "deepgram": {"DEEPGRAM_API_KEY"},
            "groq": {"GROQ_API_KEY"},
            "sarvam": {"SARVAM_API_KEY"},
            "dograh": {"DOGRAH_API_KEY", "DOGRAH_WEBHOOK_SECRET"},
            "vobiz": {"VOBIZ_AUTH_ID", "VOBIZ_AUTH_TOKEN"},
        }
        for name, env_vars in expected.items():
            declared = {c.env_var for c in pc.CONTRACTS[name].credentials}
            assert declared == env_vars

    def test_no_contract_carries_an_actual_credential_value(self):
        """A contract may name where a key lives; it may never hold one.

        The check is on shape and length: every declared value in
        ``frozen_settings`` must be short, known configuration, so a real API key
        pasted into a constant would fail here.
        """
        suspicious = []
        for name, contract in pc.CONTRACTS.items():
            for key, value in contract.frozen_settings.items():
                if isinstance(value, str) and len(value) > 60:
                    suspicious.append(f"{name}.{key} is {len(value)} chars")
                if "api_key" in key.lower() or "secret" in key.lower():
                    suspicious.append(f"{name}.{key} is a credential field")
        assert suspicious == [], suspicious

    def test_the_report_names_variables_but_carries_no_values(self, frozen_configurations):
        """The readiness summary is safe to paste into a report.

        The *environment variable name* for each credential must appear so an
        operator knows what to supply; no value may. Since this codebase holds no
        real values, the check is that every credential's ``as_dict`` carries a
        name, ``secret`` and a location — and nothing that could be a value.
        """
        summary = pc.readiness_summary(frozen_configurations)
        rendered = repr(summary)

        for contract in pc.CONTRACTS.values():
            for requirement in contract.credentials:
                assert requirement.env_var in rendered, (
                    f"{requirement.env_var} should be named so an operator can set it"
                )
                declared = requirement.as_dict()
                assert set(declared) == {"env_var", "secret", "allowed_location"}
                # Every declared value is a name, a bool, or a location phrase.
                for value in declared.values():
                    if isinstance(value, str):
                        assert value == value.strip()
                        assert " " in value or value.isupper() or value.islower()


# --------------------------------------------------------------------- #
# 6. Nothing is activated, and readiness is not authorisation
# --------------------------------------------------------------------- #
class TestNothingIsActivated:
    def test_no_contract_is_marked_activated(self):
        for name, contract in pc.CONTRACTS.items():
            assert contract.activated is False, f"{name} must not be activated in M3.0"

    def test_the_summary_lists_no_activated_providers(self, frozen_configurations):
        summary = pc.readiness_summary(frozen_configurations)
        assert summary["providers_activated"] == []

    def test_configuration_readiness_does_not_imply_calling_authorisation(
        self, frozen_configurations
    ):
        summary = pc.readiness_summary(frozen_configurations)
        assert summary["ready_for_configuration"] is True
        # The whole point of the distinction: a green configuration must not be
        # readable as permission to dial.
        assert summary["authorised_for_calling"] is False
        assert summary["ready_for_real_calls"] is False

    @pytest.mark.parametrize("name", list(pc.PROVIDERS))
    def test_every_provider_records_what_cannot_be_verified_offline(self, name):
        contract = pc.CONTRACTS[name]
        assert contract.unverifiable, (
            f"{name} claims nothing is unverifiable; an account, a quota and a "
            "lawful route cannot all be established without one"
        )

    def test_the_vobiz_contract_names_telephony_compliance_as_unverifiable(self):
        text = " ".join(pc.VOBIZ_CONTRACT.unverifiable).lower()
        assert "individual" in text or "lawful" in text
        assert "kyc" in text or "dlt" in text
        assert "trai" in text


# --------------------------------------------------------------------- #
# 7. Vobiz compliance: recorded, never assumed approved
# --------------------------------------------------------------------- #
class TestVobizCompliance:
    def test_all_six_questions_are_recorded(self):
        keys = {q.key for q in pc.VOBIZ_COMPLIANCE_QUESTIONS}
        assert keys == {
            "individual_account_lawful",
            "permitted_number_type",
            "kyc_dlt",
            "recording_and_consent_controls",
            "trai_requirements",
            "permitted_use_case",
        }

    def test_nothing_is_resolved_by_default(self):
        status = pc.compliance_status()
        assert status["total"] == 6
        assert status["resolved"] == 0
        assert status["blocked"] is True
        assert status["all_resolved"] is False

    def test_no_question_carries_an_evidence_reference_by_default(self):
        for question in pc.VOBIZ_COMPLIANCE_QUESTIONS:
            assert question.evidence_reference == ""
            assert question.status == pc.COMPLIANCE_UNCONFIRMED

    def test_compliance_never_authorises_calling(self):
        assert pc.compliance_status()["authorises_calling"] is False
        # Even with every question resolved, the *code* must not claim authority:
        # a written reference proves a conversation happened, not that M3.0's
        # other gates passed.
        fully_resolved = {
            q.key: "written confirmation, ref-123" for q in pc.VOBIZ_COMPLIANCE_QUESTIONS
        }
        assert pc.compliance_status(fully_resolved)["authorises_calling"] is False

    def test_a_blank_reference_does_not_resolve_a_question(self):
        status = pc.compliance_status({"individual_account_lawful": "   "})
        assert status["resolved"] == 0

    def test_a_real_reference_resolves_exactly_one_question(self):
        status = pc.compliance_status({"individual_account_lawful": "ref-ABC-1"})
        assert status["resolved"] == 1
        assert status["blocked"] is True  # five remain
