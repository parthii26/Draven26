# M2.5 — Provider Fidelity & Integration Hardening

**Status: COMPLETE (code + verification). Two live blockers remain, both documented below.**
**Scope discipline: provider is `MockDograhAdapter` only. No Dograh account, no Vobiz account, no API key, no telephone call, no recording, ₹0 spent.**

---

## 1. Commits

| | |
|---|---|
| Starting commit | `08ab54d` — *M2.2 + M2.3: asynchronous call engine and recruitment conversation* |
| Branch | `arena/f7ef523c-draven26` (never pushed — local commits only, per instruction) |
| Final commit | see `git log -1` after this report; the M2.5 tree is `08ab54d` + the files in §2 |

Baseline at start: **173 tests passing**. Final: **355 passing**.

---

## 2. Files modified / added

### Modified (14)

| File | +/− | What changed |
|---|---:|---|
| `backend/app/adapters/base.py` | +34 −? | `EngineRunSnapshot` gained `provider_workflow_id`, `provider_payload_digest`, `provider_payload_fetched_at`, `resolved`; `disclosure_is_proven` property |
| `backend/app/adapters/dograh_boundary.py` | +802 | Full rewrite: status/duration/transcript/identifier normalisation, disclosure fail-closed, `build_run_url`, `build_trigger_url`, `redact_payload` |
| `backend/app/adapters/mock_dograh.py` | +254 | Mock now emits Dograh's *documented* payload shape and normalises on fetch through the same boundary |
| `backend/app/domain_enums.py` | +37 | `CallStatus.INCOMPLETE`; `AiDisclosureStatus.UNKNOWN`; `PROVEN_DISCLOSURE_STATUSES` |
| `backend/app/models.py` | +27 | 4 new `Call` columns: `provider_workflow_id`, `provider_payload_digest`, `provider_payload_snapshot`, `provider_payload_fetched_at` |
| `backend/app/schema.py` | +55 | `Migration(3, "provider_fidelity")` adding those 4 columns to existing DBs |
| `backend/app/schemas/calls.py` | +19 | `CallOut` exposes the 3 provider-provenance fields |
| `backend/app/services/call_lifecycle.py` | +9 | `INCOMPLETE` blocked from pre-connect states |
| `backend/app/services/calls.py` | +25 | **Disclosure gate in `complete_review`** (§5) |
| `backend/app/services/events.py` | +34 | **Duplicate-delivery fix** (§7) |
| `backend/app/services/reconciliation.py` | +327 | Identity guard, provenance capture, withdrawal delegation, **disclosure downgrade gate** (§5) |
| `backend/app/services/worker.py` | +16 | Dial writes `PENDING` disclosure and `provider_workflow_id` instead of defaulting to `DISCLOSED` |
| `frontend/src/app/calls/[id]/page.tsx` | +67 | Disclosure panel, gate banner, disabled review button, `incomplete` tone |
| `frontend/src/lib/types.ts` | +2 | `incomplete` added to `CallStatus` and `TERMINAL_CALL_STATUSES` |

### Added (5 source + 3 test, plus 1 design note)

| File | Lines | Purpose |
|---|---:|---|
| `backend/app/adapters/dograh_fixtures.py` | 276 | Documented payload builders — the single source of truth for "what Dograh actually sends" |
| `backend/app/adapters/transcript_fetch.py` | 484 | SSRF-guarded transcript fetcher (**implemented, not yet wired** — see §11) |
| `backend/app/services/withdrawal.py` | 353 | The withdrawal product policy (§6) |
| `backend/tests/test_m2_5_provider_mapping.py` | 643 | 97 tests |
| `backend/tests/test_m2_5_transcript_fetch.py` | 453 | 52 tests |
| `backend/tests/test_m2_5_integration.py` | 866 | 33 end-to-end tests |
| `M2_5_CONSENT_WITHDRAWAL_DESIGN.md` | — | Task 5: design note only, no code (§8) |

`backend/app/services/jobs.py` was **not touched** — verified byte-identical to `08ab54d`.

---

