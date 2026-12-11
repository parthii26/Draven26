# M2.4 — Dograh Deployment & Integration Feasibility Audit

**Milestone:** M2.4 (audit only)
**Repository:** `parthii26/Draven26`
**Branch:** `arena/f7ef523c-draven26`
**Audited commit:** `08ab54d` — *"M2.2 + M2.3: asynchronous call engine and recruitment conversation"*
**Audit date:** 2026-12-10
**Documents verified:** 2026-12-10 (see §Sources for the verification stamp per page)

**Scope of this milestone:** *audit only.* No code was modified, no dependency installed, no Docker or WSL2 installed, no account created, no API key requested, no deployment performed, no telephone call placed, no provider activated, nothing pushed. This document is the deliverable. **Work stops here pending approval.**

---

## 0. Executive summary

| Question | Answer |
|---|---|
| Can Draven talk to Dograh on the wire today? | **No.** Three URL/body defects (§1.4) and one data-mapping defect (§1.5) guarantee failure on the first real call. |
| Is Dograh's API surface a fit? | **Largely yes.** Every primitive Draven needs exists — trigger, run fetch, transcript, recording, `initial_context`, `gathered_context`, webhooks. |
| Can Dograh run without Docker? | **No documented path.** It is a 5-service stack (API + UI + Postgres + Redis + MinIO), not a pip package (§2.3). The Python SDK is a *client* for the hosted API, not the platform. |
| Can Dograh run on the user's machine? | **Probably not.** Windows requires WSL2 + ≈8 GB RAM dedicated to Docker (§2.2, §4). |
| Is Vobiz supported? | **Yes — first-class**, documented provider with Auth ID/Token and auto-created Applications (§6.1). |
| Can an Indian B2C recruitment campaign legally run? | **Not on a personal/individual account.** India needs an India-registered business, DLT Principal Entity, and 140-series numbers; 160-series is BFSI-only and commercial recruitment does not qualify (§6.3). |
| Is recording suppression verified? | **No — and it is not achievable.** Dograh cannot suppress recording per call (§7). |
| Will Draven know if a candidate withdrew consent? | **No — and that is the most serious finding in this audit** (§7.3). |
| Verdict | **NOT READY** for live activation. **CONDITIONAL** for continued ₹0 development (§12). |

**Bottom line for a ₹0 budget:** every path that touches a real phone number costs money and requires a business entity. The only genuine ₹0 path is to **keep developing against the mock** and spend the next milestone fixing the contract defects this audit found — which is also the highest-value work, because those defects are what would break the first live call.

---

## 1. Existing integration readiness

### 1.1 What is actually in the repository

Verified live this audit, not taken from prior reports.

| Item | Location | State |
|---|---|---|
| Provider boundary | `backend/app/adapters/dograh_boundary.py` | Pure functions; deliberately **inert**, no I/O |
| Real adapter | `DograhAdapter` (`dograh_boundary.py:336`) | Every method raises `EngineUnavailable("provider_not_activated")` |
| Mock adapter | `backend/app/adapters/mock_dograh.py` | Fully functional; drives all 173 tests |
| Factory | `get_call_adapter()` (`mock_dograh.py:700`) | Returns `MockDograhAdapter` **unconditionally** |
| Startup gate | `config._validate_provider` (`config.py:120`) | Rejects any `CALL_PROVIDER` other than `"mock"` — the app will not boot with `dograh` |
| Config fields | `config.py:86–102` | `dograh_base_url`, `dograh_api_key`, `dograh_webhook_secret`, `recording_enabled=False`, `provider_recording_suppression_verified=False` all already declared |
| Inbound webhook | `backend/app/api/routes/webhooks.py` | `POST /webhooks/dograh`, `X-Draven-Webhook-Secret`, constant-time compare, 413 before parse |
| Run-id extraction | `backend/app/services/events.py` (`_RUN_ID_KEYS`, `_RUN_ID_RE`) | Tolerant of three key spellings |

**This is a well-built boundary.** Config, webhook auth, run-id extraction, reconciliation, and the never-lie recording posture were all designed before the provider was activated. The defects below are *contract drift*, not architecture failure — the shape is right, the URLs and field names are wrong.

### 1.2 The provider is correctly dormant

`CALL_PROVIDER` is validated to `"mock"` at startup and `get_call_adapter()` never branches. No accidental live path exists. This should be preserved as-is until §11 is complete.

### 1.3 Non-negotiable assets that must survive any M2.5 work

- `backend/app/services/jobs.py` — the M1 **vacancy** service. Must remain byte-identical.
- Human-readable `block_reasons` must not be replaced by machine codes (codes may accompany them).
- The "never lie about recording" contract in `calls.recording_info()` and `/health`.

### 1.4 Contract defects — URLs and bodies

Verified against the live OpenAPI schema embedded in Dograh's docs on 2026-12-10.

