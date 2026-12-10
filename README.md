# Draven

**An independent HR recruitment and candidate-screening application — M1.**

Draven manages candidates, jobs and applications, runs an **individual simulated
AI screening call** against a job's own screening questions, shows the transcript
and the extracted answers, lets HR correct any answer while preserving the
original, tracks a 13-state recruitment pipeline, and exports everything to Excel.

> ### ⚠️ Every call in this build is SIMULATED
> No telephone call is placed. No audio is captured. No telephony, speech or LLM
> provider is contacted. Every call record carries `is_simulated: true`, and the
> UI shows a SIMULATED banner on the call console, the call record and the
> transcript. `CALL_PROVIDER` is validated at startup and **refuses to start with
> anything other than `mock`**.

**Zero cost.** No paid service, no account, no API key, no cloud dependency.
Everything runs locally on your machine.

---

## Documentation

| Document | Contents |
|---|---|
| **[LOCAL_SETUP.md](LOCAL_SETUP.md)** | Step-by-step install and run, plus troubleshooting |
| **[ARCHITECTURE.md](ARCHITECTURE.md)** | Layers, call-engine boundary, consent gate, status machine |
| **[DATABASE_DESIGN.md](DATABASE_DESIGN.md)** | All 7 tables, columns, constraints, PostgreSQL portability |
| **[API.md](API.md)** | Every endpoint with request/response examples |
| **[TEST_REPORT.md](TEST_REPORT.md)** | Exactly what was tested and what was not |

---

## What M1 does

### Candidate management
- Add candidates manually with profile, experience, skills and location.
- Capture **three independent permissions** — contact, AI processing, recording —
  each `unknown` / `granted` / `denied`. **`unknown` is not consent.**
- A **Do Not Contact** flag with a reason and timestamp that blocks all calling.
- Duplicate detection on normalised phone and email, with a link to the existing
  record instead of a silent merge.
- Search and filter, plus full detail pages showing every application and call.

### Excel import and export
- Import `.xlsx` with flexible, case-insensitive column aliases; a template
  workbook ships with the app.
- **Row-level error reporting** — invalid rows are listed with the row number, the
  field and the problem. Nothing is silently discarded.
- Exports a workbook with a **Candidates** sheet and a **Screening** sheet where
  the AI extraction and the HR correction sit in **separate columns**.

### Jobs and screening questions
- Create vacancies with skills, experience, location and employment type.
- Configure screening questions **per job** — add, edit, reorder, mark required or
  inactive, delete. Nothing is hardcoded globally.
- Seed the 12 standard screening fields (employment status, total and relevant
  experience, current and expected CTC, notice period, last working day, location,
  relocation willingness, skills, job interest, interview availability) in one
  click, then edit them freely. `seed-defaults` is idempotent.

### Simulated screening calls
- Start an individual call from an application via a guided console: review the
  questions → verify permissions → acknowledge the AI disclosure → call.
- Deterministic simulated conversation: the AI disclosure is always the first
  agent turn, so the candidate is told they are speaking to a machine.
- Transcript available as readable turns and as raw text, with files on disk.
- Structured answers per question with confidence, evidence reference and review
  status; HR can accept, correct, flag or comment.
- **Originals are never overwritten.** `original_answer` is write-once; corrections
  go to `hr_answer`, and `effective_answer` picks the right one for display.
- Recording permission is **independent**: no permission means no artifact is
  written at all, and the API says so explicitly in `/recording-status`.

### Pipeline and audit
- All **13 recruitment statuses** with a validated transition map — illegal moves
  return `409` and list the legal targets.
- Every material change is written to an **append-only audit trail** with
  before/after values, viewable and filterable in the UI.

### Consent enforcement — the part that matters

Consent is a **pure function** (`services/consent.py`) evaluated in backend code
before any call record is created. The UI *displays* the checks; it cannot grant
permission.

A call is refused with **403** when:
- the candidate is marked Do Not Contact, **or**
- the application status is `do_not_contact`, **or**
- contact permission is not `granted`, **or**
- AI-processing permission is not `granted`.

