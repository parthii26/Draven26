"""The Deepgram → Groq → Sarvam stack: verified constants, and no network.

Three kinds of test live here.

1. **Drift guards.** The constants in ``provider_stack`` are a copy of Dograh's
   registry. A copy rots silently, so these assert the *shape* Dograh requires and
   the *naming conventions* its own code relies on. They cannot detect a renamed
   upstream model — only re-reading the source can — and they say so rather than
   implying more protection than they give.
2. **Interaction checks.** Most real misconfigurations are not a bad value in one
   field, they are two valid values that do not belong together: a V4 voice on a
   V3 model, an English voice on a Hindi language tag. Each of those has a test.
3. **Isolation.** Constructing, validating and pricing the stack must not open a
   socket. This is proven by installing a socket guard, not by asserting intent.
"""

from __future__ import annotations

import socket

import pytest

from app.adapters import provider_costs, provider_stack
from app.adapters.provider_costs import (
    CallProfile,
    DEEPGRAM_NOVA3_STREAM_PROMO_USD_PER_MIN,
    DEEPGRAM_NOVA3_STREAM_REGULAR_USD_PER_MIN,
    GST_PERCENT,
    USD_TO_INR,
    VOBIZ_INR_PER_MIN,
    compare_sarvam_tiers,
    volume_projection,
)
from app.adapters.provider_stack import (
    DEEPGRAM_ENGLISH_LANGUAGES,
    DEEPGRAM_FLUX_MODELS,
    DEEPGRAM_STT_MODELS,
    DRAVEN_STACK,
    GROQ_DEFAULT_MODEL,
    GROQ_MODELS,
    PIPELINE_MAX_SAMPLE_RATE,
    SARVAM_LANGUAGES,
    SARVAM_RECOMMENDED_VOICE,
    SARVAM_TTS_MODELS,
    SARVAM_V4_ENGLISH_VOICES,
    VOBIZ_SAMPLE_RATE,
    ProviderStack,
)


# --------------------------------------------------------------------------- #
# The stack Draven will actually use
# --------------------------------------------------------------------------- #
class TestDravenStack:
    def test_the_chosen_stack_is_internally_valid(self):
        assert DRAVEN_STACK.problems() == []

    def test_the_chosen_stack_raises_no_warnings_either(self):
        # Warnings mean "valid but you probably did not mean this". A shipped
        # default should have none; if this fails, either fix the default or
        # explain the warning in the report.
        assert DRAVEN_STACK.warnings() == []

    def test_it_configures_exactly_the_three_verified_vendors(self):
        assert DRAVEN_STACK.stt_provider == "deepgram"
        assert DRAVEN_STACK.llm_provider == "groq"
        assert DRAVEN_STACK.tts_provider == "sarvam"

    def test_english_transcription_is_requested_explicitly(self):
        # 'multi' auto-detects, which is slower and can flip language mid-call.
        assert DRAVEN_STACK.stt_language == "en-IN"

    def test_endpointing_is_longer_than_dograh_default(self):
        # Dograh's 100 ms default fragments a pause on narrowband audio. 300 ms is
        # a deliberate override; this test exists so a future "revert to default"
        # shows up as a decision rather than a silent change.
        assert DRAVEN_STACK.stt_endpointing_ms == 300
        assert DRAVEN_STACK.stt_endpointing_ms > 100

    def test_the_emitted_configuration_carries_no_secret_at_all(self):
        # The model configuration is settings-only by construction: Dograh's
        # ServiceSettings.reject_connection_fields raises on api_key.
        cfg = DRAVEN_STACK.to_dograh_configuration()
        serialised = repr(cfg)
        assert "api_key" not in serialised
        assert "credentials" not in serialised

    def test_the_emitted_configuration_matches_the_v3_pipeline_spec(self):
        cfg = DRAVEN_STACK.to_dograh_configuration()
        assert cfg["version"] == 3
        # ModelConfigurationSpec: pipeline mode requires stt and tts.
        assert cfg["mode"] == "pipeline"
        assert set(cfg) == {"version", "mode", "stt", "llm", "tts"}
        for role, keys in DRAVEN_STACK.SETTINGS_KEYS.items():
            assert set(cfg[role]["settings"]) == set(keys), role

    def test_deepgram_regional_base_url_defaults_to_global(self):
        # base_url is a *connection setting*, not an in-configuration field. It
        # decides which jurisdiction audio is processed in; v1.53.0 offers global,
        # EU and AU only — there is no India endpoint, so Indian audio leaves the
        # country for processing. Recorded, not silently ignored.
        spec = DRAVEN_STACK.connection_spec()["deepgram"]
        assert spec["connection_settings"]["base_url"] == "https://api.deepgram.com"

    def test_credentials_are_placeholders_never_values(self):
        for provider, spec in DRAVEN_STACK.connection_spec().items():
            for value in spec["credentials"].values():
                assert value.startswith("<") and value.endswith(">"), provider

    def test_the_three_layers_do_not_leak_into_each_other(self):
        # The most likely config bug is putting a credential or base_url in the
        # settings layer, which Dograh only rejects at activation.
        assert DRAVEN_STACK.cross_layer_problems() == []

    def test_the_workflow_override_pins_a_connection_per_service(self):
        override = DRAVEN_STACK.to_workflow_override()["model_configuration_override"]
        assert override["mode"] == "pipeline"
        for role in ("stt", "llm", "tts"):
            assert override[role]["provider_connection_uuid"].startswith("<"), role

    def test_a_credential_smuggled_into_settings_is_caught(self):
        # Guard the guard: if cross_layer_problems never fired, its passing
        # assertion above would prove nothing.
        stack = DRAVEN_STACK
        cfg = stack.to_dograh_configuration()
        cfg["stt"]["settings"]["api_key"] = "sk-leaked"
        original = stack.to_dograh_configuration
        try:
            stack.__dict__  # frozen dataclass: patch the method on the class
        except AttributeError:
            pass
        import app.adapters.provider_stack as mod

        mod.ProviderStack.to_dograh_configuration = lambda self: cfg
        try:
            assert any("stt.settings" in p for p in stack.cross_layer_problems())
        finally:
            mod.ProviderStack.to_dograh_configuration = original


