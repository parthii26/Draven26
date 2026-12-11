# M2.8b — Provider security, reproducibility & audio quality hardening

**Branch `arena/f7ef523c-draven26`** · **Base `42fead4`** · **Date 2026-12-10**

**Status: COMPLETE. No provider was activated. No call was placed. No money was spent.**

---

## 1. What this milestone was, and what it was not

**A hardening milestone.** It made credential handling safe, made the dependency
record checkable, modelled the audio path, measured Indian-English *text parsing*,
and corrected a false claim about silence — all without touching a live provider.

**It was not provider activation.** Every safety property is unchanged:

| Property | Value |
|---|---|
| Default adapter | `MockDograhAdapter` |
| `call_provider` | `mock` |
| `dograh_enabled` | `False` |
| Activation verdict | `not_ready` |
| `may_dial` | `False` |
| Blocked gates | `disclosure_contract`, `in_memory_audio`, `pre_consent_processing`, `recording_suppression` |
| Unverified gates | `call_termination`, `consent_to_contact`, `human_approval`, `india_eligibility`, `media_anchoring` |

**No provider account was created. No API key was generated, requested, entered or
changed. No outbound provider call was made. `may_dial` was never set true.**

---

## 2. Baseline (recorded before any change — `M2_8B_BASELINE_REPORT.md`)

| Gate | At `42fead4` |
|---|---|
| pytest | **767 passed**, 0 failed, 0 skipped, 61 s |
| ruff (no config) | **800 findings** — meaningless without a configured rule set |
| Genuine defects | **3 × F811** (`app/schema.py:98`, `:145`, `tests/test_m2_acceptance.py:518`) |
| tsc `--noEmit` | 0 errors |
| `next build` | success |
| Frontend lint | **no config exists** |
| Interpreter | sandbox 3.11.2, project target 3.12.10 |

---

## 3. Results

| Gate | Before | After |
|---|---|---|
| **pytest** | 767 passed | **1 082 passed, 1 skipped** |
| **ruff check** (configured) | 800 unconfigured | **0 — All checks passed** |
| **ruff format --check** | n/a | **14/14 M2.8b files formatted** |
| **tsc --noEmit** | 0 | **0** |
| **next build** | success | **success** |
| **frontend lint** | absent | **still absent — no config, not faked** |

The skip is one opt-in network test in the dependency suite; it states why it
skipped when it does.

**316 new tests** across eight files:

| File | Tests |
|---|---|
| `test_m2_8b_audio_pipeline.py` | 56 |
| `test_m2_8b_indic_screening.py` | 54 |
| `test_m2_8b_credential_security.py` | 54 |
| `test_m2_8b_config_layers.py` | 48 |
| `test_m2_8b_frontend_exposure.py` | 30 |
| `test_m2_8b_regression.py` | 29 |
| `test_m2_8b_sarvam_streaming.py` | 27 |
| `test_m2_8b_dependencies.py` | 18 |

**Not one existing test was deleted or weakened.** The only changes to pre-existing
tests were to fix genuine defects the new gates exposed (§6).

---

## 4. §5 — Credential security

### Findings

1. **`Settings` leaked both secrets in `repr`, `str` and `model_dump`.** Demonstrated
   against the real class before any change. Harmless on the day (no key exists),
   a disclosure the day one did.
2. **Three redaction implementations had diverged.** `audit.py`, `events.py` and
   `dograh_boundary.py` each had its own; one treated `keyterm` as secret,
   destroying the search key of every audit record.

### Remediation

| Change | Effect |
|---|---|
| New `app/utils/redaction.py` | One authority; imports nothing from `app` |
| Both secrets → `SecretStr` | `repr`/`str`/`model_dump`/`dump_json` render `**********` |
| Single `secret_value()` unwrap | Tolerates a monkeypatched plain `str` |
| Three sites delegate | Divergence impossible |
| `api-key` added to markers | The `X-API-Key` header Dograh uses was missed |
| `key` removed from markers | It made `keyterm` secret and broke audit search |

