# Draven — Architecture (M1)

**Draven** is an independent HR recruitment and candidate-screening application.
M1 is a **zero-cost, local-first foundation**: everything runs on one machine, no
account, no API key, no cloud service, and **no real telephone call is ever placed**.

---

## 1. What M1 is — and is not

| M1 delivers | M1 explicitly does not |
|---|---|
| Manual candidate management | Real PSTN / telephony calling |
| Excel import with row-level validation | A Dograh deployment |
| Jobs + per-job screening questions | Vobiz, Deepgram, Groq, Sarvam/Aura |
| Candidate ↔ job applications | Real call recording or audio capture |
| 13-state recruitment tracking | Cloud storage or paid hosting |
| **Simulated** screening calls | Batch / campaign calling |
| Transcript + structured answers | Automatic rejection or hiring |
| HR answer correction (originals kept) | Authentication or multi-user access |
| Excel export (candidates + screening) | Public deployment or tunnels |
| Append-only audit trail | Production hardening of any kind |

The single most important architectural boundary: **there is no code path in M1
that can place a real call.** `CALL_PROVIDER` is validated at startup and refuses
any value other than `mock`.

---

## 2. System shape

```
┌─────────────────────────────┐         ┌──────────────────────────────┐
│  Browser                    │         │  FastAPI backend             │
│  Next.js 16 + React 19 + TS │  /api   │  Python 3.12                 │
│  http://localhost:3000      │ ──────► │  http://127.0.0.1:8000       │
└─────────────────────────────┘  proxy  └──────────────┬───────────────┘
         ▲                                             │
         │  Next.js rewrite rule                       │ SQLAlchemy 2.x (sync)
         │  /api/:path* → BACKEND_URL                  ▼
         │                                  ┌──────────────────────────┐
         └──────────────────────────────────│  SQLite                  │
                                            │  backend/data/draven.db  │
                                            └──────────────────────────┘
                                                       │
                                            ┌──────────▼───────────────┐
                                            │  Local filesystem        │
                                            │  backend/storage/calls/… │
                                            │  backend/exports/        │
                                            └──────────────────────────┘
```

### Why the Next.js proxy matters

The browser only ever talks to `localhost:3000` and only ever requests relative
`/api/...` URLs. `next.config.mjs` rewrites `/api/:path*` to the backend. This
means:

- No CORS problem in the browser for normal requests.
- No backend origin baked into the client bundle.
- The frontend can be opened on any port without touching backend config.

CORS is still configured server-side (`CORS_ORIGINS`, default
`http://localhost:3000,http://127.0.0.1:3000`, **no wildcard**) for direct API
access during development.

---

## 3. Backend layering

Strict one-directional dependency flow. A layer may import only from the layers
below it.

```
app/api/routes/*        HTTP concerns: status codes, query params, dependencies
        │
        ▼
app/schemas/*           Pydantic request/response contracts & validation
        │
        ▼
app/services/*          Business logic: consent, calls, excel, status machine
        │
        ├──────────────► app/adapters/*   Call-engine boundary (mock today)
        ▼
app/models.py           SQLAlchemy ORM
        │
        ▼
app/db.py               Engine, session factory, pragmas
```

Cross-cutting: `config.py` (settings), `domain_enums.py` (vocabulary),
`errors.py` (error envelope + handlers), `schema.py` (migrations),
`utils/` (pure helpers).

### Module responsibilities

| Module | Responsibility |
|---|---|
| `api/routes/health.py` | `/api/health`, `/api/metadata` |
| `api/routes/dashboard.py` | `/api/dashboard`, `/api/audit` |
| `api/routes/candidates.py` | Candidate CRUD, consent, DNC, import, export |
| `api/routes/jobs.py` | Job CRUD + screening-question CRUD/reorder |
| `api/routes/applications.py` | Applications + status transitions |
| `api/routes/calls.py` | Call start/detail/transcript/answers/review |
| `services/consent.py` | **Pure** `evaluate_call_eligibility()` — no DB access |
| `services/calls.py` | 10-step call orchestration, answer correction, review |
| `services/applications.py` | `ALLOWED_TRANSITIONS`, `can_transition`, `change_status` |
| `services/candidates.py` | CRUD, duplicate detection, consent, DNC |
| `services/jobs.py` | Job CRUD, question CRUD, reorder, seed defaults |
| `services/excel.py` | Import (alias-based header resolution), export workbook |
| `services/storage.py` | Local artifact paths, transcript/recording placeholders |
| `services/audit.py` | `record_audit()`, `diff_fields()` |
| `services/dashboard.py` | Aggregate metrics |
| `adapters/base.py` | `CallEngineAdapter` ABC + result dataclasses |
| `adapters/mock_dograh.py` | `MockDograhAdapter`, `get_call_adapter()` |