**D2 — run-details URL is missing the workflow id.** `build_run_url` (`dograh_boundary.py:117`) emits:

```
{base}/api/v1/workflow/runs/{run_id}
```

Dograh documents:

```
GET /api/v1/workflow/{workflow_id}/runs/{run_id}      # both path params typed integer, both required
```

Consequence: every live reconciliation would 404/422. Worse, **Draven does not store a `workflow_id` at all**, so `external_call_id` alone is structurally insufficient to fetch a run. A `dograh_workflow_id` must be persisted on the `Call` (or the job payload) at dial time.

**D3 — trigger URL is missing the UUID.** `build_trigger_url` emits `{base}/api/v1/public/agent/workflow`; the real route is `POST /api/v1/public/agent/workflow/{workflow_uuid}`.

**D5 — two trigger families are not interchangeable.** Dograh exposes:

| Route | Path parameter is |
|---|---|
| `POST /api/v1/public/agent/{uuid}` | the **API Trigger node UUID** |
| `POST /api/v1/public/agent/workflow/{workflow_uuid}` | the **Agent UUID** |

The docs explicitly warn against swapping them. Draven must decide which it uses and store that specific identifier; passing one where the other is expected fails.

**D4 — trigger body is insufficient.** `build_initiate_body` sends only `phone_number` and `initial_context`. The documented `TriggerCallRequest` also accepts `telephony_configuration_id` and `from_phone_number_id`, both nullable integers. `phone_number` is the only *required* field — so D4 is a **routing** defect, not a 422: without them the call falls back to the organisation's default telephony configuration and default caller ID. In Draven's design that is a consent-adjacent failure, because the caller ID determines which number the candidate sees.

### 1.5 Contract defect — the data mapping (most damaging)

`normalise_run` (`dograh_boundary.py:224`) reads status from the **top level**:

```python
status_raw = payload.get("call_status") or payload.get("status")
```

Dograh does **not** return either of those at the top level. The run-details response exposes `is_completed` (bool), `cost_info`, `gathered_context`, `transcript_url`, `recording_url`, and similar — and the status vocabulary lives **nested**:

```
gathered_context.call_status                  -> "pending" | "in_progress" | "completed" | "failed"
gathered_context.call_disposition             -> raw outcome
gathered_context.mapped_call_disposition      -> organisation-mapped outcome
cost_info.call_duration_seconds               -> duration
```

Reproduced this audit with a realistic payload shaped exactly as documented:

```
map_status(None)          -> failed
snapshot.status           -> failed
snapshot.duration_seconds -> 0
snapshot.turns            -> 0

VERDICT: a completed Dograh call is recorded as: FAILED
```

**Every real call would be recorded as `FAILED` with zero duration and zero transcript turns.**

Three separate causes, all in the same function:

1. **Status is nested, not top-level** → `None` → the map's catch-all returns `FAILED`.
2. **Duration is nested** under `cost_info.call_duration_seconds` → the `payload.get(...)` lookups miss → `0`.
3. **Transcript is not inline.** `_turns_from_payload` (`dograh_boundary.py:160`) reads a list from `payload["transcript"]` or `payload["turns"]`. Dograh returns a **`transcript_url`** to download instead. So `turns` would always be `[]`, and all downstream answer extraction would run on nothing.

### 1.6 The good news: the status vocabulary is already correct

`_STATUS_MAP` already contains `in_progress`, `in-progress`, `completed`, `failed`, `answered`, `ringing`, `queued`, `busy`, `no-answer`, `canceled`, and aliases. Verified live:

```
'in_progress' -> in_progress      'completed' -> completed      'failed' -> failed
```

So the vocabulary is **not** the problem. Only one gap exists: `pending` is unmapped and falls through to `FAILED` (it should map to `QUEUED`). The repair is therefore small and contained: **read the nested `gathered_context` / `cost_info`, fetch the transcript from `transcript_url`, and add `pending`.** That is a one-function change plus a stored `workflow_id` — material for M2.5, not a rewrite.

### 1.7 Defect D1 — two contradictory run-id rules (unchanged, still needs a decision)

| Module | Rule | Correct for Dograh? |
|---|---|---|
| `dograh_boundary._RUN_ID_PATTERN` | `^[0-9]{1,19}$` | **Yes** — Dograh run ids are integers |
| `events._RUN_ID_RE` | `^[A-Za-z0-9_-]{1,64}$` | Looser than needed |

Do **not** resolve this by loosening the boundary. Reconcile it at the adapter: validate as an integer at the edge, and keep `events.py` permissive only for reading untrusted payloads.

---

## 2. Dograh version & requirements

### 2.1 Version verified

| Field | Value | Source |
|---|---|---|
| Latest stable tag | **`dograh-v1.53.0`** | GitHub Releases API |
| Published | **2026-11-30** | GitHub Releases API |
| Pre-release | No | GitHub Releases API |
| Release cadence | ~2/week (v1.48.0 → v1.53.0 spanned Oct 2 – Nov 30) | GitHub Releases API |
| Docker Compose authored against | `docker-compose.yaml` @ `dograh-v1.53.0` (14,500 bytes) | GitHub Contents API, commit-pinned |

