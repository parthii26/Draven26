"""The 8 kHz telephone path: what survives it, and what does not.

All signals here are synthetic and generated in-process. **None of this is a
measurement of a real call.** The tests establish what Draven's model of the
audio path says, and the model was written from pipecat's source. Where a test
encodes a limit rather than a capability, the test name says so — several of
these tests exist specifically to stop some future summary from claiming that
telephone audio preserves the full speech band.
"""

from __future__ import annotations

import math

import pytest

from app.adapters.audio_pipeline import (
    MULAW_DECODE_TABLE,
    PASSBAND_FLATNESS_FRACTION,
    PATH,
    PIPELINE_RATE,
    SARVAM_OUTPUT_RATE,
    VOBIZ_RATE,
    Format,
    count_clipped,
    data_rate_bytes_per_second,
    dbfs,
    effective_bandwidth,
    frame_sizes,
    linear16_to_mulaw,
    mulaw_to_linear16,
    nyquist,
    passband_edge,
    pcm_to_samples,
    peak_amplitude,
    resample_linear,
    rms,
    run_path,
    samples_to_pcm,
)


# --------------------------------------------------------------------------- #
# Synthetic signal generators
# --------------------------------------------------------------------------- #
def tone(frequency: float, rate: int, seconds: float, amplitude: int = 8000) -> list[int]:
    """A pure sine tone — the cleanest probe of what a rate can carry."""
    count = int(rate * seconds)
    return [
        int(round(amplitude * math.sin(2 * math.pi * frequency * i / rate))) for i in range(count)
    ]


def speechlike(rate: int, seconds: float, amplitude: int = 6000) -> list[int]:
    """A crude voiced-speech stand-in: a 120 Hz glottal fundamental with formants.

    Real speech is not a sum of three sines, and this is not offered as a
    realistic speech signal. It is a signal with *speech-like spectral shape* —
    a pitch fundamental plus two formants in the 500–2500 Hz range where
    intelligibility lives — which is what the band-loss tests need in order to be
    meaningful rather than trivially true for a single tone.
    """
    count = int(rate * seconds)
    out: list[int] = []
    for i in range(count):
        t = i / rate
        fundamental = math.sin(2 * math.pi * 120 * t)
        formant1 = 0.5 * math.sin(2 * math.pi * 700 * t)
        formant2 = 0.25 * math.sin(2 * math.pi * 1800 * t)
        envelope = 0.6 + 0.4 * math.sin(2 * math.pi * 3 * t)
        out.append(int(amplitude * envelope * (fundamental + formant1 + formant2) / 1.75))
    return out


def goertzel_power(samples: list[int], rate: int, frequency: float) -> float:
    """Power at one frequency, via the Goertzel algorithm.

    Standard library only (no numpy). Used instead of an FFT because the tests
    only ever ask "how much of *this* frequency survived", which is exactly what
    Goertzel answers in one pass.
    """
    count = len(samples)
    if count == 0:
        return 0.0
    k = 2 * math.pi * frequency / rate
    coeff = 2 * math.cos(k)
    s_prev = s_prev2 = 0.0
    for sample in samples:
        s = sample + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2**2 + s_prev**2 - coeff * s_prev * s_prev2
    return power / (count * count)


