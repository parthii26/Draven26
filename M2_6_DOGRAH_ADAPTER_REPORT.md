# M2.6 — Dograh Adapter Implementation & Integration Readiness

**Date:** 2026-12-11
**Milestone:** M2.6 (§4–§16)
**Verdict: CONDITIONAL PASS**

Implementation is complete and locally verified. Activation is **blocked** by two
provider-side gaps that no amount of adapter work can close. Draven remains on the
simulator.

| | |
|---|---|
| Starting commit | `54a6c20` |
| Final commit | `7a0a9e2` |
| Branch | `arena/f7ef523c-draven26` (not pushed) |
| Python | 3.11.2 |
| Node | v22.22.3 |
| Backend tests | **581 passed, 0 failed, 0 skipped** (was 451) |
| TypeScript | `tsc --noEmit` exit 0 |
| Frontend build | exit 0, 16 routes |
| New tests | +130 (103 backend assertions added across 3 files; see §10) |

---

## 1. Findings

Six findings changed the design. Each was verified from source, not assumed.

**1.1 — Dograh has no disclosure or consent concept.**
A repository-wide search for `ai_disclosure`, `disclosure_status`,
`disclosure_acknowledged`, `consent_given`, `consent_status`, `ai_consent` returns
**zero occurrences**. M2.5's design assumed the signal might be missing; in fact it
is absent from the provider entirely.
→ Disclosure resolves to **UNKNOWN** on every live call unless a workflow is built
to emit it.

**1.2 — There is no API to terminate a live call.**
`end_call` is a workflow *tool* executed inside Dograh's pipeline
(`EndCallToolDefinition`, `engine.end_call_with_reason`). The only `cancel` route in
the repository is `POST /workflow/builder/{session_id}/runs/{run_id}/cancel`, which
belongs to the workflow builder's text-run runtime and has nothing to do with
telephony.
→ Provider-side withdrawal is **unsolvable with the current API**.

**1.3 — Run details are reachable with the API key.**
`get_user` checks `X-API-Key` before falling back to a JWT. One credential covers
triggering and retrieval. M2.4 had assumed two.
→ Simplifies configuration; no token refresh path needed.

**1.4 — `"completed"` is not a status.**
A finished run reports *how* it ended: `user_hangup`, `end_call`,
`call_duration_exceeded`, … Only `FAILED_CALL_STATUSES =
("error", "failed", "pipeline_error", "unexpected_error")` means failure.
→ **This was a live-call defect in existing code**, fixed in §4.

**1.5 — The trigger response has no `workflow_id`.**
`TriggerCallResponse{status, workflow_run_id, workflow_run_name}`. The run-details
route needs a workflow id.
→ It must be configured. Inferring it from a payload would mean guessing which
workflow produced a run.

**1.6 — A `DograhAdapter` already existed as an inert stub.**
Every lifecycle method raised "not activated in M2.5". It was activated in place
rather than replaced, and its 20 normalisation helpers were already live.

---

## 2. Verified contracts

Full detail in `M2_6_DOGRAH_API_CONTRACTS.md`. Summary:

| Operation | Method & path | Auth | Result |
|---|---|---|---|
| Trigger a call | `POST /api/v1/public/agent/workflow/{workflow_uuid}` | `X-API-Key` | `{status, workflow_run_id, workflow_run_name}` |
| Fetch run | `GET /api/v1/workflow/{workflow_id}/runs/{run_id}` | `X-API-Key` | Full run record incl. `gathered_context`, `cost_info`, `transcript_url` |
| Terminate a call | — | — | **Does not exist** |
| Disclosure event | — | — | **Does not exist** |
| Dry run | `POST /api/v1/workflow/{workflow_id}/runs` | JWT/API key | `{mode, name}`, places no call |

`workflow_uuid` is the workflow's **Agent UUID**, explicitly not an API Trigger
node's `trigger_path` — a different route serves that, and the docs are emphatic
that they are not interchangeable.

Duration: `cost_info.call_duration_seconds`, falling back to
`usage_info.call_duration_seconds`.

Transcript: `transcript_url` in the run record, authorised by a per-run
`public_access_token` that may appear in the query string — which is why the
fetcher forbids logging URLs.

---

## 3. Implementation

### Files added

| File | Purpose |
|---|---|
| `backend/app/adapters/dograh_http.py` | Hardened HTTPS client, stdlib only |
| `backend/tests/dograh_contract_server.py` | Local HTTPS server modelling the verified contracts |
| `backend/tests/test_m2_6_dograh_adapter.py` | 82 adapter tests |
| `backend/tests/test_m2_6_config.py` | 37 configuration tests |
| `M2_6_DOGRAH_API_CONTRACTS.md` | Endpoint-by-endpoint verification |
| `M2_6_DOGRAH_INTEGRATION_READINESS.md` | Setup, architecture, blockers |