**Correction made mid-implementation:** the first marker list contained bare
`key`, which redacted the audit record's `keyterm` field. The test caught it.

### At-rest encryption: investigated, deliberately not implemented

**There are no credentials in Draven's database** — `app/models.py` has no
credential column of any kind. Encrypting them would encrypt an empty set, and a
scheme that has never held a real value has never exercised its "fail safely on a
missing key" path.

The constraints for when it *does* matter are recorded in
`M2_8B_CREDENTIAL_SECURITY.md` §7: authenticated encryption, key outside the DB,
failure as refusal with no plaintext fallback, read-then-write migration.

### Verified

54 credential tests, 30 exposure tests, 48 config-layer tests. The database file
and `backups/` are git-ignored and contain no secrets, checked.

---

## 5. §6 — Pipecat version and the pin decision

| Question | Answer |
|---|---|
| Exact tested version | **`pipecat-ai` 1.18.0** |
| Does Draven own the dependency? | **No** — Draven → Dograh → `tuner-pipecat-sdk` → pipecat |
| Should Draven pin it? | **No** |
| Does Dograh pin it? | **No** — pins only `tuner-pipecat-sdk==0.3.1`, whose sole pipecat constraint is `>=1.0.0` |

**The finding:** Dograh ships **no lockfile** for the pipecat chain, and
`pipecat-ai>=1.0.0` is an open floor with **no ceiling**. A build today and a
build next month resolve different versions, and a future major reaches Dograh
unconstrained. The `tuner-pipecat-sdk` shims for pipecat `<1.9` and `<1.12` show
the API has broken across 1.x before.

**Pinning it in Draven would not fix that** — Draven's `requirements.txt` does not
constrain the Dograh image's environment.

**What was built instead:** `dependency-manifest.json` records every version and
every verified source fact; `verify_dependencies.py` checks it against PyPI and
installs nothing; and 18 tests assert the manifest **equals the code**, so bumping
a constant without updating the record fails the suite.

---

## 6. §12 — Lint: what was actually found

The unconfigured 800 was not a quality signal. A configured rule set was chosen
(F, E4/E7/E9, B, BLE, C4, SIM, I, RUF100), and the project made to pass it
honestly: **0 findings**.

**Real defects the process exposed:**

| Defect | Site | Nature |
|---|---|---|
| Dead `dial_state` computation | `dograh_boundary.py:1241` | Computed, never read, recomputed 32 lines later |
| Dead `recording_permitted` | `calls.py:304` | Read like a safety gate, checked by nothing |
| Imports stranded after a function | `test_excel.py` | A genuine structural mistake |
| Duplicate `CallWorker` import | `test_m2_acceptance.py:518` | Shadowed the first binding |
| `raise` without `from` | `dograh_http.py:213` | Chained a JSONDecodeError that quotes the body |

**Two defects were mine, in my own tests**, and are worth naming: a pointless
`try/except AttributeError` that left a class patched for subsequent tests
(replaced with `monkeypatch`), and a broad string replace that corrupted two
comment lines. Both were caught by re-checking, not by assuming.

**B008 is exempted** (45 occurrences, all FastAPI `Depends`/`Query` — the
framework idiom). **C408 is exempted in tests** (`dict(a=1)` reads better).

**Backlog, recorded rather than hidden:** UP045 (390), RUF059 (73), UP006 (68),
UP037 (34), UP017 (28), I001 fixed, E501. Applying these is a whole-tree rewrite
with no behavioural effect; it belongs in its own change.
`ruff format --check` reports **70 of 97 files would change**, so the format gate
is scoped to the 14 files this milestone created.

---

## 7. §7 — Audio