Missing **recording** permission does *not* block the call — it forbids any
recording artifact, because a screening call without audio is legitimate but a
recording without consent is not. Permissions are **snapshotted onto the call** at
initiation and never rewritten, so the basis for a past call stays auditable even
after a later revocation — while the live candidate row still gates the next call.

---

## Screens

| Page | Route | Purpose |
|---|---|---|
| Dashboard | `/` | Counts, consent/DNC warnings, status breakdown, recent calls |
| Candidates | `/candidates` | Search, filter, consent badges, export |
| Add candidate | `/candidates/new` | Manual entry, permissions, duplicate handling |
| Candidate detail | `/candidates/[id]` | Applications, permissions, DNC, call eligibility |
| Edit candidate | `/candidates/[id]/edit` | Profile changes |
| Jobs | `/jobs` | Vacancy list with status filter |
| New job | `/jobs/new` | Create, optionally seeding the 12 defaults |
| Job detail | `/jobs/[id]` | Question configurator, applicants, details |
| Applications | `/applications` | Filter by job and status |
| Application detail | `/applications/[id]` | Status machine, notes, call history |
| Call console | `/calls/new` | Question review → permissions → disclosure → call |
| Call review | `/calls/[id]` | Transcript, answer correction, recording status, sign-off |
| Excel import | `/import` | Upload, summary, row errors, duplicates |
| Audit history | `/audit` | Filterable, paginated audit trail |

Responsive: a full sidebar on desktop, a compact rail on tablet, stacked cards on
mobile.

---

## Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI 0.166, SQLAlchemy 2.1 (sync), Pydantic 2.14 |
| Database | SQLite (PostgreSQL-ready without changing business logic) |
| Excel | openpyxl |
| Frontend | Next.js 16 (App Router), React 19, TypeScript strict |
| Styling | Hand-written CSS design system — no UI library, no Tailwind |
| Tests | pytest 9 + FastAPI `TestClient` |

Five frontend runtime dependencies. No Docker, no Alembic, no cloud SDK.

---

## Quick start

```bash
# 1. Backend
cd backend
python -m venv .venv
# Windows:  .venv\Scripts\activate
# POSIX:    source .venv/bin/activate
pip install -r requirements-dev.txt

copy .env.example .env        # Windows   (POSIX: cp .env.example .env)

python cli.py init-db         # create the schema
python cli.py seed-demo       # optional synthetic demo data
python run.py                 # http://127.0.0.1:8000  (docs at /docs)

# 2. Frontend — in a second terminal
cd frontend
npm install
npm run dev                   # http://localhost:3000
```

Full instructions, including verification and troubleshooting:
**[LOCAL_SETUP.md](LOCAL_SETUP.md)**.

### Verifying it works

1. Open `http://127.0.0.1:8000/api/health` → `"status": "ok"`, `"call_provider": "mock"`.
2. Open `http://localhost:3000` — the sidebar footer should read **SIMULATION MODE**.
3. Create a job with the 12 default questions.
4. Add a candidate, then set **contact** and **AI processing** to *Granted*
   (leave recording *Denied*).
5. Link the candidate to the job, then open the call console and run the call.
6. Read the transcript, correct an answer, and confirm the original is still shown.
7. Export the workbook — the Screening sheet holds both the original and your
   correction.

Try step 5 **without** granting contact permission and you will get a clear
refusal. That is the consent gate working.

---

## Project layout