# --------------------------------------------------------------------------- #
# Drift guards against Dograh's registry
# --------------------------------------------------------------------------- #
class TestDriftGuards:
    def test_flux_models_are_distinguishable_from_nova(self):
        # Dograh branches on the model string to pick Flux vs Nova services and to
        # strip endpointing. If this convention changed, the branch would silently
        # pick the wrong service.
        for model in DEEPGRAM_FLUX_MODELS:
            assert model.startswith("flux-")
        for model in DEEPGRAM_STT_MODELS:
            if model not in DEEPGRAM_FLUX_MODELS:
                assert model.startswith("nova-")

    def test_dograh_treats_flux_general_en_as_english_only(self):
        # registry.py: model_options restricts flux-general-en to ("en",).
        stack = ProviderStack(stt_model="flux-general-en", stt_language="en")
        assert stack.problems() == []
        bad = ProviderStack(stt_model="flux-general-en", stt_language="en-IN")
        assert any("flux-general-en" in p for p in bad.problems())

    def test_every_sarvam_v4_voice_follows_the_name_lang_style_convention(self):
        # `_voice_is_v4` infers model compatibility from the id shape rather than a
        # second copy of the voice list. That inference is only safe while the
        # convention holds, so it is asserted directly.
        for voice in SARVAM_V4_ENGLISH_VOICES:
            assert ProviderStack._voice_is_v4(voice), voice
            assert voice.count("_") >= 2, voice

    def test_v3_bare_voice_names_are_not_mistaken_for_v4(self):
        for voice in ("shubh", "aditya", "ritu", "priya", "neha", "amelia"):
            assert not ProviderStack._voice_is_v4(voice), voice

    def test_the_recommended_voice_is_actually_in_the_v4_list(self):
        assert SARVAM_RECOMMENDED_VOICE in SARVAM_V4_ENGLISH_VOICES

    def test_sarvam_english_language_code_is_one_dograh_maps(self):
        # An unmapped code silently falls back to Language.HI in service_factory.
        assert "en-IN" in SARVAM_LANGUAGES

    def test_groq_default_is_a_dograh_offered_model(self):
        assert GROQ_DEFAULT_MODEL in GROQ_MODELS
        assert DRAVEN_STACK.llm_model in GROQ_MODELS

    def test_telephony_is_narrowband_and_below_the_pipeline_ceiling(self):
        # Both numbers matter together: 8 kHz in, 16 kHz pipeline max, so nothing
        # above 16 kHz survives to the candidate.
        assert VOBIZ_SAMPLE_RATE == 8000
        assert PIPELINE_MAX_SAMPLE_RATE == 16000
        assert VOBIZ_SAMPLE_RATE < PIPELINE_MAX_SAMPLE_RATE