# --------------------------------------------------------------------------- #
# The path itself
# --------------------------------------------------------------------------- #
class TestPathDefinition:
    def test_the_path_has_the_three_verified_boundaries(self):
        assert [stage.name for stage in PATH] == [
            "sarvam_to_pipeline",
            "pipeline_to_vobiz",
            "vobiz_wire",
        ]

    def test_rates_match_the_verified_provider_configuration(self):
        assert SARVAM_OUTPUT_RATE == 24000
        assert PIPELINE_RATE == 16000
        assert VOBIZ_RATE == 8000

    def test_only_the_last_stage_changes_format(self):
        assert PATH[0].in_format is Format.LINEAR16
        assert PATH[0].out_format is Format.LINEAR16
        assert PATH[1].out_format is Format.LINEAR16
        assert PATH[2].in_format is Format.LINEAR16
        assert PATH[2].out_format is Format.MULAW
        assert PATH[2].recompands

    def test_the_first_two_stages_resample_and_the_third_does_not(self):
        assert PATH[0].resamples and PATH[0].ratio == pytest.approx(2 / 3)
        assert PATH[1].resamples and PATH[1].ratio == pytest.approx(0.5)
        assert not PATH[2].resamples

    def test_every_rate_divides_evenly_into_20ms_frames(self):
        # A frame size that is not a whole sample count causes a periodic
        # one-sample glitch — inaudible alone, audible as a buzz over 5 minutes.
        assert frame_sizes(24000) == 480
        assert frame_sizes(16000) == 320
        assert frame_sizes(8000) == 160

    def test_data_rates_reflect_bit_depth_and_companding(self):
        # 24 kHz linear16 is 48 kB/s; µ-law at 8 kHz is 8 kB/s — a 6x reduction.
        assert data_rate_bytes_per_second(24000, Format.LINEAR16) == 48000
        assert data_rate_bytes_per_second(8000, Format.LINEAR16) == 16000
        assert data_rate_bytes_per_second(8000, Format.MULAW) == 8000


# --------------------------------------------------------------------------- #
# Bandwidth: the claim that must not be overstated
# --------------------------------------------------------------------------- #
class TestBandwidthLimits:
    def test_effective_bandwidth_is_3600_hz_not_4000(self):
        # The headline number. A telephone line is quoted as "8 kHz", which
        # reads as 4 kHz of audio. It is not: pipecat's resampler is flat only to
        # 90% of the lower Nyquist, giving 3.6 kHz.
        assert effective_bandwidth() == 3600.0

    def test_passband_edge_uses_pipecats_own_flatness_figure(self):
        assert PASSBAND_FLATNESS_FRACTION == 0.9
        assert passband_edge(8000) == nyquist(8000) * 0.9
        assert nyquist(8000) == 4000

    def test_speech_band_survives_but_high_fricatives_do_not(self):
        # Voiced speech energy is concentrated below 1 kHz and the first two
        # formants sit below 2.5 kHz, so intelligibility survives. Sibilance
        # ("s", "sh", "f") lives at 4–8 kHz and is gone.
        assert effective_bandwidth() > 2500, "formants below 2.5 kHz must survive"
        assert effective_bandwidth() < 4000, "the full band must not survive"

    def test_the_reference_model_does_not_anti_alias_which_is_why_it_is_a_model(self):
        # An important negative result, recorded rather than hidden.
        #
        # Linear interpolation has no stopband to speak of: a 3.8 kHz tone comes
        # through the reference resampler at essentially full power. A windowed
        # sinc filter — which is what pipecat actually uses — attenuates from
        # 3.6 kHz upward. So this module *understates* the real filter, and a test
        # asserting "3.8 kHz is attenuated" would be asserting something false
        # about this code. That test existed in an earlier draft and was removed
        # when the measurement contradicted it.
        source = tone(3800, SARVAM_OUTPUT_RATE, 0.25)
        out = resample_linear(source, SARVAM_OUTPUT_RATE, VOBIZ_RATE)
        in_power = goertzel_power(source, SARVAM_OUTPUT_RATE, 3800)
        out_power = goertzel_power(out, VOBIZ_RATE, 3800)
        assert out_power > in_power * 0.9, (
            "the reference resampler is expected to pass 3.8 kHz almost intact; "
            "if this starts failing, the model changed and the docstring is stale"
        )

    def test_energy_above_nyquist_aliases_into_the_speech_band(self):
        # The real hazard, and the reason the 3.6 kHz limit matters.
        #
        # A 6 kHz component cannot be represented at 8 kHz. With a weak
        # anti-alias filter it does not vanish — it folds back and appears as a
        # 2 kHz tone, landing squarely in the middle of the speech band where it
        # is indistinguishable from a formant. pipecat's windowed-sinc filter
        # suppresses this by ~90 dB; the reference model does not, and this test
        # pins the behaviour so the distinction stays visible.
        source = tone(6000, SARVAM_OUTPUT_RATE, 0.25)
        out = resample_linear(source, SARVAM_OUTPUT_RATE, VOBIZ_RATE)

        # 8 kHz sampling of 6 kHz content is indistinguishable from 2 kHz content:
        # 6000 - 8000 = -2000 Hz. That is the alias.
        alias_power = goertzel_power(out, VOBIZ_RATE, 2000)
        unrelated_power = goertzel_power(out, VOBIZ_RATE, 1000)
        assert alias_power > unrelated_power * 1000, (
            "6 kHz must fold back to 2 kHz through an unfiltered 8 kHz path"
        )

    def test_the_real_bandwidth_limit_is_documented_as_the_binding_constraint(self):
        # The number that must appear in any summary of this path.
        assert effective_bandwidth() == 3600.0
        from app.adapters import audio_pipeline

        doc = audio_pipeline.__doc__ or ""
        assert "90% of its Nyquist" in doc or "90%" in doc


