# M3.0 — Real Provider Integration Readiness

**Status: readiness complete; NOT authorised, NOT activated.**

| | |
|---|---|
| Branch | `arena/f7ef523c-draven26` |
| HEAD at inspection | `2e5af12` — "M2.9: complete mock voice screening workflow" |
| Baseline before changes | **1113 passed, 1 skipped**; ruff clean |
| After changes | **1263 passed, 1 skipped**; all 6 gates pass |
| `call_provider` | `mock` |
| `dograh_enabled` | `false` |
| `recording_enabled` | `false` |
| Activation verdict | `not_ready` |
| `may_dial` | `false` |

The deliverable of this milestone is **readiness**, not authorisation. Nothing in
this repository now places a real call, contacts a real provider, holds a real
credential, or claims encryption, consent or compliance that is not actually
implemented and tested. Where the mandate asked for something that turns out to be
impossible on the frozen stack, this report says so and points at the evidence
rather than describing a workaround that does not exist.

---

## 1. What was inspected

Verified against code, not against prior reports.

* `backend/app/adapters/` — `provider_stack.py` (558 lines), `config_layers.py`
  (427), `sarvam_stream.py` (249), `dograh_boundary.py` (1385),
  `activation_gate.py` (521), `audio_pipeline.py` (406), `disclosure_contract.py`
  (313). These already covered the provider triple, Dograh's three configuration
  layers, the audio pipeline model and the activation gates.
* Dograh **v1.53.0** source tree (`/tmp/dograh_probe/dograh-main`) — for the
  pre-consent and DTMF questions in §4 below.
* The full test suite (38 files) to establish which M3.0 requirements were already
  covered and which were not.

**Genuine gaps found.** Two, both now closed:

1. **No encryption at rest existed.** `grep -rn "Fernet\|encrypt\|decrypt\|cipher"
   app/` returned nothing. The prior credential work (`app/utils/redaction.py`,
   `test_m2_8b_credential_security.py`, 37 tests) covers *redaction* — keeping a
   secret out of a log, an API response or a `repr` — which is a different
   property from protecting the stored copy. M3.0 §6 is explicit that encryption
   must not be claimed unless it is implemented and tested, so it was implemented.
2. **Vobiz had no code representation.** It existed only as sample-rate constants
   in `audio_pipeline.py` and a cost line in `provider_costs.py`. Nothing could
   state whether a Vobiz configuration was coherent, and nothing could hold the
   §8 compliance questions in a form a test could assert on.

---

## 2. Files changed

Sixteen files, +3193 / −175. No M2.9 code, test or table was removed.

### New — credential security (§6)

| File | Lines | Purpose |
|---|---|---|
| `backend/app/security/__init__.py` | 7 | Package marker; explains why this is not an adapter. |
| `backend/app/security/credentials.py` | 330 | Fernet encryption at rest; key loading and validation; fail-closed behaviour; rotation. |
| `backend/tests/test_m3_0_credential_at_rest.py` | 301 | 37 tests. |

### New — provider readiness (§5, §8)

| File | Lines | Purpose |
|---|---|---|
| `backend/app/adapters/provider_contracts.py` | 679 | Frozen per-provider contracts, offline validators for all five providers, Vobiz compliance registry, aggregated readiness summary. |
| `backend/tests/test_m3_0_provider_contracts.py` | 454 | 63 tests, guarded by a socket-blocking fixture. |

### New — failure/fallback (§7) and consent integrity (§4)

| File | Lines | Purpose |
|---|---|---|
| `backend/tests/test_m3_0_failure_fallback.py` | 560 | 29 tests across the full failure matrix. |
| `backend/tests/test_m3_0_consent_integrity.py` | 433 | 19 tests that consent cannot be forged or skipped. |

### Modified

| File | Change |
|---|---|
| `backend/app/adapters/conversation.py` | Four-stage opening templates replacing the two-turn opening. |
| `backend/app/adapters/mock_dograh.py` | Four-stage branching simulation, refusal and wrong-person early returns, stage-3 name confirmation. |
| `backend/app/domain_enums.py` | `CallOutcome.WRONG_PERSON` + label (6 lines). No migration: `call_outcome` is `String(32)` with no `CheckConstraint`. |
| `backend/tests/test_call_workflow.py`, `test_m2_9_screening_journey.py`, `test_m2_acceptance.py` | Opening assertions updated to the M3.0 sequence — strengthened, not weakened (§7). |
| `backend/tests/test_conversation_behaviours.py` | Rewritten to the stage mandate by the prior pass; still 24 tests. |
| `backend/requirements.txt` | `cryptography==51.0.1` (the only new runtime dependency). |
| `backend/scripts/lint.sh` | Six new files added to the format gate. |

