"""Three-layer configuration: enforcement that refuses, not merely reports.

The previous milestone's ``cross_layer_problems()`` returned a list. A caller
that ignored the list still got a payload back. These tests assert the stronger
contract: an invalid configuration raises, and there is no return path that hands
back a payload containing a credential in a settings layer.
"""

from __future__ import annotations

import copy

import pytest

from app.adapters.config_layers import (
    ALLOWED_SETTINGS,
    CONNECTION_FIELDS,
    CREDENTIAL_FIELDS,
    FORBIDDEN_IN_SETTINGS,
    LAYER_CONNECTION,
    LAYER_MODEL,
    LAYER_WORKFLOW,
    ConfigLayerError,
    ValidatedConfiguration,
    build_validated_configuration,
    validate_connection,
    validate_model_configuration,
    validate_workflow_override,
)
from app.adapters.provider_stack import DRAVEN_STACK, ProviderStack


def model_config() -> dict:
    return copy.deepcopy(DRAVEN_STACK.to_dograh_configuration())


def override() -> dict:
    return copy.deepcopy(DRAVEN_STACK.to_workflow_override()["model_configuration_override"])


# --------------------------------------------------------------------------- #
# The committed configuration is valid
# --------------------------------------------------------------------------- #
class TestValidConfiguration:
    def test_the_draven_stack_validates_at_every_layer(self):
        validated = build_validated_configuration(DRAVEN_STACK)
        assert isinstance(validated, ValidatedConfiguration)
        assert set(validated.connection) == {"deepgram", "groq", "sarvam"}

    def test_layer_separation_rechecks_clean(self):
        build_validated_configuration(DRAVEN_STACK).assert_layer_separation()

    def test_the_connection_layer_is_the_only_one_with_credentials(self):
        validated = build_validated_configuration(DRAVEN_STACK)
        for spec in validated.connection.values():
            assert "api_key" in spec["credentials"]
        rendered = repr(validated.model_configuration) + repr(validated.workflow_override)
        assert "api_key" not in rendered


# --------------------------------------------------------------------------- #
# Layer B: model configuration
# --------------------------------------------------------------------------- #
class TestModelConfigurationLayer:
    def test_a_credential_in_settings_is_rejected(self):
        payload = model_config()
        payload["tts"]["settings"]["api_key"] = "sk-leaked"
        report = validate_model_configuration(payload)
        assert not report.ok
        assert "reject_connection_fields" in report.problems[0]

    @pytest.mark.parametrize("field_name", sorted(CREDENTIAL_FIELDS))
    def test_every_credential_field_name_is_rejected(self, field_name):
        payload = model_config()
        payload["llm"]["settings"][field_name] = "x"
        assert not validate_model_configuration(payload).ok

    @pytest.mark.parametrize("field_name", sorted(CONNECTION_FIELDS))
    def test_every_connection_field_name_is_rejected(self, field_name):
        # base_url is the one that matters: it decides where audio is processed,
        # and it belongs on the connection so a workflow cannot redirect it.
        payload = model_config()
        payload["stt"]["settings"][field_name] = "x"
        assert not validate_model_configuration(payload).ok

    def test_provider_identity_is_rejected_in_settings(self):
        payload = model_config()
        payload["tts"]["settings"]["provider"] = "sarvam"
        report = validate_model_configuration(payload)
        assert not report.ok

    def test_an_unknown_setting_key_is_rejected(self):
        # Allowlist, not blocklist: a new field must be added deliberately.
        payload = model_config()
        payload["stt"]["settings"]["invented_option"] = True
        report = validate_model_configuration(payload)
        assert any("unverified keys" in p for p in report.problems)

    def test_a_credential_pasted_under_an_innocent_key_is_rejected(self):
        # The case a key-name check misses: `model` is a legitimate key, and the
        # value is a key.
        payload = model_config()
        payload["llm"]["settings"]["model"] = "sk-live-abcdef1234567890"
        report = validate_model_configuration(payload)
        assert any("looks like a credential" in p for p in report.problems)

    def test_a_jwt_pasted_as_a_voice_id_is_rejected(self):
        payload = model_config()
        payload["tts"]["settings"]["voice"] = "eyJhbGciOiJIUzI1NiJ9.payload"
        assert any(
            "looks like a credential" in p for p in validate_model_configuration(payload).problems
        )

    def test_an_ordinary_long_identifier_is_not_flagged(self):
        # The secret heuristic must not reject legitimate values, or it becomes
        # noise that gets disabled.
        payload = model_config()
        payload["llm"]["settings"]["model"] = "openai/gpt-oss-120b"
        assert validate_model_configuration(payload).ok

    def test_raw_record_shape_is_rejected(self):
        # A settings dict that carries the whole flat config, rather than the
        # nested {settings: {...}} shape Dograh expects.
        payload = model_config()
        payload["stt"] = {"model": "nova-3-general", "api_key": "x"}
        assert not validate_model_configuration(payload).ok

    def test_wrong_version_is_rejected(self):
        payload = model_config()
        payload["version"] = 2
        assert any("version must be 3" in p for p in validate_model_configuration(payload).problems)

    def test_realtime_mode_is_rejected(self):
        # This stack has no realtime service; pipeline mode is required.
        payload = model_config()
        payload["mode"] = "realtime"
        assert not validate_model_configuration(payload).ok

    def test_a_missing_role_is_rejected(self):
        payload = model_config()
        del payload["tts"]
        report = validate_model_configuration(payload)
        assert any("tts" in p for p in report.problems)

    def test_an_extra_top_level_key_is_rejected(self):
        payload = model_config()
        payload["embeddings"] = {"settings": {}}
        assert not validate_model_configuration(payload).ok


