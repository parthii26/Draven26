# Local Setup

Run Draven on your own machine. Two processes: the API on port **8000**, the UI on
port **3000**.

**Cost:** zero. No account, no API key, no external service is contacted at any
point.

---

## Prerequisites

| Requirement | Version | Check |
|---|---|---|
| Python | **3.12.x** (project standard 3.12.10) | `python --version` |
| Node.js | 20 LTS or newer (22.x recommended) | `node --version` |
| npm | 10.x | `npm --version` |
| Git | any recent | `git --version` |

You do **not** need Docker, PostgreSQL, a database server, ffmpeg, or any
telephony/speech/LLM account. SQLite is embedded in Python.

> **Windows note.** Commands below show both shells. In PowerShell use
> `.venv\Scripts\Activate.ps1`; in `cmd` use `.venv\Scripts\activate.bat`.
> `python` and `py -3.12` are interchangeable if 3.12 is your default.

---

## 1. Backend

```bash
cd backend

# Create an isolated environment (PEP 668 / "externally managed" systems require this)
python -m venv .venv

# Activate it
#   Windows PowerShell:  .venv\Scripts\Activate.ps1
#   Windows cmd:         .venv\Scripts\activate.bat
#   macOS / Linux:       source .venv/bin/activate

python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

`requirements-dev.txt` pulls in `requirements.txt` plus `pytest` and `httpx`.
For a runtime-only install use `pip install -r requirements.txt`.

### Configure

```bash
# Windows
copy .env.example .env
# macOS / Linux
cp .env.example .env
```

The defaults work as-is. `.env` is git-ignored; never commit it.

### Create the database

```bash
python cli.py init-db      # creates backend/data/draven.db at schema version 1
python cli.py status       # prints schema version, tables and row counts
```

Optional synthetic demo data (fake phone numbers and `.invalid` emails):

```bash
python cli.py seed-demo
```

### Run

```bash
python run.py              # http://127.0.0.1:8000
python run.py --reload     # auto-reload while editing
python run.py --port 8001  # if 8000 is taken
```

Verify:

```bash
curl http://127.0.0.1:8000/api/health
```

Expect `"status": "ok"`, `"call_provider": "mock"`, `"simulated_calls_only": true`.

Interactive API docs: **http://127.0.0.1:8000/docs**

> `run.py` binds to `127.0.0.1` deliberately. There is no authentication; do not
> bind to `0.0.0.0` or open the port to your network.

---

## 2. Frontend

In a **second terminal** (leave the backend running):

```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:3000**.

The dev server rewrites `/api/*` to `http://127.0.0.1:8000`, so the browser only
talks to port 3000 and there is nothing to configure.

If your backend runs on a different port, create `frontend/.env.local`:

```
BACKEND_URL=http://127.0.0.1:8001
```

Other scripts: `npm run build` (production build), `npm start` (serve the build),
`npm run typecheck` (`tsc --noEmit`).

---

## 3. Verify the whole flow

Run through this once. It exercises every major subsystem.

1. **Dashboard** at `/` loads with zeros (or demo figures).
2. **Create a job** — `/jobs/new`. Leave *seed default questions* checked.
   → 12 questions appear on the job detail page.
3. **Add a candidate** — `/candidates/new`. Set **contact** and **AI processing**
   to *Granted*; leave **recording** at *Denied*.
4. **Negative test.** Link the candidate to the job, open the call console
   (`/calls/new?applicationId=…`) and try to start a call **before** granting
   permissions if you skipped step 3. Expect a **403** with readable block
   reasons — this is the consent gate, not a bug.
5. **Link to job** from the candidate detail page → an application is created.
6. **Run the call.** Call console → review questions → verify permissions →
   acknowledge the disclosure → *Start simulated call*. You land on the review page.
7. **Check the transcript** — the first agent turn is the AI disclosure.
8. **Correct an answer** — edit one, save. The original stays visible and the
   corrected value appears beneath it.