**No test was deleted, skipped, weakened, or had an assertion loosened to reach
green.** Where an assertion was rewritten it became stricter: the old tests
asserted the disclosure appeared within the first *two* agent turns; the new tests
assert it is the first turn, that the vacancy and candidate name are absent from
it, that consent is requested second, and that identity is confirmed third.

---

## 3. The opening sequence, and what it guarantees

The mandate's four-stage opening is implemented verbatim in
`app/adapters/conversation.py` and driven by `MockDograhAdapter`.

| Stage | Spoken text | Holds |
|---|---|---|
| 1 | "Hello. This is Draven, an AI recruitment assistant calling regarding a recruitment opportunity. This call is handled by an AI system, not a person. Is this a convenient time to continue?" | AI disclosure; no vacancy; no candidate name. |
| 2 | "Before we go further: the rest of this conversation would be processed by an AI assistant to record your answers. Is it all right for me to continue? You can say no, or ask me to stop at any point, and I will end the call." | Explicit permission request; the right to stop; recording never mentioned. |
| 3 | "Thank you. Am I speaking with {name}?" | Identity, only after permission. |
| 4 | "Thank you. I am calling about the {job_title} role. It should take about five minutes. I will ask a few questions and note your answers down as we go. Are you happy to start?" | First mention of the vacancy, then screening. |

* **Refusal at stage 2** → "Thank you for telling me. I will not process anything
  further…" then the call ends with outcome `ai_processing_withdrawn`, status
  `AI_PROCESSING_WITHDRAWN`, **no answers**, and the session system note records
  that permission was declined before any question was asked.
* **Wrong person at stage 3** → identity is not confirmed, the vacancy is never
  named, the call ends politely with outcome `wrong_person`. The transcript
  contains no job title and no screening question.
* **Recording** is never requested and never implied. `recording_permission` is
  ignored; a requested recording raises rather than producing an artifact.

Each stage contains exactly one question mark, so the agent never repeats a
greeting or asks two questions at once.

### A defect found and fixed while doing this

The four-stage rewrite replaced the stage-3 reply with a bare `"Yes, speaking."`,
which silently dropped the candidate's name from the transcript. That defeated the
existing wrong-name guard
(`test_the_candidate_confirms_their_own_name_not_a_hardcoded_one`) — it went from
passing to failing, which is exactly what that test exists to catch. Stage 3 now
confirms with the candidate's own first name via `_STAGE3_CONFIRMATIONS`, and the
test passes again on its own terms.

---

## 4. Pre-consent audio: the blocker, verified

**The DTMF-consent architecture the mandate prefers is not achievable with Dograh
v1.53.0 as shipped.** This was established by reading the source, not inferred.

| Claim | Evidence in the Dograh tree |
|---|---|
| STT runs before any gate | `api/services/pipecat/pipeline_builder.py` → `build_pipeline()` builds `[transport.input(), termination_funnel, stt, …]`. STT is the third processor. |
| STT is created unconditionally | `run_pipeline.py:844` — `create_stt_service(...)` for every cascade (non-realtime) call. Only the realtime path sets `stt = None`. |
| The gate cannot prevent transcription | `call_opening.py` — `OpeningInputGate` withholds `TranscriptionFrame` *after* STT has produced it. It gates forwarding, not transcription. |
| Opening audio is captured in memory regardless | `call_audio_buffer.py` — `CallAudioBufferProcessor.capture_opening_audio()` queues it on arrival, independent of the recording-upload flag. |
| There is no DTMF consent path | `ari_manager.py` handles `ChannelDtmfReceived` by **logging the digit only**; `grep` finds no DTMF handling anywhere in `providers/vobiz/` or `providers/plivo/`. Vobiz is a Plivo-compatible WebSocket transport with no DTMF on the media path. |
| There is no IVR/DTMF node type | Node types are `startCall, endCall, agentNode, globalNode, trigger, webhook, qa`. |

There is **no insertion point ahead of STT** in `build_pipeline()`, so the preferred
design — a fixed non-LLM prompt, DTMF for consent, and no audio to Deepgram until
consent is validated — cannot be built without patching or forking Dograh, or
placing an external IVR gate in front of the media stream.

