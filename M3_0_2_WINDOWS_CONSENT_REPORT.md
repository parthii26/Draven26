# M3.0.2 — Windows ACL Verification and Durable Consent

**Status: engineering complete. Windows ACL verification is PENDING EXECUTION on a
Windows runner. `may_dial=false`.**

| | |
|---|---|
| Repository HEAD at start | `8e39e8e` — "M3.0.1: security and consent contract closure (not activated)" |
| Baseline verified | **1400 passed, 1 skipped**; all six `lint.sh` gates green |
| After this milestone | **1444 passed, 17 skipped**; all six gates green |
| Tests added | **60** (44 executed, 16 Windows-pending) |
| Schema version | 4 → **5** (`consent_events`) |
| `call_provider` | `mock` |
| `dograh_enabled` | `false` |
| `recording_enabled` | `false` |
| Activation verdict | `not_ready` |
| `may_dial` | **`false`** |
| `pre_consent_processing` | **BLOCKED** |
| Vobiz `authorises_calling` | **false** |
| Providers activated | none |

---

## 1. Windows ACL verification — PENDING EXECUTION

### The honest headline

**No test in this repository has applied an NTFS DACL on Windows.** The runner is
`Linux-6.1.158+-x86_64`. The `ctypes` calls in `Win32AclBackend` cannot execute
here, and nothing in this milestone claims otherwise.

What changed is that the verification is now *possible and specified*, rather than
absent. If it has not run, the suite says so in three places: the skips are visible,
the standalone script exits `2` for "could not run", and this section says PENDING.

### What was added

**`tests/test_m3_0_2_windows_acl_real.py` — 16 tests, all skipped on Linux.**

Every test calls the real API through `Win32AclBackend` against a real NTFS file. No
fake backend, no monkeypatched `advapi32`, no branch that reports `protected=True`
without reading a security descriptor back. They cover exactly what the mandate
asked:

| Requirement | Test |
|---|---|
| Temporary key file on NTFS | `test_a_real_dacl_can_be_read_back` |
| Actual Windows API executed | `test_the_backend_constructs_on_windows`, `test_the_current_user_sid_is_readable` |
| Inherited permissions removed | `test_inheritance_is_removed` |
| Restricted DACL applied | `test_protect_applies_and_reads_back_a_protected_dacl` |
| DACL read back from Windows | `test_a_real_dacl_can_be_read_back` |
| Only the intended identity | `test_only_the_current_identity_is_granted` |
| Null DACL rejected | `test_a_null_dacl_is_refused` |
| Unexpected ACEs rejected | `test_only_the_current_identity_is_granted` |
| Ineffective update fails closed | `test_a_failed_apply_raises_rather_than_reporting_success` |
| Rotation without exposing material | `test_rotation_produces_new_material_without_exposing_it` |
| Safe cleanup | `shutil_rmtree` helper restores access before deletion |

The skip reason is the sentence that appears in the CI transcript:

> Windows ACL verification: PENDING EXECUTION — this test calls the real Win32 API
> and requires Windows with NTFS. Run scripts/verify_windows_acl.py on a Windows
> runner to execute it.

**`scripts/verify_windows_acl.py` — the standalone verifier.**

Runs without pytest, so a Windows machine can be checked directly. Eight checks;
exit codes distinguish the three outcomes that matter:

* `0` — every check passed on Windows.
* `1` — Windows, and something failed.
* `2` — **not Windows; nothing was verified.** Never a pass.

```
$ python scripts/verify_windows_acl.py
Windows ACL verification — posix-mode
==============================================================
[FAIL] platform_is_windows
       sys.platform=linux
...
RESULT: NOT VERIFIED — this is not Windows. Run on a Windows runner.
$ echo $?
2
```

Checks that could not run are reported as `FAIL … not run: this is not Windows`
rather than omitted, so a reader is never left to assume they passed.

**`.github/workflows/windows-acl.yml` — the CI job.**

`runs-on: windows-latest`, Python 3.11, runs the standalone verifier and then the
test module. Deliberately not `continue-on-error` and not folded into the Linux job:
a run that verified nothing must fail, not be masked by a green Linux build. It
triggers on changes to `keyfile.py`, `credentials.py`, the verifier, the test module
and itself, plus `workflow_dispatch`.

**POSIX verification is unchanged** — see §6.

### What is verified, and what is still not

