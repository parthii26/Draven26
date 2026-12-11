# M2.6 — Dograh Adapter: Integration Readiness

**Status: implemented and locally verified. NOT activated.**
The adapter is real code, tested against a local contract server. It has never
spoken to a live Dograh instance, no account exists, and no call has been placed.
Ships switched off, with the simulator as the default provider.

Companion document: `M2_6_DOGRAH_API_CONTRACTS.md` — the endpoint-by-endpoint
verification these notes assume.

---

## 1. Local setup (unchanged for normal development)

Nothing about local development changes. The default configuration is the
simulator, and it needs no network, no credentials and no provider:

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # CALL_PROVIDER=mock, DOGRAH_ENABLED=false
python -m uvicorn app.main:app --reload --port 8000
```

Ports: **backend 8000**, **frontend 3000**. The frontend talks to the backend
directly; there is no proxy and no tunnel.

> No Docker, no WSL, no container instructions here by request — deployment shape
> is documented separately in §7.

### Running the tests

```bash
cd backend
.venv/bin/python -m pytest -q                    # whole suite
.venv/bin/python -m pytest tests/test_m2_6_dograh_adapter.py -q
.venv/bin/python -m pytest tests/test_m2_6_config.py -q
```

The adapter tests start a real HTTPS server on `127.0.0.1` with a throwaway
self-signed certificate and a short-lived process. They need `cryptography` or the
`openssl` binary; they skip loudly rather than disabling TLS verification if
neither is present.

---

## 2. Architecture

```
  API / worker
      │  get_call_adapter()            ← provider selection, no fallback
      ▼
  CallEngineAdapter (base.py)          ← the stable interface
      ├── MockDograhAdapter            ← default, fully functional
      └── DograhAdapter                ← real provider (M2.6)
              │
              ├── dograh_boundary        pure functions: URLs, status, disclosure,
              │                          withdrawal, transcript normalisation
              ├── dograh_http            one hardened HTTPS client
              └── transcript_fetch       the M2.5.1 SSRF-guarded fetcher
```

Three boundaries worth understanding:

**The adapter never touches the database.** It returns an `InitiationResult` or an
`EngineRunSnapshot`; persisting the run id, applying answers, and advancing the call
state belong to `services/calls.py` and the worker. This keeps the adapter testable
without a session and keeps provider concerns out of the domain model.

**Normalisation is pure.** `dograh_boundary` contains no I/O: given a payload it
computes a status, a disclosure state, a duration. That is why 114 mapping tests
existed before any adapter did, and why the adapter itself is thin.

**One HTTP client, and the origin is re-checked.** URLs come from the boundary
helpers (`build_trigger_url`, `build_run_url`), which are the single source of truth
for the documented routes. The client then takes only the *path* from that URL and
re-derives scheme, host and port from configuration, refusing any mismatch. So a URL
built by bad code still cannot send the API key to another host — a provider URL is
never trusted to name its own destination.

### The async flow is unchanged

```
enqueue ─► worker claims job ─► adapter.initiate() ─► persist run id
                                                         │
              webhook (optional)  ───────────────────────┤
                                                         ▼
                          reconciliation ─► adapter.fetch_run() ─► normalise
                                                         │
                                    ┌────────────────────┴───────────┐
                              transcript_url                  answers, status
                                    │
                          transcript_fetch (allow-list)
```

A conversation is never held inside one request. `initiate` returns as soon as the
provider accepts the call; the result arrives later through reconciliation.

---

## 3. Configuration

All settings live in `backend/app/config.py` and are documented in `.env.example`.
The shipped example yields a safe, mock-only configuration — there is a test for
that, because copying the example is the first thing anyone does.

| Setting | Default | Meaning |
|---|---|---|
| `CALL_PROVIDER` | `mock` | `mock` or `dograh`. Only these two. |
| `DOGRAH_ENABLED` | `false` | Second, independent switch. |
| `DOGRAH_BASE_URL` | `""` | Must be `https://`. |
| `DOGRAH_API_KEY` | `""` | Sent only as `X-API-Key`. |
| `DOGRAH_WORKFLOW_UUID` | `""` | The workflow's **Agent UUID**. |
| `DOGRAH_WORKFLOW_ID` | `""` | Integer id for run-details. |
| `DOGRAH_TELEPHONY_CONFIGURATION_ID` | unset | Optional routing. |
| `DOGRAH_FROM_PHONE_NUMBER_ID` | unset | Optional caller ID. |
| `DOGRAH_TIMEOUT_SECONDS` | `15` | Per-request timeout. |
| `DOGRAH_MAX_ATTEMPTS` | `3` | Transient failures only. |

### Activation is a conjunction

`settings.dograh_is_activated` requires **all** of: the provider selected, the
enable flag, an https base URL, an API key, a workflow UUID, and an integer workflow
id. Anything missing is listed by `dograh_configuration_problems()` and raised by
the factory.

### There is no silent fallback

Selecting `dograh` without configuring it raises `EngineUnavailable` naming the
missing values. It does **not** return the simulator. The distinction is the point
of the milestone: a fallback would produce a screening nobody phoned anyone for,
labelled as a real call.

### Why the workflow id is configured, not discovered

The trigger response is
`{status, workflow_run_id, workflow_run_name}` — **no workflow id**. Since the
run-details route needs one, it must come from configuration. Inferring it from a
payload would mean guessing which workflow produced a run.

---

## 4. Verified contracts (summary)

Full detail in `M2_6_DOGRAH_API_CONTRACTS.md`.

