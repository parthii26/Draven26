# Test Report — Draven M1

**Report date:** 2026-12-10 (updated after first execution)
**Build:** `1.0.0-m1`
**Verdict: PASS (backend) / CONDITIONAL PASS (frontend)** — see [§7](#7-verdict) and, for the redesign, [§8](#8-uiux-redesign-verification-commit-7d50716).

> **Update:** dependencies were installed and the suite was executed. The
> previous version of this report stated "119 written, 0 executed". That is no
> longer the situation: **124 tests collected, 124 passed.** The original
> static-only section is retained below, clearly marked, because the reasoning
> behind it (and the defects it could not catch) remains instructive.

---

## 1. The headline, stated plainly

> **124 tests collected. 124 passed. 0 failed.** (3.5 s)

Executed on **Python 3.11.2** — *not* the 3.12.10 target. Dependencies were
installed into `backend/.venv` from `requirements-dev.txt`; all pins resolved to
prebuilt wheels with no compiler.

```
$ backend/.venv/bin/python -m pytest -q
124 passed, 5 warnings in 3.58s
```

The **119** figure used earlier counted `def test_` functions. Pytest collects
**124** because `test_normalization.py` parametrises one test into 6 cases
(119 − 1 + 6 = 124). Both numbers are correct; they count different things.

### History of this section

This report originally read *"119 written, 0 executed"*, because the build
environment had no dependencies installed and installing them was not authorised.
That was accurate then. This section now records the executed result, and
[§3.8](#38-defects-found-only-by-execution) records what execution revealed that
five rounds of static analysis had missed.

### Superseded: the original static-only statement

> *At the time of first delivery:* no `pytest`, `fastapi`, `httpx` or `sqlalchemy`
> was installed, so no test could be collected. Verification was limited to
> `compileall` and AST analysis. No result was invented or estimated.

What *was* verified is **static only**:

| Verification | Method | Result |
|---|---|---|
| Syntax of all backend Python | `python3 -m compileall -q app cli.py run.py tests` | **exit 0**, no errors |
| Syntax of all frontend TypeScript/TSX | Not compilable (no `node_modules`) | Not verified by compiler |
| Internal Python import graph | AST analysis of every `from app.… import …` | All resolve (§3.3) |
| Cross-module TS/TSX exports | Static resolver over `@/lib/*`, `@/components/*` | All resolve (§3.4) |
| Frontend↔backend API contract | Field-by-field comparison against Pydantic models | Consistent (§3.5) |
| Route inventory vs. client calls | Router decorators vs. `frontend/src/lib/api.ts` | All 33 endpoints match (§3.6) |

**Nothing in this report should be read as "the application works."** It has never
been executed. See [§6](#6-what-remains-unverified).

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Debian 12 (sandbox) |
| Python used | **3.11.2** (target is 3.12.10 — see caveat below) |
| Virtual environment | `backend/.venv`, created and used |
| pip | 26.3.1 |
| Python deps installed | **33 packages**, all prebuilt wheels, exit 0 |
| Database | **Initialised** — schema v1, 8 tables incl. `schema_version` |
| Backend server | **Started** on `:8000`; exercised over HTTP |
| Frontend deps | **Not installed** |
| Frontend typecheck / build | **Never executed** |

### Installation result

```
$ ./.venv/bin/python -m pip install -r requirements-dev.txt
Successfully installed annotated-doc-0.0.7 … fastapi-0.166.0 …
  pytest-9.2.0 … sqlalchemy-2.1.10 … uvicorn-0.56.0 … websockets-17.4
=== EXIT CODE: 0 ===
```

All nine direct pins installed at their exact versions. Every wheel was
prebuilt — `pydantic-core`, `sqlalchemy`, `httptools`, `uvloop`, `pyyaml`,
`watchfiles` (abi3) and `websockets` all resolved to `cp311` manylinux
binaries. **No compiler, no system tool, no root.**

### The Python version discrepancy

The code targets **Python 3.12** and `requirements.txt` declares it. The sandbox
runs 3.11.2, so `compileall` validated syntax under 3.11 only.

This is a **real gap**, not a technicality. The backend uses `enum.StrEnum`
(3.11+) and PEP 604 unions (3.10+) via `from __future__ import annotations`, so
3.11 parses it — but 3.12-only behaviour is unproven. The user must run the suite
on 3.12 to close this.

---

## 3. What was verified statically

### 3.1 Backend syntax

```
$ cd backend && python3 -m compileall -q app cli.py run.py tests
$ echo $?
0
```

No output means every file parsed. **51 Python files** across `app/`, `tests/`,
`cli.py` and `run.py`.

This confirms *syntax only*: balanced constructs, valid grammar, no typos that
break parsing. It does **not** confirm that any function behaves correctly, that
imports succeed at runtime, or that names resolve.

### 3.2 Test inventory

**119 test functions** across 11 modules, collecting as **124** cases
(`test_normalization.py` parametrises one test into 6):

| Module | Tests | Covers |
|---|---|---|
| `test_candidates.py` | 11 | Create/get, defaults, duplicates, validation, search, audit |
| `test_consent.py` | 12 | Every consent block path, disclosure ack, audit, independence |
| `test_call_workflow.py` | 11 | Full call, transcript, disclosure-first, determinism, conflicts |
| `test_answer_correction.py` | 8 | Original preservation, schema rejection, clearing, audit |
| `test_recording_consent.py` | 6 | No-artifact-when-denied, artifact-when-granted, snapshot immutability |
| `test_status_transitions.py` | 13 | Legal/illegal moves, DNC two-step, audit, duplicate application |
| `test_excel.py` | 13 | Import valid/invalid/duplicate/blank, template, export, job filter |
| `test_jobs_and_questions.py` | 14 | Per-job questions, field keys, reorder, delete, seed idempotence |
| `test_dashboard_and_audit.py` | 9 | Every dashboard figure, audit filtering and ordering |
| `test_normalization.py` | 18 | Phone/email/skills/float parsing, consent purity |
| `test_health_and_metadata.py` | 4 | Health flags, root limitation text, vocabulary, tables |
| **Total** | **119** functions → **124** collected | |

### 3.3 Python import graph

Every intra-project import was checked with an AST walk: does the named module
exist, and does it export the name being imported?

Nine flags were investigated individually and all were **false positives** of the
checker, not defects:

| Flag | Reality |
|---|---|
| `from app.services import applications` (×4 similar) | Submodule import via the package — valid |
| `from app.api import deps` | Submodule import — valid |
| `from app import models` | Submodule import — valid |

**Result: no broken internal imports.** `app/api/deps.py` genuinely defines all
six serialisers the routers import. `app/services/applications.py` imports nothing
from `app/services/calls.py`, so the cycle `calls → applications → calls` cannot
form.

> **Caveat:** this proves the *names* resolve, not that importing them at runtime
> produces no circular-import error. Only executing the suite proves that.

### 3.4 Frontend module resolution

Every `import { … } from "@/lib/*"` and `"@/components/*"` was resolved against the
actual exports of each file. **All resolve.** Three unused imports were found and
removed (`IconAlert`, `JobStatus`, `titleCase`); every remaining import is used.

### 3.5 Frontend↔backend contract

`src/lib/types.ts` was compared field by field against the Pydantic response
models. Checked in detail:

- `CandidateOut` / `CandidateListItem` / `CandidateDetail` — match
- `JobOut` / `JobDetail` / `ScreeningQuestionOut` — match
- `ApplicationOut` — match (including the denormalised `call_count`, `last_call_status`)
- `CallOut` / `CallDetail` / `ScreeningAnswerOut` — match
- `DashboardData` — verified against `services/dashboard.py` return keys, including
  the `status_breakdown` and `recent_calls` shapes
- `ImportSummary` — verified against `ImportSummary.to_dict()`, including
  `missing_required_columns` (not `missing_required`)
- `Metadata` — all 12 enum arrays match `MetadataResponse`
- `RecordingStatusInfo` — match

One potential runtime trap was checked and cleared: `JobOut`'s derived counts
(`question_count` etc.) **default to 0**, so `JobOut.model_validate(job)` cannot
fail when the ORM object lacks them. The same holds for `ApplicationOut` and
`CallOut`.

### 3.6 Endpoint inventory

All **33 route handlers** were enumerated from the routers and compared against
the calls in `frontend/src/lib/api.ts`. Every client call targets an existing path with the
correct HTTP method. Query parameter names were checked too — including the one
non-obvious case, `GET /applications` accepting `?status=` as an alias for the
`app_status` parameter.

### 3.7 Test-assumption audits

Three assertions were previously flagged as unverified guesses. All three were
traced to source and **confirmed correct**:

| Assertion | Source of truth | Verdict |
|---|---|---|
| Storage path is `calls/call-{id:06d}/` | `services/storage.py` uses `f"call-{call_id:06d}"` | ✅ correct |
| Screening sheet columns 13/14 are the AI and HR answers | `SCREENING_EXPORT_HEADERS` index 13 = "AI Extracted Answer", 14 = "HR Corrected Answer", and the row builder writes `original_answer` then `hr_answer` | ✅ correct |
| `?job_id=` export returns exactly 1 row | `export_candidates_workbook` filters candidates to those with an application to `job_id`; the fixture gives each candidate a distinct job | ✅ correct |

---

### 3.8 Defects found only by execution

**Execution found a real product defect that five rounds of static analysis could
not.** This is the most useful thing in this report.

#### Defect 1 — blocked calls left no audit trail (product)

**Test:** `test_consent.py::test_blocked_call_is_audited` — asserted 0 events.

`start_call()` wrote a `call.blocked_by_consent` audit event and *then* raised
`ConsentError`. But `get_db()` commits on success and **rolls back on any
exception**:

```python
try:
    yield db
    db.commit()          # never reached
except Exception:
    db.rollback()        # the refusal record dies here
    raise
```

So the one audit event HR most needs — *why was this call refused?* — was the one
reliably discarded. The code looked correct; the audit call was plainly there on
the line above the raise.

**Fix:** commit the audit event before raising.

```python
        record_audit(db, …)
        # Commit before raising: get_db() rolls back on any exception, so an
        # uncommitted refusal record would be silently discarded.
        db.commit()
        raise ConsentError(…)
```

Verified live: `call.blocked_by_consent` now appears in `GET /api/audit`.

#### Defect 2 — cross-test storage contamination (test-only)

**Test:** `test_recording_consent.py::test_no_artifact_file_written_without_permission`
— found `recording.json` where none should exist.

`_clean_tables` truncated rows between tests but never cleared the storage tree.
Deleting call rows resets SQLite's integer ids to 1, so a later test inherited the
`call-000001` directory written by `test_recording_created_when_permission_granted`
and asserted against **stale files from a different call**.

Critically: **this test passed 6/6 in isolation** — the contamination was only
visible in a full-suite run. That is exactly why order-dependent test state is
dangerous.

**Fix:** remove `storage/calls` between tests.

Both fixes are 18 added lines across two files.

#### Why static analysis missed defect 1

`compileall` verifies grammar. The AST checker verified that `record_audit` exists
and is called. Neither can see that a *transaction boundary* silently undoes a
correct-looking write. Only running the code — and asserting on the **absence of a
row**, not just the HTTP status — exposes it.

The original test was already asserting the right thing (`len(events) == 1`). It
just had never been run.

## 4. Static analysis limitations

`compileall` is a **syntax check**, not a correctness check. It cannot detect:

- Wrong function signatures or argument counts
- Attribute typos on objects (`obj.wrong_name`)
- Pydantic validation failures
- SQL that is malformed or returns the wrong rows
- Logic errors in the status machine or the consent gate
- Any runtime exception whatsoever

The AST import check is stronger but still static: it confirms names exist, not
that calling them works.

---

## 5. How these results were produced

```bash
cd backend
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt

python -m pytest -q                # 124 passed
```

Reproduce the live checks:

```bash
python cli.py init-db
python cli.py seed-demo
python run.py                      # http://127.0.0.1:8000
```

Then exercise the workflow with `curl` or the Swagger UI at `/docs`: create a job
with `seed_default_questions: true`, add a candidate with permissions `unknown`,
attempt `POST /api/calls/start` (expect **403**), grant contact + AI permission,
attempt again (expect **201**), correct an answer, export the workbook.

Frontend (still unexecuted):

```bash
cd frontend
npm install                        # no lockfile yet — see the audit
npm run build                      # run BEFORE typecheck
npm run typecheck
```

## 6. What remains unverified

Now a much shorter list than before.

### Verified by execution

- All 124 tests — every assertion evaluated.
- Application startup: `init_db()` applied migration 1, all 8 tables created.
- The SQLite schema, including FK/cascade behaviour exercised by the tests.
- 39 API operations registered across 29 paths.
- The consent gate over HTTP: **403** with readable `block_reasons`.
- A full simulated call: 44 transcript turns, AI disclosure first, 12 answers.
- No recording artifact when permission denied; transcript still written.
- Answer correction preserving `original_answer` under a deliberate
  `PATCH` carrying a forged `original_answer` — ignored, as designed.
- Excel export: 2 sheets, 15 and 19 columns, original and correction in
  separate columns.
- Audit trail: 12 events for the workflow above, including the consent refusal.

### Still unverified

1. **Python 3.12.10.** Everything ran on **3.11.2**. The code uses `StrEnum`
   (3.11+) and PEP 604 unions via `from __future__ import annotations`, so 3.11
   was expected to pass — and did. 3.12 behaviour is still unproven.
2. **Browser rendering and hydration.** The frontend builds and every route
   serves, but no browser was available, so client-side data rendering has never
   been observed. Pages that fetch in `useEffect` (`/candidates`, `/jobs`,
   `/audit`, `/calls/[id]`) are verified only down to the API response.
3. **PostgreSQL** — the models are dialect-neutral by design, but only SQLite ran.
4. **Concurrency** — single-threaded test runs only.

### Frontend verification performed

```
npm install       32 packages, 0 vulnerabilities
npm run build     ✓ Compiled successfully — 14 routes
npm run typecheck Finished, 0 errors
npm run start     ready in 142ms
```

Route matrix (all HTTP 200): `/` · `/candidates` · `/candidates/new` ·
`/candidates/7` · `/candidates/7/edit` · `/jobs` · `/jobs/new` · `/jobs/3` ·
`/applications` · `/applications/5` · `/calls/new` · `/calls/1` · `/import` ·
`/audit`.

Proxy matrix through port 3000: `GET /api/health|dashboard|candidates` → 200;
`POST /api/candidates` → 201; `PATCH`, `PUT …/consent`, `DELETE` → 200.

### Known warnings (non-fatal)

- `StarletteDeprecationWarning: HTTP_422_UNPROCESSABLE_ENTITY` — raised by
  `app/errors.py:81`. The constant still equals 422; the alias is deprecated in
  Starlette 1.10. Cosmetic, worth updating eventually.
- `StarletteDeprecationWarning: Using httpx with starlette.testclient` —
  Starlette 1.10 suggests `httpx2`. Test-only, harmless.

## 7. Verdict

### PASS — backend · PASS (with one unverified area) — frontend

**Backend: PASS.** 124 tests written and 124 executed, all passing, stable across
three consecutive runs. Beyond the suite, the application was started, migrated, and
driven end to end over HTTP: consent refusal, simulated call, transcript,
answer correction with tamper resistance, recording suppression, Excel export and
audit trail all behaved as designed. Execution also surfaced and fixed a genuine
consent-audit defect that static review had missed — which is precisely the value
of having run it.

**Frontend: PASS, with one area unverified.**

```
npm install    → 32 packages, 0 vulnerabilities, no warnings
npm run build  → exit 0, 14 routes (11 static, 3 dynamic)
npm run typecheck → exit 0, zero errors
npm run start  → all 14 routes HTTP 200
```

Three genuine defects had to be fixed to get there — a `qs()` type that rejected
interfaces, a missing `offset` on `applicationApi.list`, and a missing Suspense
boundary that aborted prerendering of `/applications`. All are recorded in the
commit message; none weakened type safety.

The `/api` proxy was exercised with GET, POST, PATCH, PUT and DELETE — a real
candidate was created, updated, consented and deleted through port 3000.

**Unverified:** browser hydration. No browser exists in the sandbox, so data that
pages fetch client-side (`/candidates`, `/jobs`, `/audit`) is proven at the API and
proxy layer but has never been seen rendered. Open the app once in a browser to
close this.

**Also still true:** every test so far ran on Python **3.11.2**, not the 3.12.10
target. Re-run `pytest` on your machine.

## 8. Test design notes

Where the suite goes beyond "does the endpoint return 200":

- **Absence is asserted, not assumed.** `test_no_call_row_is_created_when_blocked`
  verifies that a refused call left *no* record behind, not merely that the status
  code was 403.
- **Original preservation is proven.** `test_correction_preserves_original_answer`
  corrects twice and asserts `original_answer` never changed.
- **The API cannot be talked into it.** `test_original_answer_field_is_rejected_by_the_schema`
  sends `original_answer` and asserts it is not honoured.
- **No-artifact is a filesystem assertion.** `test_no_artifact_file_written_without_permission`
  checks the directory: `transcript.txt` exists, `recording.json` does not.
- **Immutability is tested.** `test_consent_snapshot_is_immutable_after_call`
  changes the candidate's permissions after a call and asserts the snapshots held.
- **The simulation never overclaims.** `test_mock_engine_never_claims_real_call`
  constructs a `CallSessionResult` directly and asserts the transcript text
  contains "NO REAL TELEPHONE CALL OCCURRED" — the banner is a property of the
  result object, not something a caller opts into.
- **Consent is tested as a pure function** in `test_normalization.py` (including
  `test_garbage_permission_value_fails_closed`), independently of HTTP.
- **Import failures are itemised.**
  `test_import_reports_invalid_rows_without_discarding_them` asserts the row
  number, field and message appear — not just a non-zero failure count.
- **Idempotence is checked.** `test_seed_defaults_endpoint_is_idempotent` calls it
  twice and asserts the question count does not grow.

These are the assertions that matter most for this product, because they guard the
two rules the software exists to enforce: **no call without consent**, and **no
correction that destroys the original**.

---

## 8. UI/UX redesign verification (commit `7d50716`)

The redesign touched presentation only: no API contract, Pydantic model, route,
database table or business rule changed, and the backend source is byte-identical
to the previously verified state.

### Build and type gates

```
$ npm run build        # 16 routes generated, exit 0
$ npm run typecheck    # tsc --noEmit, exit 0
$ backend/.venv/bin/python -m pytest -q
124 passed, 5 warnings in 3.38s
```

The backend suite is unchanged at **124 passed, 0 failed**, which is the
regression evidence that the frontend work did not disturb the rules in §7.

### Route matrix (all HTTP 200, `next start` on :3000)

| Route | Status | Bytes |
|---|---|---|
| `/` | 200 | 12,967 |
| `/candidates` | 200 | 14,628 |
| `/candidates/new` | 200 | 17,994 |
| `/candidates/7` | 200 | 12,230 |
| `/candidates/7/edit` | 200 | 12,973 |
| `/jobs` | 200 | 13,941 |
| `/jobs/new` | 200 | 15,470 |
| `/jobs/3` | 200 | 12,200 |
| `/applications` | 200 | 12,259 |
| `/applications/5` | 200 | 12,233 |
| `/calls` (new) | 200 | 16,519 |
| `/calls/new?applicationId=5` | 200 | 12,712 |
| `/calls/1` | 200 | 12,274 |
| `/import` | 200 | 16,454 |
| `/audit` | 200 | 13,520 |

### Behaviour preserved through the Next.js proxy

| Check | Result |
|---|---|
| `GET /api/{health,dashboard,candidates,jobs,applications,audit}` | all 200 |
| `POST /api/candidates` | 201, new permissions default to `unknown` (never pre-granted) |
| `PATCH /api/candidates/8` | 200 |
| `PUT /api/candidates/8/consent` | 200; each of the three permissions stored independently |
| `DELETE /api/candidates/8` | 200 |
| `POST /api/calls/start` for an unconsented application | **403 `consent_required`**, two block reasons returned |
| Call record created by the refused call | **none** (`/api/calls?application_id=3` → `total: 0`) |

The consent gate is therefore still enforced server-side and is not reachable
from the redesigned UI.

### Typography and asset integrity

- Six self-hosted `woff2` files served from `/_next/static/media/` (all 200);
  `@font-face` `src` URLs resolve to local paths.
- **Zero** references to `fonts.googleapis.com` or `fonts.gstatic.com` in the
  HTML or the shipped CSS.
- Fallback stacks (`system-ui, -apple-system, Segoe UI, Roboto, Arial`) are
  declared in the same custom properties, so a blocked or missing font file
  degrades to a system face rather than to invisible text.

### Accessibility checks (static, against rendered HTML and CSS)

| Check | Result |
|---|---|
| `<html lang="en">` on every page | pass |
| Exactly one `<h1>` per page | pass (5 pages sampled) |
| Buttons with no accessible name | 0 |
| `<label for>` pairs on form pages | 8–11 per form |
| Skip link to main content | present |
| `aria-current="page"` on active nav item | present |
| Status conveyed by colour alone | none — every badge carries text plus a per-tone dot shape |
| Contrast, 13 token pairs | **0 failures**; 4.5:1 minimum, most above 7:1 |
| Breakpoints shipped | 1180 / 980 / 760 / 700 px, plus `prefers-reduced-motion` and `print` |

### What was *not* verified

**Browser rendering and hydration remain unverified.** No browser engine exists in
this environment (`chromium`, `chromium-browser`, `google-chrome`, `firefox` all
absent; `~/.cache/ms-playwright` absent) and installing one fails because the
Playwright download host is unreachable:

```
$ npx playwright install chromium
Error: Failed to download Chrome for Testing ... Download failure, code=1
```

Everything above is HTTP-response, build-output and static-analysis evidence. No
screenshot, layout measurement, font-rendering check, hydration warning capture or
real viewport test was performed, and none is claimed.