| | Status |
|---|---|
| Windows ACL **policy** (inheritance, exclusivity, null DACL, apply-then-read-back, ineffective apply) | **Verified** — 18 tests in `test_m3_0_1_keyfile_protection.py` through an injected backend |
| Windows ACL **implementation** (`ctypes` against real NTFS) | **PENDING EXECUTION** — requires a Windows runner |
| POSIX protection | **Verified** — real `0600` enforcement read back on this runner |
| POSIX symlink rejection | **Verified** |

**This is the milestone's one genuine gap, and it is not closed.** What closed is the
absence of a way to close it.

---

## 2. Durable consent events

### The defect being fixed

M3.0.1 writes `call_disclosures` once, during reconciliation, by reading a finished
transcript. That is correct for a one-pass simulation and wrong for a live call: if
the process dies after the candidate says "yes" but before the call ends, nothing was
ever written, because the record is only produced at the end. The consent would then
exist only inside a transcript that may also be lost.

### The schema — `consent_events`, migration 5

Append-only, one row per fact, written when the fact happens.

| Field | Column | Notes |
|---|---|---|
| Event ID | `event_id` | `UNIQUE`; the idempotency guard |
| Call ID | `call_id` | FK, indexed |
| Candidate ID | `candidate_id` | FK, denormalised so a mismatch is detectable without a join |
| Event type | `event_type` | 11 values, see below |
| Disclosure version | `disclosure_version` | Stored per event, not resolved later |
| Consent outcome | `consent_outcome` | The 7 `ProcessingConsentOutcome` values |
| Capture timestamp | `occurred_at` \ `recorded_at` | When it happened at the provider; when Draven wrote it |
| Capture method | `capture_method` | `test_double` in this build |
| Assurance/source | `source` | `ConsentEventSource`, 4 values |
| Idempotency key | `idempotency_key` | `UNIQUE`; second, independent guard |
| Audit metadata | `context` + `script_version` + `text` | Turn index, provider, exact wording |

Eleven event types: `disclosed`, `permission_requested`, `granted`, `refused`,
`withdrawn`, `timed_out`, `invalid_input`, `wrong_person`, `identity_confirmed`,
`vacancy_disclosed`, `screening_started`.

Four sources, and the classification is the safety property:
`SIMULATED`, `TEST_HARNESS`, `ENGINE_REPORTED`, `EXTERNALLY_VERIFIED`. Only the last
has `may_authorise_real_calling is True`, and **no code path produces it** — a test
asserts that by scanning `app/` for the qualified name.

### Transaction behaviour

`admit_next_stage()` is the entry point the workflow calls at every decision point.
It writes the event, **commits**, then `expire`s and re-reads the row to prove it is
durable rather than pending in the session. A caller that receives a result can rely
on the consent being recorded; a caller that receives an exception must not proceed,
and nothing was stored.

Tested by `test_the_write_is_committed_before_admit_returns`, which reads the row
through a **separate SQL engine connection** immediately after the call returns.

### Append-only, enforced three ways

1. SQLAlchemy `before_update` / `before_delete` listeners raise
   `ConsentHistoryMutationError`.
2. SQLite triggers `RAISE(ABORT, 'consent_events is append-only')` on `UPDATE` and
   `DELETE`.
3. `app/services/consent_events.py` exposes no update or delete function.

Tested at all three levels, including a raw `UPDATE`/`DELETE` that bypasses the ORM
entirely. The one sanctioned bypass — `schema.purge_consent_events()` — is used only
by the down-migration and the test fixture, and a test asserts that no module under
`app.services` references it.

### Duplicate vs. replay

A *duplicate* is a byte-identical retry: detected by `event_id` or
`idempotency_key`, answered with the stored row, and reported as
`PersistOutcome.DUPLICATE`. The comparison deliberately excludes `recorded_at` and
`context`, because a retry legitimately produces a new write time.

A *conflict* is the same key with different content: `ReplayedConsentEvent`. This is
a disagreement between two writers, and is never resolved by keeping the last copy.

### Mismatch is refused, not corrected

An event naming a candidate who is not the call's candidate raises. It is not
re-pointed, because an event about a different person is evidence that the caller has
confused two calls; silently re-attaching it would give this candidate somebody
else's consent.

### Reconciliation now consumes the events

`_record_consent_events()` runs before `_persist_disclosure()` at both
reconciliation call sites, writing the events the transcript evidences in order. The
disclosure record is then checked **against** them by `check_agreement()`; a
disagreement is audited as `call.consent_events_disagree` rather than resolved.
Silently preferring either log would make the other decoration.

