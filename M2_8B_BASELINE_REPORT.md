# M2.8 — Baseline Report

**Written before any code change.**
**Date:** 2026-12-10
**Branch:** `arena/f7ef523c-draven26`
**HEAD at baseline:** `42fead4a0c3a0a7820b26bf2ed49d0b8b4bae302`

This document records the state of the repository as found. Nothing below has been
remediated yet. It exists so that later claims about "what changed" can be checked
against what was actually there.

---

## 1. Repository state

```
$ git status --short
?? backups/

$ git rev-parse HEAD
42fead4a0c3a0a7820b26bf2ed49d0b8b4bae302

$ git rev-parse --abbrev-ref HEAD
arena/f7ef523c-draven26
```

The working tree is clean except for an untracked `backups/` directory, which is
not part of the project and is not touched by this milestone.

Recent history:

```
42fead4 M2.8: Groq + Sarvam + Deepgram provider integration — verdict NOT READY
d95cbab Fast-Track: first-call readiness gates — verdict NOT READY
f125ce1 M2.6: add the milestone report
7a0a9e2 M2.6: implement Dograh adapter behind the existing abstraction
54a6c20 M2.5.1: wire transcript retrieval through the SSRF guard
74763f7 M2.5: provider fidelity, disclosure fail-closed gate, withdrawal policy
08ab54d M2.2 + M2.3: asynchronous call engine and recruitment conversation
```

**Correction to the task brief:** the brief describes M2.8 as a new milestone and
calls the prior provider work "the previous audit". In fact a commit already tagged
`M2.8` exists (`42fead4`) covering the provider *integration* — verification of
provider identities, model names and the three-layer configuration schema. **This
milestone is therefore M2.8 part two, not a fresh start.** It builds on that commit
rather than replacing it, and the numbering collision is resolved by treating
`42fead4` as M2.8a and this work as M2.8b.

## 2. Structure

```
backend/
  app/
    adapters/      activation_gate, disclosure_contract, dograh_boundary,
                   dograh_http, mock_dograh, provider_stack, provider_costs,
                   transcript_fetch, conversation, dograh_fixtures, base
    api/routes/    applications, calls, candidates, dashboard, health, jobs, webhooks
    services/      calls, call_lifecycle, call_jobs, consent, withdrawal, worker,
                   reconciliation, transcript_retrieval, transcripts, extraction,
                   audit, events, storage, excel, jobs, candidates, applications,
                   dashboard
    config.py, db.py, models.py, schema.py, domain_enums.py, errors.py, main.py
  tests/           28 files
frontend/          Next.js (App Router), no test runner
workflows/         draven_recruitment_screening.v1.json
```

18 milestone documents at the repository root, from `M2_2` through `M2_8`.

## 3. Dependency baseline

`backend/requirements.txt` — 7 direct pins:

```
fastapi==0.166.0
uvicorn[standard]==0.56.0
sqlalchemy==2.1.10
pydantic==2.14.4
pydantic-settings==2.16.4
python-multipart==0.0.34
openpyxl==3.1.5
```

Interpreter in this sandbox: **Python 3.11.2**. The requirements file's own header
declares a target of **3.12.10** and states that all pins resolve on 3.11. That
discrepancy is pre-existing and is recorded here rather than silently "fixed":
everything verified in this milestone was verified on 3.11.2, not on the declared
target.

**No pipecat, no numpy, no resampling library is installed in the project venv.**
`httpx` is present as a dev-only dependency (`TestClient`), as documented.

## 4. Test and gate baseline — measured, not assumed

| Gate | Command | Baseline result |
|---|---|---|
| Backend tests | `pytest tests/ -q` | **767 passed, 0 failed, 0 skipped** (61 s) |
| Backend lint | `ruff check app/ tests/` | **800 errors** — see §5 |
| Backend format | `ruff format --check` | not configured; would reformat the tree |
| Frontend typecheck | `tsc --noEmit` | **exit 0** |
| Frontend build | `next build` | **exit 0** |
| Frontend lint | `next lint` / eslint | **no eslint config exists; no lint script** |

## 5. The ruff situation — a finding in itself

Ruff was **not** installed in the project venv and **no ruff configuration file
exists** anywhere in the repository. The task requires ruff lint and format
checks, so ruff 0.17.7 was installed into `backend/.venv` (a project-local install,
not a global one).

Run with no config, ruff reports **800 errors** over `app/` and `tests/`. By code:

| Code | Count | What it is |
|---|---|---|
| UP045 | 390 | `Optional[X]` → `X | None` (style, pyupgrade) |
| RUF059 | 73 | unused unpacked variable |
| UP006 | 68 | `Dict`/`List` → builtin generics (style) |
| B008 | 45 | function call in default — **every one is FastAPI `Depends`/`Query`**, which is the framework's required idiom |
| UP037 | 34 | quoted annotation unnecessary |
| F401 | 39 | genuinely unused imports |
| UP017 | 28 | `timezone.utc` → `datetime.UTC` |
| I001 | 21 | import order |
| UP035 | 12 | deprecated typing import |

**Genuine defects found: 3.** All are `F811` redefinition:
- `app/schema.py:98` and `app/schema.py:145` — `models` redefined, shadowing the import at line 33
- `tests/test_m2_acceptance.py:518` — `CallWorker` redefined within the test file

There are **no** `E9` (syntax/runtime) errors and no `F82` (undefined name) errors.