| Boundary | Rate | Format |
|---|---|---|
| Sarvam → pipeline | 24 000 → 16 000 Hz | linear16 → linear16 |
| pipeline → Vobiz | 16 000 → 8 000 Hz | linear16 → linear16 |
| Vobiz wire | 8 000 Hz | linear16 → **µ-law** |

**Mono throughout.** Frames 480 / 320 / 160.

**Effective bandwidth is 3 600 Hz, not 4 000** — pipecat's sinc resampler keeps a
flat passband to 90 % of Nyquist (`0.9 × 4000`). **Telephone audio carries nothing
above ~3 400 Hz and Draven claims nothing of the sort.**

**Three measurements changed the tests:**

1. **The reference resampler does not anti-alias.** 3.8 kHz survives at full
   amplitude. The first draft asserted attenuation; the test now records the
   limitation and names pipecat's sinc filter as the real guarantee.
2. **6 kHz folds to exactly 2 kHz** (`6000 − 8000`), power 16 000 000 there and
   0.000 at 1 kHz and 3 kHz.
3. **Goertzel wraps its own bin** — probing at 6 kHz returns the *same* 16 000 000
   as 2 kHz, so that probe proves nothing. The test probes at the alias.

**µ-law** reimplemented from pipecat's table after a first draft using the wrong
bias and complement (16384 → 8828, silence → 16). Relative error now: 10 → 0.200,
100 → 0.040, 1 000 → 0.012, 16 000 → 0.0003. **Absolute error is a sawtooth, not
monotonic** — the first draft asserted monotonicity and failed on its own
arithmetic.

**56 tests.** Not covered: real Sarvam output, trunk jitter, packet loss, echo
cancellation — the model tests arithmetic, not a live line.

---

## 8. §8 — Synthetic Indian-English

**This measures text parsing, not speech recognition.** No Indian speaker was
recorded; no ASR was run. **Not real-world validation.**

26 scored items over 6 fields:

| Field | Correct |
|---|---|
| phone | 5/5 |
| email | 3/3 |
| experience | 4/4 |
| current CTC | 5/5 |
| expected CTC | 3/3 |
| notice | 6/6 |
| **Total** | **26/26 = 100 %** |

Plus **16/16 held-out probes** written after tuning. `name` and `skills` are
**unscored** — no defensible answer key exists, and inventing one would be theatre.

**The first run was 65.4 %, and that is the number worth keeping.** It exposed four
real defects: no word-number parsing, no Indian digit grouping (`8,50,000` →
850 000), spoken emails keeping leading words, and spoken digit sequences
collapsing to "received 0".

**Why 100 % is credible:** 16 held-out utterances never used for tuning. All
passed — **and one caught a regression**: Western grouping `850,000` returned
850.0, because the Indian regex had been narrowed. Both conventions are now
accepted.

`immediately available` → **None, never 0**: a notice period of zero days must not
be indistinguishable from a candidate who said nothing.

`TestNoOverclaiming` injects a wrong expectation and requires the harness to fail,
and counts a raising extractor as a failure rather than a skip.

---

## 9. §9 — Sarvam streaming and silence

**The correction: `silence_time_s=1.0` inserts no silence.**

`silence_time_s` is consulted only when `push_silence_after_stop=True`. That
defaults to `False`, and Sarvam's constructor does not override it — its
`super().__init__` passes four flags but not that one.

**Reading the constructor call alone produces a wrong, confident claim.** "Dograh
requests one second of trailing silence" is textually what the line says and
factually false. Tests assert **0 samples**, and assert 24 000 when the flag is
enabled — so the zero is a property of the configuration, not a bug that would
pass either way.

Also verified from source: the key travels in an `api-subscription-key` **header,
not the URL**; completion is `event_type == "final"` → `TTSStoppedFrame`, not a
timer; `flush` is sent so the tail of an utterance is not dropped; a mid-stream
error does **not** retry within the turn (that would duplicate audio the candidate
already heard).