### Files modified

| File | Change |
|---|---|
| `backend/app/adapters/dograh_boundary.py` | Real `DograhAdapter`; `FAILED_CALL_STATUSES`; corrected `determine_status` |
| `backend/app/adapters/mock_dograh.py` | Provider selection in `get_call_adapter`, no fallback |
| `backend/app/config.py` | `ALLOWED_CALL_PROVIDERS`, `DOGRAH_*`, activation guard, CORS fix |
| `backend/app/services/storage.py` | `write_transcript` records real provenance |
| `backend/app/services/transcripts.py` | Passes that provenance |
| `backend/.env.example` | Documents every new setting |
| `backend/tests/test_m2_5_provider_mapping.py` | 1 test updated, 3 added |

### The adapter

`DograhAdapter` composes the existing boundary helpers rather than duplicating them:

- **`initiate`** builds its URL through `build_trigger_url`, posts the documented
  body, and returns `ACCEPTED` with the run id, or `UNKNOWN` when a 2xx carried no
  run id — a call may exist that cannot be addressed.
- **`fetch_run`** builds its URL through `build_run_url` and normalises via
  `normalise_run`.
- **`cancel`** raises `termination_unsupported` and sends **no request**.
- **`capability_report`** states termination, disclosure and recording proof as
  unsupported, in words an operator can act on.

The adapter holds no session and writes nothing to the database. A conversation is
never contained in one request: `initiate` returns as soon as the provider accepts
the call, and the result arrives later through the existing reconciliation path.

### No silent fallback

`get_call_adapter()` raises `EngineUnavailable` naming the specific missing values
when `dograh` is selected but incomplete. It never returns the simulator. A fallback
would produce a screening nobody telephoned for, carrying `is_simulated=False`.

That exception is already handled by the worker as a retryable job failure with the
message recorded, so misconfiguration is visible in the job record rather than
swallowed.

---

## 4. Status mapping — the defect found and fixed

`determine_status` previously treated any unrecognised `call_status` on a finished
run as `INCOMPLETE`. Since a real completed call reports `user_hangup`, **every
completed live call would have been recorded incomplete**. Fixed using the
provider's own failure vocabulary:

| `call_status` | `is_completed` | Result |
|---|---|---|
| `user_hangup`, `end_call`, `call_duration_exceeded`, … | true | `COMPLETED` |
| `error` / `failed` / `pipeline_error` / `unexpected_error` | true | `FAILED` |
| one of the four failures | false | `FAILED` |
| unrecognised | false | unresolved — keep waiting |
| absent | true | `INCOMPLETE` |
| absent | false | unresolved |

One M2.5 test asserted the old behaviour. It was **updated with an explanation, not
deleted**, and three tests were added covering the failure vocabulary, the
non-failure vocabulary, and the unfinished-run case that preserves the old safety
property.

---

## 5. Identifier handling

| Identifier | Validation | Source |
|---|---|---|
| Workflow UUID | `[A-Za-z0-9_-]{8,128}` | Configuration |
| Workflow id | digits only, ≤19 chars | Configuration |
| Run id | `[A-Za-z0-9._-]`, 1–64, alphanumeric at both ends, no `..` | Provider response |

Both URLs are built by the boundary helpers, then the client takes only the **path**
and re-derives scheme, host and port from configuration, refusing any mismatch. A
provider URL is never trusted to name its own destination, so even a URL produced by
bad code cannot send the API key to another host. `build_trigger_url` and
`build_run_url` are both exercised through the adapter by test, so neither is dead.

An invalid run id is refused **before any request is made**.

---

## 6. Mock results — what was actually tested

A local HTTPS server (`dograh_contract_server.py`) models the verified contracts and
records every request. It generates a throwaway certificate per test; the client
verifies it against a temporary trust anchor. **TLS verification is never
disabled**, and there is no flag that would allow it.

Coverage:

- Authentication: key in header, never in the URL, same key for both routes.
- Exact paths for both documented routes; trigger body limited to documented fields.
- Initiation, run-id capture, configured workflow id reported not inferred.
- 2xx without a run id → `UNKNOWN`, not rejected.
- Run detail: pending → `QUEUED`, in-progress → `IN_PROGRESS` (unresolved),
  finished → `COMPLETED`, and all four failure values → `FAILED`.