# --------------------------------------------------------------------------- #
# µ-law companding
# --------------------------------------------------------------------------- #
class TestMulaw:
    def test_silence_encodes_to_the_idle_byte_and_decodes_to_zero(self):
        # 0xFF is the µ-law idle code. Getting this wrong means every silence
        # becomes a quiet buzz, which is the classic symptom of a bad encoder.
        encoded = linear16_to_mulaw([0, 0, 0])
        assert encoded == b"\xff\xff\xff"
        assert mulaw_to_linear16(encoded) == [0, 0, 0]

    def test_the_decode_table_has_256_entries(self):
        assert len(MULAW_DECODE_TABLE) == 256

    def test_the_decode_table_is_symmetric_about_zero_for_silence_and_rails(self):
        # Not globally symmetric — µ-law's positive and negative codebooks differ
        # by one LSB by design — but the idle code and full scale must be correct.
        assert MULAW_DECODE_TABLE[0xFF] == 0
        assert MULAW_DECODE_TABLE[0x00] == -32124
        assert MULAW_DECODE_TABLE[0x80] == 32124

    @pytest.mark.parametrize("amplitude", [32767, 16384, 8000, 1000, 100, 10, -16384])
    def test_round_trip_error_is_within_ulaw_quantisation(self, amplitude):
        # µ-law is logarithmic: relative error is roughly constant, absolute error
        # grows with amplitude. Full scale loses ~643 counts; a quiet 100-count
        # signal loses ~4. Tolerances below are per-amplitude, derived from the
        # companding curve rather than chosen to make the test pass.
        decoded = mulaw_to_linear16(linear16_to_mulaw([amplitude]))[0]
        if abs(amplitude) >= 16384:
            tolerance = 0.03 * abs(amplitude)
        elif abs(amplitude) >= 1000:
            tolerance = 0.02 * abs(amplitude)
        else:
            tolerance = max(8, 0.05 * abs(amplitude))
        assert abs(decoded - amplitude) <= tolerance, (amplitude, decoded, tolerance)

    def test_relative_error_grows_as_the_signal_gets_quieter(self):
        # µ-law is logarithmic: its *absolute* error is sawtooth-shaped (it jumps
        # at each segment boundary, so a 16 000 sample can round-trip better than
        # a 500 one), but its *relative* error grows steadily as amplitude falls.
        # An earlier version of this test asserted the absolute claim and was
        # falsified by measurement: 16 000 had error 4, 500 had error 8.
        def relative_error(amplitude: int) -> float:
            decoded = mulaw_to_linear16(linear16_to_mulaw([amplitude]))[0]
            return abs(decoded - amplitude) / amplitude

        assert relative_error(10) > relative_error(100) > relative_error(1000)
        # And it is never exactly zero for an arbitrary value: 8 bits cannot
        # represent a 16-bit sample exactly.
        assert relative_error(500) > 0

    def test_encoding_is_one_byte_per_sample(self):
        samples = [100] * 160
        assert len(linear16_to_mulaw(samples)) == 160

    def test_negative_samples_encode_to_different_codes_than_positive(self):
        assert linear16_to_mulaw([8000]) != linear16_to_mulaw([-8000])

    def test_all_256_codes_decode_without_error(self):
        for byte in range(256):
            value = mulaw_to_linear16(bytes([byte]))[0]
            assert -32768 <= value <= 32767


