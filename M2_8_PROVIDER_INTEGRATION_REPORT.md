# M2.8 — Groq + Sarvam + Deepgram Provider Integration

**Date:** 2026-12-10
**Branch:** `arena/f7ef523c-draven26`
**Verdict: NOT READY** — the provider stack is configured and locally proven; nothing is activated, no credential exists, and no call may be placed.

---

## 1. What was asked, and what was done

The task was to prepare the existing Dograh workflow to run **Deepgram STT → Groq LLM → Sarvam TTS**, verify the three integrations against the real source, and stop before enabling credentials.

Done:

| Requirement | Where it is satisfied |
|---|---|
| Inspect Dograh v1.53.0 provider integrations | §2 — read from source, file-by-file |
| Exact model names, API config, env vars | §3, §4 |
| Deepgram English compatibility | §3.1 |
| Groq compatibility with Dograh's LLM interface | §3.2 |
| Sarvam English voices, streaming, audio format | §3.3 — **streaming verified; earlier draft was wrong** |
| Complete pipeline verified | §5 |
| Latency, timeout, error handling | §6 |
| Preserve async lifecycle, webhooks, transcript ingestion | §8 — tested |
| Preserve disclosure, consent withdrawal, recording safeguards | §8 — tested |
| Credentials and costs | §4, §7 |
| Vobiz kept separate | §5.4, tested |
| Integration tests with local mocks | 90 new tests, §9 |
| Remaining live-calling blockers | §10 |

Code added:
- `backend/app/adapters/provider_stack.py` — verified constants, validation, three-layer config emitters.
- `backend/app/adapters/provider_costs.py` — derived cost model with named assumptions.
- `backend/tests/test_m2_8_provider_stack.py` (67 tests).
- `backend/tests/test_m2_8_workflow_config.py` (23 tests).
- `workflows/draven_recruitment_screening.v1.json` — `configurations` block added.

**767 tests pass, 0 fail, 0 skip (6 source-comparison tests skip only if the Dograh tree is absent). `tsc --noEmit` 0. `npm run build` 0.**

---

## 2. Verified against Dograh v1.53.0 source

v1.53.0 (`dograh-v1.53.0`, released 2026-11-30) is the latest release; nothing newer. Everything below was read from the tree, not from documentation.

| Fact | File |
|---|---|
| Provider registry, model lists | `api/services/configuration/registry.py` |
| Deepgram models, languages, endpointing | `api/services/configuration/options/deepgram.py` |
| Sarvam models, voices, languages | `api/services/configuration/options/sarvam.py` |
| Service construction (streaming vs not) | `api/services/pipecat/service_factory.py` |
| Three-layer config schema | `api/schemas/model_connections.py`, `ai_model_configuration.py` |
| Fallback policy | `api/schemas/llm_fallback.py` |
| Telephony audio format | `api/services/telephony/providers/vobiz/provider.py` |

### 2.1 The architecture that matters most

Dograh splits configuration into three layers, and **pydantic enforces the split**. This is the single most important thing to get right, because getting it wrong only fails at activation.

| Layer | Contains | Table |
|---|---|---|
| `provider_connections` | `api_key`, `base_url` | `provider_connections` |
| `model_configurations` | `model`, `language`, `voice`, `temperature`, `endpointing_ms` | `model_configurations` |
| workflow override | `provider_connection_uuid` + optional settings | in the workflow |

`ServiceSettings.reject_connection_fields` raises if `api_key`, `credentials`, `base_url` or `provider` appears in a settings layer. So a workflow **cannot** carry a credential — the schema forbids it. `provider_stack.to_workflow_override()` emits this shape and `cross_layer_problems()` asserts nothing leaks.

**Finding worth flagging: `provider_connections.credentials` is a plain `JSON` column with no at-rest encryption.** There is no encryption utility anywhere in `api/`; the one "Encrypted credential data" comment belongs to webhook credentials, a different table. Provider API keys are stored in plaintext in the database. Treat the Dograh database as a secret store.

---

## 3. The three integrations

### 3.1 Deepgram STT