---

## 4. The call-engine boundary

This is the seam a future real integration plugs into. `CallEngineAdapter` is an
abstract base class with three obligations:

```python
class CallEngineAdapter(ABC):
    name: str

    def initiate(self, *, candidate_name, candidate_phone, job_title,
                 recording_permitted) -> InitiationResult: ...
    def run_conversation(self, *, external_call_id, questions, candidate_name,
                         job_title, step_delay_seconds=0.0) -> CallSessionResult: ...
    def disclosure_message(self) -> str: ...
```

`MockDograhAdapter` implements all three locally:

- **No network access.** No HTTP client, no socket, no audio device.
- **Deterministic answers.** `_seed_for(field_key, external_call_id, candidate_name)`
  hashes the inputs with SHA-256, so the same inputs always produce the same
  transcript. Tests can assert on content; runs are reproducible.
- **Disclosure first.** The AI disclosure is the first agent turn, before any
  question. A synthetic candidate acknowledgement follows it.
- **Recording honoured.** `recording_permitted=False` produces **no file at all**,
  and `RecordingStatus.NOT_PERMITTED` is recorded.
- **Refuses to be bypassed.** `get_call_adapter()` raises if `CALL_PROVIDER != "mock"`.

Every produced artifact is prefixed with the simulated banner, the API returns
`is_simulated: true`, and the UI shows an unmissable SIMULATED banner on the call
console, the call detail page and the transcript.

### Adding a real provider later

1. Implement `CallEngineAdapter` (e.g. `DograhAdapter`).
2. Return the provider's run id as `external_call_id` — the column already exists.
3. Switch `CALL_PROVIDER` and relax the validator in `config.py`.
4. Nothing in `services/calls.py`, the routers or the UI needs to change: they
   speak only to the ABC and to `calls.is_simulated`.

That is the whole contract. M1 does not implement step 1.

---

## 5. The consent gate

Consent is the most safety-critical logic in the product, so it is isolated as a
**pure function** with no database or HTTP access:

```python
evaluate_call_eligibility(
    *, do_not_contact, do_not_contact_reason, application_status,
    contact_permission, ai_processing_permission, recording_permission,
) -> EligibilityResult(allowed: bool, block_reasons: list[str], ...)
```

Because it is pure, it is exhaustively unit-testable and cannot be quietly
bypassed by a route handler.

### The rules

A call is **blocked** when any of these hold:

| Condition | Why |
|---|---|
| `do_not_contact` is set | Absolute candidate-level opt-out |
| `recruitment_status == do_not_contact` | Application-level opt-out |
| `contact_permission != granted` | No permission to make contact |
| `ai_processing_permission != granted` | No permission for AI to process the conversation |

A missing **recording** permission does **not** block the call — it forbids any
recording artifact from being produced. That asymmetry is deliberate: a screening
call without a recording is still legitimate, but a recording without consent is not.

### Three-state permissions

`unknown`, `granted`, `denied` — these are three different things. `unknown` means
"we have not recorded a decision", which is **not** consent. `_as_permission()`
converts stored strings and **fails closed**: anything unrecognised becomes
`unknown`. There is no "grant all" shortcut in the API; each permission is set
independently, because consent to be contacted is not consent to be recorded.

### Snapshots vs. live state

At call initiation the three permission values are **copied onto the call row**
and never rewritten. This answers "on what basis was this call made?" even after
the candidate later revokes consent. Simultaneously, the gate re-reads the *live*
candidate row on every attempt — so a revocation immediately blocks future calls.
Snapshots preserve history; live state governs the next decision.

---

## 6. Call workflow (10 steps)

`POST /api/calls/start` runs this sequence inside `services/calls.py`:

1. Resolve the application (or candidate + job). 404 if absent.
2. Run `evaluate_call_eligibility()`. Non-empty block reasons → **403** with the
   reasons, and **no call row is created**.
3. Require `ai_disclosure_acknowledged`. Missing → **422**.
4. Resolve the active screening questions for the job. None → **409**.
5. Insert the `calls` row: `call_provider="mock"`, `is_simulated=True`, consent
   snapshots, `call_status` set to in-progress, `started_at` set.
6. Call `adapter.initiate(...)`, then `adapter.run_conversation(...)`.
7. Persist transcript text, structured turns, and the on-disk transcript files.
8. Write the recording placeholder **only** if recording was permitted; otherwise
   record `not_permitted` and write nothing.
