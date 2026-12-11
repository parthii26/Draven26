# DRAVEN — M2.2 + M2.3 Final Report

**Async Call Engine & Recruitment Workflow**

Branch `arena/f7ef523c-draven26` · base `1cdf111` · final `08ab54d` · **not pushed**

---

## Environment (actual, not assumed)

| Item | Value |
|---|---|
| Python | **3.11.2** (CPython) — *not 3.12* |
| fastapi | 0.166.0 |
| sqlalchemy | 2.1.10 |
| pydantic | 2.14.4 |
| pydantic-settings | 2.16.4 |
| httpx | 0.29.0 |
| pytest | 9.2.0 |
| uvicorn | 0.56.0 |
| openpyxl | 3.1.5 |
| Node / Next.js | Next 16.5.1, React 19.3.1, TypeScript 5.9.3 |
| Alembic | **not installed** — schema managed by `app/schema.py` |
| Lint / format | **not configured** (no ruff, black, eslint, prettier) — see §12 |
| Provider | MockDograhAdapter only. No live network call was made. |
| Spend | **₹0** |

`requirements.txt` declares runtime deps; `requirements-dev.txt` declares pytest.
A fresh clone + fresh venv + `pip install -r requirements-dev.txt` runs the full
suite green, so the commit is self-contained.

---

## 1. Start and final commits

| | |
|---|---|
| Start | `1cdf111` — *Docs: record UI/UX redesign verification (124 tests)* |
| Final | `08ab54d` — *M2.2 + M2.3: asynchronous call engine and recruitment conversation* |

One commit on top of the base. 39 files staged, **+2,740 / −616** lines.
Nothing pushed.

---

## 2. Architecture changes

The single structural change: **a call is no longer a request-scoped operation.**

In M1, `POST /calls/start` ran the entire simulated conversation inline and
returned a finished call. That was only possible because the mock engine is
instantaneous. A real call lasts minutes, so the request path and the
conversation path had to be separated.

```
POST /calls/start ──► consent gate ──► Call row (queued) ──► call_jobs row ──► 202
                                                                 │
                                            ┌────────────────────┘
                                            ▼
                              CallWorker (background thread)
                                 │ claim job (atomic UPDATE)
                                 │ adapter.initiate()  ──► run id persisted
                                 │ adapter.fetch_run() ──► canonical snapshot
                                 │ reconcile_call()    ──► state + transcript
                                 └─► answers (only for answer-producing outcomes)
```

New modules, each with one job:

| Module | Responsibility |
|---|---|
| `services/call_lifecycle.py` | **Sole** transition authority. Forward-only, terminal absorbing, pre-connect guard. |
| `services/call_jobs.py` | Durable queue: atomic claim, backoff, stale reclaim, dead-letter. |
| `services/worker.py` | Claims and executes jobs; dial safety; restart recovery. |
| `services/reconciliation.py` | Applies the canonical provider result. Withdrawal policy. Stall timeout. |
| `services/events.py` | Webhook ingestion: auth, dedupe, run-id validation. **Never reads answers.** |
| `services/transcripts.py` | Ordered, deduplicated transcript ingestion with evidence references. |
| `services/extraction.py` | 12-field extraction; original/HR values kept separate. |
| `adapters/conversation.py` | The English script and the 13 encoded rules. |
| `adapters/dograh_boundary.py` | Inert Dograh adapter + pure normalisers. **No I/O.** |
| `api/routes/webhooks.py` | Machine-facing receiver. No CORS, no JSON envelope. |

`services/jobs.py` (the **vacancy** service from M1) was left untouched: the queue
lives in `call_jobs.py`. An early mistake overwrote `jobs.py`; it was restored
byte-identical to `HEAD` and verified with `diff`.

---

## 3. Async design

**Why a table, not `BackgroundTasks`.** A `BackgroundTask` lives in the web
process. If the process stops — crash, restart, redeploy, laptop lid — the task is
gone and the call is stuck with no record that anything was owed. The queue is a
table, so the work outlives the process that intended to do it.