```
Draven26/
├── README.md              ARCHITECTURE.md       DATABASE_DESIGN.md
├── API.md                 LOCAL_SETUP.md        TEST_REPORT.md
├── .gitignore
├── backend/
│   ├── requirements.txt · requirements-dev.txt · .env.example
│   ├── run.py                    launcher (127.0.0.1:8000)
│   ├── cli.py                    init-db · seed-demo · reset-db · status
│   ├── pytest.ini
│   ├── app/
│   │   ├── main.py               FastAPI app, CORS, routers, startup
│   │   ├── config.py             settings; refuses CALL_PROVIDER != "mock"
│   │   ├── db.py                 engine, session, SQLite pragmas
│   │   ├── models.py             7 ORM tables
│   │   ├── domain_enums.py       statuses, permissions, outcomes + labels
│   │   ├── schema.py             versioned migration runner
│   │   ├── seed_data.py          12 default questions, demo data
│   │   ├── errors.py             error hierarchy + JSON handlers
│   │   ├── adapters/             4 files — CallEngineAdapter + MockDograhAdapter
│   │   ├── api/routes/           6 routers — health · dashboard · candidates ·
│   │   │                         jobs · applications · calls
│   │   ├── schemas/              4 files — Pydantic contracts
│   │   ├── services/             9 files — consent · calls · applications ·
│   │   │                         candidates · jobs · excel · storage · audit ·
│   │   │                         dashboard
│   │   └── utils/                2 files — normalisation helpers
│   └── tests/                    11 modules, 124 tests (all passing)
└── frontend/
    ├── package.json · package-lock.json · tsconfig.json
    ├── next.config.mjs · .env.example
    └── src/
        ├── app/                  16 files — 14 pages + layout + not-found, + globals.css
        ├── components/           icons, ui primitives, app shell, candidate form
        └── lib/                  types, api client, formatters
```

---

## Configuration

Copy `backend/.env.example` to `backend/.env`. Every key is documented there.

| Setting | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/draven.db` | Change here only to move to PostgreSQL |
| `CALL_PROVIDER` | `mock` | **Any other value stops startup** |
| `CORS_ORIGINS` | `localhost:3000,127.0.0.1:3000` | Comma-separated, no wildcard |
| `AUTH_ENABLED` | `false` | Not implemented in M1 |
| `STORAGE_ROOT` | `./storage` | Transcripts and recording placeholders |
| `MAX_UPLOAD_MB` | `10` | Import size limit |

The frontend proxies `/api/*` to the backend via `next.config.mjs`, so the browser
only ever talks to port 3000 and needs no backend URL.

---

## Known limitations

These are deliberate scope decisions for M1, not defects.

1. **No authentication or user accounts.** Single local user. The backend binds to
   `127.0.0.1`. Do not expose it to a network or the internet.
2. **No real telephony.** Every call is simulated. `external_call_id` holds a
   synthetic `mock-…` identifier, never a real provider run id. Nothing in M1 can
   dial a real number.
3. **No real recording.** "Recording" is a JSON placeholder describing what audio
   would have been captured. No microphone, no audio file, no codec path.
4. **Resume files are metadata only.** Names and paths are stored; no upload,
   parsing or storage of the file itself.
5. **SQLite concurrency.** Fine for one HR user; not for concurrent writers.
6. **English only.**
7. **No data-retention automation.** Nothing is auto-deleted or anonymised.
8. **No batch calling.** One individual call at a time, by design.
9. **Not hardened.** No rate limiting, no audit tamper-evidence, no backups.
10. **The frontend is built and type-clean, but browser behaviour is unproven.**
    `npm run build` and `npm run typecheck` both pass, all 14 routes return HTTP
    200, and the `/api` proxy was exercised with GET/POST/PATCH/PUT/DELETE. No
    browser was available during verification, so client-side hydration and the
    rendered result of client-fetched data have **not** been visually confirmed.
11. **PostgreSQL is supported by design but untested** — the models are
    dialect-neutral, but only SQLite has been exercised.

---

## Out of scope for M1

Real PSTN calling · Vobiz · Dograh deployment · Deepgram · Groq · Sarvam/Aura ·
real call recording · cloud storage · paid hosting · public deployment or tunnels ·
batch calling · automatic rejection or hiring · any production AI provider.

The `CallEngineAdapter` interface is the seam for a future real integration. M1
ships only the mock implementation.

---

## Synthetic data only

No real candidate data belongs in this application. The demo seeder uses
`+9190000000xx` phone numbers and `.invalid` email addresses. Keep it that way.
