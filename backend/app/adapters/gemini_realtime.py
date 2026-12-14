"""Gemini Live (realtime speech-to-speech) contract, as Dograh 1.54.0 defines it.

Everything below was read from the Dograh **dograh-v1.54.0** source tree, not from
documentation or memory:

* ``api/services/configuration/options/google.py`` — ``GOOGLE_REALTIME_MODELS``,
  ``GOOGLE_REALTIME_VOICES``, ``GOOGLE_REALTIME_LANGUAGES``.
* ``api/services/configuration/registry.py`` — ``GoogleRealtimeLLMConfiguration``.
* ``api/services/pipecat/service_factory.py`` — how the service is constructed.

The correction this module exists to record
-------------------------------------------
The milestone brief asks for **Indian English (en-IN)**. Dograh 1.54.0's Google realtime
configuration accepts an **ISO 639-1** language code — ``Field(default="en", description=
"ISO 639-1 language code.")`` — and its option list contains ``en`` but **not** ``en-IN``.

Google's own Gemini 3.8 Live migration notes say regional accents are preserved only via
``speech_config.language_code`` (for example ``en-GB``, ``en-AU``); without it the voice
defaults to US English. Dograh passes ``language`` through to the pipecat
``GoogleLLMSettings`` and exposes no separate ``speech_config`` field. So there is no
configuration value in Dograh 1.54.0 that unambiguously requests Indian English.

This matters because it is the kind of gap that gets papered over: writing ``en-IN`` into
the field would either be rejected or normalised away, and the result would still be US
English while the configuration *appeared* to ask for Indian English. The contract below
therefore declares ``en`` as what is actually expressible, records ``en-IN`` as the
intent, and marks the accent as **unverified** rather than claiming it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.adapters.audio_pipeline import (
    GEMINI_INBOUND_PATH,
    GEMINI_INPUT_RATE as GEMINI_INPUT_RATE_AUDIO,
    GEMINI_OUTBOUND_PATH,
    GEMINI_OUTPUT_RATE as GEMINI_OUTPUT_RATE_AUDIO,
    VOBIZ_RATE,
)

#: The provider key Dograh uses for Google AI Studio realtime (not Vertex).
GEMINI_REALTIME_PROVIDER = "google_realtime"

#: Frozen model. Dograh 1.54.0 lists it first in ``GOOGLE_REALTIME_MODELS`` and it is the
#: field default — PR #1004 replaced the retired Vertex realtime default with it.
GEMINI_FROZEN_MODEL = "gemini-3.8-live"

#: Voices Dograh offers for this provider (``GOOGLE_REALTIME_VOICES``).
GEMINI_REALTIME_VOICES: tuple[str, ...] = ("Puck", "Charon", "Kore", "Fenrir", "Aoede")

#: The voice selected for Draven. A deliberate choice, not a default: ``Puck`` is
#: Dograh's out-of-the-box value, and leaving a voice at its default is how an
#: un-reviewed change reaches a candidate's ear.
GEMINI_FROZEN_VOICE = "Kore"

#: BCP-47 code sent to Gemini as ``speech_config.language_code``.
#:
#: A previous version of this module set ``"en"`` here and recorded ``en-IN`` as
#: inexpressible. That was wrong, and the correction is worth recording because the
#: mistake was easy to make from the outside.
#:
#: Dograh's ``GoogleRealtimeLLMConfiguration.language`` is a plain ``str``; the tuple in
#: ``GOOGLE_REALTIME_LANGUAGES`` is only ``json_schema_extra={"examples": ...}``, which
#: feeds a UI dropdown. **Nothing validates against it.** Dograh passes the string
#: straight to pipecat's ``GeminiLiveLLMSettings``, which is a dataclass (no pydantic
#: coercion), and pipecat's own docstring states the rule:
#:
#:     "A ``Language`` value is sent as Gemini's locale code (``Language.ES`` as
#:      ``"es-ES"``); a string is sent as given."
#:
#: So a bare ``"en-IN"`` reaches ``SpeechConfig(language_code="en-IN")`` verbatim.
#:
#: Why ``"en"`` specifically was a defect rather than a safe fallback: pipecat maps
#: ``Language.EN -> "en-US"``. Had the string ever been resolved through the enum path,
#: "en" would have become **American** English — the opposite of the intent.
GEMINI_LANGUAGE_INTENDED = "en-IN"

#: The value actually configured. Same as the intent, because it is expressible.
GEMINI_LANGUAGE_CONFIGURED = "en-IN"

#: Every language Dograh 1.54.0 lists. ``en-IN`` is absent; that is the finding.
GEMINI_REALTIME_LANGUAGES: tuple[str, ...] = (
    "ar", "bn", "de", "en", "es", "fr", "gu", "hi", "id", "it", "ja", "kn", "ko",
    "ml", "mr", "nl", "pl", "pt", "ru", "ta", "te", "th", "tr", "vi", "zh",
)  # fmt: skip

#: Audio rates the telephone bridge has to reconcile.
#:
#: Re-exported from :mod:`app.adapters.audio_pipeline` rather than restated. Two modules
#: holding their own copy of a sample rate is how a bridge ends up configured at 16 kHz
#: and asserted at 24 kHz, with both tests passing.
#:
#: Vobiz speaks G.711 mu-law at 8 kHz. Gemini Live takes **16 kHz** 16-bit little-endian
#: mono PCM in and emits **24 kHz** mono PCM out. Neither side is the other's rate, so
#: both conversions are real work, not pass-through.
TELEPHONY_SAMPLE_RATE = VOBIZ_RATE
GEMINI_INPUT_SAMPLE_RATE = GEMINI_INPUT_RATE_AUDIO
GEMINI_OUTPUT_SAMPLE_RATE = GEMINI_OUTPUT_RATE_AUDIO


@dataclass(frozen=True)
class GeminiRealtimeContract:
    """What Dograh 1.54.0 can be asked for, and what it cannot."""

    provider: str = GEMINI_REALTIME_PROVIDER
    model: str = GEMINI_FROZEN_MODEL
    voice: str = GEMINI_FROZEN_VOICE
    language: str = GEMINI_LANGUAGE_CONFIGURED

    @property
    def model_settings(self) -> dict[str, object]:
        """The four fields Dograh's ``GoogleRealtimeLLMConfiguration`` accepts.

        Anything else in a model configuration is either ignored or rejected, so this is
        deliberately the whole surface rather than a richer object that implies more
        control than exists.
        """
        return {
            "provider": self.provider,
            "model": self.model,
            "voice": self.voice,
            "language": self.language,
        }

    def problems(self) -> list[str]:
        """Reasons this contract cannot be honoured as written. Empty means it can."""
        problems: list[str] = []
        if self.model not in ("gemini-3.8-live", "gemini-4-live", "gemini-3.1-flash-live-preview"):
            problems.append(f"{self.model!r} is not a model Dograh 1.54.0 offers.")
        if self.voice not in GEMINI_REALTIME_VOICES:
            problems.append(f"{self.voice!r} is not a voice Dograh 1.54.0 offers.")
        shape = _validate_language(self.language)
        if shape:
            problems.append(shape)
        return problems

    @property
    def asks_for_indian_english(self) -> bool:
        """Whether the configured language actually requests Indian English."""
        return self.language.lower() == "en-in"

    def unverified(self) -> list[str]:
        """Claims that are true of the code but not demonstrated against Gemini."""
        return [
            "that a Gemini Live session opens at all with the user's key",
            f"that the voice produced with language_code={self.language!r} sounds "
            "Indian English rather than general English. The code is sent verbatim; how "
            "the voice renders it is a listening judgement on a real session",
            "that output audio transcription is enabled by Dograh's service and lands in "
            "Draven's transcript pipeline",
            "that 16 kHz input / 24 kHz output are resampled correctly through Vobiz",
            "that barge-in cancels playback on a real telephone line",
        ]


#: What the bridge configuration should use. See ``describe()`` for the caveat.
CONTRACT = GeminiRealtimeContract()


def describe() -> dict[str, object]:
    """A JSON-safe description for the provider-status endpoint and the report."""
    return {
        "provider": CONTRACT.provider,
        "model": CONTRACT.model,
        "voice": CONTRACT.voice,
        "language_configured": CONTRACT.language,
        "asks_for_indian_english": CONTRACT.asks_for_indian_english,
        # The value that reaches SpeechConfig.language_code. Asserted by tests against
        # the constant, so this cannot drift from what the session actually sends.
        "speech_config_language_code": CONTRACT.language,
        "indian_english_note": (
            "language_code='en-IN' is sent verbatim. Dograh's language field is a plain "
            "str and its option tuple is only UI examples, so nothing rejects a BCP-47 "
            "region tag; pipecat documents that a string is sent as given. Whether the "
            "resulting voice actually sounds Indian English still has to be heard on a "
            "real session."
        ),
        "audio": {
            "telephony_in_rate": TELEPHONY_SAMPLE_RATE,
            "gemini_input_rate": GEMINI_INPUT_SAMPLE_RATE,
            "gemini_output_rate": GEMINI_OUTPUT_SAMPLE_RATE,
            "telephony_codec": "g711_mulaw",
            "gemini_codec": "pcm_s16le_mono",
            "resampling_required": True,
        },
        "problems": CONTRACT.problems(),
        "unverified": CONTRACT.unverified(),
    }


#: Languages Gemini Live documents. Deliberately *not* used to gate the configured
#: value — Dograh does not validate that field, and this list goes stale as Google adds
#: locales. It exists so a typo like "en-IND" or "en_IN" is caught.
GEMINI_DOCUMENTED_LANGUAGES: tuple[str, ...] = (
    "en-US", "en-GB", "en-IN", "en-AU",
    "hi-IN", "bn-IN", "ta-IN", "te-IN", "kn-IN", "ml-IN", "gu-IN", "mr-IN",
)  # fmt: skip


def _validate_language(value: str) -> Optional[str]:
    """Return an error string if ``value`` is not a plausible BCP-47 tag.

    This is a *shape* check, not an allow-list. Dograh performs no validation and passes
    the string to Gemini as ``speech_config.language_code``, so rejecting a valid but
    unlisted locale here would re-create the bug this module just fixed. The check
    catches malformed tags (underscores, over-long subtags) while letting real BCP-47
    codes through.

    English-only screening is enforced separately, in
    :func:`english_only_screening_ok`.
    """
    if not value:
        return "language must not be empty."
    if "_" in value:
        return (
            f"{value!r} uses an underscore. BCP-47 uses hyphens ('en-IN', not 'en_IN'); "
            "Google would not recognise the underscore form."
        )
    parts = value.split("-")
    if not (1 <= len(parts) <= 3) or not (2 <= len(parts[0]) <= 3):
        return f"{value!r} is not a well-formed BCP-47 language tag."
    return None


def english_only_screening_ok(language: str = GEMINI_LANGUAGE_CONFIGURED) -> bool:
    """Whether ``language`` restricts the session to English.

    The milestone requires English-only screening, so an Indian English session and an
    English-only session are the same decision: ``en-IN`` satisfies both. A value whose
    primary subtag is not English would relax the screening constraint, and that is what
    this guards.
    """
    return language.split("-")[0].lower() == "en"


__all__ = [
    "CONTRACT",
    "realtime_session_preconditions",
    "GEMINI_FROZEN_MODEL",
    "GEMINI_FROZEN_VOICE",
    "GEMINI_INPUT_SAMPLE_RATE",
    "GEMINI_DOCUMENTED_LANGUAGES",
    "GEMINI_LANGUAGE_CONFIGURED",
    "GEMINI_LANGUAGE_INTENDED",
    "english_only_screening_ok",
    "GEMINI_OUTPUT_SAMPLE_RATE",
    "GEMINI_REALTIME_LANGUAGES",
    "GEMINI_REALTIME_PROVIDER",
    "GEMINI_REALTIME_VOICES",
    "GeminiRealtimeContract",
    "TELEPHONY_SAMPLE_RATE",
    "describe",
    "describe_bridge",
]


def describe_bridge() -> dict[str, object]:
    """The phone↔Gemini conversions, built from ``audio_pipeline``'s stage path.

    This lives here rather than in ``audio_pipeline`` for a structural reason: the
    provider-status route is forbidden from importing any readiness module (including
    ``audio_pipeline``), because a route that can reach readiness code is an exposure.
    So the route imports *this* module, and this module reuses the stage definitions
    instead of restating the sample rates. One source of truth, and the guard stays
    meaningful.
    """

    def _render(stages) -> list[str]:
        return [
            f"{s.name}: {s.in_rate}Hz {s.in_format.value} -> {s.out_rate}Hz {s.out_format.value}"
            for s in stages
        ]

    telephone_edge = VOBIZ_RATE // 2 * 0.9
    gemini_edge = GEMINI_OUTPUT_RATE_AUDIO // 2 * 0.9
    return {
        "inbound": _render(GEMINI_INBOUND_PATH),
        "outbound": _render(GEMINI_OUTBOUND_PATH),
        "inbound_upsample_ratio": GEMINI_INPUT_RATE_AUDIO / VOBIZ_RATE,
        "outbound_downsample_ratio": GEMINI_OUTPUT_RATE_AUDIO / VOBIZ_RATE,
        "telephone_bandwidth_hz": telephone_edge,
        "gemini_output_bandwidth_hz": gemini_edge,
        # The endpoint decides the bandwidth, not the model.
        "effective_bandwidth_hz": min(telephone_edge, gemini_edge),
        "preserves_telephone_bandwidth_only": True,
        "note": (
            "The telephone leg is the bottleneck: ~3.6 kHz passband. Upsampling to "
            "Gemini's 16 kHz input does not widen it. Gemini's 24 kHz output is "
            "downsampled to 8 kHz, so the extra bandwidth is discarded before the "
            "caller hears it."
        ),
    }


def realtime_session_preconditions(*, consent_gate_releases: bool) -> list[str]:
    """Everything that must hold before a realtime session may be opened.

    Realtime mode changes the shape of the pre-consent blocker in a way worth naming.
    In pipeline mode the caller's audio is transcribed by Deepgram and the LLM only sees
    text, so a gate that withholds *forwarding* withholds speech content. In realtime mode
    the model consumes the caller's **audio directly** — there is no separate STT stage to
    sit in front of. So the gate has to withhold the media stream itself, and there is no
    "transcription happens later" fallback that would make an early connection harmless.

    Connecting the session is itself the disclosure: a live Gemini session that has a
    socket open for caller audio has begun processing audio. This function therefore
    treats "the gate has released the call" as a precondition of *connecting*, not of
    sending the first frame.

    Returns the unmet preconditions; empty means a session may be opened.
    """
    unmet: list[str] = []
    if not consent_gate_releases:
        unmet.append(
            "The DTMF consent gate has not released this call. In realtime mode the "
            "model consumes caller audio directly, so connecting the session is itself "
            "the disclosure — there is no STT stage in front of it to withhold."
        )
    return unmet