**Claiming without a broker.** `claim_next` issues one conditional
`UPDATE ... WHERE state='pending'`. The database picks the winner: exactly one
concurrent claimer sees `rowcount == 1`. Verified exactly-once under 8 threads.

**Retry policy.** Transient failures back off `2, 4, 8, 16, 32 …` capped at 300 s.
Past `max_attempts` the job is dead-lettered with a reason — never retried forever.
Non-retryable failures (bad payload, provider rejection) dead-letter immediately.

**Restart safety.** Jobs carry `locked_by` / `locked_at`. A claim abandoned by a
dead worker is reclaimed after `CALL_JOB_STALE_CLAIM_SECONDS`. On startup,
`recover_after_restart` also re-queues *stranded* calls — an active call with no
outstanding job — which is the case where the process died after dialling.

**Double-dial protection.** A dial job can be re-claimed for two different
reasons, and they must not be treated alike:

- the provider refused, or the transport failed *before* the request arrived —
  nobody was rung, so dialling again is correct;
- a previous attempt already dialled — the candidate may be on the phone, and
  ringing them again is a real harm that leaves no trace except a confused person.

`external_call_id` distinguishes them (written only after a confirmed dial), with
`dial_may_have_happened` covering the residual "request may have arrived, no run
id came back" case. When either says a call might be live, the worker reconciles
instead of dialling.

**Cancellation.** Queued jobs are cancelled *before* the provider is asked to stop,
so a worker cannot dial a call HR has just cancelled. Cancelling a finished call is
refused with 409 rather than silently ignored.

---

## 4. Webhook + reconciliation design

The governing rule: **a notification is evidence that something happened, never an
authoritative result.** Nothing in the ingestion path reads an answer, a status or
an outcome from a request body.

What that buys, concretely:

| Attack / failure | Result |
|---|---|
| Forged body full of invented answers | Body stored verbatim, `fetch_run` supplies the real values. Fabrication is inert. |
| Exact replay | `UNIQUE(provider, event_key)` → recorded as `DUPLICATE`, no work queued. |
| Wrong shared secret | 401. Not stored, not acted on. |
| Malformed / no run id | 400. Nothing recorded against a call. |
| Unknown run id | Stored, `REJECTED`, `200 {"status":"ignored"}` so the sender stops retrying. |
| Oversized body | 413 before parsing. |
| Payload naming someone else's run | Detected at ingestion; the reconciler independently re-checks run↔call ownership and audits a hash on mismatch. |

**Authentication.** `X-Draven-Webhook-Secret`, `secrets.compare_digest`. This is
weaker than HMAC — it proves *who sent*, not *what they sent* — which is precisely
why the body is never trusted. Open mode (empty secret) is logged loudly at
startup and is still safe, because an unauthenticated caller can at most cause a
lookup of a run id that already belongs to a genuine Draven call.

**URL safety.** The fetch URL is built from `DOGRAH_BASE_URL` and a validated run
id (`^[A-Za-z0-9_-]{1,64}$`). No URL from a body is ever fetched. This check had
to be widened during the work: the first version accepted digits only, which
silently rejected every real run id in the system.

**Reconciliation order.** run-id ownership → terminal absorbing → `fetch_run`
(transient failure = retryable, state untouched) → **withdrawal short-circuit** →
validated transition + history → transcript → answers (only for
`ANSWER_PRODUCING_OUTCOMES`) → recording forced disabled → outcome/duration →
`reconciliation_state = confirmed`.

Mock environment simulates the same flow with deterministic fixtures and a
process-local run store that stands in for the provider's storage.

---

## 5. Migrations

Migration `002_async_calls`, reversible except the added columns.

