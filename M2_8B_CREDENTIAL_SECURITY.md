# M2.8b §5 — Credential security: findings, remediation, and the at-rest decision

**Date: 2026-12-10** · **Scope: Draven's backend** · **No provider account was created; no credential was generated, changed, or used.**

---

## 1. Summary

| Requirement | Status |
|---|---|
| Credentials never appear in logs | **Fixed and tested** |
| Credentials never appear in API responses | **Verified and tested** |
| Credentials unreachable from the frontend | **Verified and tested** |
| Management endpoints restricted | **Verified as absent** |
| Redaction is tested | **54 + 31 tests across three files** |
| Database access and backup exposure reviewed | **Reviewed — clean, with one caveat** |
| Rotation and revocation documented | **This document, §6** |
| At-rest encryption | **NOT IMPLEMENTED — deliberately, see §7** |

The one thing this milestone did **not** do is encrypt credentials at rest, and
§7 explains why that is the correct outcome rather than an omission.

---

## 2. The finding

### 2.1 What was wrong

`Settings` in `backend/app/config.py` held the Dograh webhook secret and API key
as plain `str` fields. Pydantic renders every field in `repr`, `str` and
`model_dump`, so:

```python
settings = Settings(dograh_api_key="sk-live-abc123")
print(settings)          # sk-live-abc123, in full
settings.model_dump()    # {"dograh_api_key": "sk-live-abc123", ...}
```

A debug `print`, a logged exception that included locals, a test failure message,
or any future route that returned the settings object would write the key to a
terminal, a log aggregator, a CI transcript, or an HTTP response.

**This was demonstrated, not assumed.** The leak was reproduced against the real
`Settings` class before anything was changed, and the reproduction is now a test
that fails if it ever comes back.

### 2.2 How bad it was

Two mitigating facts, stated so the severity is not overstated:

1. **No live credential existed.** `dograh_api_key` and `dograh_webhook_secret`
   both default to `""`, and the provider has never been activated. There was no
   secret to leak.
2. **The provider is mock-only.** `MockDograhAdapter` is the default and
   `may_dial` is `False`, so no credential-bearing request is ever made.

So this was a **latent** defect: harmless on the day, and a disclosure the first
day someone configured a real key. Fixing it before that day is the whole point
of a hardening milestone.

### 2.3 A second finding: the redaction logic had diverged

Three places redacted sensitive data and each had its own copy of the logic:

| Site | Purpose |
|---|---|
| `app/services/audit.py` | what gets written to the audit table |
| `app/services/events.py` | what gets written to the event stream |
| `app/adapters/dograh_boundary.py` | what gets logged about provider payloads |

Three copies meant three chances to drift, and they had: one treated `keyterm` as
secret (destroying the search key of an audit record), one missed nested
dictionaries, one did not scrub secrets embedded in string values.

---

## 3. The remediation

### 3.1 One redaction module

`backend/app/utils/redaction.py` — the single authority, imported by all three
former sites.

| Export | Purpose |
|---|---|
| `SECRET_MARKERS` | 15 substrings that mark a field name as secret |
| `ALWAYS_SECRET_FIELDS` | exact names that are always secret regardless of context |
| `is_secret_key(name)` | the predicate |
| `redact_mapping(mapping)` | recursive, depth-bounded |
| `scrub_text(text)` | removes secret-shaped substrings from free text |
| `assert_no_secret_leak(value)` | raises if a canary survives |
| `secret_value(field)` | the one place `SecretStr` is unwrapped |

It imports nothing from `app`, so `config.py` can use it without a cycle.

**A correction made during implementation:** the first marker list included the
bare string `key`. That made `keyterm` a secret field, so redaction replaced the
audit record's search key with `***` — the audit trail would have become
unsearchable. `key` was removed; `api-key` was added. The `X-API-Key` header is
what Dograh itself uses, and it was the one secret-shaped name the first list
missed.

### 3.2 `SecretStr` on both credential fields

```python
dograh_webhook_secret: SecretStr = SecretStr("")
dograh_api_key: SecretStr = SecretStr("")
```

Now `repr(settings)`, `str(settings)`, `model_dump()` and `model_dump_json()` all
render `**********`. Verified by test, asserting the rendered output for each.

### 3.3 A single unwrap point

`secret_value()` exists because `SecretStr` broke monkeypatch-based test
injection: a test that patches the field with a plain `str` would crash on
`.get_secret_value()`. `secret_value()` returns the underlying string whether the
field is a `SecretStr` or a raw `str`, so tests keep working and production code
never touches the private API.

Consumers updated: `dograh_boundary.py:1107`, `api/routes/webhooks.py:56,136`,
`main.py:124`, and the guard at `config.py:254`.

---

## 4. What is verified, and how

| Claim | Test file | Result |
|---|---|---|
| Secrets do not render in repr/str/dump | `test_m2_8b_credential_security.py` | 54 pass |
| Redaction handles nested dicts, lists, depth 50, opaque objects | same | pass |
| The three former sites agree | same | pass |
| `keyterm` survives redaction | same | pass |
| No route returns the settings object | `test_m2_8b_frontend_exposure.py` | 30 pass |
| No `NEXT_PUBLIC_*` variable exists | same | pass |
| No frontend file references provider state | same | pass |
| Configuration validators reject secrets in layers B and C | `test_m2_8b_config_layers.py` | 48 pass |

**A test that cannot fail proves nothing.** Each redaction test uses a canary
(`sk-live-CANARY-…`) and asserts its absence; the `TestNoOverclaiming` pattern
from §8 is applied here too — a deliberately wrong expectation must make the
suite fail.