## 3. Mapping corrections (M2.4 defects D1–D7)

All seven were first reproduced with deterministic fixtures, then fixed, then proven end-to-end through the real HTTP + worker lifecycle.

| Defect | Before (M2.4) | After (M2.5) | Proven by |
|---|---|---|---|
| **D1** status | Read from top-level `status`; `gathered_context.call_status` ignored | Reads `gathered_context.call_status` / `call_disposition` | `test_m2_5_provider_mapping.py` variations |
| **D2** duration | Always `0` | `cost_info.call_duration_seconds`, non-negative validated | live call: **573 s** |
| **D3** transcript | Read from wrong key, 0 turns | Canonical result first, then `transcript_url` | live: **44 turns**, 12/12 answers |
| **D4** identifiers | Run URL had no workflow id | `build_run_url(base, workflow_id, run_id)` | 8 URL-shape tests |
| **D5** completed→FAILED | Any unknown disposition became `FAILED` | `pending`/`in_progress`/`completed` mapped explicitly; `INCOMPLETE` split from `FAILED` | live: `completed`, 0 retries |
| **D6** duplicated data | Transcript copied into the payload snapshot | Snapshot stores counts + digest, never turns | `_redacted_snapshot` review |
| **D7** disclosure | Missing field defaulted to `DISCLOSED` | Missing/malformed → `UNKNOWN` | 12 tests + §5 gate |

**Malformed input safety.** Every normaliser path is exercised against `None`, `""`, `[]`, `{}`, wrong types, negative numbers and float strings. A bad field degrades that one field to a safe default; it never raises into the webhook handler.

---

## 4. Identifier corrections

- **`workflow_id` is now stored and used.** M2.4 built `GET /api/v1/workflow//runs/{id}` — a URL that could only ever 404. The canonical run-details URL is `GET /api/v1/workflow/{workflow_id}/runs/{run_id}`; both path segments must be integers and are validated before the URL is assembled, so neither can be redirected.
- **Trigger URL uses the workflow's Agent UUID:** `POST /api/v1/public/agent/workflow/{workflow_uuid}`. UUID shape is validated but *not* restricted to digits — it is an opaque identifier.
- **No invented identifiers.** `build_trigger_url` raises `EngineRejected("Provider trigger UUID is not configured.")` rather than substituting a placeholder. The trigger response has no `workflow_id`, so the boundary reads it from the webhook's `workflow_id` variable and stores it; it never derives one.
- **Cross-candidate / cross-call association is blocked.** The run id in a webhook body is compared against the stored `external_call_id`; a mismatch with a *different* call is rejected, and a webhook whose `workflow_run_id` matches no call returns `accepted=false, duplicate=false` with a stated reason instead of attaching to whatever call is nearby.
- **Run-id validation is intentionally strict (digits only) and this is a known limitation.** The mock produces `mock-YYYYMMDDHHMMSS-NNNNN`, which the digits-only rule would reject — but `build_run_url` is never reached by the mock (it returns payloads inline), so this is not currently exercised. **See §12, blocker class B3.**

---

## 5. Disclosure: fail-closed, and now actually enforced

**Before M2.5** a missing `ai_disclosure_status` normalised to `DISCLOSED`. That is the worst possible default: the ledger asserted an event nobody had observed, and the candidate may never have been told they were speaking to an AI.

**Normalisation now:** only an explicit, verified provider signal yields `DISCLOSED` (or `ACKNOWLEDGED`). A missing field, a malformed value, an unknown string, or an absent workflow all yield `UNKNOWN`. `PROVEN_DISCLOSURE_STATUSES = {disclosed, acknowledged}` — `pending`, `declined` and `unknown` are conspicuously excluded.

**Recording the status was not enough.** M2.5 found that `ai_disclosure_status` was written but never *read*: an `UNKNOWN` call still reached `screening_completed` and HR could sign it off. Two gates now close that, and **both implement `unknown` as a downgrade, never an upgrade**, so a normaliser bug returning `UNKNOWN` cannot silently make a screening trustworthy:

1. **In `reconcile_call`.** If the provider reports `screening_completed` but disclosure is unproven, the outcome is downgraded to `PARTIAL_SCREENING`, the review state stays `not_started`, and a `call.screening_blocked` audit event records the provider's claim alongside the applied outcome. The answers are **kept** — the conversation is still worth a human read — but it can never be recorded as a clean result.
2. **In `complete_review`.** HR sign-off raises `409 invalid_state_transition` with `details.ai_disclosure_status` and the required values. Nothing is written.

The frontend shows the disclosure status as its own stat, renders an error banner explaining *why*, and disables the review button — so the 409 is never a surprise.

### What a future Dograh workflow must emit

To satisfy this gate, the workflow must write a disclosure result into a field the webhook exposes. Recommended, in `.md` terms:

- In `gathered_context`, set **`ai_disclosure_status`** to `disclosed` **only after** the disclosure has actually been played, and `declined` if the candidate refuses.
- Do **not** pre-set it at conversation start. A value that exists before the disclosure plays is not evidence.
- If the variable is absent, Draven records `UNKNOWN` and blocks review. That is the intended behaviour, not a bug.

Until a workflow emits this, **every live Dograh call will be `UNKNOWN` and no live screening can be completed.** That is deliberate.

---

## 6. Withdrawal — Draven side implemented, live trigger impossible

`withdrawal.py` implements the approved policy in order: stop the AI, cancel pending model responses, stop audio to the AI, End Call, persist `withdrawn`, mark the call `AI Processing Withdrawn`, write a persistent audit event, block future AI calls until permission is re-granted. **No automatic Do Not Contact.** Recording permission is a separate field and is untouched.

Verified live on call 5 against a fresh database:

```
call_status            in_progress → ai_processing_withdrawn
ai_processing_permission  granted → withdrawn
transcript_retained    false        (transcript directory deleted from disk)
answers_purged         0            (already zero)
termination_requested  accepted
source                 worker
do_not_contact_set     false
recording_permission_changed false
```

Candidate afterwards: `ai_processing_permission=withdrawn`, `contact_permission=granted`, `recording_permission=granted`, `do_not_contact=false`.
Next dial attempt: **403 `consent_required`** — *"AI processing permission has not been recorded…"*
`termination_detail` persisted as `"The engine confirmed the call was stopped."` — confirmed a real column, not a transient attribute.

**The hard blocker:** Dograh exposes **no withdrawal field, no consent field and no End Call API**. There is nothing in a Dograh webhook that could ever trigger this policy. Task 5 therefore remains a **design note** (`M2_5_CONSENT_WITHDRAWAL_DESIGN.md`), which recommends Option B (an `End Call` node) to stop the call and Option A (a `gathered_context` variable) to make the withdrawal provable, with Option C (a webhook node) only as a trigger hint — never as evidence of a result. Draven's side of steps 1, 2, 5, 6, 7 and 8 is implemented and proven; steps 3 and 4 are recorded as `accepted` / `refused` / `not_attempted` / `not_supported` because the provider has no mechanism to honour them.

---

## 7. Bug found and fixed during verification (pre-existing at `08ab54d`)

**A retrying provider would have seen HTTP 500.** The duplicate bookkeeping row used the deterministic key `f"{key}#dup-{digest[:12]}"`. Delivery #2 inserted that row; **delivery #3 collided with it** and raised an uncaught `IntegrityError` from the second `db.flush()`. Reproduced deterministically, and confirmed present in `git show 08ab54d:backend/app/services/events.py`.

This matters because Dograh retries on 5xx (documented: ×5 on 408/425/429/5xx). A harmless repeat notification became a retry storm, and the provider would eventually mark the endpoint as failing.

**Fix:** the duplicate key now includes a UTC timestamp to microsecond precision, so each delivery gets its own row. A second `IntegrityError` is caught and returns a duplicate outcome anyway — the correct answer is 2xx either way, because the event *was* seen.

**Verified live after the fix:** 8 identical deliveries → **200 ×8**, `call_events` = 1 `received` + 7 `duplicate`, transcript rows unchanged at 42 (no double-ingest), call untouched.