9. **Mark reviewed**, then move the application status to *Shortlisted*.
10. **Check recording** — the page states no artifact exists, because permission
    was denied.
11. **Export** — `/import` → *Download export*. The **Screening** sheet shows the
    original and the correction in separate columns.
12. **Audit** — `/audit` lists every change above, with before/after values.

---

## Schema changes and resetting

```bash
python cli.py init-db      # idempotent; applies pending migrations
python cli.py reset-db     # DESTRUCTIVE — prompts for "yes", drops all tables
python cli.py status       # schema version + row counts
```

The database file is `backend/data/draven.db`. Deleting it and re-running
`init-db` is equivalent to a reset. Call artifacts live under
`backend/storage/calls/`; delete that folder to clear them.

**PostgreSQL instead of SQLite** — change one line in `backend/.env`:

```
DATABASE_URL="postgresql+psycopg://draven:password@localhost:5432/draven"
```

Then `pip install "psycopg[binary]"` and run `python cli.py init-db`. No
application code changes. This path is supported by design but **not exercised in
M1** — see [DATABASE_DESIGN.md](DATABASE_DESIGN.md#6-portability-to-postgresql).

---

## Tests

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest -v
```

The suite uses a temporary database and a temporary storage directory, so it never
touches your real data. `pytest.ini` sets the options.

> **Status:** 119 tests are written, but the build environment had no dependencies
> installed and could not execute them. See [TEST_REPORT.md](TEST_REPORT.md) for
> the exact situation. Run the command above to produce real results on your machine.

---

## Troubleshooting

### `error: externally-managed-environment` (pip)

Your Python is managed by the OS (common on Debian/Ubuntu). Use a virtual
environment, as shown above. Never `pip install --break-system-packages`.

### `ModuleNotFoundError: No module named 'app'`

Run commands from inside `backend/`, and confirm the venv is activated
(`python -c "import sys; print(sys.prefix)"`).

### `sqlite3.OperationalError: unable to open database file`

The `data/` directory is missing or unwritable. `python cli.py init-db` creates it;
if it still fails, check permissions on `backend/`.

### `CALL_PROVIDER=... is not permitted` at startup

Working as intended. M1 supports only `mock`. Set `CALL_PROVIDER="mock"` in `.env`.

### Port 8000 already in use

`python run.py --port 8001`, then point the frontend at it with `BACKEND_URL` in
`frontend/.env.local`.

### Frontend shows "Backend not reachable"

The API is not running, or is on another port. Start `python run.py` and check
`http://127.0.0.1:8000/api/health`. The banner in the sidebar shows this proactively.

### `CORS` errors in the browser console

Requests go through the Next.js proxy, so CORS should never trigger. If it does,
you are calling `http://127.0.0.1:8000` directly. Use relative `/api/...` paths.
For direct API access, add your origin to `CORS_ORIGINS` in `backend/.env`.

### A call is refused with 403

That is the consent gate. Open the candidate and verify:
- contact permission is **Granted**,
- AI-processing permission is **Granted**,
- Do Not Contact is **not** set,
- the application status is not *Do not contact*.

The 403 response lists the exact reason in `details.block_reasons`.

### `npm install` fails behind a proxy

Set `npm config set proxy` / `https-proxy`, or use a registry mirror. This is
environmental, not a Draven issue.

### Next.js page fails to compile

```bash
cd frontend
npm run typecheck   # surfaces TypeScript errors outside the build
rm -rf .next && npm run dev
```

---

## Stopping and cleaning up

Stop each terminal with `Ctrl+C`.

To remove everything Draven created:

```bash
cd backend
python cli.py reset-db      # or delete data/draven.db
rm -rf storage exports      # call artifacts and exports
deactivate                  # leave the venv
```

```bash
cd frontend
rm -rf node_modules .next   # npm dependencies and build cache
```

Nothing is written outside the project folder, and nothing is uploaded anywhere.
