# Draven — Database Design (M1)

**Database:** SQLite (single file, `backend/data/draven.db`) for M1.
**ORM:** SQLAlchemy 2.x, synchronous, declarative.
**PostgreSQL readiness:** every model is dialect-neutral. See [Portability](#portability-to-postgresql).

---

## 1. Entity relationships

```
jobs ──1:N──> screening_questions
  │
  └──1:N──> applications <──N:1── candidates
                 │                  │
                 └──1:N──> calls <──┘
                              │
                              └──1:N──> screening_answers

audit_events  — append-only, references any entity by (entity_type, entity_id)
```

Seven tables. `applications` is the join entity between candidates and jobs, and is
the only place a **recruitment status** lives. `calls` hangs off an application, so
every call is traceable to both a person and a vacancy.

---

## 2. Table reference

### 2.1 `candidates`

A person who may be screened for one or more jobs.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | INTEGER | PK, autoincrement | |
| `full_name` | VARCHAR(200) | NOT NULL, indexed | |
| `phone_number` | VARCHAR(40) | NOT NULL | As entered by HR |
| `normalized_phone` | VARCHAR(32) | **NOT NULL, UNIQUE**, indexed | Duplicate-detection key |
| `email` | VARCHAR(254) | NULL | As entered |
| `normalized_email` | VARCHAR(254) | **UNIQUE**, indexed, NULL | NULL does not collide |
| `current_location` | VARCHAR(160) | NULL | |
| `total_experience_years` | FLOAT | NULL | |
| `relevant_experience_years` | FLOAT | NULL | |
| `skills` | JSON | NOT NULL, default `[]` | List of strings |
| `resume_file_name` | VARCHAR(260) | NULL | Metadata only in M1 |
| `resume_file_path` | VARCHAR(600) | NULL | Metadata only in M1 |
| `candidate_source` | VARCHAR(32) | NOT NULL | `manual` \| `excel_import` \| `referral` \| `job_portal` \| `other` |
| `contact_permission` | VARCHAR(16) | NOT NULL, default `unknown` | **Three-state** |
| `ai_processing_permission` | VARCHAR(16) | NOT NULL, default `unknown` | **Three-state** |
| `recording_permission` | VARCHAR(16) | NOT NULL, default `unknown` | **Three-state** |
| `permission_notes` | TEXT | NULL | Where/how consent was captured |
| `permission_recorded_at` | TIMESTAMP | NULL | When |
| `do_not_contact` | BOOLEAN | NOT NULL, default `false`, indexed | Absolute block |
| `do_not_contact_reason` | TEXT | NULL | |
| `do_not_contact_set_at` | TIMESTAMP | NULL | |
| `created_at` / `updated_at` | TIMESTAMP | NOT NULL | UTC |

**Indexes:** `ix_candidates_name_phone` on (`full_name`, `normalized_phone`).

### 2.2 `jobs`

| Column | Type | Constraints |
|---|---|---|
| `id` | INTEGER | PK |
| `title` | VARCHAR(200) | NOT NULL, indexed |
| `department` | VARCHAR(120) | NULL |
| `description` | TEXT | NULL |
| `required_skills` | JSON | NOT NULL, default `[]` |
| `required_experience_years` | FLOAT | NULL |
| `location` | VARCHAR(160) | NULL |
| `employment_type` | VARCHAR(24) | NOT NULL, default `full_time` |
| `status` | VARCHAR(16) | NOT NULL, default `open`, indexed |
| `created_at` / `updated_at` | TIMESTAMP | NOT NULL |

### 2.3 `screening_questions`

Questions belong to **exactly one job** and are never shared. There is no global
question table — this is how the 12 screening fields stay configurable per vacancy.

| Column | Type | Constraints |
|---|---|---|
| `id` | INTEGER | PK |
| `job_id` | INTEGER | NOT NULL, FK → `jobs.id` **ON DELETE CASCADE**, indexed |
| `question_text` | TEXT | NOT NULL |
| `field_key` | VARCHAR(80) | NOT NULL — machine key, e.g. `expected_ctc` |
| `display_order` | INTEGER | NOT NULL, default `0` |
| `is_required` | BOOLEAN | NOT NULL, default `true` |
| `is_active` | BOOLEAN | NOT NULL, default `true`, indexed |
| `help_text` | TEXT | NULL |
| `created_at` / `updated_at` | TIMESTAMP | NOT NULL |

**Unique:** `uq_screening_questions_job_key` on (`job_id`, `field_key`) — the same
field cannot appear twice in one job, but may appear in many jobs.
**Index:** `ix_screening_questions_job_order` on (`job_id`, `display_order`).

### 2.4 `applications`

The candidate ↔ job link and the home of the 13 recruitment statuses.

| Column | Type | Constraints |
|---|---|---|
| `id` | INTEGER | PK |
| `candidate_id` | INTEGER | NOT NULL, FK → `candidates.id` CASCADE, indexed |
| `job_id` | INTEGER | NOT NULL, FK → `jobs.id` CASCADE, indexed |
| `recruitment_status` | VARCHAR(32) | NOT NULL, default `new`, indexed |
| `hr_notes` | TEXT | NULL |
| `screening_review_state` | VARCHAR(20) | NOT NULL, default `not_started` |
| `status_changed_at` | TIMESTAMP | NULL |
| `created_at` / `updated_at` | TIMESTAMP | NOT NULL |

**Unique:** `uq_applications_candidate_job` on (`candidate_id`, `job_id`) — a
candidate applies to a given job at most once.

### 2.5 `calls`

One screening attempt. In M1 every row is produced by `MockDograhAdapter`.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | INTEGER | PK | |
| `candidate_id` | INTEGER | NOT NULL, FK CASCADE, indexed | |
| `application_id` | INTEGER | NOT NULL, FK CASCADE, indexed | |
| `call_provider` | VARCHAR(32) | NOT NULL, default `mock` | Distinguishes future real calls |
| `external_call_id` | VARCHAR(120) | NULL | Synthetic `mock-…` id in M1; a real provider run id later |
| `call_status` | VARCHAR(24) | NOT NULL, default `queued`, indexed | |
| `started_at` / `ended_at` | TIMESTAMP | NULL | |
| `duration_seconds` | INTEGER | NULL | |
| `call_outcome` | VARCHAR(32) | NULL | |
| `ai_disclosure_status` | VARCHAR(16) | NOT NULL, default `pending` | |
| `contact_permission_snapshot` | VARCHAR(16) | NOT NULL | **Immutable after insert** |
| `ai_processing_permission_snapshot` | VARCHAR(16) | NOT NULL | **Immutable after insert** |
| `recording_permission_snapshot` | VARCHAR(16) | NOT NULL | **Immutable after insert** |
| `recording_status` | VARCHAR(20) | NOT NULL, default `disabled` | |
| `recording_path` | VARCHAR(600) | NULL | **NULL unless recording was granted** |
| `transcript` | TEXT | NULL | Plain text, banner-prefixed |
| `transcript_path` | VARCHAR(600) | NULL | Relative path under `backend/` |
| `transcript_turns` | JSON | NOT NULL, default `[]` | `[{index, speaker, text, at_seconds}]` |
| `screening_review_state` | VARCHAR(20) | NOT NULL, default `not_started` | |
| `reviewed_at` / `reviewed_by` | TIMESTAMP / VARCHAR(120) | NULL | |
| `is_simulated` | BOOLEAN | NOT NULL, default `true` | Never false in M1 |
| `hr_notes` | TEXT | NULL | |
| `created_at` / `updated_at` | TIMESTAMP | NOT NULL | |

**Index:** `ix_calls_app_status` on (`application_id`, `call_status`).

**Why snapshot the permissions?** A candidate can revoke consent later. The call
record must still show the basis on which *that* call was made. The snapshots are
written once at initiation and never updated, so the historical justification
cannot be retroactively altered — but a later revocation still blocks *future*
calls, because the gate re-reads the live candidate row.

### 2.6 `screening_answers`

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | INTEGER | PK | |
| `call_id` | INTEGER | NOT NULL, FK CASCADE, indexed | |
| `question_id` | INTEGER | FK → `screening_questions.id` **SET NULL** | Nullable: questions can be deleted |
| `field_key` | VARCHAR(80) | NOT NULL | **Snapshot** |
| `question_text` | TEXT | NOT NULL | **Snapshot** |
| `display_order` | INTEGER | NOT NULL, default `0` | |
| `original_answer` | TEXT | NULL | **Write-once. Never mutated.** |
| `hr_answer` | TEXT | NULL | HR's correction |
| `confidence` | FLOAT | NULL | 0.0–1.0 |
| `evidence_reference` | TEXT | NULL | e.g. `"turn 7"` |
| `evidence_turn_index` | INTEGER | NULL | |
| `review_status` | VARCHAR(16) | NOT NULL, default `pending`, indexed | |
| `hr_comment` | TEXT | NULL | |
| `corrected_at` | TIMESTAMP | NULL | |
| `created_at` / `updated_at` | TIMESTAMP | NOT NULL | |

**Unique:** `uq_screening_answers_call_key` on (`call_id`, `field_key`).

`question_text` and `field_key` are copied onto the answer rather than joined. If
HR later rewords or deletes the question, the historical answer stays fully
readable and unambiguous. This is why `question_id` is nullable with `SET NULL`.

**Derived in Python, not stored:**
- `effective_answer` → `hr_answer if hr_answer is not None else original_answer`
- `is_corrected` → `hr_answer is not None`

Storing `effective_answer` would create a second source of truth that can drift.

### 2.7 `audit_events`

Append-only. No UPDATE or DELETE path exists in the application.

| Column | Type | Constraints |
|---|---|---|
| `id` | INTEGER | PK |
| `entity_type` | VARCHAR(40) | NOT NULL, indexed |
| `entity_id` | INTEGER | NOT NULL, indexed |
| `action` | VARCHAR(60) | NOT NULL, indexed |
| `change_summary` | JSON | NOT NULL, default `{}` |
| `entity_label` | VARCHAR(200) | NULL |
| `actor` | VARCHAR(120) | NOT NULL, default `local-hr-user` |
| `timestamp` | TIMESTAMP | NOT NULL, indexed |

**Index:** `ix_audit_entity` on (`entity_type`, `entity_id`, `timestamp`).

`change_summary` shape for updates:

```json
{ "recruitment_status": { "from": "new", "to": "call_scheduled" } }
```

`entity_label` (e.g. the candidate's name) is denormalised so the audit page stays
readable after the underlying row is edited or deleted.

---

## 3. Enumerations

All enum-like columns are validated `String` columns, **not** native database
ENUMs. Python `StrEnum` classes in `app/domain_enums.py` are the source of truth,
and Pydantic validates every incoming value. Adding a value is a code change, not
a migration — and there is no `ALTER TYPE` to get wrong when moving to PostgreSQL.

### 13 recruitment statuses (ordered)

| # | Value | Label | Outcome | Terminal | Blocks calling |
|---|---|---|---|---|---|
| 1 | `new` | New | | | |
| 2 | `call_scheduled` | Call scheduled | | | |
| 3 | `calling` | Calling | | | |
| 4 | `no_answer` | No answer | | | |
| 5 | `busy` | Busy | | | |
| 6 | `call_failed` | Call failed | | | |
| 7 | `call_back_requested` | Call back requested | | | |
| 8 | `screening_completed` | Screening completed | | | |
| 9 | `hr_review_pending` | HR review pending | | | |
| 10 | `shortlisted` | Shortlisted | ✓ | | |
| 11 | `rejected` | Rejected | ✓ | | |
| 12 | `not_interested` | Not interested | ✓ | | |
| 13 | `do_not_contact` | Do not contact | ✓ | ✓ | ✓ |

`OUTCOME_STATUSES` = {`shortlisted`, `rejected`, `not_interested`, `do_not_contact`}
— a human decision has been reached.
`TERMINAL_STATUSES` = `BLOCKING_STATUSES` = {`do_not_contact`} — calling is blocked
while it is set. It is *not* an absorbing state: an application may leave it (to
`new` or `hr_review_pending`) **only after the candidate-level `do_not_contact`
flag has been cleared**, which is a separate audited action.

### Other enums

| Enum | Values |
|---|---|
| `PermissionStatus` | `unknown`, `granted`, `denied` |
| `JobStatus` | `draft`, `open`, `on_hold`, `closed` |
| `EmploymentType` | `full_time`, `part_time`, `contract`, `internship`, `temporary` |
| `CandidateSource` | `manual`, `excel_import`, `referral`, `job_portal`, `other` |
| `CallStatus` | `queued`, `ringing`, `in_progress`, `completed`, `no_answer`, `busy`, `failed` |
| `CallOutcome` | `screening_completed`, `candidate_not_interested`, `call_back_requested`, `partial_screening`, `no_answer`, `busy`, `failed` |
| `ReviewStatus` | `pending`, `accepted`, `corrected`, `flagged` |
| `RecordingStatus` | `disabled`, `not_permitted`, `available`, `failed` |
| `ScreeningReviewState` | `not_started`, `in_review`, `reviewed` |
| `AiDisclosureStatus` | `pending`, `disclosed`, `acknowledged`, `declined` |

### The 12 configurable screening fields

Seeded into any job on request, and freely edited, reordered, renamed or deleted
per job. **Nothing in the code hardcodes these values as required** — they are
defaults, not constraints.

| # | `field_key` | Default question text | Required |
|---|---|---|---|
| 1 | `current_employment_status` | Are you currently employed, and if so, what is your current role? | yes |
| 2 | `total_experience` | How many years of total professional experience do you have? | yes |
| 3 | `relevant_experience` | How many years of experience do you have that is directly relevant to this role? | yes |
| 4 | `current_ctc` | What is your current annual compensation? | yes |
| 5 | `expected_ctc` | What annual compensation are you expecting in your next role? | yes |
| 6 | `notice_period` | What is your notice period with your current employer? | yes |
| 7 | `last_working_day` | If you are currently serving notice, what is your last working day? | **no** |
| 8 | `current_location` | Where are you currently based? | yes |
| 9 | `relocation_willingness` | Would you be willing to relocate for this role if required? | yes |
| 10 | `relevant_skills` | Which of your skills and qualifications are most relevant to this role? | yes |
| 11 | `job_interest` | What interests you about this role and our organisation? | yes |
| 12 | `interview_availability` | When would you be available for an interview over the next two weeks? | yes |

Each template also carries `help_text` describing the expected answer shape
(e.g. "Notice period in days or weeks"), shown in the question configurator.

---

## 4. Integrity rules

| Rule | Enforced in |
|---|---|
| No two candidates share a normalised phone | DB UNIQUE + `services/candidates.py` |
| No two non-null candidates share a normalised email | DB UNIQUE (NULL allowed multiple times) |
| A candidate applies to one job at most once | DB UNIQUE (`candidate_id`, `job_id`) |
| A field appears once per job | DB UNIQUE (`job_id`, `field_key`) |
| One answer per field per call | DB UNIQUE (`call_id`, `field_key`) |
| Deleting a job deletes its questions and applications | FK ON DELETE CASCADE |
| Deleting a question keeps its historical answers | FK ON DELETE SET NULL + snapshot columns |
| `original_answer` is never overwritten | Service layer (write-once) |
| Only legal status transitions | `services/applications.py::ALLOWED_TRANSITIONS` |
| No call without granted contact + AI permissions | `services/consent.py::evaluate_call_eligibility` |
| No recording artifact without recording permission | `services/storage.py` called only when permitted |

### Recursive-delete caution

`applications` cascades from both `candidates` and `jobs`. Deleting either side
removes the application and its calls and answers. Deleting a **job that has
applications is refused** by `services/jobs.py` with a 409 — the cascade exists for
referential integrity, not as a supported bulk-delete path. Deletion requires an
explicit confirmation in the UI.

---

## 5. Schema versioning

No Alembic in M1. `app/schema.py` is a small ordered migration runner:

- The applied version is stored in a `schema_version` table (`version`, `name`, `applied_at`).
- Migrations are a list of `(version, name, callable)` in ascending order.
- Each runs inside one transaction and is recorded.
- Re-running is a no-op.
- Version 1 is `Base.metadata.create_all` — one DDL path for every dialect.
- `init_db()` runs automatically on FastAPI startup and via `python cli.py init-db`.

There is exactly one migration in M1. When the schema starts changing often, this
module is replaced by Alembic; the models are already Alembic-compatible.

---

## 6. Portability to PostgreSQL

The models were written to be swapped by changing one environment variable.

| Concern | M1 (SQLite) | PostgreSQL | Portability |
|---|---|---|---|
| Engine | `sqlite:///./data/draven.db` | `postgresql+psycopg://…` | `DATABASE_URL` only |
| JSON columns | `sqlalchemy.JSON` → TEXT | `JSON`/`jsonb` | Same model code |
| Enums | Validated `VARCHAR` | Same `VARCHAR` | No `ALTER TYPE` needed |
| Timestamps | `DateTime(timezone=True)` | `timestamptz` | Values are UTC-aware |
| Auto IDs | `INTEGER PRIMARY KEY` | `SERIAL`/`IDENTITY` | `autoincrement=True` |
| Uniqueness | Matches | Matches | Same DDL |
| FK actions | `PRAGMA foreign_keys=ON` | Native | `ondelete` declared on every FK |
| Booleans | 0/1 | `boolean` | `Boolean` type |

**No business-logic change is required.** The only SQLite-specific code is in
`app/db.py` — the `check_same_thread` flag and the `PRAGMA` statements — and both
are skipped when the URL is not SQLite. No raw SQL anywhere uses SQLite syntax.

### Caveats when moving to PostgreSQL

1. `schema_version` uses `TIMESTAMP DEFAULT CURRENT_TIMESTAMP` — valid on both, but
   PostgreSQL stores it in local time without a zone. Harmless; consider `timestamptz`.
2. SQLite permits NULLs in `UNIQUE` columns without conflict, as does PostgreSQL —
   so the nullable `normalized_email` behaves identically on both.
3. SQLite silently accepts a `VARCHAR(16)` longer than 16 characters; PostgreSQL
   enforces the limit. All writes are already bounded by Pydantic, but this is a
   behavioural difference worth knowing.
4. SQLite's `ALTER TABLE` is limited. Adding a column through the migration runner
   works, but complex changes need a table rebuild — a reason to adopt Alembic
   before the schema grows.
5. Case-insensitive search differs: SQLite `LIKE` is case-insensitive for ASCII by
   default, PostgreSQL `LIKE` is not. If search behaviour must match exactly,
   switch to `ILIKE` or `func.lower()` at that time.
6. Run `python cli.py init-db` against the new URL; the schema is created fresh.
   There is no SQLite→PostgreSQL data migration in M1.

---

## 7. Timestamps

Every timestamp is stored as timezone-aware UTC via `utcnow()` in `models.py`.
Nothing is stored in local time. The frontend formats for display. `created_at`
is set once; `updated_at` refreshes on every ORM update via `onupdate`.

`status_changed_at` is set only when a recruitment status actually changes, so
"how long has this been sitting in review" is answerable.