---

## 8. Recording-freedom

- **No recording files anywhere.** `find` for `*.wav|*.mp3|*.ogg|*.m4a|*.flac|*.webm` over the whole storage root: **0 results**. The 16 files present were all `transcript.json` / `transcript.txt`.
- **Every call** reports `recording_status: disabled`, `artifact_exists: false`, `recording_enabled: false`, `provider_suppression_verified: false`.
- `POST /api/calls/{id}/recording-status` distinguishes *permitted* from *captured*: a candidate who granted recording still gets *"The candidate permitted recording, but recording is disabled in this build. No audio was captured, stored or transmitted."*
- The withdrawn call's transcript directory was **deleted**, and `transcript_state=skipped`.

**Documented distinctions** (in `M2_5_CONSENT_WITHDRAWAL_DESIGN.md` and the recording-status payload): a stored transcript is **not** proof that recording was disabled. Draven builds no recording, but a **live Dograh workflow would record by default** — self-hosted Dograh uploads recordings on by default, and it can only be disabled server-wide via `ENABLE_CALL_RECORDING_UPLOAD=false`; there is no per-workflow switch and no retention setting. Vobiz may separately record at the carrier layer (a paid add-on, $0.0012/min). **Source-level suppression in Dograh is unverified and remains a blocker for any live call.**

---

## 9. Mock fidelity

The mock is not a shortcut around the provider boundary — it is the same path:

- It **emits Dograh's documented payload shape** (`gathered_context`, `cost_info`, `workflow_id`, `transcript_url`, `initial_context` echo) and then normalises on fetch through the *same* `normalise_run` used for a real provider.
- Full lifecycle runs with **zero external network access**.
- The failure paths are reachable deterministically: `force_completed` / `force_withdrawal` / `force_incomplete` rewrite the stored payload. A deterministic seeded decline (`_seed_for(...) % 23 == 0`) exercises the withdrawal path without hand-holding.
- Default provider is unchanged (`CALL_PROVIDER=mock`); `MockDograhAdapter` remains the only implementation.
- Fixtures deliberately **omit** `ai_disclosure_status` by default, so the realistic "provider didn't tell us" case is the default, not an afterthought.

---

## 10. Test results

| Suite | Tests | Result |
|---|---:|---|
| Baseline (M1 + M2 + M2.3) | 173 | passing |
| `test_m2_5_provider_mapping.py` | 97 | passing |
| `test_m2_5_transcript_fetch.py` | 52 | passing |
| `test_m2_5_integration.py` | 33 | passing |
| **Total** | **355** | **355 passed, 11.46 s** |

`test_m2_5_integration.py` drives the real HTTP API, the durable worker and the reconciler. It covers: nested status, pending, completed, failed, duration, transcript retrieval via local fixtures, invalid and oversized transcript URLs, missing workflow id, UUID construction, invalid/valid run ids, unknown disclosure, **disclosure not falsely completed**, turn counts, duplicate transcript ingestion, withdrawal, immediate termination, subsequent-call blocking, recording-disabled, async-execution regression, webhook–reconciliation regression, restart recovery, and multi-delivery webhook idempotency.

**Frontend:** `tsc --noEmit` exit 0; `npm run build` exit 0, **15 routes**.

**Environment (actual):** Debian GNU/Linux 12 (bookworm), kernel x86_64, **Python 3.11.2**, Node **v22.22.3**, SQLite. Not Docker, not WSL.

---

## 11. Live verification

Run against a real uvicorn server (`0.0.0.0:8011`), fresh database, worker enabled, mock provider, plus the Next.js production build proxying to it.