**Cite v1.53.0 as the audited version.** The cadence matters: a fast-moving provider with a ~2/week release rhythm will drift from Draven's boundary. Pin the version in configuration and re-audit the contract on upgrade.

### 2.2 Documented self-host requirements

| Resource | Requirement |
|---|---|
| RAM | 8 GB (4 GB allocated to Docker *for local*) |
| Disk | 10 GB free |
| CPU | 2 cores (x86_64 / ARM64) |
| OS | macOS 10.15+, **Windows 10/11 with WSL2**, Linux kernel 3.10+ |
| Runtime | Docker 20.10+ with Compose |
| RAM (remote server) | 8 GB, **4 vCPU** |

### 2.3 Is there a Docker-free path? — No

Dograh ships as **two images plus three backing services**:

```
dograh-api  ·  dograh-ui  ·  postgres  ·  redis  ·  minio
```

Verified directly from the pinned compose file — services present: `postgres`, `redis`, `minio`, `dograh-init`, `nginx`, `coturn`, `api`, `ui`, `cloudflared`.

The documented deployment paths are *Local Docker*, *Remote server*, *Custom domain*, and *Heroku (coming soon)*. **There is no documented non-Docker installation path.**

**Reject these false alternatives** (they were tempting and are wrong):

- **The Dograh Python SDK** is a *client* for the hosted API. Installing it does not run the orchestration platform. It cannot make a call on its own.
- **The MCP server** is likewise a client for Claude/Cursor/Codex to drive a *running* Dograh.
- **The `custom` telephony-provider page** is for building a new *carrier* adapter inside Dograh — not for running Dograh without Docker.

Calling either the SDK or MCP "running Dograh locally" would be inaccurate.

---

## 3. Windows feasibility

| Aspect | Finding |
|---|---|
| Native Windows support | **None documented.** Windows requires WSL2. |
| Documented path | `Invoke-WebRequest … docker-compose.yaml; … start_docker.ps1` — but the compose stack still targets a Linux Docker host via WSL2 |
| Whether the user's machine can host it | **Undetermined** — this audit did not and must not inspect the user's hardware. The 4 GB-to-Docker floor is the gate to check *later*. |

**Do not assume the machine is capable.** The honest statement for the report is: *if the machine has ≥8 GB RAM and WSL2 can be enabled, local Docker is documented to work; that has not been verified here and cannot be without installing Docker/WSL2, which is out of scope.*

---

## 4. Docker / WSL2 feasibility

| Aspect | Finding |
|---|---|
| Docker required? | **Yes, unconditionally** |
| WSL2 required on Windows? | **Yes** |
| Services that must coexist | 5 (API, UI, Postgres, Redis, MinIO) + optional nginx, coturn, cloudflared |
| Startup time | 2–3 minutes on first run |
| Profile-gated services | `nginx` and `coturn` under `[remote, local-turn]`; `cloudflared` under `[tunnel]` |
| Telemetry | On by default; `ENABLE_TELEMETRY=false` |

**Scope:** installing Docker or WSL2 was explicitly out of scope for M2.4 and was **not attempted**. The findings above are documentation-verified only.

---

## 5. India hosting

### 5.1 The hosting requirement that kills the local-only plan

Dograh's own Vobiz guide states the instance must be **"publicly accessible"**, and troubleshooting says *"Verify the webhook URL is accessible from Vobiz servers"* and *"Ensure your Dograh AI instance is publicly accessible."*

**A `localhost:3010` install can never place or receive a real Vobiz call**, because the carrier must reach the media WebSocket and answer URL. This is the single most important constraint in this section.

### 5.2 The workaround that exists — and its cost

The pinned compose file ships a `cloudflared` service under the `tunnel` profile:

```yaml
cloudflared:
  image: cloudflare/cloudflared:latest
  profiles: ["tunnel"]
  command: ${CLOUDFLARED_COMMAND:-tunnel --url http://api:8000 --metrics 0.0.0.0:2000}
```

This exposes the local API through a `*.trycloudflare.com` URL with **no server and no domain**. That is genuinely useful for a ₹0 development experiment — **but note the security caveat**: an ephemeral public URL points at your development API, which serves call payloads and recordings. Any test through it is a public exposure and must be treated as such.

### 5.3 Regional/network reality

No India-region hosting guidance exists in Dograh's docs. Self-hosting in an Indian region is possible on any provider but is a **paid** action. Not attempted.

---

## 6. Vobiz compliance & pricing

### 6.1 Vobiz is a first-class, documented provider

Contrary to the initial suspicion (the overview page names only "Twilio, Vonage, Plivo, Telnyx, etc."), Vobiz **has its own integration guide** alongside Exotel.

