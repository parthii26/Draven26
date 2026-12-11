# M3.1 — Real Telephone Calling: Implementation Report

**Status: integration complete; not activated. No real call has been placed and none can be
placed with the current configuration.** This report says exactly what was built, what was
verified, what is missing, and what the first controlled real call requires.

- Branch `arena/f7ef523c-draven26`, based on `2d58447`.
- Schema **v6** (migration 6 adds `calls.provider_context`).
- Test suite: **1449 passed, 17 skipped** (the 17 are the Windows-ACL tests, which require
  a Windows runner; see §6.1 — the first real Windows CI run exposed a bug in them).
- `CALL_PROVIDER` is still `mock`; `dograh_enabled` is false; recording is disabled;
  the activation gate still reports `may_dial=False`, verdict `NOT_READY`.

---

## 1. What was implemented

### 1.1 Vobiz telephony client — `app/adapters/vobiz_client.py` (new)

REST client for `POST https://api.vobiz.ai/api/v1/Account/{auth_id}/Call/` with
`X-Auth-ID` / `X-Auth-Token` headers. Operations: `place_call`, `transfer_call`,
`hangup`. `VobizError` carries a `.retryable` flag (429 and 5xx only). **There is no
dial retry**: a dial that fails is reported as a failed call, per the milestone rule
that mock is never a fallback and a failure is not hidden by a retry.

Two Vobiz specifics that cost time and are now encoded: the path must be PascalCase
(a lowercase path returns 401, not 404), and `from` must be E.164 **digits only, no
`+`**. Also: HTTP 200 from the dial endpoint means *queued*, not *answered*; the call
state comes from the ring/answer callbacks.

### 1.2 Consent gateway XML — `app/adapters/vobiz_xml.py` (new)

Pure, side-effect-free builders for the four documents:

| Document | Purpose |
|---|---|
| `consent_prompt` | `<Gather numDigits="1" inputType="dtmf">` around a fixed `<Speak>`, plus a timeout `<Speak>`/`<Hangup/>` fallback |
| `granted` | `<Speak>` + `<Stream bidirectional="true" contentType="audio/x-mulaw;rate=8000">` in **one** `<Response>` |
| `declined` | polite close + `<Hangup/>` |
| `no_input` | timeout/hangup close |

`granted()` deliberately contains **no** `<Hangup/>` — adding one would tear the call
down immediately after consent and the stream would never carry audio. `CONSENT_SCRIPT_VERSION`
is stored on every consent event so the exact wording that was played can be proved later.

### 1.3 The pre-consent gate — `app/services/consent_gate_vobiz.py` (new, 499 lines)

The load-bearing module. Sequence:

1. **Before dialling** the worker generates a 32-character URL-safe secret
   (`token_urlsafe(24)`) and commits it into `calls.provider_context.consent_gate`
   *before* the dial request is sent. A Vobiz webhook can arrive before `initiate()`
   returns, so the secret must already be durable. An unmatched callback is refused
   rather than accepted against a missing secret.
2. Vobiz dials with `answer_url` pointing at Draven, not at Dograh.
3. The candidate hears a **fixed, non-generative** disclosure (no LLM, no TTS from
   Draven — it is a `<Speak>` of a constant) and presses 1 or 2.
4. The DTMF webhook is authenticated, the digit is interpreted, and the decision is
   **committed before** the stream document is built.
5. Only on grant is `<Stream>` returned, which is what lets Deepgram/Groq/Sarvam be
   reached at all.

The spoken script, verbatim:

> Hello. This is Draven, an artificial intelligence recruitment assistant. This call is
> from an AI system, not a person. To allow the AI to process your answers for this
> recruitment conversation, press 1. To decline and end this call, press 2.

Gather timeout 10 s, grant digit 1, decline digit 2 (all configurable, all persisted
on the event).

### 1.4 Consent decision semantics

| Input | Outcome | Event | Event source | Capture | Stream? |
|---|---|---|---|---|---|
| `1` | granted | `granted` | `externally_verified` | `dtmf` | **yes** |
| `2` | declined | `refused` | `externally_verified` | `dtmf` | no — polite hangup |
| other digit | unknown | `invalid_input` | `externally_verified` | `dtmf` | no — safe terminate |
| no input | timed out | `timed_out` | `externally_verified` | `dtmf` | no — safe terminate |
| forged/absent secret | — | none written | — | — | no — 404, empty body |
| call not provider `vobiz` | — | none written | — | — | no — refused |