# --------------------------------------------------------------------------- #
# Layer C: workflow override
# --------------------------------------------------------------------------- #
class TestWorkflowOverrideLayer:
    def test_a_credential_in_the_override_is_rejected(self):
        payload = override()
        payload["stt"]["settings"]["api_key"] = "sk-leaked"
        assert not validate_workflow_override(payload).ok

    def test_a_base_url_in_the_override_is_rejected(self):
        payload = override()
        payload["tts"]["settings"]["base_url"] = "https://evil.example"
        assert not validate_workflow_override(payload).ok

    def test_the_override_must_pin_a_connection(self):
        payload = override()
        del payload["stt"]["provider_connection_uuid"]
        report = validate_workflow_override(payload)
        assert any("provider_connection_uuid is required" in p for p in report.problems)

    def test_a_placeholder_uuid_is_accepted(self):
        # This milestone commits configuration with no live connection to point
        # at. A placeholder is honest; a fabricated UUID would look live.
        payload = override()
        payload["llm"]["provider_connection_uuid"] = "<GROQ_CONNECTION_UUID>"
        assert validate_workflow_override(payload).ok

    def test_a_real_uuid_is_accepted(self):
        payload = override()
        payload["llm"]["provider_connection_uuid"] = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
        assert validate_workflow_override(payload).ok

    def test_a_malformed_uuid_is_rejected(self):
        payload = override()
        payload["llm"]["provider_connection_uuid"] = "not-a-uuid"
        assert not validate_workflow_override(payload).ok

    def test_an_unknown_key_in_the_override_section_is_rejected(self):
        payload = override()
        payload["stt"]["api_key"] = "sk-leaked"
        assert not validate_workflow_override(payload).ok