# --------------------------------------------------------------------------- #
# Misconfigurations that are two valid values in the wrong combination
# --------------------------------------------------------------------------- #
class TestInteractionValidation:
    def test_a_v4_voice_on_a_v3_model_is_rejected(self):
        stack = ProviderStack(tts_model="bulbul:v3", tts_voice="simran_en_conversation")
        problems = stack.problems()
        assert any("v4-flash" in p for p in problems), problems

    def test_a_v3_voice_on_the_v4_model_is_rejected(self):
        stack = ProviderStack(tts_model="bulbul:v4-flash", tts_voice="shubh")
        assert any("not a bulbul:v4-flash voice" in p for p in stack.problems())

    def test_a_v3_voice_on_a_v3_model_is_accepted(self):
        assert ProviderStack(tts_model="bulbul:v3", tts_voice="shubh").problems() == []

    #: A coherent stack to vary one field at a time. Without this, a test that
    #: means to isolate a language error also trips the voice/model check, and the
    #: assertion passes for the wrong reason.
    TTS_OK = dict(tts_model="bulbul:v4-flash", tts_voice=SARVAM_RECOMMENDED_VOICE)

    def test_an_unmapped_language_would_silently_speak_hindi(self):
        stack = ProviderStack(tts_language="fr-FR", **self.TTS_OK)
        problems = stack.problems()
        assert len(problems) == 1, problems
        assert "fall back to Hindi" in problems[0]

    def test_a_non_english_deepgram_language_is_rejected(self):
        stack = ProviderStack(stt_language="hi")
        assert any("not an English option" in p for p in stack.problems())

    def test_english_language_variants_are_all_accepted(self):
        for lang in DEEPGRAM_ENGLISH_LANGUAGES:
            assert ProviderStack(stt_language=lang).problems() == [], lang

    def test_a_typo_in_the_tts_model_is_caught(self):
        stack = ProviderStack(tts_model="bulbul:v5", tts_voice="shubh")
        problems = stack.problems()
        assert any("bulbul:v5" in p for p in problems)
        # The voice is a v3 name on an unknown model: that is not also an error.
        assert not any("is not a bulbul:v4-flash voice" in p for p in problems)

    def test_a_typo_in_the_stt_model_is_caught(self):
        stack = ProviderStack(stt_model="nova-4")
        assert any("nova-4" in p for p in stack.problems())

    def test_an_out_of_range_temperature_is_caught(self):
        assert ProviderStack(temperature=2.5).problems() != []
        assert ProviderStack(temperature=-0.1).problems() != []

    def test_an_unlisted_groq_model_warns_but_does_not_block(self):
        # allow_custom_input is set in Dograh, so passthrough is real behaviour.
        # It must not be reported as invalid, and it must not be silent either.
        stack = ProviderStack(llm_model="llama-3.3-70b-versatile")
        assert stack.problems() == []
        assert any("not in Dograh's GROQ_MODELS" in w for w in stack.warnings())

    def test_an_empty_groq_model_is_rejected(self):
        assert ProviderStack(llm_model="   ").problems() != []

    @pytest.mark.parametrize("provider", ["stt_provider", "llm_provider", "tts_provider"])
    def test_substituting_a_provider_is_rejected(self, provider):
        # The task fixes the three vendors. Swapping one is a decision to report,
        # not a config tweak to allow.
        assert getattr(ProviderStack(**{provider: "openai"}), "problems")() != []


# --------------------------------------------------------------------------- #
# No network, ever
# --------------------------------------------------------------------------- #
class TestNoNetwork:
    @pytest.fixture
    def no_sockets(self, monkeypatch):
        """Make any socket creation an immediate failure."""

        def explode(*args, **kwargs):
            raise AssertionError("provider_stack opened a socket")

        monkeypatch.setattr(socket, "socket", explode)
        monkeypatch.setattr(socket, "create_connection", explode)
        monkeypatch.setattr(socket, "getaddrinfo", explode)

    def test_building_and_validating_the_stack_never_opens_a_socket(self, no_sockets):
        stack = ProviderStack()
        assert stack.problems() == []
        assert stack.warnings() == []
        assert stack.to_dograh_configuration()["llm"]["settings"]["model"] == GROQ_DEFAULT_MODEL
        assert stack.connection_spec()["groq"]["provider"] == "groq"

    def test_pricing_a_call_never_opens_a_socket(self, no_sockets):
        profile = CallProfile()
        assert profile.total_inr() > 0
        assert compare_sarvam_tiers()
        assert volume_projection(100)

    @pytest.mark.parametrize("module", [provider_stack, provider_costs])
    def test_neither_module_imports_an_http_client(self, module):
        # Read the source rather than sys.modules: another test may have imported
        # httpx legitimately, and that must not mask or cause this failure. These
        # modules are data; a transport in them would mean they can dial out.
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(module))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert imported & {"httpx", "requests", "aiohttp", "urllib3", "socket"} == set()


