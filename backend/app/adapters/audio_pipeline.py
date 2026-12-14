"""The 8 kHz telephone audio path, modelled in the standard library.

Draven never touches audio. Vobiz carries the media, Dograh and pipecat convert
it, and Draven receives a transcript over HTTPS. So this module is not a
resampler and must never be used to process a real call. It exists because a
screening product has to be able to answer questions that are otherwise only
answerable by listening to a phone line:

* What survives the path from Sarvam's 24 kHz output to Vobiz's 8 kHz line?
* Is a given claim about audio fidelity true, and by how much?
* Does a conversion step lose, clip, or silently corrupt frames?

The path, verified from ``pipecat-ai`` 1.18.0 source:

.. code-block:: text

    Sarvam TTS                    linear16 PCM, 24 000 Hz, mono
      │                           (services/sarvam/tts.py:916, 185, 1203)
      ▼
    pipecat pipeline cap          16 000 Hz  (audio_config.pipeline_sample_rate
      │                           = min(transport_out, 16000))
      ▼
    Vobiz <Stream>                8 000 Hz G.711 µ-law
                                  (audio/x-mulaw;rate=8000)

**What the resampler actually preserves.** pipecat's streaming resampler is a
polyphase windowed-sinc filter; its own docstring states it "keeps the lower
rate's band flat up to 90% of its Nyquist frequency". At 8 kHz that is 3.6 kHz,
not the 4 kHz Nyquist figure that a naive reading of "8 kHz line" suggests. Every
passband number in this module is computed from that 0.9 factor, not from Nyquist,
because the 0.9 is what the implementation does.

**Why a reference implementation rather than importing pipecat.** pipecat is not
a Draven dependency and installing it — with its 125-package graph, numpy and a
C extension — to test a code path Draven does not run would be a dependency
change made for a test. Instead the arithmetic is reimplemented here in pure
standard library, checked against the algorithms in pipecat's source, and the test
suite measures the *model*. That distinction is stated in the report and in the
docstrings rather than glossed: these tests prove what Draven believes about the
audio path, not that pipecat's C extension behaves identically.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from enum import Enum

# --------------------------------------------------------------------------- #
# Rates and formats, all verified from source
# --------------------------------------------------------------------------- #
#: Sarvam's native output rate for both bulbul models (``TTS_MODEL_CONFIGS``).
SARVAM_OUTPUT_RATE = 24_000
#: Pipecat clamps its internal pipeline to 16 kHz to satisfy VAD.
PIPELINE_RATE = 16_000
#: Vobiz's ``<Stream>`` declares ``audio/x-mulaw;rate=8000``.
VOBIZ_RATE = 8_000
#: Sarvam's default ``output_audio_codec``; 128 kbit/s is the declared bitrate but
#: linear16 at 24 kHz mono is 384 kbit/s, so the bitrate field is advisory.
SARVAM_OUTPUT_CODEC = "linear16"
#: Mono at every stage. Sarvam emits ``TTSAudioRawFrame(audio, rate, 1, ...)``.
CHANNELS = 1

#: G.711 µ-law companding, as pipecat implements it in ``audio/g711.py``.
MULAW_BIAS = 0x84
MULAW_CLIP = 32635
MULAW_MAX = 0x7F

#: pipecat's own figure: the windowed-sinc filter is flat to 90% of the lower
#: rate's Nyquist. Quoted from the ``SincStreamAudioResampler`` docstring.
PASSBAND_FLATNESS_FRACTION = 0.9


class Format(str, Enum):
    """Sample formats the path can encounter."""

    #: 16-bit signed little-endian PCM, the shape pipecat resamplers require.
    LINEAR16 = "linear16"
    #: G.711 µ-law, one byte per sample, the shape a telephone line carries.
    MULAW = "mulaw"


@dataclass(frozen=True)
class Stage:
    """One conversion boundary on the path."""

    name: str
    in_rate: int
    out_rate: int
    in_format: Format
    out_format: Format

    @property
    def resamples(self) -> bool:
        return self.in_rate != self.out_rate

    @property
    def recompands(self) -> bool:
        return self.in_format is not self.out_format

    @property
    def ratio(self) -> float:
        return self.out_rate / self.in_rate


#: The three boundaries, in order. Named so a test can assert the path itself
#: rather than only its endpoints — a fourth stage appearing would otherwise go
#: unnoticed.
PATH: tuple[Stage, ...] = (
    Stage(
        "sarvam_to_pipeline", SARVAM_OUTPUT_RATE, PIPELINE_RATE, Format.LINEAR16, Format.LINEAR16
    ),
    Stage("pipeline_to_vobiz", PIPELINE_RATE, VOBIZ_RATE, Format.LINEAR16, Format.LINEAR16),
    Stage("vobiz_wire", VOBIZ_RATE, VOBIZ_RATE, Format.LINEAR16, Format.MULAW),
)


#: Gemini Live's rates, as the GA model documents them: 16 kHz 16-bit LE mono PCM in,
#: 24 kHz mono PCM out. Neither matches the telephone leg, so both directions need a
#: real resampling stage — this is the specific claim "WebSocket connected" cannot make.
GEMINI_INPUT_RATE = 16_000
GEMINI_OUTPUT_RATE = 24_000

#: The realtime (Gemini Live) path, inbound then outbound.
#:
#: Inbound: the caller's 8 kHz µ-law is expanded to linear16, then upsampled to 16 kHz.
#: Outbound: Gemini's 24 kHz PCM is downsampled to 8 kHz and recompanded to µ-law.
#:
#: The upsampling stage cannot invent bandwidth. A 3.4 kHz telephone signal is band-limited
#: at the carrier; resampling it to 16 kHz produces 16 kHz-sampled audio that still carries
#: only ~3.4 kHz of content. That is a property of the line, not a defect in the bridge, and
#: it is stated here so nobody later reads "16 kHz" as "wideband".
GEMINI_INBOUND_PATH: tuple[Stage, ...] = (
    Stage("vobiz_wire_in", VOBIZ_RATE, VOBIZ_RATE, Format.MULAW, Format.LINEAR16),
    Stage("in_to_gemini", VOBIZ_RATE, GEMINI_INPUT_RATE, Format.LINEAR16, Format.LINEAR16),
)

GEMINI_OUTBOUND_PATH: tuple[Stage, ...] = (
    Stage("gemini_to_out", GEMINI_OUTPUT_RATE, VOBIZ_RATE, Format.LINEAR16, Format.LINEAR16),
    Stage("vobiz_wire_out", VOBIZ_RATE, VOBIZ_RATE, Format.LINEAR16, Format.MULAW),
)


def nyquist(rate: int) -> int:
    """The Nyquist frequency: the highest frequency a rate can represent."""
    return rate // 2


def passband_edge(rate: int) -> float:
    """The frequency above which the resampler is no longer flat.

    Uses pipecat's 90%-of-Nyquist figure. This is the number that matters for a
    fidelity claim: a 4 kHz tone on an 8 kHz line is *representable* (it is at
    Nyquist) but is not *passed flat*, and may be attenuated or aliased.
    """
    return nyquist(rate) * PASSBAND_FLATNESS_FRACTION


def effective_bandwidth() -> float:
    """The usable audio band a candidate's voice is compressed into, in Hz.

    Computed by composing every resampling stage down to the final rate, because
    the narrowest stage decides. Returns the passband edge of the telephone leg.
    """
    narrowest = min(stage.out_rate for stage in PATH if stage.resamples)
    return passband_edge(narrowest)


def data_rate_bytes_per_second(rate: int, fmt: Format, channels: int = CHANNELS) -> int:
    """Bytes per second of audio — what determines frame sizes and buffer maths."""
    bytes_per_sample = 2 if fmt is Format.LINEAR16 else 1
    return rate * bytes_per_sample * channels


# --------------------------------------------------------------------------- #
# µ-law, following pipecat's table arithmetic exactly
# --------------------------------------------------------------------------- #
#: The largest magnitude in each of G.711's eight segments, over the **14-bit**
#: magnitudes µ-law actually encodes. Copied from pipecat's
#: ``audio/g711.py:_ULAW_SEGMENT_ENDS``.
ULAW_SEGMENT_ENDS: tuple[int, ...] = (0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF)
#: Offset applied after the 16→14 bit shift, pipecat's ``+ 0x21``.
ULAW_ENCODE_BIAS = 0x21


def _ulaw_compress(sample16: int) -> int:
    """Encode one 16-bit sample to a µ-law byte, following pipecat exactly.

    Three details that are easy to get wrong, and were wrong in this module's
    first draft:

    1. **16-bit input must be shifted to 14 bits first** (``>> 2``). µ-law only
       carries 14 bits, and skipping the shift makes the segment search find the
       wrong segment — a 16384 sample decoded back as 8828.
    2. **The bias is ``+ 0x21`` after the shift**, not ``+ 0x84`` before it. The
       0x84 bias appears in the *decoder*.
    3. **The sign is applied by XOR, not by complementing the byte.** pipecat
       XORs ``0x7F`` for negative and ``0xFF`` for positive over the 7-bit code.
       Complementing the whole byte instead produces a different codebook, which
       is what made the first draft's decoder disagree with its encoder.
    """
    shifted = sample16 >> 2  # 16-bit -> 14-bit
    magnitude = abs(shifted) + ULAW_ENCODE_BIAS
    # searchsorted(side="left"): index of the first end >= magnitude.
    segment = 0
    while segment < len(ULAW_SEGMENT_ENDS) and ULAW_SEGMENT_ENDS[segment] < magnitude:
        segment += 1
    code = 0x7F if segment > 7 else (segment << 4) | ((magnitude >> (segment + 1)) & 0x0F)
    return code ^ (0x7F if shifted < 0 else 0xFF)


def linear16_to_mulaw(samples: list[int]) -> bytes:
    """Encode 16-bit PCM samples as G.711 µ-law bytes.

    Implements pipecat's ``pcm_to_ulaw`` arithmetic directly rather than via
    :mod:`audioop`, which is deprecated and removed in Python 3.13 — the project
    declares a 3.12 target, so depending on it would be a latent break at the
    next interpreter bump.
    """
    return bytes(_ulaw_compress(s) for s in samples)


def _mulaw_decode_table() -> tuple[int, ...]:
    """The 256 possible µ-law codes mapped to 16-bit PCM.

    Mirrors ``pipecat.audio.g711._ulaw_to_pcm_table``.
    """
    table: list[int] = []
    for byte in range(256):
        code = (~byte) & 0xFF
        segment = (code >> 4) & 0x07
        mantissa = code & 0x0F
        magnitude = (((mantissa << 3) + MULAW_BIAS) << segment) - MULAW_BIAS
        table.append(-magnitude if code & 0x80 else magnitude)
    return tuple(table)


MULAW_DECODE_TABLE: tuple[int, ...] = _mulaw_decode_table()


def mulaw_to_linear16(data: bytes) -> list[int]:
    """Decode G.711 µ-law bytes back to 16-bit PCM samples."""
    return [MULAW_DECODE_TABLE[byte] for byte in data]


# --------------------------------------------------------------------------- #
# PCM helpers
# --------------------------------------------------------------------------- #
def pcm_to_samples(data: bytes) -> list[int]:
    """Unpack 16-bit signed little-endian PCM bytes into sample ints."""
    if len(data) % 2:
        raise ValueError("linear16 PCM must contain an even number of bytes")
    return list(struct.unpack(f"<{len(data) // 2}h", data))


def samples_to_pcm(samples: list[int]) -> bytes:
    """Pack sample ints back into 16-bit signed little-endian PCM bytes.

    Clamps rather than wrapping: ``struct`` raises on out-of-range values, and a
    silent wrap would turn a loud passage into noise of the opposite polarity,
    which is the worst possible failure mode for a clipping test.
    """
    clamped = [max(-32768, min(32767, int(s))) for s in samples]
    return struct.pack(f"<{len(clamped)}h", *clamped)


def peak_amplitude(samples: list[int]) -> int:
    """Largest absolute sample."""
    return max((abs(s) for s in samples), default=0)


def rms(samples: list[int]) -> float:
    """Root-mean-square amplitude, the standard measure of loudness."""
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def dbfs(amplitude: float) -> float:
    """Convert a linear amplitude to dBFS relative to full scale (32768)."""
    if amplitude <= 0:
        return float("-inf")
    return 20.0 * math.log10(amplitude / 32768.0)


def count_clipped(samples: list[int]) -> int:
    """Samples sitting at the rails, which is how clipping is detected."""
    return sum(1 for s in samples if s >= 32767 or s <= -32768)


def is_digital_silence(samples: list[int]) -> bool:
    """Whether every sample is exactly zero (true silence, not quiet audio)."""
    return all(s == 0 for s in samples)


def frame_sizes(rate: int, frame_ms: int = 20) -> int:
    """Samples in one frame of ``frame_ms`` at ``rate``.

    Telephone media is paced in 20 ms frames by convention; a frame size that is
    not a whole number of samples is a source of periodic glitches, so this is
    used to check every rate on the path divides evenly.
    """
    return int(rate * frame_ms / 1000)


# --------------------------------------------------------------------------- #
# Resampling (reference model)
# --------------------------------------------------------------------------- #
def resample_linear(samples: list[int], in_rate: int, out_rate: int) -> list[int]:
    """Resample by linear interpolation.

    **This is a deliberately simple model, not a reproduction of pipecat's
    filter.** pipecat uses a polyphase windowed-sinc filter with ~90 dB of
    aliasing rejection; linear interpolation has a poor stopband and will
    *understate* the real filter's quality while faithfully reproducing its
    bandwidth limit. That is the right trade for this module: it is used to
    reason about band limits and frame counts, both of which linear
    interpolation gets right, and it must never be used to judge audio quality.

    The length is computed from the ratio so a stream keeps pace with its input,
    matching the streaming resampler's contract.
    """
    if in_rate == out_rate or not samples:
        return list(samples)
    out_count = int(round(len(samples) * out_rate / in_rate))
    step = in_rate / out_rate
    out: list[int] = []
    last = len(samples) - 1
    for i in range(out_count):
        position = i * step
        left = int(position)
        frac = position - left
        if left >= last:
            out.append(samples[last])
        else:
            interpolated = samples[left] * (1 - frac) + samples[left + 1] * frac
            out.append(int(round(interpolated)))
    return out


@dataclass(frozen=True)
class PathReport:
    """What one pass through the full path did to a signal."""

    input_samples: int
    output_samples: int
    input_duration_s: float
    output_duration_s: float
    duration_error_ms: float
    clipped_in: int
    clipped_out: int
    silence_in: bool
    silence_out: bool
    peak_dbfs_in: float
    peak_dbfs_out: float

    @property
    def duration_preserved(self) -> bool:
        """Whether the path kept the audio the same length to within 1 ms.

        A duration drift compounds: a 5-minute call that gains 2 ms per frame
        ends seconds out of step with the transcript timestamps.
        """
        return abs(self.duration_error_ms) <= 1.0


def run_path(samples: list[int], *, apply_mulaw: bool = True) -> PathReport:
    """Send a signal through every stage and report what survived."""
    in_count = len(samples)
    duration_in = in_count / SARVAM_OUTPUT_RATE

    stage_samples = list(samples)
    current_rate = SARVAM_OUTPUT_RATE
    for stage in PATH:
        if stage.resamples:
            stage_samples = resample_linear(stage_samples, current_rate, stage.out_rate)
            current_rate = stage.out_rate

    payload = samples_to_pcm(stage_samples)
    if apply_mulaw:
        encoded = linear16_to_mulaw(stage_samples)
        stage_samples = mulaw_to_linear16(encoded)
    del payload

    duration_out = len(stage_samples) / current_rate
    return PathReport(
        input_samples=in_count,
        output_samples=len(stage_samples),
        input_duration_s=duration_in,
        output_duration_s=duration_out,
        duration_error_ms=(duration_out - duration_in) * 1000.0,
        clipped_in=count_clipped(samples),
        clipped_out=count_clipped(stage_samples),
        silence_in=is_digital_silence(samples),
        silence_out=is_digital_silence(stage_samples),
        peak_dbfs_in=dbfs(peak_amplitude(samples)),
        peak_dbfs_out=dbfs(peak_amplitude(stage_samples)),
    )


__all__ = [
    "CHANNELS",
    "Format",
    "MULAW_BIAS",
    "MULAW_CLIP",
    "MULAW_DECODE_TABLE",
    "PASSBAND_FLATNESS_FRACTION",
    "PATH",
    "PIPELINE_RATE",
    "PathReport",
    "SARVAM_OUTPUT_CODEC",
    "SARVAM_OUTPUT_RATE",
    "Stage",
    "VOBIZ_RATE",
    "count_clipped",
    "data_rate_bytes_per_second",
    "dbfs",
    "effective_bandwidth",
    "frame_sizes",
    "is_digital_silence",
    "linear16_to_mulaw",
    "mulaw_to_linear16",
    "nyquist",
    "passband_edge",
    "pcm_to_samples",
    "peak_amplitude",
    "resample_linear",
    "rms",
    "run_path",
    "samples_to_pcm",
]