`EXTERNALLY_VERIFIED` was previously unreachable by design (M3.0.2 asserted *nothing*
could write it). It now has exactly one producer. The invariant moved rather than
disappeared, and the test that guards it was rewritten to match: only
`consent_gate_vobiz.py` may write that source, it must only do so for provider
`vobiz`, and it must use `CaptureMethod.DTMF` — never `TEST_DOUBLE`.

**Terminality.** A decline, invalid input, timeout or wrong-person event is one-way. A
later webhook pressing 1 cannot upgrade it; the gate returns the termination document
and logs `refusing to upgrade consent`. A *grant* replay is different and is allowed:
Vobiz can redeliver a webhook, `admit_next_stage` is idempotent on `event_id`, and the
verified result is one grant event and one stream document, not two.

### 1.5 Callback routes — `app/api/routes/telephony.py` (new)

`POST/GET …/consent/{uuid}/{secret}/prompt`, `POST …/decision`, `POST …/hangup`.
Mounted outside the JSON error envelope because Vobiz consumes XML, and with
`include_in_schema=False` because they are machine-facing. A secret mismatch and an
unknown call are answered identically (404, empty body) so the endpoint cannot be used
to enumerate calls. A correctly authenticated grant that cannot be served because
Dograh is unconfigured now returns **503** rather than 404 — an operator debugging a
call that "never streamed" must not see the same response as an attacker probing
secrets.

### 1.6 The placeholder-UUID problem, and what it changed

Vobiz issues the call UUID *in the dial response* — after `answer_url` has been handed
over. The URL Draven dials therefore contains a placeholder (`pending-{call_id}`), and
Vobiz fetches that literal URL and posts the DTMF decision back to it. **Matching on the
UUID would fail for every real call**, and the decision would 404 → the call would drop.

Three real defects were found and fixed here:

1. The prompt route matched only by UUID, so the answer URL as actually dialled was not
   served. Fixed by resolving the call by the **gate secret**, which is unique per call
   and committed before the dial. The secret decides identity; the UUID in the path is
   cosmetic.
2. The secret scan was restricted to in-flight call statuses. A callback arriving after
   a status move would silently miss the row — and, worse, would turn *"you already
   declined"* into *"no such call"*, skipping the terminality guard entirely. The scan
   is now unfiltered.
3. Resolution was UUID-first, so a placeholder could match a *different* call's row and
   the secret comparison would then drop a legitimate callback. Resolution is now
   secret-first, with the UUID used only as a contradiction check against a real UUID.

### 1.7 The consent secret in access logs

The secret must ride in the URL path because Vobiz fetches a fixed URL per call and
offers no way to attach a header or body field to that fetch. That made it part of the
request line, and **uvicorn's access log wrote it verbatim** — confirmed, not assumed:
`GET …/consent/UNKNOWN/deadbeef…/prompt`. A credential in a log is a hard violation.

`app/middleware/consent_redaction.py` (new) runs before routing, lifts the secret into
an `X-Draven-Gate-Secret` header that the routes read instead, and rewrites the secret
segment in `path`, `raw_path` and `query_string` to `[redacted]`. Verified end to end:

```
INFO: 127.0.0.1 - "GET /api/telephony/vobiz/consent/UNKNOWN/[redacted]/prompt HTTP/1.1" 404
```

This does not make URL-borne authentication good — Vobiz itself and anyone observing
that request still see the secret. It is scoped to one call, one purpose, and useless
once the call reaches a terminal decision.

### 1.8 Engine adapter and wiring

- `app/adapters/vobiz_engine.py` (new): `VobizEngineAdapter`, `is_simulated=False`.
  `from_settings` raises `EngineUnavailable` listing exactly which settings are missing
  rather than degrading. `initiate` dials the consent prompt; `fetch_run` delegates to
  the Dograh adapter and relabels the provider. No mock fallback exists anywhere on this
  path.
- `app/adapters/base.py`: `InitiateCallRequest.consent_gate_secret`.
- `app/adapters/mock_dograh.py`: factory gained `elif provider == "vobiz"`.
- `app/services/worker.py`: `_execute_dial` stores and commits the gate secret before
  dialling for the vobiz provider only; the mock path is untouched (verified: mock calls
  have `provider_context = {}` and no consent events).
- `app/api/routes/provider_status.py` (new): `GET /api/providers/status` reports what
  configuration is present per provider, never a value or a length. `ready_to_dial`
  reflects configuration only and is not the activation decision.

---

## 2. Reused, not rebuilt

Nothing was replaced. The same Next.js frontend, FastAPI backend, candidate/vacancy
management, call-initiation console, conversation and screening logic, transcript
persistence, screening extraction, HR answer correction, Excel export, durable consent
event log and credential encryption are all in place and were exercised, not rewritten.