| Item | Value |
|---|---|
| Models | `nova-3-general`, `nova-3-medical`, `flux-general-en`, `flux-general-multi` |
| **Chosen** | **`nova-3-general`** |
| Language | `en` … **`en-IN`** ✓ chosen |
| Endpointing | `DEEPGRAM_DEFAULT_ENDPOINTING_MS = 100`, clamped 10–2000; **set to 300** (§6) |
| Base URLs | global, `api.eu.`, `api.au.` — **no India endpoint** |
| Config class | `DeepgramSTTConfiguration` |

English transcription is confirmed compatible, including `en-IN`. Two caveats:

- **`flux-general-en` accepts only `"en"`.** Dograh's own `model_options` restricts it: `"flux-general-en": ("en",)`. Passing `en-IN` is not valid.
- **No India processing region.** Audio from Indian candidates is processed in the US (default), EU, or AU. Under DPDP that is a cross-border transfer. `provider_stack` records the base URL explicitly rather than letting it default silently.

### 3.2 Groq LLM

| Item | Value |
|---|---|
| `GROQ_MODELS` | **exactly one entry: `openai/gpt-oss-120b`** |
| Class default | `openai/gpt-oss-120b` |
| `temperature` | `temperature_field("groq", 0.1)` — default 0.1 |
| Custom models | `allow_custom_input: True` — other identifiers are passed through unvalidated |
| Service | `GroqLLMService(OpenAISpokenToolCallMixin, BaseGroqLLMService)` |
| Streaming | **yes** — Groq's pipecat service is a streaming LLM, not a buffered one |

Compatible with Dograh's LLM interface: Groq uses pipecat's native `GroqLLMService`, wrapped only to add spoken-tool recovery, exactly as OpenAI and other providers are. `enable_direct_mode` is passed, so the fallback race works (§6.3).

Only one model is offered, so there is no model choice to make. **A custom identifier is accepted by Dograh and fails at pipeline start, not at config time** — `provider_stack.warnings()` says so rather than blocking it.

### 3.3 Sarvam TTS — and a correction

| Item | Value |
|---|---|
| Models | `bulbul:v3`, `bulbul:v4-flash` |
| **Chosen** | **`bulbul:v4-flash`**, voice **`simran_en_conversation`** |
| Language | `en-IN` ✓ maps to pipecat `Language.EN` |
| V3 voices | 39 bare names (`shubh`, `aditya`, …) — multilingual, no language in the name |
| V4 voices | `name_lang_style`, e.g. `simran_en_conversation` |

**Correction to the brief.** The task asked to "confirm Sarvam English voice availability, streaming support, audio-format compatibility." English voices: yes — 62 of the 224 V4 voices carry `_en_`, and all 62 are in `SARVAM_V4_ENGLISH_VOICES`. But:

1. **Sarvam TTS is a true streaming service — and an earlier draft of this report said the opposite.** `SarvamTTSService(InterruptibleTTSService)` → `WebsocketTTSService`, endpoint `wss://api.sarvam.ai/text-to-speech/ws`, native output **24 kHz**. The claim that it "synthesises per sentence" was wrong and has been corrected.

   The real latency constraint is different, and it comes from pipecat rather than Sarvam: **text is aggregated to sentence boundaries before synthesis.** `text_aggregation_mode` defaults to `SENTENCE` when left None, and Dograh does not pass it. So the first word waits for the first sentence boundary — roughly **200–300 ms per sentence by pipecat's own documentation**. `TextAggregationMode.TOKEN` would stream tokens straight through, but Dograh's factory does not expose it.

   Two further findings from the same read:
   - **Dograh's `silence_time_s=1.0` is inert.** It only applies when `push_silence_after_stop=True`, which defaults to `False` and which Sarvam's constructor does not set. Harmless, but not a behaviour to budget around.
   - **pipecat is not pinned.** `requirements.txt` pins only `tuner-pipecat-sdk==0.3.1`, an observability SDK whose sole constraint is `pipecat-ai>=1.0.0`. Version-specific behaviour verified here is against **1.18.0** (latest on PyPI, 2026-12-10) and can drift.