| Kind | Objects |
|---|---|
| Tables (4) | `call_jobs`, `call_state_transitions`, `call_events`, `transcript_entries` |
| Columns on `calls` (12) | `blocked_reason`, `finished_at`, `failure_reason`, `attempts`, `termination_detail`, `reconciliation_state`, `reconciled_at`, `provider_disposition`, `ai_permission_withdrawn_at`, `transcript_state`, `extraction_state`, `dial_may_have_happened` |
| Indexes (2) | `ix_calls_status_created`, `ix_calls_external_id` |

Verified: up from empty, idempotent re-run, down (drops 4 tables + 2 indexes,
**keeps rows and the 12 columns**), re-upgrade. Total schema: 11 tables.

**A real bug was found and fixed here.** The migration body was idempotent, but
`init_db` skipped it entirely once the version table said "2" — so a database that
reached v2 before a column was added to v2 never got the column, and the
application died at startup with `no such column: calls.dial_may_have_happened`.
This actually happened during the runtime gate. `init_db` now re-applies every
recorded migration's idempotent `up` at every start; `test_21` guards it by
dropping a column and asserting convergence.

---

## 6. Transcript ingestion results

- Ordering: `turn_index` is dense and monotonic; timestamps increase. Verified
  live: call 2 stored 44 turns, call 4 stored 40.
- Speaker normalisation: unknown speakers become `system`.
- Deduplication: `UNIQUE(call_id, turn_index)`; re-ingestion replaces rather than
  appends (test asserts count is unchanged after two re-ingestions).
- Evidence: each answer stores `evidence_reference` + `evidence_turn_index`
  pointing at the exact line it came from.
- **No audio is stored in M2.** The rendered transcript is text and is explicitly
  labelled as a simulated conversation.
- Withdrawn calls retain **no** transcript rows at all.

---

## 7. Conversation results (Part B — 10 behaviours)

Verified against generated transcripts, not against the prompt text.
`tests/test_conversation_behaviours.py` — 19 tests.

| # | Behaviour | Result |
|---|---|---|
| 1 | Identifies as AI on behalf of the recruiting org | ✅ "automated AI assistant … not a person", before any question |
| 2 | Explains purpose | ✅ "collect a few details about your application", duration stated |
| 3 | Introduces the approved job | ✅ job title named; absent facts omitted, never filled in |
| 4 | Asks willingness | ✅ before the first question |
| 5 | Respects AI permission | ✅ refusal ends the call, answers dropped, no persuasion script |
| 6 | One question at a time | ✅ ≤1 question mark per agent turn; every question followed by a candidate turn |
| 7 | Handles natural responses | ✅ free-text answers; injection treated as data |
| 8 | Avoids repeating answered questions | ✅ no duplicate screening question |
| 9 | Summarises | ✅ summary contains only recorded values |
| 10 | Closes politely | ✅ thanks, neutral next steps, no interview promise |

**English only** — asserted by rejecting Devanagari, Arabic and CJK ranges in the
transcript. **Context limited** — `JobContext.fact_summary()` omits absent facts,
`approved_compensation` is `None` by default, and unknown facts route to
`UNKNOWN_FACT_RESPONSE` ("the recruitment team can clarify").

One genuine defect was found and fixed: the adapter's `disclosure_message()` had
no job-title parameter and hardcoded the placeholder `"the role you applied for"`,
producing "about the the role you applied for role". The signature now threads the
real title through, and an absent title falls back to "advertised" (bare modifier,
because the template supplies the noun).

---

## 8. Withdrawal verification (Part C — 9 steps)

| Step | Implementation | Verified |
|---|---|---|
| Stop processing | reconciliation short-circuits before extraction | ✅ live |
| Stop sending audio | no audio path exists in M2 | ✅ by construction |
| Cancel pending AI responses | queued jobs cancelled | ✅ |
| Stop recording | recording never started | ✅ |
| End politely | `WITHDRAWAL_ACKNOWLEDGEMENT`; no persuasion phrases | ✅ |
| Permission → `withdrawn` | written to the **candidate**, not only the call | ✅ live: 403 `ai_permission_withdrawn` |
| Call → `AI Processing Withdrawn` | validated transition | ✅ live |
| Audit event | `call.ai_permission_withdrawn`, `actor=candidate`, plus `candidate.ai_permission_withdrawn` | ✅ |
| Block until explicitly re-granted | consent gate reads candidate permission; re-grant restores calling | ✅ |