### What was done instead

Nothing was faked. The honest consequences are all enforced in code and tests:

* The activation gate reports `pre_consent_processing` as **BLOCKED**, with the
  processor order quoted in the remedy. It is not "accepted with sign-off"; the
  only way to mark it passed is an explicit
  `residual_risk_accepted` argument, which is off by default and is not reachable
  from any HTTP request.
* **No configuration can claim DTMF works.** `validate_vobiz` rejects
  `dtmf_support_on_media_path: True` outright — this is the specific overstatement
  the mandate forbids.
* **No pre-consent processing is claimed to be prevented.** The mock models the
  four-stage script faithfully; it does not pretend the real pipeline would keep
  audio from STT.
* The safest behaviour is the default behaviour: providers disabled, mock adapter,
  `may_dial = false`.

### What the tests prove about consent

`test_m3_0_consent_integrity.py` (19 tests) establishes, against the real API:

* **Consent cannot be skipped.** A candidate with `unknown` or `denied` contact or
  AI-processing permission gets 403 with the specific reason. `unknown` is treated
  as *not consent*, never as implied permission.
* **Consent cannot be forged through a request.** `CallStartRequest` carries no
  in-call consent field; the OpenAPI spec carries no `consent`,
  `ai_processing_permission`, `recording_permission` or `may_proceed` body field;
  and a smuggled grant is ignored — a candidate who denied permission still gets
  403 when the request body asserts consent.
* **Do Not Contact is absolute.** It blocks even when both other permissions are
  granted.
* **Recording permission unlocks nothing.** It cannot produce an artifact and does
  not clear a block.
* **No endpoint accepts an activation key.** The published OpenAPI spec was scanned
  across all 33 paths: no request body contains `call_provider`,
  `dograh_enabled`, `may_dial` or `activate_provider`. Read models legitimately
  *report* `call_provider`, which is asserted separately as reporting-not-writing.
* **No route assigns to settings**, and the activation verdict is computed rather
  than stored, so there is no row to flip.

**Honest limitation:** because DTMF consent is impossible, the *real* pipeline
would transcribe audio spoken before consent. The mock cannot demonstrate
otherwise and this report does not claim it does. That is precisely why
`pre_consent_processing` is a hard blocker.

---

## 5. Provider readiness — all five

`app/adapters/provider_contracts.py` encodes the frozen mandate as constants,
validates each provider offline, and records what cannot be verified without an
account. `DRAVEN_STACK` and the contracts are cross-checked against each other by
test, so neither can drift alone.

| Provider | Role | Frozen configuration | Validated offline | Cannot be verified offline |
|---|---|---|---|---|
| **Deepgram** | STT | `nova-3-general`, `en-IN`, 300 ms endpointing, 16 kHz | model, language, English-only (rejects `multi`), endpointing range | account exists; key valid; model enabled; quota; real 8 kHz accuracy |
| **Groq** | LLM | `openai/gpt-oss-120b`, temperature `0.1` | model, exact temperature, numeric non-bool, range | account; key; model availability; rate limits; conversational latency |
| **Sarvam** | TTS | `bulbul:v4-flash`, `simran_en_conversation`, `en-IN`, 24 kHz, streaming | model/voice/language triple, V3-vs-V4 voice pairing, no false silence claim | account; key; voice offered on V4; character quota; quality after 8 kHz downsampling |
| **Dograh** | orchestration | v1.53.0, `pipeline` mode, config version 3, telephony = Vobiz | version, mode, config version, **no credential or URL in model settings** | instance reachable; ids exist; webhook delivery; termination works |
| **Vobiz** | telephony | 8 kHz, `audio/x-mulaw;rate=8000`, WebSocket, Plivo-compatible | sample rate, content type, transport, no DTMF claim | **lawful individual-account use (see §8)**; number type/route; KYC/DLT; carrier recording state; TRAI |

### Sarvam `silence_time_s` — the claim was overstated and is now contradicted

`silence_time_s=1.0` reads as "insert one second of silence". In pipecat 1.18.0 it
does nothing of the kind: it is a flush interval, not appended audio. This was
already recorded correctly in `provider_stack.py`
(`DOGRAH_SILENCE_TIME_IS_INERT = True`) and `sarvam_stream.py`.

M3.0 §5 requires that the claim not be overstated, so it is now enforced rather
than merely documented: a Sarvam configuration asserting
`silence_time_s_inserts_silence: True` **fails validation**, and the contract
states `false` as the frozen value.