The only UI-adjacent addition is the read-only provider status endpoint. No redesign,
no new abstractions.

---

## 3. Frozen providers — confirmed, not substituted

| Layer | Frozen choice | State |
|---|---|---|
| Orchestration | Dograh v1.53.0 | wired; **not running** |
| STT | Deepgram `nova-3-general`, `en-IN` | constant; key absent |
| LLM | Groq `openai/gpt-oss-120b`, temperature 0.1 | constant; key absent |
| TTS | Sarvam `bulbul:v4-flash`, `simran_en_conversation`, `en-IN` | constant; key absent |
| Telephony | Vobiz, India outbound | client + gate built; account absent |

Verified live via `GET /api/providers/status`. No different provider or model was
used because integration was inconvenient.

---

## 4. Provider configuration status

```
call_provider        mock
ready_to_dial        false
vobiz problem        CALL_PROVIDER is not 'vobiz'.
credentials          deepgram false · groq false · sarvam false
                     vobiz_auth_id false · vobiz_auth_token false
                     consent_webhook_secret false · dograh_api_key false
                     encryption_key false
```

Every credential is absent. Nothing was invented, no account was created, nothing was
purchased.

### What you must supply

| Setting | What it is |
|---|---|
| `CALL_PROVIDER=vobiz` | activates the real path |
| `PUBLIC_BASE_URL` | **https** URL Vobiz can reach — the consent webhooks live here |
| `VOBIZ_AUTH_ID`, `VOBIZ_AUTH_TOKEN` | Vobiz API credentials |
| `VOBIZ_FROM_NUMBER` | owned Indian caller ID, E.164 **digits only** |
| `CONSENT_WEBHOOK_SECRET` | gate secret seed |
| `DOGRAH_ENABLED=true`, `DOGRAH_BASE_URL`, `DOGRAH_API_KEY`, `DOGRAH_WORKFLOW_ID` | orchestration |
| `DEEPGRAM_API_KEY`, `GROQ_API_KEY`, `SARVAM_API_KEY` | the three model providers |

Credentials go into the existing encrypted store / environment, never into the
frontend, logs, API responses or exception messages.

---

## 5. Vobiz eligibility — external and unverified

Researched, not assumed. **No written confirmation exists for any of the following**,
and none of it is recorded as approved:

- **Outbound Indian recruitment calling** from this account type — not confirmed.
- **KYC** — not started.
- **Number provisioning / number type / route** — no number owned.
- **DLT / TRAI** obligations for the number and the use case — not established.
- **DTMF + transfer on this account** — supported in the product documentation, not
  demonstrated on an account.

Per M3.0 §8, none of these may be marked approved on assumption. They remain open until
written confirmation is in hand.

One design note: Dograh's documented Vobiz integration points `answer_url` straight at
its own XML endpoint, which would let the candidate's first words reach the engine
before any consent exists. That is why Draven dials its own gate and only issues
`<Stream>` after a committed grant, instead of using the documented integration as-is.
Dograh is not forked.

---

## 6. Verification

### Automated

- `pytest`: **1449 passed, 17 skipped** (Windows-only ACL tests).
- `ruff check app/ tests/`: clean. `ruff format --check` on every touched file: clean.
- Four pre-existing tests changed, each because an invariant legitimately moved — no
  test deleted, skipped or weakened:
  - schema version 5 → 6;
  - two "the consent contract must not be imported" scans were matching the substring
    `consent_gate` in my new *field names*; they now look for an actual import;
  - the "nobody may write `EXTERNALLY_VERIFIED`" test became "only the DTMF gate may,
    and only for provider vobiz with capture DTMF" — strictly more specific.

### Consent gate, exercised end to end over HTTP

| Case | Result |
|---|---|
| prompt | 200, `application/xml`, Gather present, **no** Stream, no provider names |
| decline `2` | 200, Hangup, no Stream; event `refused/declined` |
| replay `1` after decline | still refused; detail `a terminal decision (refused) was already recorded` |
| grant `1` | 200, `<Stream bidirectional="true">`, `audio/x-mulaw;rate=8000` |
| grant with Dograh unconfigured | **503**, no XML — distinguishable from forgery |
| forged secret | 404, empty body |
| another call's valid secret | 404 — does not act on the first call |
| mock call forced through the gate | 404 — a simulated call can never be gated |
| replay of a grant | one grant event, stream redelivered (idempotent) |

### 6.1 Windows ACL verification — first real run, and what it caught

The Windows ACL path had been carried as **PENDING EXECUTION** through M3.0.2 precisely
because it needs a Windows runner. The first real CI run (`Real NTFS DACL verification`)
executed it and failed immediately:

```
AttributeError: module 'app.security.keyfile' has no attribute 'provision_key_file'.
Did you mean: 'protect_key_file'?
```

`provision_key_file` exists — it lives in `app.security.credentials`, which owns key
material and returns a `CredentialKeyStatus`. `keyfile` owns only platform protection.
Six call sites across `scripts/verify_windows_acl.py` and the Windows test module named
the wrong module. The suite was green for a whole milestone while the code was broken,
because the call sits behind `skipif(not is_windows())`.

A second defect was hiding directly behind the first. `test_provisioning_refuses_to_
overwrite_an_existing_key` expected `KeyFileProtectionError`, but refusing to overwrite
is a *store* policy decision and raises `CredentialStoreError` (verified: it is not a
subclass). That assertion could only ever have failed on Windows — on the one module
that never runs elsewhere.

Both are fixed. The provisioning logic was then exercised on Linux against a fake
`AclBackend`, driving the real policy code rather than skipping it: `acceptable=True`,
`protection_verified=True`, inheritance removed, only the owner's SID present, and an
overwrite refused with the key bytes unchanged.

**A guard now prevents the class of bug.** `tests/test_m3_1_static_symbol_resolution.py`
parses every source file, resolves each `module.attribute` reference bound by
`from app.x import y`, and asserts it exists — 1791 references across 128 files. It needs
no Windows, so this cannot regress silently again. Verified by reintroducing the original
line: the guard fails with the exact file and line, and passes once restored.

**Status: still PENDING EXECUTION.** The fix is done, but a green CI run has not yet been
observed, and per M3.0 §8 that is not recorded as resolved until it is.

### Browser workflow

Playwright's bundled browser could not be installed: the browser CDN is blocked by this
sandbox's network, and the system libraries it needs (`libnspr4`, `libnss3`) cannot be
fetched because the Debian mirrors are blocked too. Rather than claim a browser test
that did not run, the real Next.js client bundle was executed in **jsdom** against the
live dev server and live API — 21/21 checks passed:

- home, candidates list (25 rows), candidate detail;
- call console loads candidate + vacancy, shows the AI-disclosure and permission steps;
- the three-step wizard drives in order to **"Start simulated call"**;
- calls screen renders 20 rows with outcomes;
- provider status reports `ready_to_dial=false` and the frozen choices;
- **no console errors.**

A real call was then completed through that UI path: call 76, `completed`,
`screening_completed`, `recording_status=disabled`, transcript persisted, and the
opening line is verbatim *"Hello. This is Draven, an AI recruitment assistant calling
regarding a recruitment opportunity…"*.

**This is a simulated call, and it is labelled as one in the transcript itself** — it is
not evidence that real calling works. It is evidence that the existing product workflow
still works end to end after these changes.

---

## 7. What works end to end, and what does not

**Works now:** the full HR workflow in simulation; the consent gateway in every path
grant/decline/invalid/timeout/forgery/replay; the secret-before-dial ordering; the
stream document issued only after a committed grant; log redaction; fail-closed adapter
selection; the activation gate still refusing to dial.

**Does not work, and is not claimed to:** any real call. There is no Vobiz account, no
number, no KYC, no Dograh instance, and no model keys. `may_dial` is `False` and the
verdict is `NOT_READY`. Nothing was dialled; no provider was charged.

---

## 8. Exact next action for the first controlled real call

1. Obtain the credentials in §4 and a **publicly reachable https** `PUBLIC_BASE_URL`.
2. Obtain written confirmation of Vobiz eligibility (§5): outbound recruitment use,
   KYC complete, number type and route, DLT/TRAI position, DTMF + transfer enabled.
3. Run Dograh v1.53.0 where Draven can reach it; confirm `/api/v1/health`.
4. Bring the stack up with `CALL_PROVIDER=vobiz` and confirm `GET /api/providers/status`
   shows `ready_to_dial: true` and no vobiz/dograh problems.
5. Place **one** call to a consented internal test number, with `recording` left
   disabled, and watch for: prompt XML served → digit → `granted` event →
   `<Stream>` → Dograh run created → transcript.
6. Re-run the activation gate. It will still read `NOT_READY` until every gate
   (`disclosure_contract`, `call_termination`, `recording_suppression`,
   `in_memory_audio`, `india_eligibility`, `media_anchoring`, `consent_to_contact`,
   `human_approval`) has evidence. **Explicit final authorisation is still required
   before that call is dialled.**

The single blocking action for a first real call is step 1 — credentials and a public
https URL. Until those exist, this build correctly refuses to dial.