**Not auto-marked Do Not Contact.** Asserted explicitly: after withdrawal
`do_not_contact` is `false`. The three permissions stay separate — only
AI-processing changes.

No screening extraction, no partial answers shown as complete, transcript and
turns cleared, artifacts purged, minimal audit retained.

**A real gap was found and fixed here.** The original code marked the *call* as
withdrawn but never updated the *candidate*, so the next call was still allowed —
exactly the failure Part C forbids. Fixed and covered by `test_15`.

---

## 9. Recording verification (Part D)

**Recording is disabled end to end.**

| Check | Result |
|---|---|
| `settings.recording_enabled` | `False` |
| Artifact for permission = granted | **none** |
| Artifact for permission = denied / unknown | **none** |
| `recording_status` on every call | `disabled` |
| `recording_path` on every call | `null` |
| Disclosure text | never mentions recording when disabled |
| Endpoint states `permitted` and `artifact_exists` separately | ✅ |

The provider capability boundary exists: `recording_suppression_verified = False`
on the adapter, `provider_recording_suppression_verified = False` in config and
exposed by the API. **Dograh/Vobiz source-level suppression is not claimed to be
verified anywhere** — it cannot be, without a live account, which this milestone
forbids. Live activation stays blocked until both layers are independently
verified.

The message distinguishes the two facts honestly: when a candidate *permitted*
recording, the UI says "permitted, but recording is disabled in this build" rather
than implying the candidate refused.

---

## 10. HR UI changes

All inside the existing design system — no separate app.

- **202 handling.** `callApi.start` documents and returns the queued envelope; the
  start console navigates straight to the call page instead of pretending a result
  exists (the M1 artificial 900 ms delay was removed).
- **Live polling.** The call page polls every 2 s while the call is in an active
  state and stops at any terminal state.
- **15-state tone map.** Written out rather than `=== "completed"`, so a withdrawal
  no longer shares a colour with a success.
- **Banners** for in-flight (with *Fetch provider result* and *Cancel call*),
  withdrawal, failed and cancelled, each with its own explanation.
- **Withdrawal banner** states that no answers/transcript are retained, that the
  candidate is *not* marked Do Not Contact, and when the withdrawal happened.
- **Recording panel** shows permission, artifact existence and the honest message.
- **Disclosure preview** now renders `metadata.disclosure_text` — the real script —
  instead of a hardcoded paraphrase that had drifted from the adapter.
- **Calls list** badges M2 states and flags withdrawal per row.
- Answer correction unchanged: original and HR value always shown separately.

---

## 11. Test counts (original → new)

| | Tests | Result |
|---|---|---|
| M1 baseline (`1cdf111`) | 124 | all passed |
| **M2 final** | **173** | **173 passed** |

+49 net. Full suite run 5× consecutively: 173 passed each time, zero flakes.

New: `test_m2_acceptance.py` (29), `test_conversation_behaviours.py` (19),
`test_21` schema convergence (1).

**Rewritten M1 tests, reported rather than hidden** — the specification overturns
their behaviour:

| Test file | What changed and why |
|---|---|
| `test_call_workflow.py` | 201 → **202**; `_run_call` now drives the worker. Determinism re-asserted across `initiate`/`fetch_run` (the M1 `run_conversation` no longer exists). `CallSessionResult` assertions moved to the stored transcript. "AI screening assistant" → the approved M2 wording. |
| `test_recording_consent.py` | **Rewritten for the opposite policy.** M1 asserted a recording artifact appears when permission is granted; M2 asserts none ever appears, parametrised across granted/denied/unknown. |
| `test_consent.py` | 201 → 202. |
| `test_answer_correction.py`, `test_excel.py`, `test_dashboard_and_audit.py` | Drive the worker before asserting on answers. `call.started` → `call.initiated` + `call.dialled`. |
| `test_health_and_metadata.py` | Permission vocabulary gains `withdrawn`. |