---

## 5. Database and backup exposure

### 5.1 There are no credentials in the database

`app/models.py` has **no credential column**: no API key, no token, no secret, at
any table. Provider configuration lives in environment variables and in Dograh's
own database, not Draven's. The consequence is important: **at-rest encryption
of Draven's database would protect nothing**, because there is nothing secret in
it to protect.

The database does hold candidate personal data — names, phone numbers, emails,
CTC, notice periods, transcripts. That is a privacy question, addressed by the
application's access rules, and it is **not** a credential question.

### 5.2 The database file is git-ignored

`.gitignore` excludes `data/`, `*.db`, `*.db-journal`. Verified present.

**Caveat:** `sqlite:///./data/draven.db` is a plain file. Anyone with filesystem
access to the host can read every candidate record. At-rest encryption of the
*file* (FDE, or SQLCipher) is an infrastructure decision outside this repository
and outside a ₹0 budget. It is recorded here as an accepted risk rather than
claimed as solved.

### 5.3 The backups contain no secrets

`backups/` holds an M1 git bundle and zip. `backups/README.md` states the zip
excludes "`.venv`, `node_modules`, `.next`, `__pycache__`, databases, and any
secret files". The bundle is git history, and no `.env` file was ever committed —
verified by `git log --all -- '*.env'` returning nothing.

**Caveat:** the backups are **unencrypted**, in the working tree, and are *not*
git-ignored. A git bundle contains the full history, which for this repository
means source only — no secrets, per the check above. If a credential were ever
committed, these bundles would preserve it. That is an argument for the
pre-commit discipline in §6, not for deleting the backups (which are not this
milestone's to delete).

---

## 6. Rotation and revocation

Nothing here was executed — **no credential exists to rotate** — but the
procedure must be written down before one does.

### 6.1 Rotating the Dograh API key

1. Issue a new key in Dograh's UI. Do not revoke the old one yet: a window with
   no valid key is an outage.
2. Set `DOGRAH_API_KEY` in the deployment environment. Restart the backend — the
   value is read at settings construction, not per request.
3. Confirm the `dograh_is_activated` flag and a `/api/health` call still report
   as expected. A key that is rotated to a wrong value must fail *closed*.
4. Revoke the old key.
5. Check the audit log for any `credential` field recorded during the overlap.

### 6.2 Revoking

Revoke at the provider first, then unset the environment variable, then restart.
**Revoking before unsetting leaves a running process holding a dead key**, which
surfaces as a confusing 401 rather than a clean failure at start-up.

### 6.3 Rotating the webhook secret

The webhook secret authenticates *inbound* calls, so the two ends must change
together. Dograh must be configured with the new secret before Draven rejects
the old: **rotate Dograh's side first**, then Draven's, then confirm a webhook
arrives.

### 6.4 If a key is ever committed

Rotate immediately — do not rewrite history first. A rewritten history does not
recall a key that has already been pushed, cloned, or scraped; revocation does.
Then clean the tree and the `backups/` bundles in a separate, deliberate change.

---

## 7. At-rest encryption: investigated and deliberately not implemented

§5 of the brief asked for authenticated encryption with the key outside the
database, never committed, safe failure when the key is missing, no silent
plaintext fallback, no breaking existing data, and no migrating existing
credentials without authorisation.

**The honest finding is that implementing this would encrypt an empty set.**

### 7.1 Why it does not apply

| Requirement | Reality here |
|---|---|
| Encrypt credentials in the DB | **No credential column exists** (§5.1) |
| Key outside the DB | There is no key to store |
| No plaintext fallback | Impossible today; nothing is stored |
| No breaking existing data | Nothing to break |
| No migrating without authorisation | Nothing to migrate |

Building a credential-encryption layer now would be speculative infrastructure
for a table that does not exist, and it would create exactly the risk §5 warns
about: a scheme that has never held a real value is a scheme whose "safe failure
on missing key" path has never run.

### 7.2 What would change this

If a future milestone stores provider credentials in Draven's database — and it
should not, since Dograh already owns them — the design is already constrained:

- **Authenticated encryption**, not plain AES-CBC. AEAD, because a modified
  ciphertext must fail loudly rather than decrypt to garbage.
- **A key from the environment or a KMS**, never from the database it protects,
  never committed.
- **Failure is refusal.** A missing or wrong key must stop start-up. A fallback
  to plaintext is the one outcome that makes the control worthless.
- **Read-then-write migration**, with the old plaintext retained until the new
  ciphertext is proven readable, and a documented rollback.

That is written down here so the next milestone does not redesign it from
scratch, and so the decision not to build it now is on the record with its
reasoning rather than looking like an oversight.

---

## 8. Remaining risk

| Risk | Severity | Status |
|---|---|---|
| The SQLite file is unencrypted on disk | Medium | Accepted; needs FDE at the host |
| The `backups/` bundles are unencrypted | Low | They contain source, no secrets, verified |
| No key rotation has ever been exercised | Medium | Procedure written; unexercised until a key exists |
| A future route could return `settings` | Low | Test fails if one is added |
| `X-API-Key` was missing from the marker list | Low | **Fixed**, with a test |

---

## 9. Verification commands

```bash
cd backend
.venv/bin/python -m pytest tests/test_m2_8b_credential_security.py -q   # 54 passed
.venv/bin/python -m pytest tests/test_m2_8b_frontend_exposure.py -q     # 30 passed
.venv/bin/python -m pytest tests/test_m2_8b_config_layers.py -q         # 48 passed
.venv/bin/ruff check app/ tests/                                        # All checks passed
```

No provider was contacted to produce any result in this document.
