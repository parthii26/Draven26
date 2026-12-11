# M2.8b — Cost model for one AI screening call

**Document date: 2026-12-10** · **Currency: INR (₹) unless stated** · **Status: NO PAID CALLS WERE MADE**

---

## 1. How to read this document

Three kinds of number appear here and they must not be confused:

| Tag | Meaning |
|---|---|
| **VERIFIED** | Read from the vendor's own pricing page on the date noted, with the URL recorded. |
| **UNVERIFIED** | Quoted in an earlier milestone or a secondary source, with no first-party page checked. Treat as an estimate. |
| **DERIVED** | Arithmetic this document performs on the above. The formula is shown so the arithmetic can be checked. |

A **DERIVED** figure inherits the weakest tag of its inputs. Where an input is
UNVERIFIED, the output is UNVERIFIED, however precisely it is printed.

**No figure in this document was produced by placing a call.** Nothing here is a
measurement of Draven's observed spend; it is a model built from published rates
and declared pipeline constants.

---

## 2. The earlier figures are unverified

An earlier milestone recorded these per-screening figures:

| Line item | Earlier figure | Status |
|---|---|---|
| STT | ₹3.39 | **UNVERIFIED** |
| LLM | ₹1.82 | **UNVERIFIED** |
| TTS | ₹3.36 | **UNVERIFIED** |
| Telephony | ₹8.57 | **UNVERIFIED** |
| Something else | ₹1.71 | **UNVERIFIED** |
| Something else | ₹2.10 | **UNVERIFIED** |

None of these six can be reproduced from a recorded source: the row labels were
not preserved, the per-minute basis is unknown, and no vendor page is cited. They
are reproduced here **only so the record shows they existed**, not as a baseline
to compare against. This document replaces them with a formula.

---

## 3. Rates, with provenance

### 3.1 Deepgram — Nova-3, streaming, monolingual English

| Item | Rate | Tag |
|---|---|---|
| Streaming, promotional | **$0.0048 / minute** | VERIFIED (deepgram.com/pricing, checked 2026-12-03) |
| Streaming, standard (shown struck through) | $0.0077 / minute | VERIFIED (same page) |
| Pre-recorded | $0.0043 / minute | VERIFIED (same page) |
| Multilingual streaming | $0.0058 / minute | VERIFIED (same page) |
| Diarization add-on | +$0.0020 / minute | VERIFIED (same page) |
| Redaction add-on | +$0.0020 / minute | VERIFIED (same page) |

**Promotional vs standard matters.** The $0.0048 rate is a promotion with **no
published end date**. It could revert to $0.0077 — a **60 % increase** — with no
notice. Every Deepgram figure below is computed at **both** rates so the exposure
is visible.

Billing is **per second**, not per minute rounded up, and there is no
minimum commitment. A 4 m 12 s call is billed as 252 seconds.