2. **Voice and model are a matched pair.** Pipecat's own docstring for V4 Flash says the v3 speaker names are not accepted, and vice versa. Dograh's own default pairs `bulbul:v3` with `shubh`; the factory picks `shubh_enhi_ads` when the model is V4. So `ProviderStack.problems()` validates the pair, and the dataclass defaults are a coherent pair rather than two independent defaults. *(An early version of this code had exactly that bug — V3 model, V4 voice — and the tests caught it.)*
3. **Audio-format compatibility: compatible, but lossy.** See §5.3. Vobiz is 8 kHz µ-law narrowband; the pipecat pipeline caps at 16 kHz. Wideband Sarvam output is resampled twice before the candidate hears it.

Also present but unused: `SARVAM_STT_MODELS` (`saarika:v2.5`, `saaras:v3`) and `SARVAM_LLM_MODELS` (`sarvam-105b-conversations`, `sarvam-105b`). The source comment notes `sarvam-30b` was withdrawn and broke runs — a concrete reason to pin model identifiers and test them rather than trust them.

---

## 4. Credentials required

**There are no environment variables for these three providers.** Verified: `DEEPGRAM_API_KEY` appears only in `evals/` test harnesses, never in the service path. Provider keys are entered per-organisation and stored in `provider_connections.credentials`.

| Provider | Credential | Where it goes | Notes |
|---|---|---|---|
| Deepgram | API key | `provider_connections.credentials.api_key` | plus `connection_settings.base_url` |
| Groq | API key | `provider_connections.credentials.api_key` | no connection settings |
| Sarvam | API key | `provider_connections.credentials.api_key` | no connection settings |
| Vobiz | Account SID / auth token / caller ID | separate integration | **out of scope, kept separate** |

Operational notes:
- One connection per provider; a workflow pins a `provider_connection_uuid` per service.
- Keys are masked as `***` on read; writes containing `***` are rejected, so a masked value cannot be re-submitted as a real one.
- Credential pools (lists) are supported.
- **Plaintext at rest** (§2.1). Set database access control and backups accordingly.
- Onboarding a new key: `validate_provider_connection_credentials` checks it against a live provider **before** storing it. That check is an outbound provider call — which is precisely why this milestone stops here.

**Not supplied:** no account created, no key obtained, no key entered, no call made. `workflows/draven_recruitment_screening.v1.json` contains only `<DEEPGRAM_API_KEY>`-style placeholders, and a test fails if a real UUID or secret appears.

---

## 5. The proposed workflow configuration

### 5.1 The stack

```
Deepgram nova-3-general (en-IN, endpointing 300 ms)
        → Groq openai/gpt-oss-120b (temperature 0.1)
        → Sarvam bulbul:v4-flash (simran_en_conversation, en-IN)
```

Recorded in `workflows/draven_recruitment_screening.v1.json` under `configurations`, in all three layers. `test_m2_8_workflow_config.py` asserts the file and the code constants agree field-by-field, so the JSON cannot drift from the validated values.

### 5.2 Why these choices

| Choice | Reason |
|---|---|
| `nova-3-general` over Flux | Flux needs `en` or `multi`, not `en-IN`. Nova-3 gives explicit Indian-English. Flux costs more. Flux is the better long-term choice **if** `en` proves sufficient. |
| `en-IN` over `multi` | Auto-detect is slower and can flip language mid-call. The candidate pool is Indian. |
| `gpt-oss-120b` | The only model in `GROQ_MODELS`. No decision available. |
| `bulbul:v4-flash` over `v3` | 33% cheaper per character (₹2.00 vs ₹3.00/1k) and — on an 8 kHz line — no audible quality loss. |
| `simran_en_conversation` | A conversational English voice, not narration or ads. Screening is a conversation. |
| temperature 0.1 | Dograh's default for Groq; screening needs consistency, not creativity. |

### 5.3 The 8 kHz constraint — the thing most likely to disappoint

```
Sarvam synthesises wideband (≥16 kHz)
    → pipecat resamples to ≤16 kHz  (PIPELINE_MAX_SAMPLE_RATE, "limited to 16kHz maximum to support VAD")
        → Vobiz resamples to 8 kHz µ-law  (audio/x-mulaw;rate=8000)
```

Everything above 4 kHz is discarded. Consequences, stated plainly:

- Paying for a premium wideband voice buys nothing on this transport.
- Indian-English **names and numbers** — the highest-risk content in a screening call — are exactly what narrowband degrades. `simran_en_numbers` is available as a V4 voice if that turns out to matter, and Deepgram `keyterm` prompting can be set to candidate names.
- The 300 ms endpointing choice is partly a response to this: on an 8 kHz line, short pauses are more likely to read as turn ends.

### 5.4 Vobiz stays separate

Vobiz appears only in `configurations.transport`, never in the model configuration. Tested: `test_vobiz_is_not_a_service_in_the_model_configuration`.

---

## 6. Latency, timeout and error handling

### 6.1 Budget

No provider call was made, so **these are structural estimates, not measurements**. Every number below is either a verified Dograh default or an explicitly-labelled choice.

| Stage | Component | Figure | Source |
|---|---|---|---|
| Caller stops speaking → transcript | Deepgram endpointing | **300 ms** | Draven choice (Dograh default 100) |
| Transcript → first LLM token | Groq | unmeasured | — |
| LLM → first audio *starts* | Sarvam WebSocket, sentence-aggregated | **200–300 ms** of aggregation before synthesis begins | pipecat 1.18.0 default |
| Sarvam first audio at the API | `bulbul:v4-flash` | under 250 ms *claimed* by Sarvam | **unverified** — no call made |
| Audio → earpiece | 24 kHz → 16 kHz → 8 kHz | unmeasured | — |
| **End-to-end** | | **unmeasured** | needs a call |

The sentence-aggregation line is the one that changes the arithmetic. It is a fixed
cost added to *every* turn, it applies before Sarvam is even contacted, and it is
not configurable through Dograh.

### 6.2 Why endpointing is 300 ms, not 100

At 100 ms, "I have… five years" is split into two turns and the model answers the first half. That is worse on narrowband audio. 300 ms is still inside a natural conversational gap. **This is a Draven tuning choice, not a Dograh default**, and `ENDPOINTING_RATIONALE` says so in code.

### 6.3 Error handling that exists

| Mechanism | Verified behaviour |
|---|---|
| **LLM fallback** | `FallbackPolicy` v1; conditions `no_output` (default **1500 ms**, range 100–10000) and `error`; max 2 rules, one per condition. Requires a non-Dograh primary LLM — Groq qualifies. |
| **Flux EOT backstop** | `eot_timeout_ms` 3000 (500–60000); `eot_threshold` 0.7; `eager_eot_threshold` 0.5, must be ≤ `eot_threshold`. Nova does not use these. |
| **Final extraction** | 20 s bound on the closing variable extraction. |
| **Termination funnel** | 20 s grace, then cancel. |
| **Interruption** | `should_interrupt=False` on Deepgram and Sarvam — a `UserAggregator` handles it. Not a per-provider setting. |

### 6.4 Error handling that does not exist

- **No STT fallback.** The `FallbackPolicy` type is LLM-only (`llm_fallback`). A Deepgram outage ends the call. No second STT provider is configured.
- **No TTS fallback.** Same. A Sarvam outage ends the call.
- **`llm_fallback.rules` is intentionally empty.** Naming a target requires a verified fourth provider and its own `provider_connection_uuid`. Leaving it empty is the honest state; filling it with an unverified provider would be worse than having none.

**Recommendation, not implemented:** if Deepgram or Sarvam outage tolerance matters, that is a separate milestone requiring a second verified provider for each. Do not assume the LLM fallback covers speech.

---

## 7. Cost

Derived by `provider_costs.py`, not typed by hand. Rate basis dated **2026-12-10**; `USD_TO_INR = 88`.

### 7.1 Rates used

| Component | Rate | Note |
|---|---|---|
| Deepgram Nova-3 streaming | **$0.0077/min** (regular) | listed at $0.0048 *promotional*, no end date published |
| Groq `gpt-oss-120b` | **$0.33 in / $0.71 out** per 1M tokens | **raised 2026-12-01** from $0.15/$0.60 |
| Sarvam `bulbul:v4-flash` | **₹2.00** / 1k chars | excl. GST |
| Sarvam `bulbul:v3` | ₹3.00 / 1k chars | excl. GST |
| Vobiz | ₹0.42/min | **separate** |

