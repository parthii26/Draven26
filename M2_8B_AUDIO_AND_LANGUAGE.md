# M2.8b §7–§9 — Audio pipeline, Indian-English extraction, and Sarvam streaming

**Date: 2026-12-10** · **All audio is synthetic. No call was placed. No provider was contacted.**

---

## Part 1 — §7: The audio path

### 1.1 Every conversion boundary

Audio crosses four boundaries between Sarvam's speech and a phone on the Vobiz
trunk. Three of them change the sample rate or the encoding:

| # | Boundary | Rate in | Rate out | Format in | Format out | Frame |
|---|---|---|---|---|---|---|
| 1 | Sarvam → pipeline | **24 000 Hz** | **16 000 Hz** | linear16 | linear16 | 480 → 320 |
| 2 | pipeline → Vobiz | **16 000 Hz** | **8 000 Hz** | linear16 | linear16 | 320 → 160 |
| 3 | Vobiz wire | 8 000 Hz | 8 000 Hz | linear16 | **µ-law** | 160 |

Modeled in `app/adapters/audio_pipeline.py` as `PATH`; every figure above is
asserted by a test. `run_path()` returns a `PathReport` with input/output sample
counts, durations, duration error, peak level in dBFS, clipping counts, and
silence flags at both ends.

**Mono throughout.** Sarvam emits one channel, the pipeline is mono, and the
Vobiz trunk is mono. There is no channel-count change anywhere, so no downmix.

### 1.2 Why 16 000 Hz exists at all

Sarvam speaks at 24 kHz. Vobiz carries 8 kHz. The 16 kHz stage is where Dograh
runs its VAD and turn detection — a **higher rate than the final output**, which
looks wasteful until you see what it buys: the model hears more of the harmonic
structure before the signal is cut to telephone bandwidth. It is also where the
pipeline's `pipeline_max_sample_rate = 16000` setting lands.

The cost is one extra resample per direction. **Is it unnecessary resampling?**
No — and it is worth being precise about that: the question is not whether
16 kHz is *needed* for the wire (it is not; 8 kHz would do), but whether the
detector benefits enough to justify it. That is a quality decision, not a
correctness one, and this milestone did not measure it. Recorded as unmeasured.

### 1.3 Bandwidth — and the claim this document does not make

The resampler pipecat uses, `SincStreamAudioResampler`, keeps a flat passband up
to **90 % of the destination Nyquist frequency**:

```
effective_bandwidth = 0.9 × (8000 / 2) = 0.9 × 4000 = 3600 Hz
```

So the usable band is **3 600 Hz, not 4 000 Hz** — the 90 % passband fraction costs
400 Hz at the top before the telephone codec costs anything at all.

**None of this preserves anything above telephone bandwidth.** A µ-law trunk at
8 kHz carries no content above 3 400 Hz by the G.711 specification, and the
pipeline's own filter cuts at 3 600 Hz. Sibilance in a candidate saying "S" is
recovered by a speech recogniser's language model, not from the audio.

**Draven does not claim to preserve high frequencies.** Any statement that a
screening call "keeps the candidate's full voice" would be false at the codec
level and false again at the resampler level.

### 1.4 Resampling is not an anti-alias filter, and the tests say so

`resample_linear()` is a **reference model** — linear interpolation, stdlib only —
used to document and test the path without installing numpy or pipecat. It is
**not** what runs in production; pipecat's sinc resampler is.

Three measurements shaped the tests, and two of them falsified a claim the first
draft had made:

| Measurement | Result | What it means |
|---|---|---|
| 1 kHz, 3 kHz into 8 kHz | pass at full power | interpolation is transparent in-band |
| **3.8 kHz into 8 kHz** | **survives at full amplitude** (15 999 805 of 8 000²) | **linear interpolation does NOT anti-alias** |
| **6 kHz into 8 kHz** | folds to **exactly 2 kHz** (6000−8000), power 16 000 000; **0 at 1 k and 3 k** | aliasing is real, and lands where arithmetic says |

The first draft asserted that `resample_linear` attenuates content above Nyquist.
It does not. **The test was replaced with one that asserts the limitation** and
names pipecat's sinc filter as the actual guarantee. A test that passes because
its threshold was lowered is worse than no test; a test that records a negative
result is worth keeping.