**Latency: no measurement was made.** `M2_8B_AUDIO_AND_LANGUAGE.md` §3.5 records
the method (first non-empty audio message, median of ≥30 turns, p95 reported,
aggregation latency separate) so a future milestone measures it consistently.

A `socket`-exploding test drives a full cycle to prove the model opens nothing.

---

## 10. §10 — Costs

**`M2_8B_COST_MODEL.md`**, dated 2026-12-10.

| Line | Rate | Basis |
|---|---|---|
| Deepgram Nova-3 streaming | $0.0048/min promo, $0.0077 standard | per second |
| Sarvam Bulbul v4 Flash | ₹2.00 / 1 000 chars | per character |
| Groq gpt-oss-120b | $0.33 / $0.71 per Mtok | per token, reasoning billed as output |
| Vobiz INR outbound | ₹0.42–0.45/min | per second |

**One 5-minute screening call: ₹7.83 – ₹9.33.** The range exists because the
Deepgram promotion has **no published end date** and could revert to $0.0077 — a
**60 % increase** — and because reasoning-token volume is uncertain.

**The six earlier figures (₹3.39 / ₹1.82 / ₹3.36 / ₹8.57 / ₹1.71 / ₹2.10) remain
UNVERIFIED.** Their row labels were never preserved and no source was cited; they
are listed only to record that they existed, not as a baseline.

**The counter-intuitive finding worth keeping: silence costs money.** No vendor
bills on speech seconds — Deepgram bills the open socket, Vobiz the connected
call, Sarvam characters, Groq tokens. **Speech density has zero effect on cost.**
That is an argument for tight turn timeouts, not for modelling talkativeness.

Groq's rate is **VERIFIED-but-secondary**: three independent trackers agree,
Groq's own changelog is silent, and `groq.com/pricing` now redirects to the
marketing home page.

---

## 11. §4 — Config layers

`app/adapters/config_layers.py` validates Dograh's three layers against allowlists:

| Layer | Holds | Rejects |
|---|---|---|
| A `provider_connections` | credentials, base URL | nothing secret-shaped missing |
| B `model_configurations` | model, voice, language, temperature | **credentials and base URLs** |
| C workflow overrides | connection UUID | **credentials and base URLs** |

Every credential and connection field name is enumerated; a secret-shaped value
under an innocent key (`"model": "sk-live-…"`) is caught; placeholder `<NAME>`
UUIDs are accepted while fabricated ones neither pass nor get used as live.
`build_validated_configuration(DRAVEN_STACK)` succeeds; `BadStack` and `LeakyStack`
raise `ConfigLayerError`. **48 tests.**

**No schema field was invented.** One test bug was fixed: `validate_model_configuration`
returns a report rather than raising — the test was rewritten to assert the report
shape and `raise_if_invalid()`, not the code changed to match the test.

---

## 12. §11 — Activation-gate regression

29 tests pin that readiness cannot become permission:

- The verdict, `may_dial`, and both gate sets are unchanged.
- **`activation_gate` imports none of the six readiness modules** (AST-checked).
- A fully validated configuration still yields `may_dial is False`.
- No route module imports readiness code; no route returns the settings object.
- Consent states stay distinct; missing disclosure stays `unknown`; withdrawal
  persists `withdrawn` and remains wired to a caller.
- SSRF guard and HR-correction mechanisms intact.

---

## 13. Files changed