Two traps worth naming. **Groq's price changed three days before this report** — any figure from November is 2.2× too low on input. And **Deepgram's headline rate is promotional**; budgeting on it understates STT by 38%. Both are defaults in `CallProfile`, and two tests assert the promo-vs-regular gap and the dated Groq rates.

### 7.2 Per-call cost — 5-minute screening

Assumptions: 5 min, agent speaks 40%, 14 char/s, 60k input tokens, 1.2k output.

| Component | ₹ |
|---|---|
| Deepgram STT | 3.39 |
| Groq LLM | 1.82 |
| Sarvam TTS | 3.36 |
| **Model total (ex-GST)** | **8.57** |
| per minute | 1.71 |
| with 18% GST | 10.11 |
| Vobiz (separate) | 2.10 |
| **All-in** | **10.67** |

Split: STT 40%, TTS 39%, LLM 21%. **Speech is 79% of the model cost.**

### 7.3 Sensitivities

| Change | Effect |
|---|---|
| Agent talks 60% not 40% | +₹1.68 TTS — 92% of the whole LLM line |
| `bulbul:v3` instead of v4-flash | ₹8.57 → ₹10.25 |
| Deepgram at promo rate | ₹8.57 → ₹7.29 (understates) |
| `flux-general-en` instead of Nova-3 | STT ₹3.39 → ₹2.86 |

**The lever is script length, not model choice.** A 20-point reduction in agent talk time recovers almost exactly what switching the LLM would — and neither matters as much as call duration.

### 7.4 Volume (model cost, telephony separate)

| Calls/month | Model ₹ | Telephony ₹ |
|---|---|---|
| 100 | 857 | 210 |
| 1,000 | 8,570 | 2,100 |
| 10,000 | 85,700 | 21,000 |

Excludes the ₹1,000/month 140/1600-series rental (fixed, not per call). GST: a GST-registered Indian business can generally claim input credit, so ex-GST is the real cost; without registration, add 18%.

---

## 8. Safeguards preserved

The task requires that async lifecycle, webhook reconciliation and transcript ingestion are not regressed, and that disclosure, consent withdrawal and recording safeguards hold. A provider integration is exactly the change that could look like progress without moving a gate.

| Check | Result |
|---|---|
| Full suite | **767 passed**, 0 failed, 0 skipped (677 before + 90 new) |
| `tsc --noEmit` | exit 0 |
| `npm run build` | exit 0 |
| Activation verdict | **still `NOT_READY`** |
| `may_dial` | **`False`** |
| Blocked gates | unchanged: `disclosure_contract`, `pre_consent_processing`, `recording_suppression`, `in_memory_audio` |
| Unverified gates | unchanged: `call_termination`, `india_eligibility`, `media_anchoring`, `consent_to_contact`, `human_approval` |
| `MockDograhAdapter` | still default |
| Contract field names | unchanged and asserted |
| Non-consent mock emission | unchanged |

Five tests enforce this directly: a fully-configured, validated, priced provider stack still yields `NOT_READY` and `may_dial is False`; the blocked-gate set is unchanged; and the activation state must not mention `groq`, `sarvam`, `deepgram`, `bulbul` or `nova-3` — if anyone wires provider configuration into the gate, that test fails and the change has to be argued rather than slipped in.

**A configured stack is not a demonstrated one.** Nothing here moves a gate.

---

## 9. Tests

90 new tests.

**`test_m2_8_provider_stack.py` (67)** — the chosen stack is valid and warning-free; emitted config matches the v3 pipeline spec; no secret in any settings layer; drift guards (Flux/Nova naming, V4 voice convention, `flux-general-en` English-only, Groq default is offered); interaction checks (V4 voice on V3 model, unmapped language silently going Hindi, unknown model, out-of-range temperature); an unlisted Groq model **warns but does not block**; **no network** — socket creation is monkeypatched to raise, and the modules are AST-checked to import no HTTP client; cost arithmetic (breakdown sums to total, GST exact, promo understates, V4 is a third cheaper, speech dominates, cost scales with length, telephony stays separate); safeguards (§8).

**A fourth error was caught by reading the dependency source rather than by a test.** The report initially claimed Sarvam TTS was a buffered, per-sentence service. It is a WebSocket streaming service; the sentence buffering is pipecat's text aggregation, one layer up. `TestPipecatBehaviour` (6 tests) now pins the corrected facts — streaming, the real aggregation constraint, the 200–300 ms figure, the 24 kHz native rate, the inert `silence_time_s`, and the unpinned pipecat version — so the report and the code cannot drift back apart.