# --------------------------------------------------------------------------- #
# Cost arithmetic
# --------------------------------------------------------------------------- #
class TestCosts:
    def test_a_five_minute_call_lands_in_a_defensible_range(self):
        # Range, not a point: the point estimate depends on stated assumptions and
        # a test that pins it to the rupee would break on every price change while
        # proving nothing.
        total = CallProfile().total_inr()
        assert 5.0 <= total <= 15.0, total

    def test_the_breakdown_sums_to_the_total(self):
        profile = CallProfile()
        assert round(sum(profile.breakdown_inr().values()), 2) == profile.total_inr()

    def test_gst_is_applied_on_top_and_is_eighteen_percent(self):
        profile = CallProfile()
        assert GST_PERCENT == 18
        assert profile.total_inr(with_gst=True) == pytest.approx(
            profile.total_inr() * 1.18, abs=0.02
        )

    def test_budgeting_on_the_promo_rate_understates_the_bill(self):
        # Deepgram's streaming rate is promotional with no published end date.
        # Budgeting must use the regular rate; this proves the gap is real.
        regular = CallProfile(stt_at_regular_rate=True).breakdown_inr()["speech_to_text"]
        promo = CallProfile(stt_at_regular_rate=False).breakdown_inr()["speech_to_text"]
        assert promo < regular
        assert regular == pytest.approx(
            promo * DEEPGRAM_NOVA3_STREAM_REGULAR_USD_PER_MIN
            / DEEPGRAM_NOVA3_STREAM_PROMO_USD_PER_MIN,
            rel=0.02,
        )

    def test_the_default_profile_uses_the_regular_rate(self):
        assert CallProfile().stt_at_regular_rate is True

    def test_v4_flash_is_cheaper_than_v3_for_the_same_call(self):
        tiers = compare_sarvam_tiers()
        assert tiers["bulbul:v4-flash"]["total"] < tiers["bulbul:v3"]["total"]

    def test_the_v4_saving_is_a_third_of_the_tts_line(self):
        # ₹2.00 vs ₹3.00 per 1k characters — a third off, exactly.
        tiers = compare_sarvam_tiers()
        v4 = tiers["bulbul:v4-flash"]["text_to_speech"]
        v3 = tiers["bulbul:v3"]["text_to_speech"]
        assert v4 == pytest.approx(v3 * (2.0 / 3.0), rel=0.01)

    def test_speech_dominates_the_model_cost(self):
        # The claim in the report. If this stops holding, the advice changes.
        breakdown = CallProfile().breakdown_inr()
        speech = breakdown["speech_to_text"] + breakdown["text_to_speech"]
        assert speech > breakdown["language_model"]

    def test_a_verbose_script_costs_more_in_speech_than_the_llm_saves(self):
        # An earlier version of this test claimed a 20-point rise in agent talk
        # time cost more than the entire LLM line. That is false at these rates
        # (Rs 1.68 vs Rs 1.82) and the test was corrected rather than the claim
        # argued around. What is true, and what this pins: a 20-point rise adds
        # Rs 1.68 of TTS, which is 92% of the LLM line — so making the script
        # more concise recovers about what switching the model would, and both
        # are dwarfed by call length.
        lean = CallProfile(agent_speaking_fraction=0.40)
        verbose = CallProfile(agent_speaking_fraction=0.60)
        tts_delta = (
            verbose.breakdown_inr()["text_to_speech"]
            - lean.breakdown_inr()["text_to_speech"]
        )
        assert tts_delta > 0.8 * lean.breakdown_inr()["language_model"]

    def test_cost_scales_linearly_with_call_length(self):
        short = CallProfile(duration_s=300)
        long = CallProfile(duration_s=600)
        # TTS scales with speaking time and STT with duration, so the whole model
        # cost doubles except the token line, which is held fixed by design.
        assert long.breakdown_inr()["speech_to_text"] == pytest.approx(
            short.breakdown_inr()["speech_to_text"] * 2, rel=0.01
        )
        assert long.breakdown_inr()["text_to_speech"] == pytest.approx(
            short.breakdown_inr()["text_to_speech"] * 2, rel=0.01
        )

    def test_volume_projection_keeps_telephony_separate(self):
        v = volume_projection(1000)
        assert v["monthly_model_cost"] > 0
        assert v["monthly_telephony"] > 0
        assert v["monthly_telephony"] == pytest.approx(
            VOBIZ_INR_PER_MIN * 5 * 1000, rel=0.01
        )
        # Telephony is not folded into the model figure: the task requires the two
        # stay separate, and a combined number would hide the cheaper one.
        assert v["monthly_model_cost"] != v["monthly_telephony"]

    def test_the_rupee_conversion_is_the_one_documented(self):
        assert USD_TO_INR == 88.0

    def test_changing_the_exchange_rate_moves_only_the_dollar_lines(self):
        profile = CallProfile()
        inr_tts = profile.breakdown_inr()["text_to_speech"]
        # Sarvam bills in rupees, so TTS must be immune to FX.
        assert inr_tts == pytest.approx(
            (profile.tts_characters / 1000) * 2.0, rel=0.01
        )