# --------------------------------------------------------------------------- #
# Layer A: connection
# --------------------------------------------------------------------------- #
class TestConnectionLayer:
    def test_a_valid_connection_passes(self):
        spec = DRAVEN_STACK.connection_spec()["deepgram"]
        assert validate_connection(spec, "deepgram").ok

    def test_the_provider_must_match_the_key(self):
        spec = DRAVEN_STACK.connection_spec()["groq"]
        assert not validate_connection(spec, "sarvam").ok

    def test_a_masked_credential_is_rejected(self):
        # Dograh refuses these too; catching it here gives a clearer message than
        # "incomplete or invalid".
        spec = copy.deepcopy(DRAVEN_STACK.connection_spec()["sarvam"])
        spec["credentials"]["api_key"] = "sk-***abcd"
        report = validate_connection(spec, "sarvam")
        assert any("masked value" in p for p in report.problems)

    def test_base_url_is_only_allowed_for_deepgram(self):
        # Groq and Sarvam have no base_url field on their configuration classes,
        # so emitting one would be an invented schema field.
        allowed = ALLOWED_SETTINGS  # referenced to keep the import meaningful
        assert allowed
        for provider in ("groq", "sarvam"):
            spec = copy.deepcopy(DRAVEN_STACK.connection_spec()[provider])
            spec["connection_settings"] = {"base_url": "https://x.example"}
            assert not validate_connection(spec, provider).ok

    def test_an_unknown_credential_key_is_rejected(self):
        spec = copy.deepcopy(DRAVEN_STACK.connection_spec()["groq"])
        spec["credentials"]["password"] = "hunter2"
        assert not validate_connection(spec, "groq").ok


# --------------------------------------------------------------------------- #
# The gate refuses to hand back a bad payload
# --------------------------------------------------------------------------- #
class TestTheGateRefuses:
    def test_a_bad_stack_raises_rather_than_returning(self):
        class BadStack(ProviderStack):
            def to_dograh_configuration(self) -> dict:
                payload = super().to_dograh_configuration()
                payload["tts"]["settings"]["api_key"] = "sk-leaked"
                return payload

        with pytest.raises(ConfigLayerError) as excinfo:
            build_validated_configuration(BadStack())
        assert "reject_connection_fields" in str(excinfo.value)

    def test_a_report_names_the_layer_it_examined(self):
        # validate_model_configuration returns a report rather than raising: a
        # caller may want to collect every problem before deciding. The *gate*
        # (build_validated_configuration) is what raises.
        report = validate_model_configuration(
            {"version": 2, "mode": "realtime", "stt": {}, "llm": {}, "tts": {}}
        )
        assert not report.ok
        assert report.layers_checked == [LAYER_MODEL]

    def test_raise_if_invalid_turns_a_report_into_an_error(self):
        report = validate_model_configuration({"version": 1, "mode": "pipeline"})
        with pytest.raises(ConfigLayerError) as excinfo:
            report.raise_if_invalid()
        assert excinfo.value.problems == report.problems

    def test_a_credential_in_the_override_raises_from_the_gate(self):
        class LeakyStack(ProviderStack):
            def to_workflow_override(self) -> dict:
                payload = super().to_workflow_override()
                payload["model_configuration_override"]["llm"]["settings"]["api_key"] = "k"
                return payload

        with pytest.raises(ConfigLayerError):
            build_validated_configuration(LeakyStack())


class TestConstantsMatchDograh:
    """The field sets are copied from Dograh's source; pin the ones that matter."""

    def test_credential_fields_match_source(self):
        assert {
            "api_key",
            "credentials",
            "aws_access_key",
            "aws_secret_key",
            "aws_session_token",
        } == CREDENTIAL_FIELDS

    def test_base_url_is_a_connection_field(self):
        assert "base_url" in CONNECTION_FIELDS

    def test_the_forbidden_union_is_complete(self):
        assert FORBIDDEN_IN_SETTINGS >= CREDENTIAL_FIELDS | CONNECTION_FIELDS
        assert "provider" in FORBIDDEN_IN_SETTINGS

    def test_layer_names_are_distinct(self):
        assert len({LAYER_CONNECTION, LAYER_MODEL, LAYER_WORKFLOW}) == 3
