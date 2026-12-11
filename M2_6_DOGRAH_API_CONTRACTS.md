# M2.6 — Dograh API Contracts (verified from source, not inferred)

**Method.** Every contract below was read from the `dograh-hq/dograh` repository at `main`
(commit fetched 2026-12-11) and cross-checked against the repository's own
`docs/api-reference/*.mdx`. Where the two disagree, the code wins and the
disagreement is recorded. No endpoint is included because it "seemed reasonable".

**Nothing in this document was verified against a running instance.** No Dograh
server was started, no request was made, no account exists.

---

## 1. Base URL and version

| | |
|---|---|
| API prefix | `/api/v1` |
| Router mounting | `api/routes/main.py` includes `public_agent_router` |
| Documented version | Docs are generated from the live FastAPI OpenAPI schema (`openapi:` front-matter), so paths are exact |
| Deployment | Self-hosted is **Docker Compose only** (`dograh-api`, `dograh-ui`, Postgres, Redis, MinIO) |

---

## 2. Authentication

Two schemes, and which one applies depends on the route.

| Route family | Auth | Evidence |
|---|---|---|
| `POST /public/agent/...` | `X-API-Key` header, **required** | `Header(..., alias="X-API-Key")` in `public_agent.py` |
| `GET /workflow/{id}/runs/{run_id}` | `get_user` dependency, which accepts **`X-API-Key` first**, then a JWT | `api/services/auth/depends.py:31` — `if x_api_key: return await _handle_api_key_auth(x_api_key)` |

**This corrects an earlier assumption.** The run-details route is *not* JWT-only.
Because `get_user` checks `x_api_key` before anything else, a single API key works
for both triggering and run-detail retrieval. That matters: one credential, two
capabilities, no session token to refresh.

API keys are organisation-scoped. `401 Invalid API key` on failure.

---

## 3. Trigger a call

```
POST /api/v1/public/agent/workflow/{workflow_uuid}
Header: X-API-Key: <key>
Content-Type: application/json
```

**`workflow_uuid`** is the workflow's **Agent UUID** — explicitly **not** an API
Trigger node's `trigger_path`. The sibling route `POST /public/agent/{uuid}` takes
the trigger path; the two are not interchangeable.

| Body field | Required | Type | Notes |
|---|---|---|---|
| `phone_number` | **yes** | string | E.164 |
| `initial_context` | no | object | Template variables for the agent prompt |
| `telephony_configuration_id` | no | int | Falls back to org default |
| `from_phone_number_id` | no | int | Must belong to that configuration |
| `model_overrides` | no | object | |

**Response `TriggerCallResponse`:**

```json
{ "status": "success", "workflow_run_id": 123, "workflow_run_name": "..." }
```

- `workflow_run_id` is an **integer**.
- The response carries **no `workflow_id`**. Draven must take it from configuration
  and must never infer it.

Telephony must be configured or the outbound call will not connect.

---

## 4. Retrieve run details

```
GET /api/v1/workflow/{workflow_id}/runs/{run_id}
Header: X-API-Key: <key>
```

Both path parameters are **integers**.

**Response fields actually returned** (`api/routes/workflow.py:1590`):

`id`, `workflow_id`, `name`, `mode`, `is_completed`, `transcript_url`,
`recording_url`, `user_recording_url`, `bot_recording_url`, `transcript_public_url`,
`recording_public_url`, `user_recording_public_url`, `bot_recording_public_url`,
`public_access_token`, `cost_info`, `usage_info`, `created_at`, `definition_id`,
`initial_context`, `gathered_context`, `call_type`, `logs`, `annotations`.

Note the response has **no single `status` string**. Completion is `is_completed`
(boolean); the outcome lives in `gathered_context`.

---

## 5. Run status representation

There is **no `status: "completed"`** field. The authoritative signals are:

| Signal | Where | Meaning |
|---|---|---|
| `is_completed` | top level | The run has finished. Boolean, not a status. |
| `gathered_context.call_status` | nested | **The observed reason the call ended** — a pipecat `EndTaskReason` value |
| `gathered_context.call_disposition` | nested | Raw business outcome |
| `gathered_context.mapped_call_disposition` | nested | Org-mapped outcome |

`FAILED_CALL_STATUSES = ("error", "failed", "pipeline_error", "unexpected_error")`
— declared in `api/db/workflow_run_client.py:57`. These four are failures,
everything else that is `is_completed` is a finished call.

Values produced by `EndTaskReason` observed in the codebase:
`user_hangup`, `end_call`, `call_transferred`, `transfer_call`, `pipeline_error`,
`unexpected_error`, `system_cancelled`, `voicemail_detected`,
`call_duration_exceeded`, `user_idle_max_duration_exceeded`.
(`end_reason` is a separate field from the business `reason`; see
`recorder.call_ended`.)

**Modelling consequence for Draven.** A completed call commonly reports
`call_status = "user_hangup"`. Draven's current `_STATUS_MAP` does not know that
token. Handled correctly by the existing precedence: `is_completed` true plus an
unrecognised status yields `INCOMPLETE` — safe, but it would make *every* live call
look incomplete. The adapter must therefore treat the four documented failure
values as failures and treat any other `is_completed` run as finished. This is a
real mapping requirement, not a cosmetic one.

---

## 6. Duration