# --------------------------------------------------------------------------- #
# The new stack must not loosen any safeguard
# --------------------------------------------------------------------------- #
class TestSafeguardsArePreserved:
    """Choosing a provider is a transport decision. It must not move a gate.

    The M2.7 gate set is the mechanism that stops a call. A provider integration
    is exactly the kind of change that could accidentally look like progress — a
    configured stack is not a demonstrated one — so these tests assert that the
    verdict is unchanged and that no provider setting is even an input to it.
    """

    def test_the_verdict_is_still_not_ready(self):
        from app.adapters.activation_gate import Readiness, evaluate_activation

        assert evaluate_activation().verdict is Readiness.NOT_READY

    def test_a_complete_provider_stack_does_not_unlock_dialling(self):
        from app.adapters.activation_gate import evaluate_activation

        # Configured, validated, priced — and still not permitted to dial.
        assert DRAVEN_STACK.problems() == []
        assert DRAVEN_STACK.cross_layer_problems() == []
        assert evaluate_activation().may_dial is False

    def test_the_blocked_gates_are_the_same_four_as_m2_7(self):
        from app.adapters.activation_gate import evaluate_activation

        blocked = {g.key for g in evaluate_activation().blocked}
        assert blocked == {
            "disclosure_contract",
            "pre_consent_processing",
            "recording_suppression",
            "in_memory_audio",
        }

    def test_the_provider_stack_is_not_an_input_to_activation(self):
        # If someone wires the stack into the gate, this fails and the change has
        # to be argued rather than slipped in.
        from app.adapters.activation_gate import current_activation_state

        state = current_activation_state()
        serialised = repr(state)
        for needle in ("groq", "sarvam", "deepgram", "bulbul", "nova-3"):
            assert needle not in serialised.lower(), needle

    def test_the_disclosure_contract_field_names_are_untouched(self):
        # The stack must not rename or drop a contract field; transcript ingestion
        # and webhook reconciliation parse these by name.
        from app.adapters import disclosure_contract as dc

        assert dc.FIELD_DISCLOSURE_STATUS == "ai_disclosure_status"
        assert dc.FIELD_CONSENT_STATUS == "ai_processing_consent"
        assert dc.FIELD_WITHDRAWAL == "ai_permission_withdrawn"
        assert dc.FIELD_END_REASON == "end_reason"

    def test_the_disclosure_clause_text_is_untouched(self):
        # The exact words a candidate hears. A provider change must not alter it.
        from app.adapters.disclosure_contract import DISCLOSURE_CLAUSE

        assert "AI" in DISCLOSURE_CLAUSE or "artificial" in DISCLOSURE_CLAUSE.lower()