Why the tests did not catch it: the claim was about a *transitive* dependency, and the first suite only checked Dograh's own source. Verifying it meant downloading `pipecat-ai` from PyPI and reading `services/sarvam/tts.py`, which is what should have been done before writing the sentence the first time.

Three further tests failed on first run and all three were **real**:

1. `ProviderStack()` defaulted to a V3 model with a V4 voice — a mismatched pair that would have failed at pipeline start.
2. A cost claim ("a verbose script costs more than the whole LLM line") was arithmetically false: ₹1.68 vs ₹1.82.
3. **The V4 English voice list was wrong — 31 of 62 entries, and one (`simran_hi_interview`) is not a V4 voice at all.** It was hand-copied from the source; it is now generated from it.

(3) is the important one, because it shows the limits of the first version of these tests. They checked *conventions* (does an `_en_` voice follow `name_lang_style`?) which passed happily on an incomplete list. The list is now derived, and a second layer of tests parses `options/sarvam.py`, `options/deepgram.py` and `registry.py` directly and compares the sets — skipping loudly with a reason when the source tree is absent, so a green suite never implies a check that did not run. **A convention check confirms shape, not completeness; only comparison against the source confirms completeness.**

The code and the claims were corrected in every case, not the tests relaxed.

**`test_m2_8_workflow_config.py` (23)** — the workflow JSON agrees with the code constants field-by-field; every secret is a placeholder; no live UUID; no credential in a settings layer; still marked DRAFT; `_unsupported_requirements` still lists all four; Vobiz only in `transport`; fallback honestly empty; **plus 6 direct source-comparison drift tests** (Sarvam V4 English voices, TTS models, Sarvam languages, Deepgram models, Deepgram `en-IN`, Groq models) that parse the Dograh tree itself.

**Local mocks only.** No provider SDK is imported, no socket is opened, no credential exists. The "mocks" here are the source-derived constants themselves — which is the strongest available proof short of an account.

---

## 10. Remaining blockers to a live call

Nothing in §1–§9 changes this list. It is M2.7's list, with the provider layer now moved from "unverified" to "configured and locally proven" — which is not the same as "done".

### Blocking (must be true before any call)
1. **Disclosure contract not demonstrated.** Built, but no call has shown the clause spoken before the first question and the field populated.
2. **Pre-consent processing not solvable in v1.53.0.** STT sits ahead of the consent gate; audio is buffered regardless. Needs an explicit accepted residual risk with sign-off, or an out-of-band consent step. **Not implementable as specified.**
3. **Recording suppression not verified.** `ENABLE_CALL_RECORDING_UPLOAD=false` skips only the WAV upload; the transcript still uploads, and the Vobiz trunk recording setting is unverified.
4. **In-memory audio buffering is unconditional.** Turning off recording does not mean nothing was captured.

### Unverified
5. **Call termination** — the `end_call` tool does terminate, but it is model-invoked; prompt compliance untested.
6. **India eligibility** — KYC, owned caller ID, DLT.
7. **Media anchoring** — a non-India host fails with "Violates Media Anchoring".
8. **Consent to contact** — owner's number only for a first test.
9. **Human approval** — none given.

### New, specific to this stack
10. **No credential exists and none may be created in this milestone.** Activating requires an outbound validation call to each provider.
11. **No India processing region for Deepgram** — cross-border transfer under DPDP; needs a documented basis.
12. **Provider keys are plaintext at rest** in `provider_connections.credentials`.
13. **No STT or TTS failover.** Only the LLM has a fallback, and its rules are empty.
14. **Latency is unmeasured end-to-end.** Every figure in §6.1 is structural.

---

## 11. What was not done, deliberately

No provider account, no API key, no credential entered, no outbound call to Deepgram, Groq, Sarvam or Vobiz, no number purchase, no deployment, no public tunnel, no recording, no real call, no push. `MockDograhAdapter` remains the default. Vobiz was not touched beyond confirming it stays out of the model configuration.

**Awaiting approval before enabling any provider credential.**