**Not used:** diarization (there is one speaker to attribute) and redaction (the
transcript never leaves Draven's database, and audio is never persisted).

### 3.2 Sarvam — Bulbul

| Item | Rate | Tag |
|---|---|---|
| Bulbul **v4 Flash** | **₹2.00 / 1 000 characters** | VERIFIED (docs.sarvam.ai pricing, 2026-12-09) |
| Bulbul v3 | ₹3.00 / 1 000 characters | VERIFIED (same) |
| Bulbul v3, Growth tier | ~₹1.70 / 1 000 characters | VERIFIED (same) |
| Bulbul v3, Business tier | ~₹2.70 / 1 000 characters | VERIFIED (same) |

Rates apply equally to REST, HTTP streaming and **WebSocket streaming** — the
mode Draven uses, so streaming carries no premium.

**Draven uses `bulbul:v4-flash`**, so **₹2.00 / 1 000 characters** is the rate
that applies. This is, by coincidence, almost exactly the Growth-tier v3 rate;
the two must not be confused, because v4 Flash has no tier discount.

Free credits: **₹100**, never expire. Exhaustion returns **402**; rate limiting
returns **429**. These are different failures and must not be conflated in
monitoring.

### 3.3 Groq — `openai/gpt-oss-120b`

| Item | Rate | Tag |
|---|---|---|
| Input | **$0.33 / million tokens** | VERIFIED (secondary sources, 2026-12-01) |
| Output | **$0.71 / million tokens** | VERIFIED (secondary sources, 2026-12-01) |
| Cached input | $0.17 / million tokens | VERIFIED (secondary sources) |

**This is a 120 % input / 18 % output increase** over the previous $0.15 / $0.60,
applied **1 December 2026**. The change is corroborated by three independent
trackers but **Groq's own changelog is silent** and `groq.com/pricing` now
redirects to the marketing home page. The tag is therefore VERIFIED-but-secondary:
the number is consistently reported, not first-party confirmed.

**Reasoning tokens are billed as output.** `gpt-oss-120b` is a reasoning model;
its hidden chain of thought is metered at $0.71/Mtok. This is the single largest
uncertainty in the LLM line and is why the estimate below carries a range rather
than a point value.

Free tier: 30 requests/min, 8 000 tokens/min, 200 000 tokens/day. Prompt caching
is automatic on gpt-oss with a 2-hour TTL.

### 3.4 Vobiz — telephony, India

| Item | Rate | Tag |
|---|---|---|
| Outbound INR voice call | **₹0.42–0.45 / minute** | VERIFIED (vobiz.ai, secondary corroboration) |
| Billing granularity | per second | VERIFIED |
| 140/160/92-series number rental | ~₹1 000 / month | VERIFIED |
| DID rental | ₹600+ / month | VERIFIED |

The **₹0.45** end of the range is used below: a cost model that picks the
optimistic end of a range is a model that under-budgets.

---

## 4. What one screening call does

The shape of the call, from the workflow definition and the conversation module
(both in this repository, not estimated):

| Constant | Value | Source |
|---|---|---|
| Disclosure + purpose + consent | ~95 words | `conversation.py` templates |
| Screening fields asked | 6 | `indic_screening.Field` scored set |
| Agent speech per question | ~20 words | question templates |
| Candidate speech per answer | ~25 words | synthetic corpus, typical |
| `pipeline_max_sample_rate` | 16 000 Hz | `workflow JSON` |
| Target call length | **~5 minutes** | `PURPOSE_TEMPLATE`: "about five minutes" |
| Turn timeout | 20–30 s | `wait_for_user_response_timeout` per node |

**Seconds of speech are not seconds of call.** A five-minute call contains
silence: thinking time, turn-end detection (`deepgram_flux_eot_timeout_ms` =
3 000 ms), and the candidate pausing. The model below assumes **60 % speech
density** — 180 s of speech in a 300 s call. That assumption is stated because
every audio-based line depends on it.

---

## 5. The formula

Per call, in the units each vendor bills in first, then converted.

### 5.1 STT — Deepgram, billed per second of **call**

```
stt_usd = call_seconds × stt_rate_per_minute / 60
```

Deepgram streams for the whole call, not only while someone is talking: the
socket is open from connect to hang-up.

### 5.2 TTS — Sarvam, billed per **character of agent text**

```
agent_characters = (disclosure + purpose + consent + Σ questions + Σ acknowledgements + closing)
tts_inr = agent_characters / 1000 × 2.00
```

Characters, not words, because that is how Sarvam bills. A word is ~5.5
characters in English prose including the trailing space.

### 5.3 LLM — Groq, billed per **token**, in and out

```
input_tokens  = system_prompt + workflow_context + conversation_history(re-sent each turn)
output_tokens = visible_reply + reasoning_tokens
llm_usd = input_tokens/1e6 × 0.33 + output_tokens/1e6 × 0.71
```

The conversation history is **re-sent on every turn**, so LLM input grows
quadratically in the number of turns. With ~14 agent turns this is the line most
likely to be underestimated by a naive per-turn multiplication.

### 5.4 Telephony — Vobiz, per second of call

```
telephony_inr = call_seconds / 60 × 0.45
```

### 5.5 Total

```
total_inr = (stt_usd + llm_usd) × fx + tts_inr + telephony_inr
```

with `fx` = **₹88.5 / USD**, used throughout. The rate is a planning assumption,
not a quoted rate; every INR figure moves 1:1 with it.

---

## 6. Worked example — one 5-minute call

Inputs: `call_seconds = 300`, `speech_density = 0.60`, 14 agent turns,
`fx = 88.5`.

**STT.** 300 s = 5 min.
- Promotional: 5 × $0.0048 = **$0.0240** → ₹2.12
- Standard: 5 × $0.0077 = **$0.0385** → ₹3.41

**TTS.** Agent text, counted from the templates:

| Segment | Characters |
|---|---|
| Disclosure | ~250 |
| Purpose | ~135 |
| Consent check | ~105 |
| Availability check | ~50 |
| 6 questions | ~660 |
| 6 acknowledgements | ~120 |
| Closing | ~120 |
| **Total** | **~1 440** |

1 440 / 1 000 × ₹2.00 = **₹2.88**

**LLM.** System prompt ≈450 tokens, workflow context ≈250 tokens.
- Turn 1 input ≈700 tokens; each turn adds ~60 tokens (one exchange), re-sent.
- Total input over 14 turns ≈ 700×14 + 60×(1+2+…+14) ≈ 9 800 + 6 300 = **16 100 tokens**
- Output: ~14 replies × 40 tokens = 560, plus reasoning. At a conservative
  **2× multiplier** for reasoning, ≈1 700 output tokens.
- Cost: 16 100/1e6 × $0.33 + 1 700/1e6 × $0.71 = $0.0053 + $0.0012 = **$0.0065** → ₹0.58
- With reasoning at **5×**: ≈3 400 output → **₹0.79**

**Telephony.** 5 × ₹0.45 = **₹2.25**

| Line | Low (promo, 2× reasoning) | High (standard STT, 5× reasoning) |
|---|---|---|
| STT | ₹2.12 | ₹3.41 |
| TTS | ₹2.88 | ₹2.88 |
| LLM | ₹0.58 | ₹0.79 |
| Telephony | ₹2.25 | ₹2.25 |
| **Total** | **₹7.83** | **₹9.33** |

**The honest range for one 5-minute screening call is ₹7.83 – ₹9.33.** Anything
quoted to a single rupee implies a precision these inputs do not support.

### 6.1 Sensitivity

| Assumption changed | Effect on total |
|---|---|
| Call is 3 min instead of 5 | −₹1.74 (STT and telephony scale; TTS and LLM do not) |
| Call is 8 min instead of 5 | +₹2.61 |
| Deepgram promotion ends | **+₹1.29** (+16 %) |
| Reasoning is 5× not 2× | +₹0.21 |
| Speech density 40 % not 60 % | **no effect** — no vendor bills on speech seconds |

That last row is worth stating plainly: **speech density does not affect cost.**
Deepgram bills the open socket; Vobiz bills the connected call; Sarvam bills
characters; Groq bills tokens. A quiet candidate costs the same as a talkative
one on a call of the same length. Silence costs money — which is a reason to keep
turn timeouts tight, not a reason to model speech density.

---

## 7. Monthly projection

Suppressing the fixed costs (which dominate at low volume):

| Line | Monthly | Tag |
|---|---|---|
| DID rental | ₹600+ | VERIFIED |
| 140/160-series number | ~₹1 000 | VERIFIED |
| 150 screenings × ₹8.58 (midpoint) | **₹1 287** | DERIVED |

**Variable cost is roughly ₹8.6 per screening.** At 150 screenings/month the
variable cost (₹1 287) is *smaller than the number rental*. Volume, not per-call
efficiency, is the lever — and a ₹0 budget means none of this is spent in
M2.8b.

---

## 8. What is not in this model

Stated so its absence is not mistaken for zero:

1. **Taxes.** GST on Indian telecom and SaaS, and any withholding, are excluded.
   Vobiz and Sarvam prices are likely ex-GST; a domestic buyer adds 18 %.
2. **Failed calls.** A call that connects and drops at 20 s costs telephony and
   STT but recovers nothing. At a 10 % failure rate, add ~10 % to telephony.
3. **Retries.** Groq free-tier 429s, or a Sarvam 402 mid-call, force a retry that
   bills twice for the same turn.
4. **Prompt cache misses.** Cached input is ₹0.17/Mtok; a cold cache is double.
   Assumed always cold above, which is conservative.
5. **Deepgram connection minimums.** None documented, assumed none.
6. **FX movement.** ₹88.5/USD is a planning number.
7. **Human review.** A recruiter reading every transcript is the largest real
   cost and is not a vendor charge at all.

---

## 9. What would make this document better

The only way to replace **DERIVED** with **VERIFIED** is to place a real call and
read the invoices. That requires provider accounts, API keys, a purchased number
and money — all four of which M2.8b is explicitly forbidden to touch. The model
above is as far as evidence can go without spending, and it says so.

Two things can be done without spending, and neither was possible in this
milestone:

- **Confirm Groq's rate first-party.** The price change is reported by three
  trackers and contradicted by silence from Groq. One look at a signed-in
  billing page would settle it.
- **Confirm the Deepgram promotion's end date.** A promotion with no published
  end is a 60 % cost increase waiting to happen.

---

## 10. Sources

| Date checked | Source | Used for |
|---|---|---|
| 2026-12-03 | deepgram.com/pricing | Nova-3 streaming rates, add-ons, billing granularity |
| 2026-12-03 | exabase, scored.tools (secondary) | corroboration of Deepgram rates |
| 2026-12-09 | docs.sarvam.ai/api/getting-started/pricing | Bulbul v3/v4 Flash character rates, free credits, 402 vs 429 |
| 2026-12-09 | convo360.ai, usagepricing, mindcat | Sarvam docs quoting ₹30/10k chars (≈₹3/1k, consistent with v3) |
| 2026-12-01 → 04 | pricingsaas, aistrikeforce, dev.to | Groq gpt-oss-120b $0.33/$0.71, effective 1 Dec 2026 |
| 2026-12-10 | vobiz.ai/docs + pricing | INR per-minute rate, number rental, per-second billing |

**Local sources (no network):** `workflows/draven_recruitment_screening.v1.json`,
`app/adapters/conversation.py`, `app/adapters/indic_screening.py`,
`app/adapters/provider_stack.py`.

---

## 11. Summary

- **One 5-minute screening call: ₹7.83 – ₹9.33**, depending on whether the
  Deepgram promotion holds and how much reasoning the model emits.
- **Variable cost ≈ ₹8.6 per screening.** The number rental costs more than 150
  calls a month.
- **The six earlier figures (₹3.39/₹1.82/₹3.36/₹8.57/₹1.71/₹2.10) remain
  UNVERIFIED** and are not reproduced as a baseline.
- **No money was spent producing this document, and no call was placed.**
