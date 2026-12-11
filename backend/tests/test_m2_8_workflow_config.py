"""The workflow draft and the code must agree.

``workflows/draven_recruitment_screening.v1.json`` is the artifact an operator
would eventually deploy. ``app.adapters.provider_stack`` is what the test suite
validates. If those two say different things, one of them is wrong and nobody
notices until a call fails, so the duplication is closed here.

These tests also pin the properties that make the file safe to commit: no secret,
no live UUID, and the transport kept apart from the voice-model block.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.adapters.provider_stack import DRAVEN_STACK, GROQ_DEFAULT_MODEL

WORKFLOW_PATH = (
    Path(__file__).resolve().parents[2]
    / "workflows"
    / "draven_recruitment_screening.v1.json"
)


@pytest.fixture(scope="module")
def workflow() -> dict:
    return json.loads(WORKFLOW_PATH.read_text())


@pytest.fixture(scope="module")
def configs(workflow) -> dict:
    return workflow["configurations"]


class TestWorkflowMatchesCode:
    def test_the_stt_settings_match_the_validated_stack(self, configs):
        settings = configs["model_configuration"]["stt"]["settings"]
        assert settings["model"] == DRAVEN_STACK.stt_model
        assert settings["language"] == DRAVEN_STACK.stt_language
        assert settings["endpointing_ms"] == DRAVEN_STACK.stt_endpointing_ms

    def test_the_llm_settings_match_the_validated_stack(self, configs):
        settings = configs["model_configuration"]["llm"]["settings"]
        assert settings["model"] == DRAVEN_STACK.llm_model
        assert settings["temperature"] == DRAVEN_STACK.temperature

    def test_the_tts_settings_match_the_validated_stack(self, configs):
        settings = configs["model_configuration"]["tts"]["settings"]
        assert settings["model"] == DRAVEN_STACK.tts_model
        assert settings["voice"] == DRAVEN_STACK.tts_voice
        assert settings["language"] == DRAVEN_STACK.tts_language

    def test_the_override_settings_match_the_model_configuration(self, configs):
        override = configs["model_configuration_override"]
        base = configs["model_configuration"]
        for role in ("stt", "llm", "tts"):
            assert override[role]["settings"] == base[role]["settings"], role

    def test_the_file_emits_a_pipeline_mode_v3_configuration(self, configs):
        assert configs["model_configuration"]["version"] == 3
        assert configs["model_configuration"]["mode"] == "pipeline"

    def test_groq_is_the_model_the_code_defaults_to(self, configs):
        assert (
            configs["model_configuration"]["llm"]["settings"]["model"]
            == GROQ_DEFAULT_MODEL
        )


class TestWorkflowIsSafeToCommit:
    def test_every_provider_secret_is_a_placeholder(self, configs):
        for name, connection in configs["provider_connections"].items():
            assert name != "_note"
            for value in connection["credentials"].values():
                assert value.startswith("<") and value.endswith(">"), name

    def test_no_uuid_looks_live(self, configs):
        # A real UUID is 8-4-4-4-12 hex. A placeholder is delimited differently,
        # so a careless paste of a real connection id would fail this.
        import re

        live = re.compile(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
            re.IGNORECASE,
        )
        assert not live.search(json.dumps(configs))

    def test_no_credential_appears_in_a_settings_layer(self, configs):
        for role in ("stt", "llm", "tts"):
            for layer in ("model_configuration", "model_configuration_override"):
                settings = configs[layer][role]["settings"]
                assert "api_key" not in settings
                assert "base_url" not in settings
                assert "provider" not in settings

    def test_the_draft_is_still_marked_as_a_draft(self, workflow):
        joined = " ".join(workflow["_comment"])
        assert "DRAFT" in joined

    def test_the_unsupported_requirements_are_still_declared(self, workflow):
        # These four were established as not achievable in v1.53.0 during M2.6/2.7.
        # If one silently disappears from this list, the report would be claiming a
        # capability the source does not have.
        assert set(workflow["_unsupported_requirements"]) == {
            "pre_consent_dtmf",
            "hard_withdrawal_interlock",
            "per_workflow_recording_switch",
            "retention_control",
        }


class TestTransportStaysSeparate:
    def test_vobiz_is_not_a_service_in_the_model_configuration(self, configs):
        # The task requires the telephony leg stay out of the voice-model workflow.
        for role in ("stt", "llm", "tts"):
            assert "vobiz" not in json.dumps(configs["model_configuration"][role])

    def test_vobiz_appears_only_in_the_transport_block(self, configs):
        assert configs["transport"]["provider"] == "vobiz"
        assert configs["transport"]["vobiz_sample_rate"] == 8000

    def test_the_narrowband_consequence_is_stated_in_the_file(self, configs):
        assert "resampled to 8 kHz" in configs["transport"]["consequence"]


class TestFallbackIsHonestlyEmpty:
    def test_no_fallback_target_is_named(self, configs):
        # Naming one would imply a verified fourth provider. There is none.
        assert configs["llm_fallback"]["rules"] == []

    def test_the_fallback_policy_version_is_the_verified_one(self, configs):
        assert configs["llm_fallback"]["version"] == 1

    def test_the_no_output_threshold_matches_the_source_default(self, configs):
        # NoOutputCondition.after_ms default in api/schemas/llm_fallback.py.
        assert configs["behaviour"]["llm_no_output_fallback_ms"] == 1500


# --------------------------------------------------------------------------- #
# Drift against the real Dograh source, when it is on disk
# --------------------------------------------------------------------------- #
DOGRAH_SOURCE = Path("/tmp/dograh_probe/dograh-main")

#: The constants are a hand-maintained copy of Dograh's registry, and a first
#: attempt at the voice list was wrong — 31 of 62 entries, one of them not a V4
#: voice at all. A convention check cannot catch that. When the source tree is
#: present, compare against it directly; when it is not, skip loudly rather than
#: pass silently, so a green suite never implies a check that did not run.
requires_source = pytest.mark.skipif(
    not (DOGRAH_SOURCE / "api/services/configuration/options/sarvam.py").exists(),
    reason="Dograh source tree not present; source-comparison drift check did not run",
)


def _dograh_tuple(module_path: Path, name: str) -> list[str]:
    """Read a tuple-of-strings constant out of a Dograh source file.

    Resolves composition: ``DEEPGRAM_STT_MODELS`` is written as
    ``(*DEEPGRAM_NOVA_MODELS, *DEEPGRAM_FLUX_MODELS)``, so a parser that only
    reads string literals returns an empty set and the comparison then fails for
    a reason that has nothing to do with drift. References are expanded
    recursively.
    """
    import re

    src = module_path.read_text()

    def read(const_name: str, depth: int = 0) -> list[str]:
        if depth > 5:
            raise AssertionError(f"recursive constant reference: {const_name}")
        start = src.index(const_name)
        open_paren = src.index("(", start)
        nesting = 0
        for i in range(open_paren, len(src)):
            if src[i] == "(":
                nesting += 1
            elif src[i] == ")":
                nesting -= 1
                if nesting == 0:
                    body = src[open_paren + 1 : i]
                    break
        else:
            raise AssertionError(f"unterminated tuple for {const_name}")
        out = re.findall(r'"([^"]+)"', body)
        for ref in re.findall(r"\*([A-Z][A-Z0-9_]+)", body):
            out.extend(read(ref, depth + 1))
        return out

    return read(name)


@requires_source
class TestAgainstDograhSource:
    def test_the_sarvam_v4_english_voice_list_is_complete(self):
        from app.adapters.provider_stack import SARVAM_V4_ENGLISH_VOICES

        v4 = _dograh_tuple(
            DOGRAH_SOURCE / "api/services/configuration/options/sarvam.py",
            "SARVAM_V4_VOICES",
        )
        expected = {v for v in v4 if "_en_" in v}
        assert set(SARVAM_V4_ENGLISH_VOICES) == expected, (
            f"missing {sorted(expected - set(SARVAM_V4_ENGLISH_VOICES))}, "
            f"extra {sorted(set(SARVAM_V4_ENGLISH_VOICES) - expected)}"
        )

    def test_the_tts_model_list_matches_source(self):
        from app.adapters.provider_stack import SARVAM_TTS_MODELS

        models = _dograh_tuple(
            DOGRAH_SOURCE / "api/services/configuration/options/sarvam.py",
            "SARVAM_TTS_MODELS",
        )
        assert set(SARVAM_TTS_MODELS) == set(models)

    def test_the_deepgram_model_list_matches_source(self):
        from app.adapters.provider_stack import DEEPGRAM_STT_MODELS

        models = _dograh_tuple(
            DOGRAH_SOURCE / "api/services/configuration/options/deepgram.py",
            "DEEPGRAM_STT_MODELS",
        )
        assert set(DEEPGRAM_STT_MODELS) == set(models)

    def test_the_sarvam_language_list_matches_source(self):
        from app.adapters.provider_stack import SARVAM_LANGUAGES

        langs = _dograh_tuple(
            DOGRAH_SOURCE / "api/services/configuration/options/sarvam.py",
            "SARVAM_LANGUAGES",
        )
        assert set(SARVAM_LANGUAGES) == set(langs)

    def test_en_in_is_offered_for_deepgram(self):
        from app.adapters.provider_stack import DEEPGRAM_ENGLISH_LANGUAGES

        langs = _dograh_tuple(
            DOGRAH_SOURCE / "api/services/configuration/options/deepgram.py",
            "DEEPGRAM_LANGUAGES",
        )
        for lang in DEEPGRAM_ENGLISH_LANGUAGES:
            assert lang in langs, lang

    def test_the_groq_model_list_matches_source(self):
        import re

        from app.adapters.provider_stack import GROQ_MODELS

        src = (DOGRAH_SOURCE / "api/services/configuration/registry.py").read_text()
        start = src.index("GROQ_MODELS = [")
        end = src.index("]", start)
        assert set(GROQ_MODELS) == set(re.findall(r'"([^"]+)"', src[start:end]))