- Duration from the documented field; absent duration → `0`, never invented.
- Transcript URL surfaced; absent URL does not fabricate one.
- Disclosure: absent → `UNKNOWN`; unproven snapshot cannot complete a screening;
  unrecognised string → `UNKNOWN`; boolean `true` → `DISCLOSED` but never
  `ACKNOWLEDGED` (a claim, not candidate consent); `refused` → `DECLINED`.
- Withdrawal signal outranks a completed status.
- Termination: raises, sends no request, capability report says unsupported.
- Recording: `recording_suppression_verified is False`; the snapshot has **no**
  recording field, so a provider `recording_url` dies at the boundary and no audio
  is fetched.
- Failures: 401/403 rejected and not retried; 404 and 422 rejected; 400 rejected;
  5xx → `UNKNOWN` (retrying could dial twice); timeouts; malformed JSON not
  retried; JSON array rejected; dropped connection; redirects not followed;
  retry exhaustion bounded to exactly N requests.
- Identifiers: 7 hostile run ids refused with no request emitted; non-numeric
  workflow id refused; path cannot acquire an authority or a double slash.
- Origin guard: 4 hostile URLs refused before the key is sent.
- Secret hygiene: key absent from `repr`, errors and logs.
- SSRF: 3 hostile transcript URLs refused even with their hosts deliberately
  allow-listed, proving the network guard — not the hostname check — is load-bearing.

### What these results do not prove

Local mocks demonstrate **protocol conformance**. They cannot demonstrate live
compatibility, and this report does not claim it. No live Dograh instance was
contacted; no account, key or telephone number exists.

---

## 7. Disclosure

**Status: BLOCKED.**

The provider has no disclosure concept (§1.1). The adapter maps a field that will
be absent on live traffic, and M2.5's fail-closed logic already resolves it to
`UNKNOWN`. `normalise_run` sets the field explicitly, so the `EngineRunSnapshot`
default of `DISCLOSED` is never used — verified by test.

M2.5's gate then downgrades `SCREENING_COMPLETED` to `PARTIAL_SCREENING` and blocks
HR sign-off. That is re-verified in M2.6 against a **real adapter snapshot**, not
just the mock.

There is a path forward, and it is honest: a workflow can declare
`extraction_variables: [{name: ai_disclosure_status, type: string, prompt: …}]` and
reference it from a `webhook` node's free-form `payload_template`, populating
`gathered_context`. Draven would then read it. Until a workflow is built that way,
every live call is UNKNOWN and no live screening can complete.

No disclosure event was fabricated at any point.

---

## 8. Withdrawal and End Call

**Status: BLOCKED.**

The §8 sequence is: stop AI → cancel pending responses → stop audio → **end the
call** → persist withdrawal → audit → block further AI.

Draven can do every step except the one that matters: **ending the call**. There is
no documented API for it (§1.2).

`cancel()` therefore raises rather than returning `True`, and issues no HTTP request
— asserted by a test. A `cancel()` that updated only Draven's database would mark the
candidate's record stopped while the provider kept talking to them.

The M2.5 database-side withdrawal machinery remains intact and correct; it simply
cannot complete the sequence against this provider. Live activation stays blocked.

---

## 9. Recording risks

**Status: DISABLED, activation blocked.**

- Provider-side recording is **on by default**; only a server-wide
  `ENABLE_CALL_RECORDING_UPLOAD=false` disables it, and there is **no retention
  setting**.
- No per-workflow switch and no documented way to prove suppression for a given
  call.
- `recording_url = null` when absent — consistent with suppression, **not proof** of
  it.

`recording_suppression_verified` stays `False` and is reported in the capability
report. Draven fetches no audio, stores no audio, and serves no recording URL; the
canonical snapshot carries no recording field. **No source-level suppression claim
is made.**

---

## 10. Configuration behaviour

`CALL_PROVIDER` accepts `mock` (default) or `dograh`. Anything else is refused at
startup.

Activation is a conjunction of six conditions: provider selected, `DOGRAH_ENABLED`,
https base URL, API key, workflow UUID, integer workflow id. `dograh_is_activated`
is a computed property, so it cannot drift from the configuration it describes.

Verified behaviours:

- Default is `mock`; `DOGRAH_ENABLED` defaults to `false`.
- `CALL_PROVIDER=dograh` alone activates nothing.
- A plaintext base URL is refused (the key would travel in clear text).
- Missing values are named individually, and never include the key.
- Selecting `dograh` incompletely **raises** — no fallback to mock.

### §13 housekeeping — two real bugs fixed