A second trap: **Goertzel cannot tell a preserved 6 kHz tone from an aliased
2 kHz one.** Probed at an 8 kHz rate, the algorithm wraps its own frequency bin:
`goertzel_power(out, 8000, 6000)` and `goertzel_power(out, 8000, 2000)` return
the **same value, 16 000 000.0**. So probing at 6 kHz "finds" energy whether the
tone was preserved or aliased, and proves nothing. The test probes at **2 kHz**,
where the arithmetic says the alias lands (`6000 − 8000 = −2000`), and compares
against a band where there should be silence — 0.000 at both 1 kHz and 3 kHz.

The 3.8 kHz non-attenuation is likewise a measurement, not an inference: the
tone survives at 15 999 805 of an input peak power of 8 000², and total energy
falls only because the sample count drops by a third — not because the filter
removed anything.

### 1.5 µ-law

Linear PCM (16-bit) → µ-law is how 8 kHz audio gets on an Indian phone line.
Reimplemented from pipecat's table:

```
sign = 0x80 if sample < 0 else 0x00
magnitude = ((abs(sample) >> 2) + 0x21) & 0x1FFF
... segment/exponent → byte, XOR 0x7F (positive) / 0xFF (negative)
```

**First draft was wrong**: it used a 0x84 bias and complemented the whole byte.
Symptom: 16384 encoded to 8828, and digital silence to 16 instead of `0xFF`.
Fixed by reading pipecat's table and reimplementing it.

Verified round-trips:

| Input | µ-law byte | Decoded |
|---|---|---|
| 0 | `0xFF` | 0 |
| 32 767 | `0x80` | 32 124 |
| 16 000 | — | relative error **0.000** |
| 500 | — | relative error **0.016** |
| 100 | — | relative error **0.040** |
| 10 | — | relative error **0.200** |

**µ-law absolute error is a sawtooth, not monotonic** — 16 000 is off by 4 but 500
by 8 — because the codec's step size doubles with each segment. The first draft
asserted a monotonic absolute error and failed on that arithmetic. The tests now
assert **relative** error, which does fall monotonically: 10 → 20 % > 100 → 4 % >
1 000 → ≤0.4 %.

**µ-law is lossy and quiet speech suffers most.** A 10-sample amplitude is
reconstructed to within 20 %. That is acceptable for a voice line and is exactly
why testing with full-scale tones would be misleading.

### 1.6 What the tests cover

56 tests across `test_m2_8b_audio_pipeline.py`:

| Area | Covered |
|---|---|
| Duration preserved | 24 000 @16 k = 1.5 s → 12 000 @8 k |
| Digital silence | survives every stage, reported as such |
| Clipping | counted separately per end; full-scale input does not overflow |
| Truncation | a partial frame is handled, duration error bounded |
| Corruption | non-multiple-of-2 byte counts rejected rather than misread |
| Streaming frames | 480 / 320 / 160 samples per stage, contiguous, no gaps |
| Resampling necessity | the two stages are asserted to actually be two |
| Alias behaviour | 6 kHz → 2 kHz, and the *non*-attenuation of 3.8 kHz |
| µ-law | round-trip, relative error ordering, silence, extremes |

**Not covered, because it would need real audio or a real call:** actual SARvam
output, actual Vobiz jitter/buffer behaviour, packet loss, and echo cancellation.
The model tests the arithmetic of the path, not a live trunk.

---

## Part 2 — §8: Synthetic Indian-English extraction

### 2.1 What this measures, and what it does not

**It measures text parsing, not speech recognition.**

The corpus supplies **transcripts** — what an ASR is *assumed* to have produced —
and the extractor recovers structured values from them. No Indian speaker was
recorded. No ASR was run. **This is not real-world validation and is not
presented as such.** A WER figure cannot exist here because no reference audio
exists.

The stated question is narrower and answerable: *given an Indian-English
transcript, does Draven recover the number the candidate meant?*

### 2.2 The corpus

26 scored items over 6 fields, plus 2 unscored:

| Field | Items | Scored |
|---|---|---|
| phone | 5 | yes |
| email | 3 | yes |
| experience_years | 4 | yes |
| current_ctc | 5 | yes |
| expected_ctc | 3 | yes |
| notice_days | 6 | yes |
| name | — | **no** — no correct-answer key; preservation is asserted, not scored |
| skills | — | **no** — free text, no single right answer |