`cost_info.call_duration_seconds`, materialised by
`format_public_cost_info` from `usage_info.call_duration_seconds` when present,
otherwise from `cost_info`. Integer seconds after rounding. May be `null` when the
run produced no usage.

---

## 7. Transcript

`transcript_url` is a provider-hosted URL. Draven retrieves it through the M2.5.1
guard; the host must be present in `TRANSCRIPT_ALLOWED_HOSTS`.

Signing: `api/routes/public_download.py` plus `artifact_url(public_access_token, "transcript")`
— downloads are authorised by a per-run `public_access_token`, which is itself in
the run-details response. A transcript URL may therefore carry a token in its
**query string**, which is why the fetcher forbids logging URLs.

---

## 8. Webhooks

Webhooks are **workflow nodes**, not a server-level callback. A `webhook` node with
`endpoint_url`, `http_method` and a free-form `payload_template` is executed
asynchronously after the run completes.

Available template variables include `workflow_run_id`, `workflow_id`,
`gathered_context.call_status`, `gathered_context.call_disposition`,
`cost_info.call_duration_seconds`, `recording_url`, `transcript_url`.

Delivery: 2xx success; retries on `408`, `425`, `429`, `5xx` up to **5 attempts**;
duplicates are explicitly possible, so receivers must be idempotent. Must respond
within 30 s.

Auth is via a stored credential: `NONE`, `API_KEY`, `BEARER_TOKEN`, `BASIC_AUTH`,
`CUSTOM_HEADER`. **There is no HMAC signature**, so a payload cannot be proven
authentic by signature — only by the shared secret header the operator configures.

---

## 9. End Call — capability finding

**There is no HTTP endpoint to terminate a live voice call.**

| Candidate | Verdict |
|---|---|
| `POST /public/agent/.../cancel` | does not exist |
| `POST /workflow/{id}/runs/{run_id}/cancel` | does not exist |
| `POST /workflow/builder/{session_id}/runs/{run_id}/cancel` | exists, but belongs to the **workflow builder's text-run runtime** (`builder_runtime/execution.py`), not to telephony |
| `end_call` | an internal **tool type** (`EndCallToolDefinition`) attached to an agent node; executed inside the pipeline by `PipecatEngine.end_call_with_reason(...)` |

So: an `end_call` **node/tool** can end a call that Dograh itself is driving, and
`POST /public/agent/{uuid}` can start one — but nothing external can stop a call in
flight.

**Consequence (unchanged from M2.5):** Draven must not implement a `cancel()` that
only writes to its own database. Live withdrawal remains blocked until a
provider-side termination path is demonstrated.

---

## 10. Disclosure and consent — capability finding

Searched the whole repository for `ai_disclosure`, `disclosure_status`,
`disclosure_acknowledged`, `consent_given`, `consent_status`, `ai_consent`:
**0 occurrences.** There is no built-in disclosure or consent event, field, or
audit record.

What *does* exist and makes the requirement achievable:

- `agentNode.extraction_variables` — `[{name, type, prompt}]`, types `string` /
  `number` / `boolean` — lets a node extract structured values into
  `gathered_context.extracted_variables` during the call.
- `webhook` node `payload_template` is **free-form** and can reference
  `{{gathered_context.<anything>}}`.

**Therefore:** a workflow *can* emit a disclosure signal, but only if an author
builds it. Dograh does not provide one out of the box. Draven must therefore map a
field that **may be absent** and fail closed when it is — which is exactly what
M2.5 already does.

A future workflow satisfies the gate by extracting a boolean, e.g.
`ai_disclosure_acknowledged`, via `extraction_variables`, and referencing it in the
webhook payload. Until then every live call resolves to `UNKNOWN`, and no live
screening may be completed.

---

## 11. Recording

Recording exists on the provider side: `recording_url`, `user_recording_url`,
`bot_recording_url`, plus `POST/DELETE /workflow/.../recording` routes
(`workflow_recording.py`). There is no per-workflow "disable recording" switch; the
server-wide environment flag governs uploads.

**Unverified:** whether any documented API can prove recording was suppressed for a
specific call. The run-details response returns `recording_url = null` when no
recording exists, which is consistent with — but not proof of — suppression. Live
activation stays blocked on this.

---

## 12. Error, retry and timeout behaviour

| Code | Meaning | Draven response |
|---|---|---|
| 400 | telephony not configured / dial failed | rejected |
| 401 / 403 | bad or missing API key | rejected |
| 404 | workflow not found, or trigger inactive | rejected |
| 422 | bad model overrides / validation | rejected |
| 408 / 5xx | transient | **unknown — reconcile, never re-dial** |

Rate limits are not documented. Draven's own retry budget bounds the blast radius.

---

## 13. What this means for the adapter

1. Trigger: `POST /public/agent/workflow/{workflow_uuid}` with `X-API-Key`, body
   `{phone_number, initial_context}`.
2. Persist `workflow_run_id` as the run id and the configured workflow id; store
   both against the Draven call.
3. Fetch: `GET /workflow/{workflow_id}/runs/{run_id}` with the same key.
4. Map status from `is_completed` + `gathered_context.call_status`, treating
   `FAILED_CALL_STATUSES` as failure and any other completed run as finished.
5. Duration from `cost_info.call_duration_seconds`.
6. Transcript from `transcript_url` through the M2.5.1 guard.
7. Disclosure from a field that may not exist → `UNKNOWN`.
8. `cancel()` must report **unsupported**, not pretend.