### Dograh boundary preserved

`config_layers.py` (unchanged) already enforced Dograh's three-layer separation.
The new contract adds a second, independent check: a Dograh model configuration
carrying `api_key`, `credentials`, `base_url` or `endpoint` is rejected, and this
is tested per field. No credential is embedded in a model setting and none is
exposed to the frontend.

---

## 6. Credential security — implemented, not claimed

### What is actually implemented

`app/security/credentials.py` uses **Fernet** (AES-128-CBC + HMAC-SHA256), so
ciphertext is authenticated: a modified token fails rather than decrypting to
attacker-chosen plaintext.

| Property | Implementation | Test |
|---|---|---|
| Encryption at rest | `CredentialCipher.encrypt/decrypt`, `draven-fernet-v1:` prefix | 37 tests in `test_m3_0_credential_at_rest.py` |
| Keys **outside** the database | `DRAVEN_CREDENTIAL_KEY_FILE` names a file; loaded directly, not through `Settings` | schema scan for key-like columns; `Settings` scan |
| Key file permissions | Refuses group/world-readable files; 0600 required | parametrised over 0644/0640/0604/0660 |
| **Fail closed** on missing key | raises `CredentialStoreError`; never returns `None` and never falls back to plaintext | unset, missing file, short key, non-base64 key |
| Fail closed on invalid key | malformed key rejected at load; wrong key rejected at decrypt | both |
| Tamper detection | authenticated encryption | truncation and byte-flip cases |
| Safe replacement / revocation | `rotate(stored, new_key=…)` re-encrypts; bad replacement leaves the old value readable; rotated token no longer opens under the old key | 3 tests |
| No leakage | no key or plaintext in any exception, report or `repr`; `redacted_view` masks plaintext as `***` | 4 tests |

**Two implementation details worth recording, both found by testing:**

* `cryptography.fernet.InvalidToken` derives from `Exception`, **not**
  `ValueError` (verified on 51.0.1). An `except ValueError` handler — the
  intuitive choice — would let a wrong-key failure escape as a traceback. Both are
  caught explicitly.
* The first draft of `redacted_view` used `secret_value()`, which *unwraps* a
  `SecretStr` and returned the credential verbatim. It now uses `redact_value()`
  and a test asserts a plaintext credential is masked, not echoed.

### Honest scope

Encryption at rest protects the stored copy — the database, a dump, a backup. It
does not protect a running process that has the key loaded, and it does not
replace keeping credentials out of logs and responses, which `redaction.py` and
its 37 existing tests already cover. **No real credential exists anywhere in this
repository or its test output**, and none was requested.

`cryptography==51.0.1` is the only new dependency. It is pinned in
`requirements.txt`, and the existing dependency-manifest gate still passes.

---

## 7. Failure and fallback — the invariant holds

`test_m3_0_failure_fallback.py` (29 tests) covers the required matrix. **There is
no fallback path anywhere**: `get_call_adapter()` raises when `dograh` is selected
but misconfigured, rather than returning the simulator — a mock wearing a real
provider's badge would store `is_simulated=False` on a simulated call.

| Failure | Behaviour | Verified |
|---|---|---|
| Connection unavailable | classified retryable; call left active for reconciliation | yes |
| Invalid configuration | refused at startup / adapter selection; specific problems listed | yes |
| Auth failure (401/403) | **not retried** — retrying a bad credential triples the failure | yes (classification) |
| Rate limit (429) | transient and retryable | yes |
| Timeout | retryable with a stable `timeout` detail code | yes |
| Unexpected response | non-transient statuses returned, not guessed at | yes |
| Interrupted / ambiguous dial | `dial_may_have_happened = true`, awaiting reconciliation, **not** re-dialled | yes |
| Provider refusal | call failed outright, nothing to reconcile | yes |
| Unexpected exception | worker does not crash; attempt counted; call not buried | yes |
| Failed termination | not recorded as cancelled | yes |
| Duplicate webhook | accepted as duplicate, never 5xx (a 5xx invites a retry storm) | yes |
| Delayed / missing transcript | stays in flight, recovers on the next drain | yes |
| Safe cancellation | cancelling a queued call prevents the dial | yes |
| **Failure never switches to a real provider** | `call_provider` asserted `mock` after failure | yes |
| **Mock stays fully usable** | end-to-end mock call after a failure | yes |

---

## 8. Vobiz compliance — recorded as unresolved

