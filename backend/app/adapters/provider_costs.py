"""What one screening call costs on the Deepgram → Groq → Sarvam stack.

Prices are list rates read on 2026-12-10, in the currency each vendor publishes,
with the rupee conversion stated rather than hidden. Every assumption is a named
field on :class:`CallProfile` so a reader can disagree with one number without
rewriting the arithmetic.

The point of this module is not a single headline figure — it is that the figure
is *derived*, and that the sensitivities are visible. Two of those sensitivities
turn out to matter more than the model choice:

* **Speech dominates.** Transcription bills per second of audio and synthesis per
  character, so a longer call costs more in speech than in reasoning. A cheaper
  LLM is close to irrelevant next to a shorter script.
* **The telephone leg is 8 kHz.** Paying for a wideband TTS voice buys audio that
  is resampled to narrowband before the candidate hears it, so there is no quality
  reason to choose the expensive voice tier on this transport.
"""

from __future__ import annotations

from dataclasses import dataclass

# --------------------------------------------------------------------------- #
# Published list rates, 2026-12-10
# --------------------------------------------------------------------------- #
#: Deepgram Nova-3 monolingual, *streaming*, pay-as-you-go, USD per minute.
#: Deepgram currently lists this as a promotional rate against a regular
#: $0.0077 that the page strikes through without giving an end date. Budgeting on
#: the promo is how a budget gets broken, so both are carried.
DEEPGRAM_NOVA3_STREAM_PROMO_USD_PER_MIN = 0.0048
DEEPGRAM_NOVA3_STREAM_REGULAR_USD_PER_MIN = 0.0077
#: Deepgram Flux English streaming, USD per minute.
DEEPGRAM_FLUX_EN_USD_PER_MIN = 0.0065
#: Pre-recorded is cheaper than streaming and is what a batch backfill would use.
DEEPGRAM_NOVA3_PRERECORDED_USD_PER_MIN = 0.0043

#: Sarvam Bulbul, INR per 1,000 characters, pay-as-you-go, excluding GST.
SARVAM_BULBUL_V4_FLASH_INR_PER_1K_CHARS = 2.00
SARVAM_BULBUL_V3_INR_PER_1K_CHARS = 3.00

#: USD → INR. A planning rate, not a quote; treasury settles at the day's rate.
USD_TO_INR = 88.0

#: GST. Sarvam's published prices exclude it. A domestic Indian business can
#: generally claim input credit, so the pre-tax figure is the real cost; a
#: business without Indian registration cannot, and pays 18% more.
GST_PERCENT = 18


@dataclass(frozen=True)
class CallProfile:
    """One screening call, described in the units each vendor bills in.

    Defaults describe a five-minute English screening: a ~20-second greeting,
    eight probing questions averaging ~15 s of answer each, and a closing. They
    are a planning shape, not a measurement. Replace them with real numbers from
    ``call_sessions`` once calls exist — that is the whole point of the field.
    """

    duration_s: float = 300.0
    #: Fraction of the call that is the agent speaking, post-interruption. A
    #: screening agent talks less than it listens; 0.40 of five minutes is 120 s.
    agent_speaking_fraction: float = 0.40
    #: Characters per second of agent speech. Sarvam bills characters, so this
    #: converts "two minutes of talking" into a billable quantity. ~14 char/s is a
    #: normal conversational English rate; it is the least certain number here and
    #: is therefore its own field.
    chars_per_second: float = 14.0

    #: LLM tokens. A screening prompt with the rubric runs a few thousand tokens
    #: of input carried on every turn, which is what dominates the input bill.
    llm_input_tokens: int = 60_000
    llm_output_tokens: int = 1_200

    #: Groq gpt-oss-120b, USD per million tokens.
    #:
    #: Groq raised these on 2026-12-01, from $0.15/$0.60 to $0.33/$0.71 — the
    #: first increase on its pricing page since tracking began. A three-day-old
    #: figure is already wrong, so the rate lives here as a dated constant and the
    #: report cites the date. Re-check before any budget is approved.
    groq_input_usd_per_mtok: float = 0.33
    groq_output_usd_per_mtok: float = 0.71

    sarvam_model: str = "bulbul:v4-flash"
    stt_streaming: bool = True
    #: Whether to budget on Deepgram's regular rate instead of its promo rate.
    stt_at_regular_rate: bool = True

    @property
    def agent_speaking_seconds(self) -> float:
        return self.duration_s * self.agent_speaking_fraction

    @property
    def tts_characters(self) -> float:
        return self.agent_speaking_seconds * self.chars_per_second

    @property
    def tts_inr_per_1k(self) -> float:
        if self.sarvam_model == "bulbul:v4-flash":
            return SARVAM_BULBUL_V4_FLASH_INR_PER_1K_CHARS
        return SARVAM_BULBUL_V3_INR_PER_1K_CHARS

    def breakdown_inr(self) -> dict[str, float]:
        """Cost per component in rupees, excluding GST and excluding telephony."""
        if self.stt_streaming:
            usd_per_min = (
                DEEPGRAM_NOVA3_STREAM_REGULAR_USD_PER_MIN
                if self.stt_at_regular_rate
                else DEEPGRAM_NOVA3_STREAM_PROMO_USD_PER_MIN
            )
        else:
            usd_per_min = DEEPGRAM_NOVA3_PRERECORDED_USD_PER_MIN

        stt = (self.duration_s / 60.0) * usd_per_min * USD_TO_INR
        llm = (
            (self.llm_input_tokens / 1_000_000) * self.groq_input_usd_per_mtok
            + (self.llm_output_tokens / 1_000_000) * self.groq_output_usd_per_mtok
        ) * USD_TO_INR
        tts = (self.tts_characters / 1_000) * self.tts_inr_per_1k

        return {
            "speech_to_text": round(stt, 2),
            "language_model": round(llm, 2),
            "text_to_speech": round(tts, 2),
        }

    def total_inr(self, *, with_gst: bool = False) -> float:
        total = sum(self.breakdown_inr().values())
        if with_gst:
            total *= 1 + GST_PERCENT / 100
        return round(total, 2)

    def per_minute_inr(self, *, with_gst: bool = False) -> float:
        return round(self.total_inr(with_gst=with_gst) / (self.duration_s / 60.0), 2)