Bugs these suites caught, all fixed:

1. `mark_failed` received a **vacancy** instead of a **call job** — the local
   variable `job` shadowed the job parameter.
2. Run-id validation rejected every real run id (digits-only regex).
3. Withdrawal never reached the candidate row (Part C gap).
4. A retried dial could **re-dial the candidate** after a reconcile failure.
5. Migration reconciliation skipped columns added after a DB reached v2 — caused a
   real startup crash.
6. Mock seeded from the timestamped run id, so outcomes changed every second.
7. `CREATED → COMPLETED` was permitted by the lifecycle (now guarded).
8. Disclosure message rendered garbled text.

---

## 12. Build + typecheck + lint results

| Gate | Result |
|---|---|
| `python -m pytest` | **173 passed** |
| `npx tsc --noEmit` | **exit 0**, no errors |
| `npm run build` | **success** — 15 routes, static + dynamic as expected |
| Lint | **not run — not configured.** No ruff/black/eslint/prettier config, no lint script in `package.json`. Per the brief, not invented. |
| Format | **not run — not configured.** Same reason. |
| Clean-clone verification | fresh clone → `pip install -r requirements-dev.txt` → **173 passed**; `npm ci` → typecheck 0 → build success |

**Runtime gates (against a live server, Python 3.11.2, mock provider):**

| Gate | Result |
|---|---|
| Start returns without waiting | 202, `queued`, `transcript: null`, `answers: 0` in ~40 ms |
| Async completion | background worker completed the call; 12 answers, 44 turns, `reconciliation_state=confirmed` |
| **Restart recovery** | call queued **while the server was down** → server started → call dialled and completed **24 ms after startup** |
| Duplicate start | 409, exactly one call row |
| Duplicate webhook | `{"status":"duplicate"}`; one primary delivery, one recorded duplicate |
| Invalid webhook (malformed) | 400 |
| Wrong shared secret | 401 |
| Unknown run | `{"status":"ignored"}`, stored as `rejected` |
| Forged body | `{"status":"queued"}` then reconciler applied the **real** result: status stayed `completed`, answers 12, `fabricated present: False` |
| Replay webhooks | 3 seen, 2 queued, 1 duplicate skipped; state unchanged |
| Terminal absorbing | reconcile on a finished call → `applied: False`, "already terminal" |
| Cancel finished call | 409 |
| Cancel before dial | `cancelled`, `attempts: 0`, answers 0 — the dial never happened |
| Withdrawal block | 403 `ai_permission_withdrawn`, `do_not_contact: false` |
| Audit persistence | 57 events; `call.initiated`, `call.dialled`, `call.completed`, `call.cancelled`, `call.blocked_by_consent`, `webhook.received/duplicate/rejected` |
| Frontend | all routes 200; `/api` proxy reaches the backend; production bundle contains the M2 code; `metadata.disclosure_text` served |

---

## 13. Limitations

Reported plainly rather than papered over.

1. **No browser engine in this sandbox.** The UI is verified by typecheck, a
   successful production build, bundle inspection and the live API contract — **not
   by rendering**. Client-side pages serve a "Loading…" shell before hydration, so
   HTML inspection cannot confirm hydrated state. Do not read this report as
   evidence that the screens were seen working.
2. **No live provider, no telephony, no audio.** Everything runs on the mock
   adapter. Dograh/Vobiz/Deepgram/Groq/Sarvam remain proposed, not approved.