| Aspect | Finding |
|---|---|
| Credentials | **Auth ID** + **Auth Token** |
| Application | Optional — leave blank and Dograh **auto-creates** a Vobiz Application with `answer_url` pre-set |
| Number format | E.164 (`+…`, no spaces) |
| Inbound | Dograh pushes the webhook URL to the Vobiz Application's `answer_url` automatically |
| Self-hosted inbound answer URL | Replace `api.dograh.com` with your backend domain |
| Provider metadata | `GET /organizations/telephony-providers/metadata` — the supported, provider-agnostic way to build this |
| Webhook signature | **Not HMAC-signed.** Auth is a stored credential (NONE / API_KEY / BEARER_TOKEN / BASIC_AUTH / CUSTOM_HEADER), and Vobiz's guide mentions "signature validation … Auth Token". Draven's `X-Draven-Webhook-Secret` remains the right control. |

### 6.2 Calling requirements (India)

| Requirement | Detail |
|---|---|
| Outbound commercial calls | **140-series, DLT-registered only** |
| Service/transactional | **160-series — BFSI only** |
| Calling window | **09:00–21:00 only**, regardless of consent |
| NDNC/DND | Scrubbing mandatory before each campaign |
| Consent | Explicit, digital, **≤6 months old**, documentable |
| Cold calling | **Prohibited** |
| AI self-identification | Required — *"This is an automated call from [Company]"* |
| Media anchoring | **Both legs must originate and terminate in India**; violations hang up with `violates_media_anchoring` |
| Who may rent numbers | **Only India-registered businesses**; KYC mandatory |
| Toll-free (1800/1860) | **Not offered** in India |
| 140-series inbound | Not supported — separate DID needed |

### 6.3 The blocker for a recruitment use case

This deserves to be stated plainly rather than buried:

- **160-series** (24×7, DND bypass for pre-consented) is **limited to BFSI**. Candidate screening is not BFSI.
- **140-series** (promotional) is **9 AM–9 PM only**, DLT-gated, and requires a *signed Letter of Intent*, GST, Certificate of Incorporation, an authorised signatory's KYC, and a **TATA DLT** PE ID specifically (no other DLT provider is accepted).

**Conclusion:** an Indian outbound screening campaign is legal only for an **India-registered business with completed DLT registration**. It is not achievable on an individual/personal account, at any price. This is a legal/entity constraint, not a technical one, and no amount of engineering removes it.

### 6.4 Pricing — stated honestly

| Source | What it says |
|---|---|
| Vobiz India coverage page | *"Rates for India are quoted **on request**"* |
| Vobiz India SIP-trunking pricing page | A **sales enquiry form**; "Pricing for India is available on request" |
| US pricing page (for calibration only) | Local outbound **$0.0046/min**; number rental **$1.00/mo** |
| Call recording add-on | **$0.0012/min** |
| Recording storage | Free |

**Do not quote a specific India rate.** A third-party blog claims ₹0.42/min flat, but no official page confirms it; that figure is **not** cited as fact here, per the standing instruction not to invent pricing. The honest statement: **India per-minute pricing is undisclosed publicly and must be obtained from Vobiz sales, which is a non-₹0 action.**

---

## 7. Recording suppression

### 7.1 Draven's current posture is correct and must be preserved

`recording_enabled=False`; `services/calls.py` refuses to fetch an artifact even if a provider offers one; the startup log warns loudly; `/health` and the UI state *"permitted, but recording is switched off in this build"*. This is exactly the right design.

### 7.2 Dograh cannot suppress recording on Draven's terms

| Fact | Consequence for Draven |
|---|---|
| **Recording upload is ON by default** on self-hosted installs | The default contradicts Draven's default |
| It can be disabled **only server-wide** via `ENABLE_CALL_RECORDING_UPLOAD=false` | Per-call/per-candidate control is impossible |
| Transcripts are still saved when recording is off | "Recording off" ≠ "nothing stored" |
| **No retention setting**; nothing is deleted automatically | Retention is entirely the operator's problem |
| Vobiz charges **$0.0012/min** for recording | Recording is an extra cost, not free |

**There is no per-call recording control.** Draven's model is *candidate grants permission → then record*. Dograh's model is *server decides → then records*. These are incompatible. A candidate who declines recording can still be recorded, and there is no setting to prevent it.

### 7.3 The most serious finding — Dograh cannot report consent withdrawal

Draven's consent gate depends on learning, mid-call, that the candidate withdrew AI permission. `_apply_withdrawal` (`services/reconciliation.py:242`) reads `snapshot.ai_permission_withdrawn`.

`ai_permission_withdrawn` is derived from:

```python
payload.get("ai_permission_withdrawn")  or  status is CallStatus.AI_PROCESSING_WITHDRAWN
```

Dograh's documented webhook variables are:

```
workflow_run_id · workflow_run_name · workflow_id · workflow_name · campaign_id
call_time · initial_context · gathered_context{call_status, call_disposition,
mapped_call_disposition} · cost_info{call_duration_seconds} · annotations
recording_url · transcript_url
```

There is **no withdrawal/disclosure field**. Therefore `ai_permission_withdrawn` would always be `False` on live traffic, and `_apply_withdrawal` would never fire. **A candidate who says "stop, I withdraw consent" would be silently ignored** — their data would be stored and used.

Note also that `normalise_run` **defaults `ai_disclosure_status` to `DISCLOSED`** when the field is absent. On real Dograh traffic the field is always absent, so **the ledger would record "disclosed" unconditionally, whether or not the greeting said so.** The mock sets this honestly; the real mapping would not.

**This is a safety and legal-exposure defect, not a bug.** It cannot be papered over with configuration. It must block live activation.

### 7.4 Status of recording suppression: UNVERIFIED

Per the standing instruction, `provider_recording_suppression_verified` **stays `False`**. No test was permitted and no test was possible. Documentation now shows the answer is *"not achievable per call"* — which is stronger than "unverified", and should be recorded as such.

---

## 8. Port & network architecture

### 8.1 Hard port collisions — verified from the pinned compose file

Host port bindings are **hard-coded**; there is no `${VAR}` indirection for any of them.

| Port | Dograh uses it for | Conflicts with Draven? |
|---|---|---|
| **8000** | `dograh-api` | **YES — Draven FastAPI is on :8000** |
| **3010** | `dograh-ui` | No — Draven web is :3000 |
| **5432** | Postgres | Yes, if a local Postgres exists |
| **6379** | Redis | Yes, if a local Redis exists |
| **9000 / 9001** | MinIO (bound `127.0.0.1` only) | Possible |
| **80 / 443** | nginx (`remote` profile only) | Yes, needs root |
| 3478 / 5349 | coturn (`remote`, `local-turn`) | Unlikely |

```yaml
postgres:   ports: - "5432:5432"
redis:      ports: - "6379:6379"
minio:      ports: - "127.0.0.1:9000:9000"  / "127.0.0.1:9001:9001"
api:        ports: - "8000:8000"
ui:         ports: - "3010:3010"
```

### 8.2 Consequence

**`:8000` is a guaranteed collision.** Draven and Dograh cannot both bind it. This is not fatal, but it means:

- Dograh must be run on a machine other than the one serving Draven, **or**
- the compose file must be edited to remap the host side (e.g. `"8100:8000"`) — a modification of a vendor file that will be **overwritten by every `start_docker.sh` pull**, so it must be reapplied on each upgrade, **or**
- Draven moves off `:8000`, which touches `frontend/next.config.mjs` (`BACKEND_URL`, default `127.0.0.1:8000`) and every test that assumes the default.

**Recommendation: remap the Dograh side, never Draven's.** Changing Draven's port would ripple through the verified M1/M2 test suite for no benefit.

### 8.3 Ports that must be reachable from the carrier

For real calls, inbound media and answer URLs must be reachable from Vobiz's network — i.e. port 443/80 with a valid certificate. On a remote deployment the docs list TCP 80, 443, 3478, 5349 and UDP 3478, 5349, 49152–49200.

### 8.4 Separate databases — non-negotiable

Dograh brings **its own Postgres**. Draven has its own SQLite/SQLAlchemy store with its own migration system (`_reconcile_schema`, v1 + v2). **Pointing either at the other's database would corrupt both.** They must remain entirely separate processes with entirely separate stores, talking only over HTTP. Draven's `_reconcile_schema` convergence logic must never be relevant to Dograh's schema.

---

## 9. Cost comparison

All figures are documentation-sourced; where a source does not publish a number, that is stated rather than estimated.

| Option | Cost | Account / entity needed | Verdict for ₹0 |
|---|---|---|---|
| **A. Continue on mock** | **₹0** | None | ✅ **The only genuine ₹0 path** |
| B. Local Dograh, no telephony | ₹0 in licence | None | ⚠️ Needs Docker/WSL2 + ~4 GB RAM; proves nothing about calls |
| C. Local Dograh + Cloudflare quick tunnel + Vobiz | Per-minute + number rental | Vobiz account, KYC, **business entity** | ❌ Not ₹0 |
| D. Dograh Cloud (managed) | Per-minute (≈$0.036/min list estimate from the M2.1 audit; **unconfirmed — `/pricing` 404s**) | Account + card | ❌ Not ₹0 |
| E. Remote VPS self-host | Server rental (≥8 GB/4 vCPU) + domain optional | Account + card | ❌ Not ₹0 |
| F. BYOC SIP (own trunk) | Carrier contract | Telecom agreement | ❌ Not ₹0 |

**Cost shape at scale (once paid):** carrier per-minute × duration, plus recording at $0.0012/min if enabled, plus number rental. China/India-style "free tier" claims appear **nowhere** in official Dograh or Vobiz documentation — **do not invent one.**