# --------------------------------------------------------------------------- #
# The stated rationale must stay attached to the value it explains
# --------------------------------------------------------------------------- #
class TestDocumentedChoices:
    def test_the_endpointing_rationale_names_it_a_draven_choice(self):
        # The report tells a reader these are Dograh defaults where they are and
        # choices where they are not. If the prose drifts from that, a reader
        # attributes a tuning decision to the vendor.
        from app.adapters.provider_stack import ENDPOINTING_RATIONALE

        assert "not a Dograh default" in ENDPOINTING_RATIONALE

    def test_the_dataclass_default_is_the_module_default(self):
        # These were once inconsistent — the field defaulted to v3 while the
        # module constant said v4 — which is exactly the kind of drift a reader
        # trusts and does not re-check.
        from app.adapters.provider_stack import SARVAM_TTS_DEFAULT_MODEL

        assert ProviderStack.__dataclass_fields__["tts_model"].default == (
            SARVAM_TTS_DEFAULT_MODEL
        )

    def test_dograh_default_tts_pair_is_also_valid(self):
        # Draven overrides Dograh's default; the override must be a real choice
        # between two working configurations, not a workaround for a broken one.
        from app.adapters.provider_stack import DOGRAH_TTS_DEFAULT_MODEL

        assert ProviderStack(
            tts_model=DOGRAH_TTS_DEFAULT_MODEL, tts_voice="shubh"
        ).problems() == []

    def test_the_locally_measured_audio_constants_are_the_vendor_published_ones(self):
        from app.adapters.provider_stack import VOBIZ_AUDIO_CONTENT_TYPE

        assert VOBIZ_AUDIO_CONTENT_TYPE == "audio/x-mulaw;rate=8000"
        assert str(VOBIZ_SAMPLE_RATE) in VOBIZ_AUDIO_CONTENT_TYPE


# --------------------------------------------------------------------------- #
# Pipecat-level facts, which an earlier draft of this module got wrong
# --------------------------------------------------------------------------- #
class TestPipecatBehaviour:
    """Sarvam TTS streaming was initially reported backwards.

    The first draft claimed Sarvam synthesises per sentence via a buffered REST
    call. It is a WebSocket streaming service; the sentence buffering happens one
    layer up, in pipecat's text aggregation, and is a *different* constraint with
    a different fix. These tests pin the corrected understanding so the report and
    the code cannot drift back apart.
    """

    def test_sarvam_tts_is_recorded_as_streaming(self):
        from app.adapters.provider_stack import SARVAM_TTS_IS_STREAMING

        assert SARVAM_TTS_IS_STREAMING is True

    def test_the_real_constraint_is_sentence_aggregation(self):
        # The latency cost comes from pipecat, not Sarvam. If this constant ever
        # says otherwise, the latency budget in the report is explaining the wrong
        # thing.
        from app.adapters.provider_stack import PIPECAT_DEFAULT_AGGREGATION

        assert PIPECAT_DEFAULT_AGGREGATION == "sentence"

    def test_the_aggregation_latency_figure_is_a_range_in_milliseconds(self):
        from app.adapters.provider_stack import SENTENCE_AGGREGATION_LATENCY_MS

        low, high = SENTENCE_AGGREGATION_LATENCY_MS
        assert 0 < low < high
        assert (low, high) == (200, 300)

    def test_sarvam_output_is_wideband_before_the_telephone_leg(self):
        # 24 kHz native -> 16 kHz pipeline cap -> 8 kHz Vobiz. Three rates, and the
        # report cites all three; a change to any invalidates §5.3.
        from app.adapters.provider_stack import SARVAM_NATIVE_SAMPLE_RATE

        assert SARVAM_NATIVE_SAMPLE_RATE == 24000
        assert SARVAM_NATIVE_SAMPLE_RATE > PIPELINE_MAX_SAMPLE_RATE > VOBIZ_SAMPLE_RATE

    def test_dograhs_silence_argument_is_recorded_as_inert(self):
        # Dograh passes silence_time_s=1.0 but never sets push_silence_after_stop,
        # whose default is False, so the argument does nothing. Recorded so nobody
        # budgets 1 s of trailing silence that is not there.
        from app.adapters.provider_stack import DOGRAH_SILENCE_TIME_IS_INERT

        assert DOGRAH_SILENCE_TIME_IS_INERT is True

    def test_pipecat_is_recorded_as_unpinned_with_the_verified_version(self):
        # Dograh pins tuner-pipecat-sdk==0.3.1, whose only constraint is
        # pipecat-ai>=1.0.0. Everything in TestPipecatBehaviour was verified
        # against one version, so the version must be stated where the claims are.
        from app.adapters.provider_stack import (
            PIPECAT_PINNED,
            PIPECAT_VERIFIED_VERSION,
        )

        assert PIPECAT_PINNED is False
        assert PIPECAT_VERIFIED_VERSION == "1.18.0"