9. Insert one `screening_answers` row per question — `original_answer` written once.
10. Move the application status, write audit events, and return the call.

Failure at any point leaves no half-written call: the transaction rolls back and
the error surfaces through the standard envelope.

### Answer correction

`PATCH /api/calls/answers/{id}` accepts only `hr_answer`, `hr_comment` and
`review_status`. The request schema has **no `original_answer` field**, so a client
cannot overwrite the extraction even if it tries. `hr_answer = null` clears the
correction and falls back to the original. Every correction is audited.

---

## 7. Recruitment status machine

Transitions are declared once, in `services/applications.py::ALLOWED_TRANSITIONS`,
as an explicit adjacency map. Anything not listed is rejected with **409
`invalid_state_transition`**, and the response names the legal targets.

### Full transition map

| From | Allowed targets |
|---|---|
| `new` | `call_scheduled`, `calling`, `call_back_requested`, `screening_completed`, `hr_review_pending`, `not_interested`, `rejected`, `do_not_contact` |
| `call_scheduled` | `new`, `calling`, `no_answer`, `busy`, `call_failed`, `call_back_requested`, `not_interested`, `do_not_contact` |
| `calling` | `no_answer`, `busy`, `call_failed`, `call_back_requested`, `screening_completed`, `hr_review_pending`, `do_not_contact` |
| `no_answer` | `call_scheduled`, `calling`, `call_back_requested`, `not_interested`, `do_not_contact` |
| `busy` | `call_scheduled`, `calling`, `call_back_requested`, `not_interested`, `do_not_contact` |
| `call_failed` | `call_scheduled`, `calling`, `call_back_requested`, `not_interested`, `do_not_contact` |
| `call_back_requested` | `call_scheduled`, `calling`, `not_interested`, `do_not_contact` |
| `screening_completed` | `hr_review_pending`, `shortlisted`, `rejected`, `not_interested`, `do_not_contact` |
| `hr_review_pending` | `shortlisted`, `rejected`, `not_interested`, `call_back_requested`, `do_not_contact` |
| `shortlisted` | `hr_review_pending`, `rejected`, `not_interested`, `do_not_contact` |
| `rejected` | `hr_review_pending`, `shortlisted`, `not_interested`, `do_not_contact` |
| `not_interested` | `hr_review_pending`, `shortlisted`, `rejected`, `do_not_contact` |
| `do_not_contact` | `new`, `hr_review_pending` — **only after the candidate flag is cleared** |

### Design rules

- **Entering `do_not_contact`** *also* sets the candidate-level flag, so the block
  survives across every other application that candidate has. Doing it without
  `set_do_not_contact=true` is refused with **400**: the status and the flag are
  never allowed to disagree.
- **Leaving `do_not_contact`** is permitted only after the candidate flag has been
  cleared separately. Attempting it while the flag is still set returns **409**
  naming the candidate — the two are deliberately separate, audited actions.
- **Outcome statuses** (`shortlisted`, `rejected`, `not_interested`) do not fall
  through automatically; changing them is always an explicit HR action, and each
  move is audited with its reason.
- **No status is set automatically** from screening content.

Nothing in the system sets a status automatically based on screening content. In
M1 there is no automatic rejection or hiring, by design.

---

## 8. Data integrity

| Concern | Mechanism |
|---|---|
| Duplicate candidates | `normalized_phone` / `normalized_email` UNIQUE + service-level check returning 409 with the existing candidate |
| Same candidate, same job twice | UNIQUE (`candidate_id`, `job_id`) |
| Duplicate question key per job | UNIQUE (`job_id`, `field_key`) |
| Duplicate answer per call | UNIQUE (`call_id`, `field_key`) |
| Original answer preservation | Write-once service rule; no API field can overwrite it |
| Historical answers after question edits | `question_text`/`field_key` snapshotted onto the answer |
| Cascade behaviour | FK `ondelete` declared on every FK; SQLite `PRAGMA foreign_keys=ON` |
| Audit completeness | Written in the same transaction as the change it describes |
| Time | All timestamps timezone-aware UTC |

Phone normalisation (`utils/normalization.py`): strip non-digits, drop a leading
`00`, drop a leading `91` when exactly 10 digits remain; require 7–15 digits.
The raw value is kept for display; only the normalised key is unique.

---

## 9. Frontend architecture

Next.js 16 App Router, React 19, TypeScript strict. No UI library and **no
Tailwind** — a hand-written design system in `src/app/globals.css` using CSS
custom properties. This keeps the dependency count to five packages and avoids
build-tool churn.