3. **The mock is a plausible simulation, not a model of a real conversation.** It
   cannot surface the failure modes a real ASR/LLM stack has (barge-in, misheard
   numbers, accent drift).
4. **Post-call webhooks are not HMAC-signed** by Dograh. The shared secret proves
   who sent, not what they sent; the pull-before-trust design is what carries the
   security weight. A future Vobiz integration must add its own HMAC with
   timestamp replay protection.
5. **No authentication on the API.** Single-user local use only, as in M1.
6. **Recording cannot be validated.** Source-level suppression is unverified on
   every provider; the code refuses to claim otherwise.
7. **Single worker process.** Claiming is concurrency-safe within a process and
   across processes on the same database, but no multi-process deployment was
   exercised.
8. **SQLite.** A concurrent-write production deployment would need PostgreSQL; the
   claim query is written to be portable but only SQLite was tested.
9. **No push to GitHub.** The commit exists only in this workspace.

---

## 14. Requirements for M2.4

Prerequisites, not a wish list.

1. **Verify recording suppression at the provider level, independently**, for
   whichever engine is chosen — by observing a real call, not by reading docs. Only
   then flip `provider_recording_suppression_verified` and `recording_enabled`.
2. **Real provider credential handling.** `DOGRAH_API_KEY` / webhook secret /
   base URL via a secret store; no secrets in logs (already enforced) and no
   secrets in the repository.
3. **Dograh activation** behind the existing boundary: replace the inert adapter,
   keep `fetch_run` as the only answer source, and confirm the run-id ownership
   check against the real API's id shape.
4. **Consent withdrawal propagation to the provider.** M2 stops *our* processing.
   M2.4 must also instruct the provider to delete its copy, and prove it did.
5. **PostgreSQL migration** plus a multi-worker deployment test, including
   concurrent claim behaviour and dead-letter handling under load.
6. **API authentication** before any non-local exposure.
7. **Retention policy implementation.** Part C specifies a separate retention
   policy for pre-withdrawal audit data; M2 keeps minimal audit but does not yet
   implement scheduled purge.
8. **Real-conversation evaluation** — ASR accuracy on Indian English names and
   numbers, LLM latency budget, and a measured cost per call against the ~$0.036/min
   list estimate recorded in the M2.1 audit.
9. **Webhook HMAC + timestamp replay window** for any carrier-facing endpoint,
   separate from the post-call notification path built here.

---

## Verdict

# CONDITIONAL PASS

**Why pass.** Every Part A–E requirement is implemented and demonstrably works on
a live server, not just in tests. The 17 acceptance scenarios are covered by 29
tests; 173 tests pass five consecutive runs and from a clean clone. Restart
recovery was proven by queueing work while the server was down. The security
properties that matter are enforced and measured: a forged webhook cannot fabricate
an answer, replay cannot apply twice, terminal states cannot be overwritten, and a
withdrawn candidate cannot be called. Eight genuine defects were found by the new
tests and fixed, two of which (double-dial, candidate permission not updated) would
have caused real harm in production.

**Why conditional.** Three gaps cannot be closed inside this milestone's own
restrictions:

1. Recording safety is asserted by *configuration*, not verified against a real
   provider. Part D explicitly forbids claiming the source-level suppression is
   verified, and it is not. Until it is, recording must stay off — which it is.
2. The HR UI is verified by build, typecheck and API contract, but **not rendered**.
   No browser engine exists in this environment, and saying otherwise would be a
   false claim.
3. Everything runs on a mock. The conversation behaviours pass against a plausible
   simulation; whether a real ASR/LLM stack reproduces them is unproven.

None of these are defects in the delivered work; they are the boundary of what
₹0 and no live provider can establish. On the criteria that can be evaluated here —
architecture, asynchronous correctness, webhook trust model, withdrawal handling,
data model, and regression safety — the milestone holds.

**Stopped at M2.3 as instructed. M2.4 not started. No live voice provider
activated. Nothing pushed.**