The mandate requires written confirmation before any real call. Six questions are
encoded in `VOBIZ_COMPLIANCE_QUESTIONS`, and **all six are unconfirmed**:

1. May an individual (non-enterprise) account lawfully provision Indian outbound calling?
2. Which number type and route is permitted (mobile / landline / virtual / CLI series)?
3. What KYC and DLT registration applies, and to which number types?
4. What are the carrier-side recording defaults and consent controls on this account and trunk?
5. What TRAI requirements apply to outbound AI-voice calls, including disclosure of automated calling?
6. Is recruitment screening a permitted use case on this account and route?

They cannot be marked resolved by configuration. `compliance_status()` reports
`0 / 6`, `all_resolved: false`, `blocked: true`, and — deliberately —
`authorises_calling: false` **even when every question is passed a written
reference**, because a reference proves a conversation happened, not that the
other gates passed. No live call, account, number or subscription was created.

---

## 9. Gates — exact before and after

| Gate | Before (HEAD `2e5af12`) | After |
|---|---|---|
| pytest | **1113 passed, 1 skipped** | **1263 passed, 1 skipped** |
| ruff check | clean | clean |
| ruff format --check | clean | clean (6 new files added to the gate) |
| dependency manifest | pass | pass |
| frontend typecheck | pass | pass |
| frontend build | pass | pass |
| `backend/scripts/lint.sh` | — | **All gates passed** |

The 150 added tests: 63 provider contracts, 37 credential at rest, 29 failure and
fallback, 19 consent integrity, and 2 added to the conversation-behaviour suite by
the previous pass. The single skip is the pre-existing opt-in PyPI check
(`DRAVEN_CHECK_PYPI=1`), unchanged.

Frontend lint remains **not configured** — there is no ESLint config in the
repository, so there is no gate to report. Typecheck and build cover it.

Final state, verified by running it: `call_provider = mock`,
`dograh_enabled = false`, `recording_enabled = false`, verdict `not_ready`,
`may_dial = false`, no provider activated.

---

## 10. Remaining blockers before a real call

Ordered by whether they can be closed by engineering or need the outside world.

**Needs external confirmation or a product decision**

1. **Pre-consent audio (hard).** Dograh v1.53.0 transcribes before any gate and has
   no DTMF path. Requires patching or forking Dograh, or an external IVR gate —
   neither is authorised in this milestone.
2. **Vobiz lawful use (hard, §8).** All six questions unresolved.
3. **India eligibility, media anchoring, consent-to-contact, human approval**
   (four of the **five** gate items still `UNVERIFIED` — this line originally
   said "the four gate items", undercounting the gate set by one. Call
   termination is the fifth; see `M3_0_1_SECURITY_CONSENT_CLOSURE_REPORT.md` §4,
   where the count is now derived from `evaluate_activation()` and checked
   against the report by a test).
4. **Disclosure contract.** No workflow has been built to emit the disclosure
   signal into a field the source returns, so every call currently resolves to
   `UNKNOWN`.
5. **Recording suppression at the carrier.** Unverified by design — a setting is
   not evidence.

**Closable by engineering once the above permit it**

6. A real Dograh workflow, agent and telephony configuration ids.
7. Live webhook signature verification against the instance.
8. Real termination and reconciliation against a real run.
9. A key file provisioned and a first credential encrypted — the code is ready and
   tested; no key exists.

---

## 11. Readiness decision

**Not ready to place a real call. Ready for the next engineering step.**

What is now true:

* The four-stage disclosure and consent sequence is implemented and tested,
  including refusal, wrong-person and successful-screening paths.
* Provider configuration for all five providers is frozen, validated offline and
  cross-checked against a second source of truth.
* Credentials can be encrypted at rest with keys outside the database, failing
  closed on every bad-key path — implemented and tested, not claimed.
* The failure matrix is covered, and no failure can silently activate a provider.
* Consent cannot be forged, skipped or reached through a frontend request.
* The pre-consent blocker is documented honestly with quotable evidence, and no
  configuration can overstate it.
* The mock screening workflow remains fully functional and is the default.

What is deliberately **not** true, and must not be reported as if it were:

* No provider is activated. No call is placed. No credential, account, number or
  subscription exists.
* The real pipeline would process audio before consent. This milestone makes that
  impossible to overlook; it does not make it impossible.
* Vobiz compliance is unresolved and cannot be resolved from inside this codebase.

Activation requires explicit authorisation, the pre-consent decision, and written
compliance confirmation — in that order.