---

## 10. Recommended architecture

### 10.1 Target shape (for when money and an entity exist)

```
Candidate ──PSTN──> Vobiz (140-series, DLT, 9–21 IST)
                       │  SIP / media WS
                       ▼
                 Dograh stack  ──  api / ui / postgres / redis / minio
                 (public HTTPS, its own DB)
                       │  webhook node (X-Draven-Webhook-Secret)
                       │  GET /api/v1/workflow/{workflow_id}/runs/{run_id}
                       ▼
                 Draven FastAPI (its own DB, :8000)
                       │
                       ▼
                 Draven Next.js (:3000)
```

**Invariants:**

1. **Two databases, never merged.** Dograh owns runs/transcripts/recordings; Draven owns vacancies, candidates, applications, consent.
2. **One direction of truth.** Draven is the system of record for *consent* and *hiring decisions*; Dograh is the system of record for *the conversation*. Neither writes into the other's database.
3. **Persist `dograh_workflow_id` at dial time** — `external_call_id` alone cannot fetch a run (§1.4, D2).
4. **Draven's port stays `:8000`; Dograh's host port gets remapped** (§8.2).
5. **Recording stays OFF on both sides** until §7 is genuinely resolved. `ENABLE_CALL_RECORDING_UPLOAD=false` is a baseline, not a compliance answer.
6. **`CALL_PROVIDER` stays `mock`** until the contract defects in §1.4–§1.5 are fixed and covered by tests.

### 10.2 What must NOT be done

- Do not loosen `_RUN_ID_PATTERN` to match `events._RUN_ID_RE`.
- Do not treat the Dograh SDK/MCP as a substitute for the platform.
- Do not edit `services/jobs.py`.
- Do not enable `recording_enabled` to "make it work".
- Do not swap the two trigger UUID families.

---

## 11. Remaining engineering tasks

Ordered by value-per-rupee. **All are ₹0 and none require Docker, WSL2, accounts, credentials, or calls.**

| # | Task | Why it matters | Effort |
|---|---|---|---|
| 1 | **Fix `normalise_run` to read nested `gathered_context` + `cost_info`** | Without it every real call is `FAILED` with 0 duration and 0 turns (§1.5) | S |
| 2 | **Add `pending` to `_STATUS_MAP`** (→ `QUEUED`) | One-line gap; the rest of the vocabulary is already right | XS |
| 3 | **Persist + thread `dograh_workflow_id`** through `Call`/job payload | Required by the run-details path; no schema field exists today | M |
| 4 | **Fix `build_run_url` / `build_trigger_url` → `/workflow/{workflow_id}/runs/{run_id}` and `/public/agent/workflow/{workflow_uuid}`** | Guaranteed 404/422 today (§1.4) | S |
| 5 | **Model consent withdrawal for a provider that cannot report it** | §7.3 — the safety-critical gap. Options: explicit prompt-driven `End Call` reason, a webhook `gathered_context` field, or an out-of-band signal. Needs design, not a patch | **L** |
| 6 | **Stop defaulting `ai_disclosure_status` to `DISCLOSED`** when absent | Currently would write "disclosed" unconditionally (§7.3) | S |
| 7 | **Fetch transcripts from `transcript_url`** rather than expecting an inline list | Otherwise answer extraction sees nothing | M |
| 8 | **Add live-shaped fixture tests** built from the documented payloads | Turns §1.5 from an audit finding into a regression test | M |
| 9 | **Decide and document the trigger-family choice** (API Trigger UUID vs Agent UUID) | Prevents silent misrouting (§1.4, D5) | S |
| 10 | **Pin the Dograh version** and add a contract-drift checklist | ~2 releases/week; the boundary will rot | S |
| 11 | **Bump `recording_enabled` guard message** to reference this audit | Keeps the safety intent discoverable | XS |

**Sequencing note:** tasks 1, 2, 4, 6, 8 are all ₹0 and all inside the already-tested boundary surface. Doing them would raise real-provider fidelity enormously without touching a single live system. Task 5 is the one that needs genuine design thought.

### 11.1 Why this order

Because the defects above are precisely what would make a *first paid call* useless. Spending money before task 1 is done would produce a `FAILED` row, no transcript, and no answers — and would look like a provider outage rather than a mapping bug. **Fix the boundary first; it is free.**

---

## 12. Decision

### 12.1 Verdict

# ⛔ NOT READY — for live activation

# ✅ CONDITIONAL — for continued development

**NOT READY** to place a real call, activate Dograh, or set `CALL_PROVIDER=dograh`. Blocking reasons, in order of severity:

1. **Consent withdrawal cannot be observed** (§7.3). A candidate revoking consent would be ignored. This is a legal and ethical blocker, not a technical one.
2. **`ai_disclosure_status` would default to `DISCLOSED`** on every real call (§7.3) — the system would assert something it does not know.
3. **Recording cannot be suppressed per call** (§7.2) — Draven's consent model is incompatible with Dograh's server-wide model.
4. **Every real call would be recorded as `FAILED`** (§1.5) — status, duration, and transcript all fail to map.
5. **Run-details and trigger URLs are wrong** (§1.4) — 404/422 on first contact.
6. **No `workflow_id` is stored** — structurally unable to fetch a run even with a correct URL.
7. **India compliance is an entity problem**: 140-series + DLT + India-registered business; 160-series is BFSI-only. Not solvable by engineering (§6.3).
8. **Dograh requires Docker**; Windows requires WSL2; ≈4 GB RAM to Docker (§2.2–2.3, §4).
9. **A publicly reachable instance is mandatory** for telephony — `localhost` cannot work (§5.1).
10. **India pricing is undisclosed**, so no cost plan can be written from official sources (§6.4).

**CONDITIONAL pass** is granted to *continue development* on the mock, because:

- The application is **intact and verified**: 173 passed, HEAD `08ab54d`, 116 tracked files, zero source modifications during this audit.
- The integration architecture is **sound**: config, webhook auth, run-id extraction, consent gating, and the never-lie recording posture are all correct and reusable.
- The most damaging defects are **₹0 to fix**, small in scope, and inside already-tested code.
- The mock already exercises the full lifecycle; fixing the boundary raises fidelity without any external dependency.

### 12.2 The ₹0 recommendation

**Do not spend anything. Do not install Docker or WSL2. Do not create a Vobiz or Dograh account.**

Proceed with a **M2.5 "provider-fidelity" milestone** on the mock, containing tasks **1, 2, 4, 6, 7, 8, 9** from §11 (all S/XS except transcript fetching), plus a design note for task 5 (consent withdrawal). Target outcome: *a documented Dograh payload, dropped into a fixture, flows end-to-end through Draven and produces `COMPLETED` with a real duration, real turns, and real answers.*

That milestone is genuinely ₹0, requires no account or credential, keeps all 173 tests green, and removes the six technical defects that would otherwise make a first paid call a waste of money.

**Task 5 (consent withdrawal) should be designed, not implemented, in M2.5** — because its correct solution depends on a product decision (does a withdrawn call end immediately via `End Call`, or is consent withdrawal surfaced some other way?) that belongs to the user, not the agent.

### 12.3 What would change this verdict

| Gate | To clear it |
|---|---|
| G1 | Task 1 + 7 done; live-shaped fixture proves `COMPLETED` + duration + turns + answers |
| G2 | Task 5 resolved with an explicit, testable withdrawal path |
| G3 | Task 6 done — no default `DISCLOSED` |
| G4 | Recording decision made: `ENABLE_CALL_RECORDING_UPLOAD=false` accepted as a *server-wide* baseline, with the limitation documented to candidates |
| G5 | Business entity + DLT + 140-series confirmed with Vobiz sales (money + legal, outside engineering) |
| G6 | Docker/WSL2 available on a machine with ≥8 GB RAM, **or** a remote host |
| G7 | Public HTTPS endpoint available for carrier callbacks |

G1–G4 are engineering and ₹0. **G5–G7 cost money and depend on the user.**

---

## Sources

All pages accessed and verified **2026-12-10**. No live provider was contacted; no credentials were used.

### Dograh — documentation (`docs.dograh.com`)

| Page | Key finding used |
|---|---|
| `/llms.txt` (full doc index) | Canonical page list; confirmed Vobiz + Exotel integration pages exist |
| `/api-reference/runs` | Two non-interchangeable trigger families; `initial_context` `{{var}}` templating; statuses `pending`/`in_progress`/`completed`/`failed` |
| `/api-reference/runs/trigger-workflow` (+ `.md`, OpenAPI) | `POST /public/agent/workflow/{workflow_uuid}`; `TriggerCallRequest` = `phone_number` (only required), `initial_context`, `telephony_configuration_id?`, `from_phone_number_id?`, `model_overrides?`; **`TriggerCallResponse` = `status`, `workflow_run_id` (integer), `workflow_run_name`** |
| `/api-reference/runs/get-run` | `GET /workflow/{workflow_id}/runs/{run_id}`, both integers; returns `is_completed`, `cost_info`, `gathered_context`, `transcript_url`, `recording_url`, `public_access_token`; **no top-level `call_status`** |
| `/api-reference/authentication` | `X-API-Key`, org-scoped, shown once; 401/403 |
| `/api-reference/telephony-configs` + `/providers` | Provider-agnostic metadata endpoint; "Twilio, Vonage, Plivo, Telnyx, etc." |
| `/integrations/telephony/vobiz` | **First-class Vobiz support**; Auth ID/Token; auto-created Application; inbound `answer_url` push; **instance must be publicly accessible** |
| `/developer/webhooks` | Full variable table — `workflow_run_id`, `workflow_id`, `gathered_context.*`, `cost_info.call_duration_seconds`, `recording_url`, `transcript_url`; **no withdrawal field**; non-HMAC auth; retries ×5 |
| `/developer/environment-variables` | `PUBLIC_BASE_URL`, `BACKEND_API_ENDPOINT`, `ENABLE_CALL_RECORDING_UPLOAD`, MinIO/Redis/Postgres config, `TELEPHONY_WS_TOKEN_SECRET`; **no per-call recording flag** |
| `/deployment/introduction` + `/deployment/docker` | Local Docker has "no public URL, no telephony"; remote needs 8 GB/4 vCPU + ports 80/443/3478/5349/UDP 49152–49200; `sslip.io` cert |
| `/getting-started/prerequisites` | 8 GB RAM (4 GB to Docker), 10 GB disk, 2 cores, Windows→WSL2, Docker 20.10+, ports 3010/8000/5432/6379/9000/9001 |
| `/api-reference/agents/runs/create` | `POST /api/v1/workflow/{workflow_id}/runs` — **free, no-call test execution** |