**`CORS_ORIGINS` crashed startup.** `pydantic-settings` decodes list fields before
validators run, so the comma-separated value this project's own `.env.example`
documents raised `SettingsError` at import. A clean checkout following the
instructions could not start. Fixed with the same `NoDecode` annotation used for
`transcript_allowed_hosts` in M2.5.1; comma-separated, JSON-array and list forms all
parse, and the default is unchanged.

**`storage.write_transcript` hardcoded `"simulated": True`.** Accurate while the
simulator was the only engine, but it would have stamped a real call's transcript as
simulated — an artifact-level lie outliving the request. Now takes `simulated`,
defaulting to `True` so untouched callers keep the safe reading, and fed from
`call.is_simulated`.

A third issue surfaced while writing the example file: the optional telephony ids
ship as `""`, which failed int parsing. Empty now means "unset". A test loads
`.env.example` verbatim and asserts a safe, mock-only configuration — because both
of these traps were invisible until someone followed the instructions.

---

## 11. Test totals

| | Before | After |
|---|---|---|
| Passed | 451 | **581** |
| Failed | 0 | 0 |
| Skipped | 0 | 0 |

New test files: `test_m2_6_dograh_adapter.py` (82),
`test_m2_6_config.py` (37). `test_m2_5_provider_mapping.py` gained 45 lines and lost
2 — one assertion replaced, nothing weakened. No test was deleted or skipped.

Frontend: `tsc --noEmit` exit 0. Production build exit 0, 16 routes, unchanged from
M2.5.1 (the frontend was not touched in this milestone).

Retrieval, reconciliation, queue, restart recovery, withdrawal and SSRF suites were
re-run: 65 passed.

---

## 12. Security

| Property | Mechanism |
|---|---|
| Key never leaks | Header only; excluded from `repr`, errors, logs; tested |
| No arbitrary destinations | Origin re-derived from config; mismatch refused pre-send |
| TLS always verified | No `verify=False`; plaintext base URL refused at construction |
| Redirects not followed | 3xx is an error, not a hop |
| Identifiers contained | Validated, quoted, refused before any request |
| Bounded work | Timeouts plus capped retries; 4xx never retried |
| Transcripts guarded | M2.5.1 SSRF allow-list is the only path; no second route |
| No new dependency | stdlib only; `httpx` stays dev-only |

---

## 13. Blockers

Four, in order of severity:

1. **No call-termination API.** Withdrawal cannot stop a live call. §8 cannot
   complete.
2. **No disclosure or consent signal.** Every live call resolves UNKNOWN, blocking
   screening completion by design. §7 cannot complete.
3. **No recording-suppression proof.** Recording is on provider-side by default with
   no retention control. §9 cannot complete.
4. **Never tested live.** Every claim here is local-contract only.

Blockers 1 and 2 are provider limitations, not Draven defects. Closing them requires
either a provider change or an explicitly approved, honestly-labelled workflow
contract.

---

## 14. Deployment reality (documented, not performed)

Recorded so the decision is informed; nothing was executed.

- **Docker Compose only.** Local Docker **cannot place calls** — Dograh's own docs
  say so: no public URL, no telephony. A public HTTPS endpoint is mandatory.
- **8 GB RAM / 4 vCPU minimum**; ports 80/443 TCP, 3478/5349 TCP+UDP, UDP
  49152:49200. Remote setup runs as root; certificates via `sslip.io`.
- **Vobiz India**: domestic numbers only, KYC, DLT PE registration with a 6-character
  header, **media anchoring enforced** — constraining where the backend may run.
  **Pricing for India is on request**, so no honest INR budget figure exists.
- AI disclosure is mandatory for marketing calls; cold calling without documented
  consent is prohibited.

No Docker, WSL, deployment or tunnel was used in this milestone.

---

## 15. Verdict

**CONDITIONAL PASS.**

The adapter is implemented against verified contracts, tested end-to-end against a
local server over real TLS, and wired behind the existing abstraction with the
simulator untouched and still the default. Configuration safeguards hold: activation
requires six independent conditions, misconfiguration is loud, and there is no
silent fallback.

It is **not** activation-ready, for reasons outside Draven's control:

- Withdrawal cannot end a live call (§8 blocked).
- Disclosure resolves to UNKNOWN, so screening cannot complete (§7 blocked).
- Recording suppression cannot be proven (§9 blocked).
- No live instance was ever contacted.

Recommended next step, on approval: build the workflow-side disclosure contract
(backed by `extraction_variables`) and document it as an explicit, unverified-until-
demonstrated assumption. That closes blocker 2 only. Blocker 1 requires a provider
capability that does not currently exist.

**Stopping here. No M2.7 work has begun.**