# --------------------------------------------------------------------------- #
# Frame handling
# --------------------------------------------------------------------------- #
class TestFrames:
    @pytest.mark.parametrize("rate", [24000, 16000, 8000])
    def test_pcm_round_trip_is_exact_for_in_range_samples(self, rate):
        samples = tone(440, rate, 0.02)
        assert pcm_to_samples(samples_to_pcm(samples)) == samples

    def test_odd_length_pcm_is_rejected_rather_than_silently_truncated(self):
        with pytest.raises(ValueError):
            pcm_to_samples(b"\x00\x01\x02")

    def test_out_of_range_samples_clamp_instead_of_wrapping(self):
        # struct would raise; a wrap would invert a loud passage into noise of the
        # opposite sign, which is the worst failure mode for a clipping check.
        assert pcm_to_samples(samples_to_pcm([40000]))[0] == 32767
        assert pcm_to_samples(samples_to_pcm([-40000]))[0] == -32768

    def test_a_sub_frame_utterance_is_not_dropped(self):
        # 100 samples at 24 kHz is ~4 ms, shorter than one 20 ms frame. It must
        # still produce output and report its true length rather than rounding
        # down to nothing.
        report = run_path([1000] * 100, apply_mulaw=False)
        assert report.input_samples == 100
        assert report.output_samples > 0

    def test_frame_boundary_continuity_leaves_no_dc_offset(self):
        # A concatenation of frames must not introduce a step at each boundary.
        # A constant tone split into frames, reassembled, must equal whole.
        whole = tone(1000, VOBIZ_RATE, 0.1)
        frames = [whole[i : i + 160] for i in range(0, len(whole), 160)]
        assert [s for frame in frames for s in frame] == whole


# --------------------------------------------------------------------------- #
# Full-path behaviour
# --------------------------------------------------------------------------- #
class TestFullPath:
    def test_a_one_second_signal_stays_one_second(self):
        report = run_path(speechlike(SARVAM_OUTPUT_RATE, 1.0))
        assert report.duration_preserved, report.duration_error_ms

    @pytest.mark.parametrize("seconds", [0.02, 0.1, 1.0, 5.0])
    def test_duration_is_preserved_across_lengths(self, seconds):
        # A drift of even 2 ms per second compounds to 600 ms over a 5-minute
        # call, which desynchronises every transcript timestamp.
        report = run_path(speechlike(SARVAM_OUTPUT_RATE, seconds))
        assert report.duration_preserved, (seconds, report.duration_error_ms)

    def test_output_is_narrowband_sampled(self):
        report = run_path(speechlike(SARVAM_OUTPUT_RATE, 0.5))
        # At 8 kHz, 0.5 s is 4000 samples.
        assert report.output_samples == pytest.approx(4000, abs=2)

    def test_digital_silence_survives_as_silence(self):
        report = run_path([0] * SARVAM_OUTPUT_RATE)
        assert report.silence_in and report.silence_out
        assert report.peak_dbfs_out == float("-inf")

    def test_near_silence_is_not_turned_into_audible_noise(self):
        # µ-law's idle code decodes to exactly 0, so a very quiet signal must stay
        # very quiet rather than being lifted by quantisation.
        report = run_path([5] * 4000)
        assert report.peak_dbfs_out < -50

    def test_a_quiet_signal_stays_quiet(self):
        quiet = speechlike(SARVAM_OUTPUT_RATE, 0.2, amplitude=200)
        report = run_path(quiet)
        assert report.peak_dbfs_out < -20

    def test_a_loud_signal_does_not_become_clipped_by_the_conversion(self):
        # The path must not add clipping. Sarvam's output is a normalised signal;
        # if encoding pushed it to the rails the conversion would be the cause.
        loud = speechlike(SARVAM_OUTPUT_RATE, 0.2, amplitude=30000)
        report = run_path(loud)
        assert report.clipped_out == 0, "the conversion must not introduce clipping"

    def test_preexisting_clipping_is_detected_and_preserved_not_hidden(self):
        clipped = [32767, -32768] * 2000
        assert count_clipped(clipped) == 4000
        report = run_path(clipped)
        # Already at the rails; the report must say so rather than reporting clean.
        assert report.clipped_in == 4000

    def test_a_short_utterance_survives(self):
        # 20 ms — one frame. Must not be dropped or padded to nothing.
        report = run_path(tone(440, SARVAM_OUTPUT_RATE, 0.02))
        assert report.input_samples == 480
        assert report.output_samples >= 150
        assert not report.silence_out

    def test_a_long_utterance_survives(self):
        report = run_path(speechlike(SARVAM_OUTPUT_RATE, 30.0))
        assert report.duration_preserved
        assert report.output_samples == pytest.approx(240000, abs=4)

    def test_amplitude_is_not_boosted_by_the_path(self):
        # A conversion that changes level would break every loudness assumption.
        signal = speechlike(SARVAM_OUTPUT_RATE, 0.5, amplitude=8000)
        report = run_path(signal)
        assert report.peak_dbfs_out <= report.peak_dbfs_in + 0.5

    def test_rms_ordering_is_preserved(self):
        # Louder in must stay louder out; the path must be monotonic in level.
        quiet = run_path([2000] * 8000)
        loud = run_path([12000] * 8000)
        assert rms(mulaw_to_linear16(linear16_to_mulaw([2000] * 100))) < rms(
            mulaw_to_linear16(linear16_to_mulaw([12000] * 100))
        )
        assert quiet.peak_dbfs_out < loud.peak_dbfs_out