**45 modified, 23 added** (excluding `backups/`, which is not this milestone's).

**New source:** `utils/redaction.py`, `adapters/{audio_pipeline,indic_screening,config_layers,sarvam_stream}.py`
**New tests:** `tests/test_m2_8b_*.py` (8 files, 316 tests)
**New tooling:** `ruff.toml`, `dependency-manifest.json`, `verify_dependencies.py`, `scripts/lint.sh`
**New documents:** `M2_8B_{BASELINE_REPORT,CREDENTIAL_SECURITY,DEPENDENCIES,AUDIO_AND_LANGUAGE,COST_MODEL}.md` + this report

**Modified application code, by reason:**

| Reason | Files |
|---|---|
| `SecretStr` + shared redaction (§5) | `config.py`, `main.py`, `audit.py`, `events.py`, `dograh_boundary.py`, `webhooks.py` |
| Dead code removed (§6) | `calls.py`, `dograh_http.py` |
| Unused imports removed (§6) | 21 files, import-only |
| Lint fixes (§6) | `schema.py`, `excel.py`, `applications.py`, `candidates.py`, `transcript_fetch.py`, `provider_stack.py` |

---

## 14. Errors made, and what they cost

Recorded because a report that lists only successes is not a report.

| Error | Caught by | Cost |
|---|---|---|
| µ-law: wrong bias and complement | round-trip test | Rewrite from pipecat's table |
| `resample_linear` claimed to anti-alias | measuring 3.8 kHz | Test replaced with the true negative result |
| Goertzel probe at the source frequency | measuring the alias | Probe moved to 2 kHz |
| `key` marker made `keyterm` secret | credential test | Marker removed |
| `X-API-Key` missed entirely | credential test | `api-key` added |
| Grouping regex matched `8,50` of `8,50,000` | corpus | Both conventions in the alternation |
| Corpus fitted to itself | 16 held-out probes | One real regression (`850,000`) found |
| `validate_model_configuration` "should raise" | the test itself | Test rewritten; code was right |
| Broad `str.replace` corrupted 2 comments | re-reading the file | Repaired; nothing else touched |
| `requires_dist` split on whitespace | running the script | False failure fixed |

---

## 15. Remaining blockers

**Nothing here blocks M2.8b completion. Each blocks activation.**

| Blocker | Effect |
|---|---|
| Four blocked gates, five unverified | `NOT_READY`; unchanged by this milestone |
| Dograh has no pipecat lockfile | Two builds cannot be guaranteed identical |
| `pipecat-ai>=1.0.0` has no ceiling | A future major reaches Dograh unbounded |
| No end-to-end Dograh + pipecat run | Compatibility is constraint-level, not observed |
| Suite runs on 3.11.2, not 3.12.10 | Pins resolve; 3.12 unexercised |
| Draven cannot import pipecat | Stale source facts are not caught automatically |
| **No latency was ever measured** | §9 gives the method, not a result |
| **No real audio or ASR was tested** | §8 measures text parsing only |
| Frontend lint absent | No ESLint config; not fabricated |
| Groq rate is second-hand | 2× cost uncertainty on the LLM line |
| Deepgram promo has no end date | +60 % exposure, unbounded |
| SQLite is unencrypted on disk | Accepted; needs host-level FDE |
| No key rotation ever exercised | Procedure written, unproven |

---

## 16. Verification

```bash
cd backend
.venv/bin/python -m pytest tests/ -q                                  # 1082 passed, 1 skipped
.venv/bin/ruff check app/ tests/ verify_dependencies.py               # All checks passed
.venv/bin/ruff format --check <14 M2.8b files>                        # 14 already formatted
.venv/bin/python verify_dependencies.py                               # OK, exit 0
cd ../frontend && npm run typecheck && npm run build                   # 0 errors, success
```

Or in one command: `backend/scripts/lint.sh`.

---

## 17. What this milestone did not do

- Did not create a provider account, key, or number.
- Did not make an outbound provider call.
- Did not place a call or set `may_dial` true.
- Did not change the default adapter.
- Did not spend money.
- Did not rewrite existing application behaviour — the 45 modified files changed
  credentials handling, removed dead code, and satisfied lint; no feature changed.
- Did not delete or weaken an existing test.
- Did not claim synthetic results are real-world validation.
- Did not claim telephone audio preserves high frequencies.
- Did not claim silence is inserted, or that it is not — **measured that it is not**.

---

**STOP.** M2.8b is complete. Awaiting approval before M2.9 or any provider
activation.