A completed mock call now produces, in order:

```
disclosed → permission_requested → granted → identity_confirmed
          → vacancy_disclosed → screening_started
```

all `source=simulated`, all `may_authorise_real_calling=false`, with
`is_real_consent: false` on the disclosure record.

### Fails closed

`summary_for()` reports `missing: true`, `granted: false`,
`may_begin_screening: false` for a call with no events. A grant followed by a
withdrawal reports `granted: true` **and** `may_begin_screening: false` — the grant
happened, and it was revoked. `missing` is not the same as "consent was not needed".

### Frontend cannot grant consent

The event log is exposed read-only on `GET /api/calls/{id}` as `consent`. There is no
route that accepts a consent event. Every event is written by the workflow.

### A real bug this surfaced

The first implementation passed `snapshot.ai_disclosure_status` as the consent
outcome for the `DISCLOSED` event. `"disclosed"` is not a member of
`ProcessingConsentOutcome`, so **every reconciliation failed** with *"not a valid
ProcessingConsentOutcome"* and retried. Caught by the pre-existing disclosure tests,
not by the new ones. A disclosure is not a decision; it now carries the call's overall
outcome. Fixed, and the reasoning is recorded in a comment at the site.

---

## 3. Crash recovery

The property this milestone exists for, tested directly.

| Test | What it asserts |
|---|---|
| `test_consent_survives_a_crash_immediately_after_persistence` | A grant is written, the session closes with no further work, and a **new** session still finds the event. Also asserts no `call_disclosures` row exists — reconciliation never ran, which is what a crash looks like. |
| `test_the_call_is_still_recoverable_and_screening_never_started` | After the crash the call is re-queued by `recover_after_restart()`, and the event log contains `granted` but not `screening_started` — the stage after consent did not run. |
| `test_a_crash_before_consent_leaves_no_grant` | The mirror image: no event reads as `missing`, `granted: false`, `may_begin_screening: false`. |
| `test_replaying_the_consent_after_restart_does_not_duplicate` | A recovered process re-recording the grant is answered `DUPLICATE`; still one row. |

Under M3.0.1 the first of these would fail, because the only record of consent was
written at reconciliation.

---

## 4. External gate — unchanged

`consent_gate.py` is untouched. It remains unwired, imported by nothing under `app/`,
and `gate_status()` still reports `ready: false`,
`pre_consent_blocker_closed: false`.

The distinction the mandate draws is now enforced in two places rather than one. A
valid signature is not authority — `GateAssurance.GATE_SIGNED` does not release a
call, only `EXTERNALLY_VERIFIED` does, and nothing produces it. And a durable event's
`source` is a *separate* classification: `ENGINE_REPORTED` — a real engine's account
of a real call — still cannot authorise calling, because a transcript is testimony,
not verified consent.

**Do not confuse the two `EXTERNALLY_VERIFIED` members.** `GateAssurance` belongs to
the external gate; `ConsentEventSource` belongs to the durable log. The M3.0.1
inertness test scanned for the bare string and would have silently started flagging
the new enum for no reason; it now matches the qualified name. Narrowed, not loosened.

Nothing about live consent capture through Dograh has changed. The architecture
blocker stands: `build_pipeline()` still creates STT before any gate, and DTMF is
still `console.log`'d in `ari_manager.py`.

---

## 5. Regression coverage

**M3.0.2 added 60 tests.**

| Suite | Tests | Executed |
|---|---|---|
| `test_m3_0_2_consent_events.py` | 33 | 33 |
| `test_m3_0_2_reconciliation_events.py` | 11 | 11 |
| `test_m3_0_2_windows_acl_real.py` | 16 | **0 — pending on Windows** |

Every item the mandate listed is covered: durable persistence, duplicate handling,
replay rejection, candidate/call mismatch, crash immediately after persistence,
recovery after restart, reconciliation using durable events, mock consent never
authorising calling, and missing or contradictory events failing closed.

**No test was deleted, skipped or weakened.** Two existing assertions changed, both
narrowed rather than loosened:

1. `test_the_schema_reaches_the_latest_version` — `LATEST_VERSION` 4 → 5, as
   migration 5 requires. It still asserts both the literal and `current_version()`.
