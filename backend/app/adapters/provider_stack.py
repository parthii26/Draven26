"""The verified STT → LLM → TTS stack, as Dograh v1.53.0 actually supports it.

Deepgram for speech-to-text, Groq for the model, Sarvam for speech. Every constant
below was read from the Dograh v1.53.0 source tree, not from memory or from a blog:

* model lists — ``api/services/configuration/options/{deepgram,sarvam}.py`` and
  ``GROQ_MODELS`` in ``api/services/configuration/registry.py``
* configuration classes — ``DeepgramSTTConfiguration``, ``GroqLLMService``,
  ``SarvamTTSConfiguration`` in the same registry module
* the services actually constructed — ``api/services/pipecat/service_factory.py``

**What this module is.** A single place that answers "is this triple valid, what
will it cost per call, and what will break", so the answer is computed rather than
recalled. It validates configuration offline. It never contacts a provider —
constructing it cannot open a socket, and there is a test that proves it.

**What this module is not.** It is not a model registry of its own. Dograh's
registry is the authority; this file encodes the subset Draven uses, and the
companion test suite re-reads the constants and fails if they drift. If a future
Dograh release renames a model, the test fails rather than the call failing at
pipeline start — which is exactly how ``sarvam-30b`` broke calls when it was
withdrawn (see the comment above ``SARVAM_LLM_MODELS`` in Dograh's own source).

**One layer down.** Some behaviour lives in pipecat, not Dograh, and is therefore
invisible to a read of the Dograh tree alone: whether Sarvam streams, whether text
is sentence-aggregated before synthesis, what sample rate arrives at the telephone
leg. Those facts are marked with the pipecat version they were verified against
(``PIPECAT_VERIFIED_VERSION``). An earlier draft of this module asserted Sarvam was
a buffered service on the strength of the Dograh tree alone; it is a WebSocket
streaming service, and the buffering is pipecat's sentence aggregation. Verifying
a claim about a transitive dependency requires reading that dependency.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

# --------------------------------------------------------------------------- #
# Verified model identifiers
# --------------------------------------------------------------------------- #
#: Deepgram STT models Dograh offers (``DEEPGRAM_STT_MODELS``).
DEEPGRAM_NOVA_MODELS: tuple[str, ...] = ("nova-3-general", "nova-3-medical")
DEEPGRAM_FLUX_MODELS: tuple[str, ...] = ("flux-general-en", "flux-general-multi")
DEEPGRAM_STT_MODELS: tuple[str, ...] = (*DEEPGRAM_NOVA_MODELS, *DEEPGRAM_FLUX_MODELS)

#: English-capable options. ``en-IN`` is in Dograh's ``DEEPGRAM_LANGUAGES`` and is
#: the right choice for an Indian candidate pool: it tells Nova-3 to expect Indian
#: English, which matters for names, numbers and the " lakh/crore" register.
DEEPGRAM_ENGLISH_LANGUAGES: tuple[str, ...] = ("en", "en-IN", "en-US", "en-GB", "en-AU", "en-NZ")

#: Groq is the only model in ``GROQ_MODELS``, and it is the class default.
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"
GROQ_MODELS: tuple[str, ...] = (GROQ_DEFAULT_MODEL,)
#: ``allow_custom_input`` is set on the Groq model field, so other Groq-hosted
#: identifiers are accepted. They are *unverified*: Dograh will pass whatever
#: string it is given straight to the SDK, so a wrong one fails at call time.
GROQ_ALLOWS_CUSTOM_MODEL = True

#: Sarvam TTS models and their voice lists (``SARVAM_TTS_MODELS``).
SARVAM_TTS_MODELS: tuple[str, ...] = ("bulbul:v3", "bulbul:v4-flash")
#: Dograh's own default is ``bulbul:v3``. Draven's is v4-flash — see
#: ``ProviderStack.tts_model`` for why. Named separately so the difference from
#: Dograh is a visible decision rather than a copied default.
DOGRAH_TTS_DEFAULT_MODEL = "bulbul:v3"
DRAVEN_TTS_MODEL = "bulbul:v4-flash"
SARVAM_TTS_DEFAULT_MODEL = DRAVEN_TTS_MODEL

#: English voices. ``bulbul:v4-flash`` carries the explicitly English-labelled
#: voices; ``bulbul:v3`` voices have no language in the name and are multilingual.
#: Every entry here is copied verbatim from ``SARVAM_V4_VOICES`` / ``SARVAM_V3_VOICES``.
SARVAM_V4_ENGLISH_VOICES: tuple[str, ...] = (
    "aditi_en_stories",
    "amelia_en_conversational",
    "aparna_en_companion",
    "aparna_en_edtech",
    "ashwin_en_sports",
    "ashwin_en_sports_energetic",
    "chandrika_en_stories",
    "dev_en_conversational",
    "dev_en_recovery",
    "deven_en_conversation",
    "girish_en_devotional",
    "girish_en_documentary",
    "ishita_en_customer",
    "ishita_en_medical",
    "ishita_en_numbers",
    "ishita_en_social",
    "ishita_en_stories",
    "kalpit_en_edtech",
    "nachiket_en_ads",
    "neha_en_customer",
    "neha_en_latenight",
    "nupur_en_kids",
    "ojas_en_social",
    "payal_en_edtech",
    "ritu_en_edtech",
    "ritu_en_latenight",
    "ritu_en_medical",
    "ritu_en_reels",
    "rohan_en_recovery",
    "roopa_en_conversational",
    "rustom_en_suspense",
    "sanchita_en_companion",
    "sanchita_en_insurance",
    "sanchita_en_market",
    "sanchita_en_recovery",
    "sanchita_en_social",
    "sarang_en_narration",
    "shabana_en_edtech",
    "shalini_en_companion",
    "shalini_en_customer",
    "shubh_en_ads",
    "shubh_en_audiobook",
    "shubh_en_narration",
    "shubh_en_narration_gentle",
    "shubh_en_numbers",
    "shubh_en_recovery",
    "shubh_en_sports",
    "simran_en_ads",
    "simran_en_automobile",
    "simran_en_conversation",
    "simran_en_customer",
    "simran_en_edtech",
    "simran_en_edtech_bot",
    "simran_en_narration",
    "simran_en_recovery",
    "simran_en_sales",
    "simran_en_therapist",
    "sophia_en_conversational",
    "sunny_en_social",
    "varun_en_ads",
    "varun_en_suspense",
    "zarina_en_conversation",
)
#: The closest thing to a screening voice in the list: ``simran_en_conversation``
#: is a conversational English voice, which is what a screening call wants.
SARVAM_RECOMMENDED_VOICE = "simran_en_conversation"

# --------------------------------------------------------------------------- #
# How Sarvam TTS actually behaves (pipecat-ai 1.18.0, verified from source)
# --------------------------------------------------------------------------- #
#: Sarvam TTS is a **streaming WebSocket service**, not a buffered REST one:
#: ``SarvamTTSService(InterruptibleTTSService)`` → ``WebsocketTTSService``, with a
#: default endpoint of ``wss://api.sarvam.ai/text-to-speech/ws``.
#:
#: An earlier draft of this module claimed the opposite — that it synthesises
#: sentence by sentence. That was wrong, and it mattered: it would have made a
#: latency budget pessimistic for the wrong reason.
#:
#: The real constraint is different, and is set by the *base class*, not Sarvam:
#: pipecat aggregates text to sentence boundaries before synthesising unless told
#: otherwise. ``text_aggregation_mode`` defaults to ``SENTENCE`` when None, and
#: Dograh does not pass it. So the first word cannot be spoken until the first
#: sentence boundary is reached — roughly 200–300 ms of added latency per sentence
#: by pipecat's own documentation.
#:
#: Setting ``TextAggregationMode.TOKEN`` would stream tokens straight through, but
#: Dograh's factory does not expose it, so it is not something this stack can
#: change without a Dograh patch. Recorded as a known cost, not a defect.
SARVAM_TTS_IS_STREAMING = True
#: pipecat's default when ``text_aggregation_mode`` is left None — which is what
#: Dograh's ``SarvamTTSService`` construction does.
PIPECAT_DEFAULT_AGGREGATION = "sentence"
#: pipecat's own figure for the latency sentence aggregation adds.
SENTENCE_AGGREGATION_LATENCY_MS = (200, 300)
#: Sarvam's native output rate for both bulbul models — resampled to 16 kHz by the
#: pipeline cap, then to 8 kHz by Vobiz.
SARVAM_NATIVE_SAMPLE_RATE = 24000
#: Dograh passes ``silence_time_s=1.0`` to ``SarvamTTSService``. In pipecat that
#: only takes effect when ``push_silence_after_stop=True``, which defaults to
#: False and which Sarvam's constructor does not set. The argument is therefore
#: inert in this configuration — harmless, but not a behaviour to budget around.
DOGRAH_SILENCE_TIME_IS_INERT = True
#: pipecat itself is **not pinned** by Dograh. ``requirements.txt`` pins only
#: ``tuner-pipecat-sdk==0.3.1``, an observability SDK whose sole pipecat
#: constraint is ``pipecat-ai>=1.0.0``. Behaviour verified here against 1.18.0
#: (latest on PyPI, 2026-12-10); an unpinned floor means it can drift.
PIPECAT_PINNED = False
PIPECAT_VERIFIED_VERSION = "1.18.0"

#: ``SARVAM_LANGUAGES``. Only ``en-IN`` is relevant to an English screening.
SARVAM_ENGLISH_LANGUAGE = "en-IN"
SARVAM_LANGUAGES: tuple[str, ...] = (
    "bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN",
    "mr-IN", "od-IN", "pa-IN", "ta-IN", "te-IN",
)

#: Dograh maps each of these to a pipecat ``Language``; ``en-IN`` maps to
#: ``Language.EN``, so an English voice is correctly selected. Verified in
#: ``service_factory.py``. An unmapped code falls back to ``hi-IN``/``Language.HI``
#: — a Hindi voice reading English text — which is why this is validated.
SARVAM_TTS_LANGUAGES_MAPPED: tuple[str, ...] = SARVAM_LANGUAGES


# --------------------------------------------------------------------------- #
# Telephony audio constraints
# --------------------------------------------------------------------------- #
#: Vobiz's `<Stream>` element declares `audio/x-mulaw;rate=8000` — G.711 µ-law,
#: narrowband. Everything is resampled to this on the way out.
VOBIZ_SAMPLE_RATE = 8000
VOBIZ_AUDIO_CONTENT_TYPE = "audio/x-mulaw;rate=8000"
#: Pipecat clamps its internal pipeline to 16 kHz ("limited to 16kHz maximum to
#: support VAD"). Audio above that is resampled down before it reaches the
#: services, so a TTS model producing 24 kHz output is resampled twice on the way
#: to an 8 kHz telephone line.
PIPELINE_MAX_SAMPLE_RATE = 16000


# --------------------------------------------------------------------------- #
# Latency and failure behaviour
# --------------------------------------------------------------------------- #
#: Why ``stt_endpointing_ms`` is 300 and not Dograh's 100 default.
#:
#: At 100 ms, a candidate pausing mid-answer ("I have… five years") is split into
#: two turns, and the model answers the first half. That is worse on an 8 kHz
#: line, where more of the speech is lost to resampling. 300 ms is still well
#: inside a natural conversational gap. It is a Draven choice, not a Dograh
#: default, and it is flagged as such.
ENDPOINTING_RATIONALE = (
    "300 ms is a Draven tuning choice, not a Dograh default. Dograh defaults to "
    "100 ms, which fragments a pause into two turns on narrowband audio."
)


# --------------------------------------------------------------------------- #
# The stack
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ProviderStack:
    """A complete STT/LLM/TTS choice, validated offline."""

    stt_provider: str = "deepgram"
    stt_model: str = "nova-3-general"
    stt_language: str = "en-IN"

    llm_provider: str = "groq"
    llm_model: str = GROQ_DEFAULT_MODEL

    tts_provider: str = "sarvam"
    #: Defaults are a *coherent pair*: the voice must belong to the model. Dograh's
    #: own default is `bulbul:v3` + `shubh`; Draven's is the V4 pair, because V4
    #: Flash is both cheaper per character and no worse on an 8 kHz line. Stated
    #: as a pair so the dataclass cannot be constructed into an invalid state by
    #: taking each field's default independently.
    tts_model: str = "bulbul:v4-flash"
    tts_voice: str = SARVAM_RECOMMENDED_VOICE
    tts_language: str = SARVAM_ENGLISH_LANGUAGE

    #: Endpointing applies to Nova only; Flux decides turns itself.
    stt_endpointing_ms: int = 300
    #: Sampling temperature. Dograh's default for Groq is 0.1.
    temperature: float = 0.1

    def problems(self) -> list[str]:
        """Everything wrong with this triple, in plain language. Empty is valid.

        Deliberately checks the *interactions*, not just the members: an English
        Sarvam voice with a Hindi language tag would pass a naive per-field check
        and then have the agent read English in a Hindi accent.
        """
        issues: list[str] = []

        # ---- STT -------------------------------------------------------
        if self.stt_provider != "deepgram":
            issues.append(f"STT provider {self.stt_provider!r} is not 'deepgram'.")
        if self.stt_model not in DEEPGRAM_STT_MODELS:
            issues.append(
                f"Deepgram model {self.stt_model!r} is not one of "
                f"{list(DEEPGRAM_STT_MODELS)}."
            )
        if self.stt_language not in DEEPGRAM_ENGLISH_LANGUAGES:
            issues.append(
                f"Deepgram language {self.stt_language!r} is not an English option "
                f"{list(DEEPGRAM_ENGLISH_LANGUAGES)}."
            )
        if self.stt_model == "flux-general-en" and self.stt_language != "en":
            issues.append(
                "flux-general-en accepts only 'en'; Dograh's own model_options "
                "restrict it to ('en',)."
            )

        # ---- LLM -------------------------------------------------------
        if self.llm_provider != "groq":
            issues.append(f"LLM provider {self.llm_provider!r} is not 'groq'.")
        if self.llm_model not in GROQ_MODELS:
            if not GROQ_ALLOWS_CUSTOM_MODEL:
                issues.append(f"Groq model {self.llm_model!r} is not offered by Dograh.")
            elif not self.llm_model.strip():
                issues.append("A Groq model identifier is required.")
            # A non-listed but non-empty model is accepted by Dograh and passed
            # through. It is not flagged as an error, but `warnings()` says so.
        if not 0.0 <= self.temperature <= 2.0:
            issues.append("Temperature must be between 0 and 2.")

        # ---- TTS -------------------------------------------------------
        if self.tts_provider != "sarvam":
            issues.append(f"TTS provider {self.tts_provider!r} is not 'sarvam'.")
        if self.tts_model not in SARVAM_TTS_MODELS:
            issues.append(
                f"Sarvam model {self.tts_model!r} is not one of "
                f"{list(SARVAM_TTS_MODELS)}."
            )
        if self.tts_language not in SARVAM_TTS_LANGUAGES_MAPPED:
            issues.append(
                f"Sarvam language {self.tts_language!r} has no pipecat mapping and "
                f"would silently fall back to Hindi: {list(SARVAM_TTS_LANGUAGES_MAPPED)}."
            )
        # The interaction check: a V3 voice on a V4 model, or vice versa.
        if self.tts_model == "bulbul:v4-flash":
            if not self._voice_is_v4(self.tts_voice):
                issues.append(
                    f"Voice {self.tts_voice!r} is not a bulbul:v4-flash voice. V3 "
                    "voice names do not work on V4 and vice versa."
                )
        elif self.tts_model == "bulbul:v3":
            if self.tts_voice.startswith(("shubh_en", "simran_en", "ishita_en")):
                issues.append(
                    f"Voice {self.tts_voice!r} is a v4-flash English voice and is "
                    "not in SARVAM_V3_VOICES; bulbul:v3 expects a v3 voice name."
                )
        return issues

    @staticmethod
    def _voice_is_v4(voice: str) -> bool:
        """Whether a voice id is one Dograh lists under ``SARVAM_V4_VOICES``.

        Uses the naming convention rather than a second copy of the list: V4 ids
        all carry a language-and-style segment (``_en_``, ``_hi_``, ``_ta_`` …),
        where V3 ids are bare names like ``shubh``.
        """
        return any(
            f"_{code}_" in voice
            for code in ("en", "hi", "ta", "te", "kn", "ml", "mr", "bn", "gu", "pa", "od")
        )

    def warnings(self) -> list[str]:
        """Valid but noteworthy. Never blocks; always shown."""
        notes: list[str] = []
        if self.llm_model not in GROQ_MODELS:
            notes.append(
                f"Groq model {self.llm_model!r} is not in Dograh's GROQ_MODELS "
                f"{list(GROQ_MODELS)}. Dograh passes it through (allow_custom_input), "
                "so a wrong identifier fails at pipeline start, not here."
            )
        if self.stt_model.startswith("flux-"):
            notes.append(
                "Flux models decide turn-end themselves; stt_endpointing_ms has no "
                "effect and Dograh strips it from the settings."
            )
        return notes

    #: Fields each provider treats as a *credential* (stored in
    #: ``provider_connections.credentials``) versus a *connection setting* (stored
    #: in ``connection_settings``). Dograh's ``CREDENTIAL_FIELDS`` and
    #: ``CONNECTION_FIELDS`` are hard-coded sets, and a provider connection is
    #: rejected if a key belongs to neither.
    CREDENTIAL_KEYS: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "deepgram": ("api_key",),
            "groq": ("api_key",),
            "sarvam": ("api_key",),
        }
    )
    CONNECTION_KEYS: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "deepgram": ("base_url",),
            "groq": (),
            "sarvam": (),
        }
    )
    #: Behavioural settings. These live in the *model configuration*, are
    #: overridable per workflow, and may never contain a credential: Dograh's
    #: ``ServiceSettings.reject_connection_fields`` raises if they do.
    SETTINGS_KEYS: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "stt": ("model", "language", "endpointing_ms"),
            "llm": ("model", "temperature"),
            "tts": ("model", "voice", "language", "speed"),
        }
    )

    def connection_spec(self) -> dict[str, dict]:
        """The three ``provider_connections`` to create — **credentials only**.

        One connection per provider, because a workflow's service selection pins a
        ``provider_connection_uuid`` and a connection belongs to exactly one
        provider. ``api_key`` is delimited by angle brackets to make it obvious in
        a diff that no real secret is present; the name is what an operator
        supplies, not a value this file can carry.
        """
        return {
            "deepgram": {
                "provider": "deepgram",
                "credentials": {"api_key": "<DEEPGRAM_API_KEY>"},
                "connection_settings": {"base_url": "https://api.deepgram.com"},
            },
            "groq": {
                "provider": "groq",
                "credentials": {"api_key": "<GROQ_API_KEY>"},
                "connection_settings": {},
            },
            "sarvam": {
                "provider": "sarvam",
                "credentials": {"api_key": "<SARVAM_API_KEY>"},
                "connection_settings": {},
            },
        }

    def to_dograh_configuration(self) -> dict:
        """The ``model_configurations`` payload — settings only, no secrets.

        Shape verified against ``ModelConfigurationSpec`` (version 3, mode
        ``pipeline``), which requires ``stt`` and ``tts`` in pipeline mode and
        additionally validates each service schema. ``provider`` is omitted
        deliberately: it lives on the connection, and ``ServiceSettings`` rejects
        it here.
        """
        return {
            "version": 3,
            "mode": "pipeline",
            "stt": {
                "settings": {
                    "model": self.stt_model,
                    "language": self.stt_language,
                    "endpointing_ms": self.stt_endpointing_ms,
                }
            },
            "llm": {
                "settings": {"model": self.llm_model, "temperature": self.temperature}
            },
            "tts": {
                "settings": {
                    "model": self.tts_model,
                    "voice": self.tts_voice,
                    "language": self.tts_language,
                    "speed": 1.0,
                }
            },
        }

    def to_workflow_override(self) -> dict:
        """The per-workflow block, which references connections and may change settings.

        This is what goes into a workflow's ``configurations`` under
        ``model_configuration_override``. Every key here is a reference or an
        overridable setting — never a credential, never ``base_url``.
        """
        return {
            "model_configuration_override": {
                "mode": "pipeline",
                "stt": {
                    "provider_connection_uuid": "<DEEPGRAM_CONNECTION_UUID>",
                    "settings": {
                        "model": self.stt_model,
                        "language": self.stt_language,
                        "endpointing_ms": self.stt_endpointing_ms,
                    },
                },
                "llm": {
                    "provider_connection_uuid": "<GROQ_CONNECTION_UUID>",
                    "settings": {
                        "model": self.llm_model,
                        "temperature": self.temperature,
                    },
                },
                "tts": {
                    "provider_connection_uuid": "<SARVAM_CONNECTION_UUID>",
                    "settings": {
                        "model": self.tts_model,
                        "voice": self.tts_voice,
                        "language": self.tts_language,
                        "speed": 1.0,
                    },
                },
            }
        }

    def cross_layer_problems(self) -> list[str]:
        """Check that no setting the schema forbids appears where it is rejected.

        Dograh rejects ``base_url`` inside ``settings`` and rejects ``api_key`` in
        a credential-less layer. A config emitter that put either in the wrong
        place would fail only at activation, so it is checked here instead.
        """
        issues: list[str] = []
        forbidden_in_settings = {"api_key", "credentials", "base_url", "provider"}
        cfg = self.to_dograh_configuration()
        for role in ("stt", "llm", "tts"):
            stray = forbidden_in_settings & set(cfg[role]["settings"])
            if stray:
                issues.append(f"{role}.settings contains {sorted(stray)}")
        override = self.to_workflow_override()["model_configuration_override"]
        for role in ("stt", "llm", "tts"):
            stray = forbidden_in_settings & set(override[role]["settings"])
            if stray:
                issues.append(f"override.{role}.settings contains {sorted(stray)}")
        for role, keys in self.SETTINGS_KEYS.items():
            extra = set(cfg[role]["settings"]) - set(keys)
            if extra:
                issues.append(f"{role}.settings has unverified keys {sorted(extra)}")
            missing = set(keys) - set(cfg[role]["settings"])
            if missing:
                issues.append(f"{role}.settings is missing {sorted(missing)}")
        for provider, spec in self.connection_spec().items():
            if set(spec["credentials"]) - set(self.CREDENTIAL_KEYS[provider]):
                issues.append(f"{provider} connection has a non-credential key")
            if set(spec["connection_settings"]) - set(self.CONNECTION_KEYS[provider]):
                issues.append(f"{provider} connection has a non-connection key")
        return issues


#: The stack Draven should use. Validated by ``problems()`` being empty.
DRAVEN_STACK = ProviderStack(
    # en-IN: the candidate pool is Indian and names/numbers dominate the error
    # cases. Multi would auto-detect, which is slower and can flip mid-call.
    stt_model="nova-3-general",
    stt_language="en-IN",
    stt_endpointing_ms=300,
    llm_model=GROQ_DEFAULT_MODEL,
    tts_model="bulbul:v4-flash",
    tts_voice=SARVAM_RECOMMENDED_VOICE,
    tts_language="en-IN",
    temperature=0.1,
)


__all__ = [
    "DEEPGRAM_ENGLISH_LANGUAGES",
    "DEEPGRAM_FLUX_MODELS",
    "DEEPGRAM_NOVA_MODELS",
    "DEEPGRAM_STT_MODELS",
    "DRAVEN_STACK",
    "ENDPOINTING_RATIONALE",
    "GROQ_ALLOWS_CUSTOM_MODEL",
    "GROQ_DEFAULT_MODEL",
    "GROQ_MODELS",
    "PIPELINE_MAX_SAMPLE_RATE",
    "ProviderStack",
    "SARVAM_ENGLISH_LANGUAGE",
    "SARVAM_LANGUAGES",
    "SARVAM_RECOMMENDED_VOICE",
    "SARVAM_TTS_IS_STREAMING",
    "SARVAM_NATIVE_SAMPLE_RATE",
    "PIPECAT_DEFAULT_AGGREGATION",
    "PIPECAT_PINNED",
    "PIPECAT_VERIFIED_VERSION",
    "SENTENCE_AGGREGATION_LATENCY_MS",
    "DOGRAH_SILENCE_TIME_IS_INERT",
    "SARVAM_TTS_DEFAULT_MODEL",
    "DOGRAH_TTS_DEFAULT_MODEL",
    "DRAVEN_TTS_MODEL",
    "SARVAM_TTS_LANGUAGES_MAPPED",
    "SARVAM_TTS_MODELS",
    "SARVAM_V4_ENGLISH_VOICES",
    "VOBIZ_AUDIO_CONTENT_TYPE",
    "VOBIZ_SAMPLE_RATE",
]