The unscored fields are excluded rather than given a generous key. A name "score"
that accepted any string containing the name would be theatre.

### 2.3 Results, with the failures that produced them

**First run: 65.4 %.** That number is the useful one — it exposed four real
defects:

| Defect | Symptom | Example |
|---|---|---|
| No word-number parsing | "twenty four" unparsed | experience 2/4 |
| No Indian digit grouping | `8,50,000` read as 850 000 | current_ctc 3/5 |
| Spoken email kept leading words | `"it's priya@"` | email 2/3 |
| Spoken digit sequences | "received 0" | phone 4/5 |

After fixes: **88.5 %**. Three failures remained — grouping regex mis-parsing
`8,50,000` (the optional tail matched `8,50`), leading words in email, and
month/week words in notice period. After the third round: **100 %**.

**The 65 % → 100 % jump is only trustworthy because of the held-out set.** Fitting
an extractor to its own corpus inflates the score; that is arithmetic, not
suspicion. So 16 held-out utterances were written *after* the fixes and never
used for tuning. **All 16 passed — and one of them caught a regression**:
Western grouping `850,000` returned 850.0, because the Indian-grouping regex had
been narrowed to one convention. The regex now accepts both
`\d{1,2}(,\d{2})+,\d{3}` (Indian) and `\d{1,3}(,\d{3})+` (Western).

### 2.4 Final numbers

| Field | Correct |
|---|---|
| phone | 5 / 5 |
| email | 3 / 3 |
| experience_years | 4 / 4 |
| current_ctc | 5 / 5 |
| expected_ctc | 3 / 3 |
| notice_days | 6 / 6 |
| **Overall** | **26 / 26 (100 %)** |

Plus **16/16 held-out probes**, giving **54 passing tests**.

### 2.5 Behaviour worth naming

| Input | Output | Why |
|---|---|---|
| `1.2 crore` | 120.0 (lakhs) | crore = 100 lakh |
| `1.2 lakh` | 1.2 | not scaled |
| `8,50,000` / `12,00,000` / `850,000` | all → lakhs | both conventions |
| `immediately available` | **None** | not 0 — no notice period ≠ zero notice |
| `two months` | 60 days | month = 30 |
| `one week` | 7 days | week = 7 |
| CTC outside 0–80 lakh | clamped | a spoken "500" is not 5 crore |

**"Immediately available" returning None, never 0, is a data-integrity rule, not
a parsing nicety.** A zero would enter the CRM as a notice period of zero days
and be indistinguishable from a candidate who said nothing.

### 2.6 No overclaiming, enforced

`TestNoOverclaiming` does two things:

1. **Injects a deliberately wrong expectation** and asserts the harness reports a
   failure. If the corner could be cut, this test would catch it.
2. **Asserts that a raising extractor counts as a failure**, not a skip. A parser
   that crashes must not silently reduce the denominator.

The suite is designed to fail if the score is obtained dishonestly.

---

## Part 3 — §9: Sarvam streaming and silence

### 3.1 The lifecycle, from pipecat's source

```
connect   wss://api.sarvam.ai/text-to-speech/ws?model=…&send_completion_event=true
header    api-subscription-key: <key>
send      {"type": "config", …sample_rate, output_audio_codec…}
send      {"type": "text",   "data": {"text": "<chunk>"}}
send      {"type": "flush"}
recv      {"type": "audio",  "data": {"audio": "<base64>"}}
recv      {"type": "event",  "data": {"event_type": "final"}}
```

**The key travels in a header, not the URL.** A key in a query string is written
to every proxy access log on the path. A test asserts the URL contains no key.

Modeled in `app/adapters/sarvam_stream.py` as an explicit state machine —
`IDLE → CONNECTING → CONFIGURED → STREAMING → COMPLETED`, with `FAILED` and
`CLOSED` branches. It opens no socket; a test monkeypatches `socket.socket`,
`create_connection` and `getaddrinfo` to explode, then drives a full cycle to
prove it.

### 3.2 Completion is an event, not a timer

pipecat emits `TTSStoppedFrame` on `event_type == "final"`, so the "bot stopped
speaking" boundary tracks the audio rather than a guessed timeout. A test asserts
that a stream which never sends `final` never reports `STOPPED` — the failure
mode that would otherwise cut a candidate off mid-word.