**How this milestone will treat it.** The 800 errors are predominantly a style
backlog from a codebase that never had a linter, spread across 18 milestones of
reviewed work. Mass-applying `ruff --fix` would rewrite ~2,000 lines across the
whole application in a hardening milestone that is forbidden from "rewriting the
existing application", and would make the diff unreviewable. The approach taken is
therefore:

1. Add an **explicit ruff configuration** that selects the rule families this
   project actually holds itself to, with the FastAPI `Depends` idiom exempted
   (`B008`) because it is framework-required, not a defect.
2. Fix the 3 real defects and the unused imports in files this milestone touches.
3. Run `ruff check` and `ruff format --check` as gates **on the selected rule
   set**, and report the exact configuration so the claim is reproducible.
4. Record the un-selected style families as known, documented debt rather than
   hiding them.

The alternative — deleting or weakening the rule set until it passes — is exactly
what the task forbids, so the configuration will be committed and visible.

## 6. Provider configuration as it stands (from `42fead4`)

`backend/app/adapters/provider_stack.py` holds a validated `ProviderStack` and three
emitters: `connection_spec()`, `to_dograh_configuration()`,
`to_workflow_override()`. `cross_layer_problems()` checks that no credential or
`base_url` appears in a settings layer.

**Gap identified at baseline:** `provider_stack` is not referenced anywhere in
application code — it is exercised only by its own tests. It therefore cannot leak
into an API response today. But that is an accident of it being unwired, not a
guarantee, and there is no test asserting it *stays* unwired in a way that would
catch a future import. This milestone adds that test.

## 7. Credential handling as it stands

Already in place and verified by reading the code:

| Control | Where | Status |
|---|---|---|
| API key sent only as a header | `dograh_http.py` | present |
| API key excluded from `__repr__` | `dograh_http.py:154` | present |
| Redaction of token/secret/key fields in provider payloads | `dograh_boundary.py:184` | present |
| Redaction of notification bodies before storage | `events.py:387` | present |
| Audit-log redaction of `password`/`token`/`secret`/`api_key` | `audit.py:16` | present |
| `dograh_api_key` in settings | `config.py:112` | **plain `str`, not `SecretStr`** |

**Gaps identified at baseline:**
- `dograh_api_key` and `dograh_webhook_secret` are plain `str` fields on the
  settings object, so a stray `repr(settings)` or a debug print of the settings
  model would render them. `pydantic.SecretStr` would mask them by default.
- There is no shared redaction helper. Three different modules each implement
  their own string matching with slightly different marker lists
  (`dograh_boundary` matches `signature|credential`, `events` does not;
  `events` matches `authorization`, `audit` does not). Divergence like this is how
  a leak gets through one path and not another.
- There is no test that scans the health endpoint or any API response for a
  credential-shaped string.

## 8. Audio pipeline as it stands

Nothing in Draven processes audio. Samples are never decoded, converted, or
resampled: Vobiz carries the media, Dograh+pipecat do the conversion, and Draven
receives transcripts over HTTPS. The audio path is a **specification Draven must
not violate**, not code it runs.

Verified from `pipecat-ai` 1.18.0 source (downloaded from PyPI for this purpose):

| Fact | Evidence |
|---|---|
| Sarvam default output codec is `linear16` @ 128 kbit/s | `services/sarvam/tts.py:916-917` |
| Sarvam default sample rate 24 000 Hz for both bulbul models | `services/sarvam/tts.py:185,195` — `TTS_MODEL_CONFIGS` |
| Frames are mono: `TTSAudioRawFrame(audio, self.sample_rate, 1, …)` | `services/sarvam/tts.py:1203` |
| Audio arrives base64-encoded in a JSON `{"type": "audio"}` message | `services/sarvam/tts.py:1200-1203` |
| Streaming resampler is **`SincStreamAudioResampler`** | `audio/utils.py:44` `create_stream_resampler` |
| µ-law conversion is pipecat's own table-driven `pcm_to_ulaw`/`ulaw_to_pcm` | `audio/g711.py:63,75` |
| `silence_time_s` only acts when `push_silence_after_stop=True`, default `False` | `services/tts_service.py:204-206,347` |

**Constraint on test strategy:** `numpy` is not a project dependency and pipecat is
not installed. Audio tests must therefore be written against a **pure-standard-
library reference implementation** that reproduces the documented arithmetic, not
by importing pipecat. That is a limitation to state plainly: the tests verify
Draven's *model* of the conversion, and are checked against the algorithms read
from pipecat's source, but they do not execute pipecat's code.

## 9. Safety state as it stands

| Property | Evidence at baseline |
|---|---|
| `MockDograhAdapter` is the default | `CALL_PROVIDER=mock` in test config; `dograh_boundary` constructs mock unless configured |
| `may_dial` is false | `evaluate_activation().may_dial is False` |
| Verdict is `NOT_READY` | 4 blocked, 5 unverified gates |
| Provider config cannot move a gate | asserted by `test_m2_8_provider_stack.py::TestSafeguardsArePreserved` |

The existing safeguard tests are real and were read, not assumed. They will be
extended, not replaced.

## 10. What this milestone will and will not do

**Will:** harden the credential surface, pin and verify the dependency graph, build
a tested model of the 8 kHz audio path, add a synthetic Indian-English extraction
suite, document Sarvam streaming and silence behaviour against source, produce a
dated cost document, and add a real lint gate.

**Will not:** create accounts, obtain or enter keys, call any provider, place any
call, change the default adapter, set `may_dial`, or rewrite the application.

---

**Baseline recorded.** Code changes follow in the next commit.