```
src/
  app/
    layout.tsx, page.tsx (dashboard), globals.css
    candidates/     list, new, [id], [id]/edit
    jobs/           list, new, [id]  (question configurator)
    applications/   list, [id]
    calls/          new (console), [id] (transcript + answers)
    import/         Excel upload
    audit/          audit history
  components/       icons, ui primitives, app-shell, candidate-form
  lib/              types, api client, formatters
```

- **`lib/api.ts`** — one typed client. `ApiError` exposes `fieldErrors` and
  `blockReasons` parsed from the error envelope, so consent refusals render as a
  readable list rather than "request failed".
- **Server components** for shells and layouts; **client components** only where
  interaction is needed.
- **Every action on screen works.** There are no decorative buttons: an action
  either performs a real API call or is explicitly labelled unavailable in M1.
- **Failure states are designed**, not an afterthought: loading skeletons, empty
  states with a next step, and error states with retry.
- **The shell polls `/api/health`** and shows a red banner with the fix
  (`python run.py`) when the backend is down — the most common first-run problem.

---

## 10. Error contract

Every error, from any layer, returns the same envelope:

```json
{ "error": { "code": "consent_required", "message": "…", "details": { … } } }
```

| Code | HTTP | Meaning |
|---|---|---|
| `validation_error` | 422 | Request body/query failed validation |
| `not_found` | 404 | Entity does not exist |
| `duplicate_candidate` | 409 | Normalised phone/email already exists |
| `conflict` | 409 | Generic state conflict (e.g. delete job with applications) |
| `invalid_state_transition` | 409 | Illegal recruitment status move |
| `consent_required` | 403 | Permission missing/denied |
| `do_not_contact` | 403 | Candidate opted out |
| `import_failed` | 400 | Workbook unusable |
| `provider_error` | 502 | Call engine failed (not reachable in M1 mock) |
| `internal_error` | 500 | Unexpected server error |

`details` is typed per code — `field_errors` for validation, `block_reasons` for
consent — and the frontend client already parses both.

---

## 11. Configuration

`app/config.py` (pydantic-settings). Every path resolves relative to `backend/`,
so the app behaves the same regardless of the shell's working directory.

| Setting | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/draven.db` | Change to `postgresql+psycopg://…` |
| `CALL_PROVIDER` | `mock` | **Startup fails for any other value** |
| `CORS_ORIGINS` | `localhost:3000,127.0.0.1:3000` | Comma-separated; no wildcard |
| `STORAGE_ROOT` | `./storage` | Call artifacts |
| `EXPORT_ROOT` | `./exports` | Generated workbooks |
| `MAX_UPLOAD_MB` | `10` | Import limit |
| `AUTH_ENABLED` | `false` | Not implemented in M1 |
| `MOCK_CALL_STEP_DELAY_SECONDS` | `0.0` | Raise to watch call progress |

Secrets never live in code; `.env` is git-ignored and `.env.example` documents
every key.

---

## 12. Deliberate M1 simplifications

Each is a documented trade-off, not an oversight.

| Choice | Instead of | Why |
|---|---|---|
| Sync SQLAlchemy | Async | One user, local SQLite; async adds complexity with no benefit at this scale |
| Custom migration runner | Alembic | One migration so far; keeps the dependency list small; models stay Alembic-ready |
| Hand-written CSS | Tailwind v4 | Avoids a fast-moving build integration for an M1 UI |
| No auth | Auth provider | Would be security theatre at this scope; documented as a limitation, guarded by binding to `127.0.0.1` |
| Deterministic mock answers | Random text | Reproducible demos and assertable tests |
| Snapshot question text on answers | Join to `screening_questions` | History must survive question edits and deletes |
| No batch calling | Campaign engine | Out of scope; individual calls only, by design |

---

## 13. Known limitations

1. **No authentication.** Single local user. The backend binds to `127.0.0.1` by
   default. Do not expose it to a network.
2. **SQLite concurrency.** Fine for one HR user; not for concurrent writers.
3. **No real telephony.** Every call is simulated. `external_call_id` is a synthetic
   `mock-…` string, never a real provider run id.
4. **No audio.** "Recording" is a JSON placeholder describing what a real
   recording would have been. No microphone, no audio file, no codec path.
5. **Resume files are metadata only.** `resume_file_name`/`resume_file_path` are
   recorded but no file is uploaded, parsed or stored in M1.
6. **English only.** No localisation.
7. **No data-retention automation.** Nothing is auto-deleted or auto-anonymised.
8. **No pagination on the question list** — a job has tens of questions, not thousands.
9. **Single-process.** No queue, no worker, no scheduler.
10. **Not hardened.** No rate limiting, no audit tamper-evidence, no backup tooling.