**`flush` is load-bearing.** Without it the server may hold the tail of an
utterance, and the last word of a question is exactly the word that matters
("…your current CTC?"). A test asserts the flush is sent.

### 3.3 Failure and disconnect

| Situation | Behaviour |
|---|---|
| Server error mid-stream | state → `FAILED`, error frame emitted |
| After a failure | `send_text` raises; **no retry within the turn** |
| Disconnect | explicit `CLOSED` |
| Next turn | a **fresh** service instance, not the failed one |

**No in-turn retry** is a deliberate choice: retrying after partial audio
duplicates what the candidate already heard. The sentence is truncated and the
conversation continues.

### 3.4 Sentence aggregation

`TextAggregationMode` defaults to `SENTENCE` when unset — pipecat's own docstring
says it buffers to sentence boundaries and adds **~200–300 ms per sentence**.
`TOKEN` streams tokens instead.

Draven uses the default, so **expect 200–300 ms of added latency before the first
audio of each sentence.** That figure is recorded in
`provider_stack.SENTENCE_AGGREGATION_LATENCY_MS` and asserted against the
manifest.

### 3.5 First-audio latency: methodology, not a measurement

**No latency was measured. No call was placed.** The method, so a future
milestone measures it the same way every time:

1. Record `t0` immediately before sending the `text` message.
2. Record `t1` at the **first** `{"type": "audio"}` message *with non-empty
   payload* — an empty frame proves nothing.
3. First-audio latency = `t1 − t0`.
4. Report the **median of ≥30 turns**, not a best case. The first turn of a call
   is cold and will be slower.
5. Report p95 alongside. A 300 ms median with a 2 s p95 is a bad experience.
6. Measure per-sentence, and add the aggregation allowance separately rather than
   folding it in invisibly.

**Why it must be measured and not assumed:** the pipeline is Sarvam WS → 24 k →
sinc resample → 16 k → linear → 8 k → µ-law, and only the Sarvam leg is visible
from outside. A number quoted without this breakdown cannot say where the time
went.

### 3.6 The silence correction

Dograh constructs the service as `SarvamTTSService(..., silence_time_s=1.0)`.
That reads as "insert one second of silence" — **and it inserts none.**

In pipecat, `silence_time_s` is trailing silence appended **after**
`TTSStoppedFrame`, applied **only** when `push_silence_after_stop=True`. That
parameter **defaults to `False`**, and Sarvam's constructor does not override it —
its `super().__init__` passes `push_text_frames`, `pause_frame_processing`,
`push_stop_frames` and `push_start_frame`, but not `push_silence_after_stop`.

```
emitted_silence_samples = 0
```

A test asserts that zero, and a second test asserts 24 000 when the flag is
turned on — so the zero is a property of the configuration, not a bug that would
pass either way.

**What this means in practice:** any silence a candidate hears between turns is
end-of-turn detection (`deepgram_flux_eot_timeout_ms = 3000`) plus synthesis
latency. **It is not Sarvam inserting a pause**, and no report should say it is.

This is the one place where reading the constructor call alone would have
produced a wrong, confident claim — "Dograh requests one second of trailing
silence" is textually what the line says and factually false.

### 3.7 Timeouts

| Parameter | Value | Effect |
|---|---|---|
| Keepalive | 20 s | an idle proxy drops the socket otherwise |
| `wait_for_user_response_timeout` | 20–30 s per node | how long the agent waits |
| `deepgram_flux_eot_timeout_ms` | 3 000 | turn-end detection |
| `final_extraction_timeout_s` | 20 | post-call extraction bound |

---

## Part 4 — What none of this proves

Stated together so the three sections cannot be read as more than they are:

1. **No audio was recorded from a person, and no ASR was run.** §8 measures text
   parsing. WER is not measurable here.
2. **No network call reached Sarvam.** §9 models the protocol from source; it
   does not exercise it.
3. **No latency was measured.** §3.5 is a method, not a result.
4. **The reference resampler is not the production resampler.** The 3.8 kHz result
   is a property of linear interpolation, and is stated as such.
5. **Telephone audio does not carry anything above ~3.4 kHz**, and the pipeline's
   own filter cuts at 3.6 kHz. No claim is made otherwise.
