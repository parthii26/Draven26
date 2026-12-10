# Test Report — Draven M1

**Report date:** 2026-12-10
**Build:** `1.0.0-m1`
**Verdict: CONDITIONAL PASS** — see [§7](#7-verdict).

---

## 1. The headline, stated plainly

> **119 tests are written. 0 were executed.**

This is not a formatting quirk. The build environment had **no dependencies
installed**, and installing them was **not authorised** for this task. Without
`pytest`, `fastapi`, `httpx` and `sqlalchemy` present, no test can be collected,
let alone run. No test result in this document is invented, inferred or estimated.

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
| Python available | **3.11.2** |
| Python required | **3.12.10** (user's machine) |
| Node.js | 22.22.3 |
| npm | 10.9.8 |
| Dependencies installed | **None** |
| Virtual environment | **Not created** (not authorised) |
| Database | Never initialised |
| Backend server | Never started |
| Frontend dev server | Never started |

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

**119 test functions** across 11 modules:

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
| **Total** | **119** | |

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

## 5. How to produce real results

On a machine with Python 3.12:

```bash
cd backend
python -m venv .venv
# Windows:  .venv\Scripts\activate
# POSIX:    source .venv/bin/activate
pip install -r requirements-dev.txt

python -m pytest -v
```

For a compact summary: `python -m pytest -q`.
For one module: `python -m pytest tests/test_consent.py -v`.

The expected shape of a healthy run:

```
119 passed
```

**Any deviation from that is a real finding and should be treated as such.** The
fixtures use a temporary database and temporary storage directory, so the suite is
safe to run repeatedly and never touches real data.

Frontend, once `npm install` has run:

```bash
cd frontend
npm run typecheck     # TypeScript strict — never yet executed
npm run build         # production build — never yet executed
```

Neither has been run in this environment. **Type errors are a live possibility.**

---

## 6. What remains unverified

Everything that requires execution:

1. **Every one of the 119 tests.** No assertion has ever been evaluated.
2. **Application startup.** `init_db()` on startup, migration application, router
   registration — none has run.
3. **The database schema.** Never created. No table has ever existed.
4. **Every API endpoint.** No request has been served.
5. **The consent gate at runtime.** Logic reviewed line by line, but never executed.
6. **The status machine.** Transition map read and transcribed, never run.
7. **Excel import and export.** No workbook has been written or read.
8. **`MockDograhAdapter`.** Determinism, transcript generation, answer extraction —
   never executed.
9. **Filesystem artifacts.** No transcript or recording placeholder has been written.
10. **Frontend compilation.** No `tsc`, no `next build`. Type errors may exist.
11. **Frontend behaviour.** No page has been rendered in a browser.
12. **The proxy path** `/api` → backend. Never exercised.
13. **Python 3.12 compatibility.** Verified only under 3.11 syntax rules.

Additional risks specific to the unexecuted state:

- **Pydantic response-model mismatches** at runtime (e.g. a serialiser emitting a
  key the model forbids) would surface only on a real request.
- **SQLite `PRAGMA` / `check_same_thread`** behaviour is untested.
- **`datetime` serialisation** of timezone-aware values through `JSONResponse` is
  standard, but unproven here.
- **openpyxl column widths and sheet styling** have never been exercised.

---

## 7. Verdict

### CONDITIONAL PASS

**Why not PASS.** An unexecuted test suite cannot support a clean pass. Syntax and
import structure are sound, the frontend and backend agree on the contract, and
the route inventory is complete — but no test has run, the application has never
started, and the database has never been created. Claiming PASS would overstate
what is known.

**Why not FAIL.** Everything that *could* be verified without a runtime was
verified and is consistent: 51 Python files compile, 119 tests are written and
compile against the real fixtures, every import resolves, every frontend import
resolves, every endpoint the UI calls exists with the right method and parameters,
the type definitions match the Pydantic models field for field, and the three
previously-unverified test assertions were traced to source and confirmed.

**The condition.** Run the suite on Python 3.12 (`pytest -q`) and the frontend
checks (`npm run typecheck && npm run build`). If the suite reports **119 passed**
and both frontend commands exit 0, this verdict upgrades to **PASS** with no code
changes required. If anything fails, the failure is a genuine defect that static
analysis could not see — which is exactly why this report refuses to claim more
than it can prove.

---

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