2. `test_the_release_path_exists_but_is_unreachable_in_this_build` — the scan now
   matches `GateAssurance.EXTERNALLY_VERIFIED` instead of the bare string, because a
   second, unrelated enum member acquired the same name. The property asserted is
   unchanged: constructing the gate's strongest assurance anywhere outside
   `consent_gate.py` is still a failure.

One shared fixture changed: `_clean_tables` now purges consent events through
`schema.purge_consent_events()` before deleting calls. Without it the append-only
triggers abort a cascade delete and the entire suite errors — which is the trigger
working correctly, not a defect. The bypass is centralised so the trigger DDL has
exactly one definition.

### Scope discipline

A `ruff format` run initially reformatted **56 files** across the repository, most of
them untouched by this milestone. All were reverted; the final diff is 740 insertions
and 7 deletions across nine files, every one intentional. `models.py` is not
`ruff format`-clean in this repository and was not before this milestone — confirmed
by stashing the work and re-checking — so it is left as it was rather than
reformatted, and the format gate (which covers milestone-created files only) is
unaffected. The new files added to that gate are `consent_events.py`,
`verify_windows_acl.py` and the three new test modules.

---

## 6. Quality gates

| Gate | Before (`8e39e8e`) | After |
|---|---|---|
| `ruff check` (whole backend) | pass | **pass** |
| `ruff format --check` (gated files) | pass | **pass** |
| dependency manifest | pass | **pass** |
| pytest (full suite) | 1400 passed, 1 skipped | **1444 passed, 17 skipped** |
| frontend typecheck | pass | **pass** |
| frontend build | pass | **pass** |
| `backend/scripts/lint.sh` | all gates passed | **all gates passed** |

The 17 skips are: **16 Windows ACL tests pending execution** and the 1 pre-existing
opt-in PyPI network check. These are counted as skipped, never as passed.

No frontend lint script is configured in this repository; the typecheck and build are
the two frontend gates and both pass.

---

## 7. Remaining blockers

**Unchanged by this milestone and not claimable as closed:**

1. **Pre-consent processing — BLOCKED.** Dograh builds `[transport.input(),
   termination_funnel, stt, …]`; STT precedes any possible gate. Requires patching or
   forking Dograh, or an external IVR gate — neither authorised.
2. **Recording suppression — BLOCKED.** A setting is not evidence.
3. **In-memory audio — BLOCKED.**
4. **Disclosure contract — BLOCKED** as a *live* gate. The mock path records it; no
   Dograh workflow emits the signal into a field the source returns.
5. **Vobiz lawful use — UNRESOLVED.** Six written confirmations, none obtained.
   `authorises_calling` remains false.
6. **Five UNVERIFIED gates** — `call_termination`, `india_eligibility`,
   `media_anchoring`, `consent_to_contact`, `human_approval`.

**Newly identified, added to the list honestly:**

7. **Windows DACL execution.** The verification path now exists; it has not run. A
   Windows runner is a prerequisite, and until it executes, Windows protection is
   tested policy, not demonstrated behaviour.
8. **Live consent durability end-to-end.** Events are written by reconciliation from
   a transcript. In a *live* call the gate must write the `GRANTED` event before
   Dograh's pipeline advances, which requires the same external gate that unblocks
   item 1. The store and the contract are ready; the writer does not exist.

---

## 8. Final activation decision

**Not ready to place a real call.**

What this milestone established:

* Consent is now **durable evidence**, written at the moment of the event, committed
  before the next stage, append-only at three levels, idempotent, and refused on
  mismatch or conflict. A crash after consent leaves the consent.
* A **simulated grant authorises nothing**, structurally, in two independent
  classifications, both asserted by tests that scan for the unreachable value.
* Reconciliation now treats the event log as primary and the transcript as an
  additional integrity check, and reports disagreements rather than resolving them.
* The **Windows verification path exists and is specified**: a real-API test module,
  a standalone verifier with a distinct "not verified" exit code, and a CI job. It
  is **PENDING EXECUTION**, and is reported as such.

What remains open, stated plainly:

* No NTFS DACL has been applied by any test in this repository.
* The external consent gate does not exist; the pre-consent architecture blocker is
  unchanged and still BLOCKED.
* Vobiz compliance is unresolved and cannot be resolved from this codebase.

Final state: `call_provider=mock`, `dograh_enabled=false`, `recording_enabled=false`,
verdict `not_ready`, `pre_consent_processing` BLOCKED, Vobiz
`authorises_calling=false`, **`may_dial=false`**.