#: Vobiz, the telephony leg. Kept separate on purpose: it is neither a voice-model
#: cost nor billed by the same vendor, and the task requires the two stay
#: separate. Carried here only so a reader comparing figures sees the whole call
#: and does not mistake the model cost for the call cost.
VOBIZ_INR_PER_MIN = 0.42
#: Indian 140/1600-series numbers carry a monthly rental (reported ~₹1,000/mo);
#: it is a fixed cost, so it does not appear per call and must be budgeted apart.
VOBIZ_SERIES_RENTAL_INR_PER_MONTH = 1000.0


def compare_sarvam_tiers(profile: CallProfile | None = None) -> dict[str, dict[str, float]]:
    """The same call on the two Sarvam tiers, holding everything else fixed.

    This exists to answer one question honestly: is the cheaper tier actually
    cheaper *for this call shape*. It is, and by enough to matter at volume —
    but only because V4 Flash is also the better fit on an 8 kHz line, so the
    saving costs nothing in quality here.
    """
    base = profile or CallProfile()
    out: dict[str, dict[str, float]] = {}
    for model in ("bulbul:v4-flash", "bulbul:v3"):
        variant = CallProfile(**{**base.__dict__, "sarvam_model": model})
        out[model] = {
            "text_to_speech": variant.breakdown_inr()["text_to_speech"],
            "total": variant.total_inr(),
        }
    return out


def volume_projection(calls_per_month: int, profile: CallProfile | None = None) -> dict[str, float]:
    """Monthly model cost at a given call volume, telephony excluded."""
    base = profile or CallProfile()
    per_call = base.total_inr()
    return {
        "calls_per_month": float(calls_per_month),
        "per_call": per_call,
        "monthly_model_cost": round(per_call * calls_per_month, 2),
        "monthly_telephony": round(
            VOBIZ_INR_PER_MIN * (base.duration_s / 60.0) * calls_per_month, 2
        ),
    }


__all__ = [
    "CallProfile",
    "DEEPGRAM_FLUX_EN_USD_PER_MIN",
    "DEEPGRAM_NOVA3_PRERECORDED_USD_PER_MIN",
    "DEEPGRAM_NOVA3_STREAM_PROMO_USD_PER_MIN",
    "DEEPGRAM_NOVA3_STREAM_REGULAR_USD_PER_MIN",
    "GST_PERCENT",
    "SARVAM_BULBUL_V3_INR_PER_1K_CHARS",
    "SARVAM_BULBUL_V4_FLASH_INR_PER_1K_CHARS",
    "USD_TO_INR",
    "VOBIZ_INR_PER_MIN",
    "VOBIZ_SERIES_RENTAL_INR_PER_MONTH",
    "compare_sarvam_tiers",
    "volume_projection",
]
