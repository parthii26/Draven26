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

#: What Dograh's field accepts. ISO 639-1 only.
GEMINI_LANGUAGE_ISO639_1 = "en"

#: What the milestone asks for, and what Dograh 1.54.0 cannot express in that field.
GEMINI_LANGUAGE_INTENDED = "en-IN"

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
    language: str = GEMINI_LANGUAGE_ISO639_1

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
        if self.language not in GEMINI_REALTIME_LANGUAGES:
            problems.append(f"{self.language!r} is not an ISO 639-1 code Dograh 1.54.0 accepts.")
        return problems

    @property
    def asks_for_indian_english(self) -> bool:
        """Whether the configured language actually requests Indian English."""
        return self.language.lower().startswith("en-in")

    def unverified(self) -> list[str]:
        """Claims that are true of the code but not demonstrated against Gemini."""
        return [
            "that a Gemini Live session opens at all with the user's key",
            "that the voice produced with language='en' reads as Indian English rather "
            "than the US-English default Google documents for a missing regional code",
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
        "language_intended": GEMINI_LANGUAGE_INTENDED,
        "asks_for_indian_english": CONTRACT.asks_for_indian_english,
        "indian_english_verifiable_in_dograh": False,
        "indian_english_note": (
            "Dograh 1.54.0's Google realtime config takes an ISO 639-1 code and its "
            "option list has 'en' but not 'en-IN'. Google preserves regional accents "
            "only via speech_config.language_code, which Dograh does not expose for "
            "this provider. So 'en' is what can be configured; whether the voice reads "
            "as Indian English is unverified and must be judged on a real call."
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


def _validate_language(value: str) -> Optional[str]:
    """Return an error string if ``value`` is not expressible in Dograh 1.54.0."""
    if value == GEMINI_LANGUAGE_INTENDED:
        return (
            "Dograh 1.54.0 cannot accept 'en-IN': its Google realtime language field is "
            "ISO 639-1 and its options are bare codes. Configure 'en' and record the "
            "accent as unverified, rather than writing a value that looks right and is "
            "not honoured."
        )
    if value not in GEMINI_REALTIME_LANGUAGES:
        return f"{value!r} is not in GOOGLE_REALTIME_LANGUAGES for Dograh 1.54.0."
    return None


__all__ = [
    "CONTRACT",
    "realtime_session_preconditions",
    "GEMINI_FROZEN_MODEL",
    "GEMINI_FROZEN_VOICE",
    "GEMINI_INPUT_SAMPLE_RATE",
    "GEMINI_LANGUAGE_INTENDED",
    "GEMINI_LANGUAGE_ISO639_1",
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