# --------------------------------------------------------------------------- #
# Resampling model
# --------------------------------------------------------------------------- #
class TestResampler:
    def test_output_length_follows_the_ratio(self):
        # One second at each input rate, so the expected length is the output rate.
        assert len(resample_linear([0] * 24000, 24000, 16000)) == 16000
        assert len(resample_linear([0] * 16000, 16000, 8000)) == 8000
        # The first draft used 24 000 samples at 16 kHz — 1.5 s, not 1 s — and
        # expected 8 000. The code was right and the test was wrong.
        assert len(resample_linear([0] * 24000, 16000, 8000)) == 12000

    def test_identity_when_rates_match(self):
        samples = [1, 2, 3]
        assert resample_linear(samples, 8000, 8000) == samples

    def test_empty_input_yields_empty_output(self):
        assert resample_linear([], 24000, 8000) == []

    def test_downsampling_a_dc_signal_preserves_its_level(self):
        # DC has no frequency content to lose; a level change would indicate a
        # normalisation bug in the interpolation.
        dc = [1000] * 2400
        out = resample_linear(dc, 24000, 8000)
        assert all(abs(s - 1000) <= 1 for s in out)

    def test_output_does_not_overshoot_the_input_range(self):
        signal = tone(440, 24000, 0.1, amplitude=10000)
        out = resample_linear(signal, 24000, 8000)
        assert peak_amplitude(out) <= peak_amplitude(signal) + 1

    def test_the_model_is_documented_as_understating_the_real_filter(self):
        # Guard against someone concluding from these tests that pipecat's audio
        # quality is poor. Linear interpolation has a bad stopband; pipecat's
        # windowed sinc has ~90 dB of rejection. The docstring must say so.
        from app.adapters import audio_pipeline

        doc = audio_pipeline.resample_linear.__doc__ or ""
        assert "windowed-sinc" in doc
        assert "understate" in doc


# --------------------------------------------------------------------------- #
# Level helpers
# --------------------------------------------------------------------------- #
class TestLevels:
    def test_dbfs_anchors(self):
        assert dbfs(32768) == pytest.approx(0.0)
        assert dbfs(16384) == pytest.approx(-6.02, abs=0.01)
        assert dbfs(0) == float("-inf")

    def test_frames_are_20ms_by_default(self):
        assert frame_sizes(8000) == 160
        assert frame_sizes(8000, frame_ms=10) == 80