| Operation | Endpoint | Auth |
|---|---|---|
| Trigger a call | `POST /api/v1/public/agent/workflow/{workflow_uuid}` | `X-API-Key` |
| Fetch run details | `GET /api/v1/workflow/{workflow_id}/runs/{run_id}` | `X-API-Key` (checked first) |
| Terminate a call | **does not exist** | — |
| Disclosure signal | **does not exist** | — |

Run status is **not** a `status: "completed"` field. It is `is_completed` plus
`gathered_context.call_status`, whose value says *how* the call ended. Only
`("error", "failed", "pipeline_error", "unexpected_error")` mean failure; the rest
of the vocabulary (`user_hangup`, `end_call`, `call_duration_exceeded`, …) means a
finished call.

---

## 5. What is unsupported, and why

### Termination — the blocking gap

**No documented API terminates a live voice call.** `end_call` is a workflow *tool*
executed inside Dograh's own pipeline; the only `cancel` route belongs to the
workflow builder's text-run runtime.

`DograhAdapter.cancel()` therefore raises `EngineRejected("termination_unsupported")`
and issues **no HTTP request**. This is deliberate. A `cancel()` that updated only
Draven's database would mark the candidate's record "stopped" while the provider
kept talking to them — the exact failure the product policy forbids.

**Consequence:** the §8 withdrawal sequence cannot complete end-to-end. Draven can
stop its own work, record the withdrawal and block further AI use
(`services/withdrawal.py`, M2.5), but it cannot silence the call in progress. Live
activation is blocked on this.

### Disclosure — the other blocking gap

A repository-wide search for six disclosure/consent terms returns **zero**
occurrences. Dograh has no such concept.

What exists is the machinery to *build* one: an `agentNode` can declare
`extraction_variables: [{name, type, prompt}]`, and a `webhook` node's
`payload_template` is free-form and can reference
`{{gathered_context.<anything>}}`. So a workflow author can emit
`ai_disclosure_status` and Draven will read it.

Until a workflow does, every live call resolves to **UNKNOWN**, and M2.5's gate
already refuses to complete a screening on UNKNOWN. The adapter does not fabricate
the signal and does not default to DISCLOSED — `normalise_run` always sets the field
explicitly, and `determine_disclosure` returns UNKNOWN for anything it cannot
positively verify.

**Consequence:** live screening cannot complete. Reported as **blocked**.

### Recording

Recording exists provider-side (`recording_url`, `user_recording_url`,
`bot_recording_url`), is **on by default**, and has no retention setting. There is no
per-workflow switch and no documented way to prove suppression for a specific call.

`recording_suppression_verified` stays `False`. The adapter exposes the capability
and never claims suppression. No audio is fetched, stored or served, and the
canonical snapshot has no recording field at all, so a `recording_url` dies at the
boundary.

---

## 6. Security properties

| Property | How it holds |
|---|---|
| The API key never leaks | Header only; excluded from `repr`, errors and logs; asserted by tests |
| No arbitrary destinations | Origin re-derived from config; a mismatched host, port or scheme is refused before sending |
| TLS always verified | No `verify=False` anywhere; a plaintext base URL is refused at construction |
| Redirects not followed | A 3xx is an error, not a hop to an unapproved host |
| Identifiers cannot escape | Run ids validated against `[A-Za-z0-9._-]` with no `..`; workflow ids integers |
| Bounded work | Timeouts plus a capped retry budget; 4xx never retried |
| Secrets out of logs | Redaction of `token|secret|key|password|signature` in payload helpers |
| Transcripts still guarded | The M2.5.1 SSRF allow-list is the only transcript path |

---

## 7. Deployment requirements (documented, not performed)

Recorded so the decision is informed; **nothing here was executed.**

- **Docker Compose only.** Dograh publishes no non-container deployment. Stack:
  `dograh-api`, `dograh-ui`, Postgres, Redis, MinIO.
- **Local Docker cannot place calls.** Dograh's own documentation is explicit: no
  public URL, no telephony. A public HTTPS endpoint is required.
- **Minimum 8 GB RAM / 4 vCPU.** Ports 80/443 TCP, plus 3478/5349 TCP+UDP and
  UDP 49152:49200 for TURN. Remote setup must run as root; certificates come via
  `sslip.io`.
- **Vobiz telephony, India.** Domestic numbers only, KYC required, DLT PE
  registration with a 6-character header, and media anchoring enforced — a compliant
  call must be anchored in India, which constrains where the backend runs.
- **AI disclosure is mandatory** for marketing calls, and cold calling without
  documented consent is prohibited. **Pricing for India is on request** — no INR
  rate is published, so no budget figure can be stated honestly.

---

## 8. Live-activation blockers

All four must clear before `DOGRAH_ENABLED=true` is defensible:

1. **No call termination API.** Withdrawal cannot stop a live call.
2. **No disclosure or consent signal.** Every call resolves to UNKNOWN, which
   blocks screening completion by design.
3. **No recording suppression proof.** Recording is on provider-side by default
   with no retention control.
4. **Never tested against a live instance.** Every claim in this milestone is
   local-contract only.

---

## 9. What this milestone does and does not prove

**Proven, locally:**
- Draven speaks the documented protocol: paths, header, body, both routes.
- Status mapping handles the real `EndTaskReason` vocabulary and the four failure
  values.
- Auth failures, validation failures, 5xx, timeouts, malformed bodies, dropped
  connections and retry exhaustion are each handled distinctly.
- Identifiers cannot alter the destination.
- The simulator is untouched and remains the default.
- A misconfiguration is loud and never falls back.

**Not proven, and not claimed:**
- That a live Dograh instance accepts these calls.
- That a real call's payload matches the local contract server in every field.
- That recording is suppressed.
- That withdrawal works end-to-end.

Local mocks demonstrate protocol conformance. They cannot demonstrate live
compatibility, and this document does not.