### Dograh — GitHub API

| Resource | Finding |
|---|---|
| `GET /repos/dograh-hq/dograh/releases/latest` | **`dograh-v1.53.0`, published 2026-11-30**, not pre-release |
| Releases ×6 | v1.48.0 (Oct 2) → v1.53.0 (Nov 30) — ~2/week cadence |
| `GET /contents/docker-compose.yaml?ref=dograh-v1.53.0` | Hard-coded host ports `5432`, `6379`, `127.0.0.1:9000/9001`, `8000`, `3010`, `80/443`; profiles `remote`/`local-turn`/`tunnel`; `cloudflared` quick-tunnel option |

### Vobiz (`vobiz.ai`)

| Page | Finding |
|---|---|
| `/coverage/in/` | **"Rates for India are quoted on request"**; only India-registered businesses may rent; media anchoring enforced; cold calling prohibited; 140 = 9 AM–9 PM + TATA DLT; **160 = BFSI only**; no toll-free |
| `/sip-trunking/pricing/in/` | Sales enquiry form — India pricing not published |
| `/pricing/` | US calibration rates; **recording add-on $0.0012/min**; storage free |
| `/docs/compliance/india/ucc` | NDNC/DND enforcement; 6-month consent; UCC complaint escalation → TRAI blacklisting |
| `/docs/best-practices/dlt-registration` | PE registration, header, template, consent template; 24-hour approval; **TATA DLT only** |

### Dograh — engineering blogs (recording behaviour)

| Page | Finding |
|---|---|
| `dograh.com/hub/blogs/call-recording-consent-voice-agent` (2026-11-23) | Recording upload on by default; **`ENABLE_CALL_RECORDING_UPLOAD=false` is server-wide only**; transcripts still saved; **no retention setting**; cannot stop recording for one call |
| `dograh.com/hub/blogs/gdpr-voice-ai` (2026-12-08) | Same, restated; telemetry on by default |

> These are marketing-site blogs, not `/docs`. They are cited because they are the **only** authoritative source describing per-call recording behaviour, and they are written by Dograh's co-founder. This provenance difference is stated deliberately.

### Not verified / could not verify

- India per-minute pricing — quoted on request only. **No official figure is asserted in this document.**
- Dograh Cloud pricing — `docs.dograh.com/pricing` 404s.
- Whether the user's machine can run Docker — out of scope, not inspected.
- Any live API behaviour — no credentials, no calls, no provider activation.

---

## Appendix A — Audit integrity statement

| Check | Result |
|---|---|
| Source files modified | **None** |
| `git status --porcelain` | `?? M2_2_M2_3_FINAL_REPORT.md`, `?? M2_VOICE_ENGINE_AUDIT.md`, `?? backups/` — **plus this report**; no tracked file touched |
| HEAD | `08ab54d` (unchanged) |
| Tracked files | 116 (unchanged) |
| Test suite | **173 passed** in 6.52 s (re-run during this audit) |
| Packages installed | None |
| Docker / WSL2 | Not installed, not attempted |
| Accounts / API keys created | None |
| Calls placed | None |
| Provider activated | No |
| Pushed | No |
| `services/jobs.py` | Untouched |

**The verified M1, M2.2, and M2.3 application is intact.**

## Appendix B — Claims explicitly *not* made

- ❌ That Dograh was installed, deployed, or run.
- ❌ That any live call, webhook, or reconciliation was exercised against Dograh.
- ❌ That recording suppression is verified (`provider_recording_suppression_verified` remains **False**).
- ❌ That a free tier exists for Dograh Cloud or Vobiz.
- ❌ That the boundary fixtures match real Dograh payloads — **this audit shows they do not**.
- ❌ That rendered-UI verification occurred (no browser engine was used).
- ❌ That any lint or format tooling ran (none is configured in this repo).

---

*End of M2.4 audit. Awaiting approval before any code change, installation, account creation, or deployment.*