| Check | Result |
|---|---|
| Schema migrate from scratch | version **3**, 4 provider columns present |
| Queue → complete | `queued` → `completed`, duration **573 s**, workflow id **42**, digest 64 chars |
| Transcript | **44 turns** (`ai_agent`/`candidate`/`system`) |
| Answers | **12 / 12** with content |
| Re-reconcile (already terminal) | `{"applied": false, "reason": "Call is already terminal (completed)."}` |
| Recording | `disabled`, `recording_path=None`, **0** files |
| Withdrawal | see §6 |
| Next call after withdrawal | **403 `consent_required`** |
| Duplicate webhook ×8 | **200 ×8**, 1 received + 7 duplicate, no double-ingest |
| Unknown run id | 200, `accepted=false` |
| Malformed body | 400 |
| Oversized body | 413 |
| Attacker-supplied URLs in payload | 200, **never fetched** |
| **Restart recovery** | call queued with worker **off** → `queued` + durable `pending` job → server restarted with worker **on** → job picked up automatically → `completed`, duration 558, 42 turns, 12/12 answers, **no intervention** |
| **Disclosure gate (API)** | `unknown` → review returns **409** with `blocked_reason: disclosure_unverified`; state stays `not_started`; flipping to `disclosed` → **200** |
| **Disclosure gate (UI)** | page reads `unknown`, renders the gate banner, button disabled; review POST through the UI proxy → **409** |
| **Auto-downgrade** | provider claims `screening_completed` with no disclosure field → applied outcome `partial_screening`, `call.screening_blocked` audited |

---

## 12. Remaining live blockers

**Class A — blocks any live Dograh activation**

1. **No consent/withdrawal field or End Call API in Dograh.** The entire withdrawal policy has no live trigger. Draven's side is complete and proven; the provider half does not exist. This is the finding of task 5.
2. **No disclosure field in Dograh.** Every live call would be `UNKNOWN`, and no live screening could be completed. Correct behaviour, but it means a production workflow **must** be authored to emit `ai_disclosure_status` before M2.6 can mean anything.
3. **Recording cannot be suppressed per workflow.** Self-hosted Dograh records and uploads by default; disabling is server-wide only (`ENABLE_CALL_RECORDING_UPLOAD=false`), and there is no retention control. Unverified at source level.
4. **Vobiz India compliance.** Domestic numbers only; India-registered business + KYC mandatory; DLT PE registration; media anchoring; AI disclosure mandatory on promotional series. India pricing is *"available on request"* — no published rate.

**Class B — implemented but not wired / not exercised (safe, but incomplete)**

5. **`transcript_fetch.py` is not wired.** The fetcher is implemented and has 52 tests (HTTPS-only, hostname allowlist, redirect restrictions with destination revalidation, connect/response timeouts, `MAX_TRANSCRIPT_BYTES = 512 KB`, content-type validation, retry limits, credential redaction in logs). But nothing calls it: the mock returns turns inline, so the fetch path never executes in a real call. Wiring it requires a `transcript_allowed_hosts` config entry that does not yet exist.
6. **`_RUN_ID_PATTERN` is digits-only** (`^[0-9]{1,19}$`) while the mock's ids are `mock-…`. `build_run_url` is never reached in mock flow, so this is latent. Unifying on `^[A-Za-z0-9_-]{1,64}$` would close it, but the digits-only rule is deliberate SSRF hardening and the change should be made together with wiring the fetcher, not before.
7. **`_WORKFLOW_ID_PATTERN`** is likewise digits-only; real Dograh workflow ids are integers per the run-details route, so this one is probably correct as-is.

**Class C — known cosmetic/debt**

8. `storage.write_transcript` hardcodes `"simulated": True` — correct today, wrong the moment a real provider is used.
9. `GET /api/health` does not expose `recording_enabled`; use `/api/calls/{id}/recording-status`.

---

## 13. What is *not* claimed

- **Live Dograh compatibility is not proven.** Every result here comes from `MockDograhAdapter`. The payload shapes come from Dograh's published documentation, not from a running instance.
- **Live withdrawal is not solved.** Draven's side is; Dograh's is not.
- **Live disclosure is not solved.** It fails closed, which is the correct failure.
- **No recording suppression has been verified at source level** in Dograh.
- **No real telephone call was made. No Vobiz account exists. ₹0 was spent.**

**M2.5 stops here.** M2.6 and any real-provider work await explicit approval.
