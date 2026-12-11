# M3.0.1 — Security and Consent Contract Closure

**Status: engineering tasks closed; the pre-consent blocker and Vobiz eligibility remain open by design.**

| | |
|---|---|
| Branch | `arena/f7ef523c-draven26` |
| HEAD at start | `715ea1a` — "M3.0: real provider integration readiness (not activated)" |
| Baseline verified | **1263 passed, 1 skipped**; ruff, format, manifest, typecheck, build all green |
| After this milestone | **1400 passed, 1 skipped**; all six gates pass |
| Tests added | **137** across five new suites |
| `call_provider` | `mock` |
| `dograh_enabled` | `false` |
| `recording_enabled` | `false` |
| Activation verdict | `not_ready` |
| `may_dial` | `false` |
| Providers activated | none |

Nothing in this milestone places a call, contacts a provider, holds a credential or
claims a capability that is not implemented. Where a requirement cannot be met on
the current stack, this report says so and points at the evidence.

---

## 1. Encryption-key protection on Windows

### The bug this closes

M3.0 checked the key file with `st_mode` only. On Windows that is worse than no
check: CPython reports a **synthetic mode** there, because there is no POSIX owner
bit to report. A key file readable by every local account, and by any service
account that can reach the path, would have **passed** — `stat.S_IMODE()` would
have returned something that looks harmless.

`os.chmod(path, 0o600)` on Windows only toggles the read-only attribute. It does
not restrict who may read the file. The M3.0 code therefore asserted a protection
that did not exist on the platform it was most likely to be deployed on.

### What replaced it

`app/security/keyfile.py` (new, 620 lines) dispatches on platform and **verifies by
read-back** in both cases:

| Platform | Mechanism | Verification |
|---|---|---|
| POSIX | `st_mode` with no group or other bits, `0600` | `lstat`, plus a symlink and regular-file check |
| Windows | Protected NTFS DACL — inheritance removed, one full-access ACE for the current identity | `GetNamedSecurityInfoW` + ACE walk, read back after applying |
| Other | none | **fails closed** |

Five specific protections, each tested:

1. **Inheritance must be removed.** A protected DACL is required. An inherited ACE
   from a parent directory can re-grant access to `Users` or `Everyone` behind the
   application's back, which is the failure mode a "restrictive" DACL still allows.
2. **Only the current identity may appear.** A DACL that is restricted but not
   *exclusive* still leaks the key to whoever holds the extra grant.
3. **A null DACL is refused.** It grants everyone full access — the worst case, and
   the one most likely to be mistaken for "no permissions".
4. **Apply-then-verify.** `WindowsKeyFileProtector.protect()` reads the ACL back
   after applying it. A call to `SetNamedSecurityInfoW` returning success is not
   evidence the resulting DACL is restrictive; the test `an_apply_that_changes_nothing_must_fail`
   models exactly that and asserts the protector raises.
5. **Symlinks are refused** on POSIX, because a link can be retargeted to a file
   with any permissions and judging the target's mode proves nothing.

New: `provision_key_file()` creates the file with `os.open(..., 0o600)` — never
create-then-chmod, which leaves a window in which the key exists world-readable —
then applies and verifies platform protection, and refuses to overwrite an existing
key (which would render every stored credential undecryptable).

### Windows verification evidence — what is and is not established

This must be read carefully, because the mandate is explicit that a passing test
which only inspects `chmod` proves nothing.

**Executed for real, on this runner (Linux):**

* `is_windows()` is False, `is_posix()` is True, `current_mechanism()` is `posix-mode`.
* Provisioning produced mode `0o600`; verification reported `protected: True`,
  `mechanism: posix-mode`, `protection_verified: True`.
* A `0644` file was refused: *"mode 0644 grants access to group or others. A key
  file must be 0600; chmod it."*
* Symlink, directory, missing-file and no-owner-read cases were all refused.

**Executed against an injected ACL backend (models NTFS state):** the entire
Windows *policy* — inheritance, exclusivity, null DACL, apply-then-verify, an apply
that silently does nothing, and an apply that raises. 18 tests, all passing.

**Not executed, and not claimed:** the `ctypes` calls in `Win32AclBackend` are
never run by this suite. `Win32AclBackend()` raises on a non-Windows platform
deliberately, and a test asserts that it does, so a Windows policy test cannot pass
while exercising no platform call. **No test in this repository demonstrates that a
real NTFS DACL was applied to a real file.** That requires a Windows runner and is
listed as an open item in §6.

### Honest scope

Encryption at rest protects the stored copy. It does not protect a running process
with the key loaded, and it does not replace keeping credentials out of logs and
responses — which `app/utils/redaction.py` and its existing tests already cover.
No real credential exists anywhere in this repository or its test output.

---

## 2. The disclosure contract

### Why a new record, when `Call` already has consent columns

`Call` carries `ai_disclosure_status` and three permission snapshots. Those answer
*"was this person permitted to be called?"* and they are legitimately overwritten as
an application progresses. They cannot answer what a compliance audit asks: **what
exactly was this person told, in what order, and what did they say in reply?**

Four things the snapshot cannot express:

1. **Order.** The mandate fixes the sequence. Whether it was followed is a property
   of the transcript, not of a permission flag.
2. **Timing.** When permission was granted — not merely that the candidate had
   previously consented to being contacted.
3. **How.** A spoken grant and a keypress are different evidence. Recording which
   one applies is the difference between evidence and an assertion.
4. **Recording state at the time**, and that no permission was inferred.

### What was built

**`call_disclosures`** — one row per call (`UNIQUE(call_id)`), added by **migration
4**. Every required distinction is a separate, typed field:

| Requirement | Field | Notes |
|---|---|---|
| AI identity disclosure | `disclosure_status`, `disclosure_text` | The exact words, stored verbatim — a template will change, the record must not |
| AI processing permission | `consent_text`, `consent_outcome` | Superset of disclosure states, because consent has terminal states disclosure does not |
| Processing consent outcome | `ProcessingConsentOutcome` | 7 values, incl. `timed_out` and `wrong_person` |
| Consent timestamp | `consent_timestamp` | Required when granted; **asserted**, not merely populated |
| Disclosure version | `disclosure_version`, `script_version` | Stored, not resolved at display time |
| Consent capture method | `ConsentCaptureMethod` | `spoken` / `dtmf` / `test_double` |
| Recording availability and status | `recording_available`, `recording_status`, `recording_permission_inferred_from_ai` | `available` hard False; inferred structurally False |

`ProcessingConsentOutcome` gives explicit outcomes to every case the mandate names:
**denial** `declined`, **withdrawal** `withdrawn`, **wrong person** `wrong_person`,
**timeout** `timed_out`, plus `not_asked` and `unknown`. `unknown` and `not_asked` are
deliberately excluded from `is_terminal_refusal` — an absence of a decision is not a
decision to refuse, and treating it as one would misreport an unanswered call.

### The ordering is checked, not assumed

`app/services/disclosures.py` derives the record **from the transcript** and
**refuses to persist a record that contradicts the contract**. Two independent
guards therefore exist: the simulation is written to the order, and a record claiming
a different order cannot be stored.

`CallDisclosure.problems()` enforces:

* the vacancy may not be disclosed without a grant;
* screening may not start without a grant;
* screening may not start without a confirmed identity;
* the vacancy may not be disclosed before identity confirmation;
* a wrong-person call may never have the vacancy disclosed;
* a grant must carry a timestamp;
* recording may not be available, may not be `available`, and may not be inferred
  from AI-processing permission.

Implemented as a method rather than SQL `CHECK` constraints deliberately: SQLite's
`ALTER TABLE` cannot add a constraint to an existing table, so a CHECK would apply
on fresh databases and silently not on upgraded ones. The `screening started with
consent outcome 'wrong_person'` violation fired for real during development and
blocked a bad record — the guard is exercised, not decorative.

### The five-stage order, verified from the transcript

`test_the_transcript_follows_the_mandated_five_stage_order` reads the turns and
asserts the positions of stage 1 < stage 2 < stage 3 < stage 4, then asserts the
record derived from them. Asserting on template text would pass even if the stages
were emitted in the wrong order.

### Recording

`recording_available` is hard False, `recording_status` can only be a disabled
state, and `recording_permission_inferred_from_ai` exists purely so the forbidden
inference is **visibly** False and auditable. A candidate's `recording_permission:
granted` cannot produce an artifact and does not unlock a blocked call.

### No frontend-controlled consent grants

`disclosure` is exposed on `GET /api/calls/{id}` as a **read-only** block. Asserted
against the published OpenAPI spec:

* `GET /api/calls/{call_id}` accepts only `GET` — no POST/PUT/PATCH.
* No request body anywhere in the 33 paths carries `consent_outcome`,
  `disclosure_status`, `recording_available` or `is_real_consent`.
* A client that smuggles `consent_outcome: "granted"` on `/calls/start` is ignored;
  the record still shows the outcome the transcript supports.

The capture method defaults to `TEST_DOUBLE`, never `SPOKEN`: this build only
simulates calls, and `is_real_consent` is therefore False for every record it
writes, so the mock can never inflate a compliance number.

---

## 3. The pre-consent blocker

### Still blocked. Not solved, and not claimed to be.

```
verdict: not_ready
pre_consent_processing: BLOCKED
```

Dograh v1.53.0 builds `[transport.input(), termination_funnel, stt, ...]`. STT is the
third processor and there is no insertion point ahead of it; `OpeningInputGate` holds
`TranscriptionFrame` *after* STT has produced it; opening audio is buffered in memory
regardless of the recording flag; and DTMF exists nowhere on the Vobiz/Plivo path.

### The integration boundary, defined

`app/adapters/consent_gate.py` (new) gives the future external IVR/DTMF gate a
contract to satisfy rather than a paragraph to read. **It is not wired in** — no
module under `app/` imports it, and a test asserts that.

The intended production shape, encoded: carrier connects to the **gate**, not to
Dograh; the gate plays a fixed pre-recorded prompt with no LLM, no TTS synthesis and
no STT; the candidate presses a key; the gate posts a **signed** event; only then is
the call released to Dograh.

Each mandate requirement maps to an enforced property:

| Requirement | Enforcement | Test |
|---|---|---|
| No pre-consent audio to STT/LLM | The gate sits ahead of the media stream; recorded as `no_stt_before_consent` with an external owner | gate requirement + §1 blocker tests |
| Consent validated by a trusted backend/provider event | HMAC-SHA256 over a canonical material that binds call, candidate, decision, assurance, time and nonce | 4 forgery tests |
| Refusal / timeout / invalid input terminate safely | `ConsentDecision.requires_termination` is True for every non-grant; a non-grant is *accepted* as information but never `releases_call` | 3 parametrised tests |
| Consent tied to the call and candidate | Both bound into the signature **and** re-checked against the expected ids | 3 tests |
| Replay and forged events rejected | Separate from signature: a per-call event-id window catches replay; relabelling the call id breaks the signature | 5 tests |
| Production path blocked until verified | Only `GateAssurance.EXTERNALLY_VERIFIED.may_release_call` is True, and no code path constructs it | 3 tests |

**The subtle one.** A perfectly signed, fresh, non-replayed grant from a gate that
has **not been independently verified** is accepted as information and **does not
release the call**. Without that rule the boundary could be used to claim the blocker
was solved merely by building a signing endpoint.

`gate_status()` reports `configured: False`, `ready: False`, and
`pre_consent_blocker_closed: False` as a field, so no consumer can read the report
and conclude otherwise. Dograh was not forked and no speculative Vobiz functionality
was implemented.

### Two real defects found while building this

1. **`wrong_person` was missing from `_DISPOSITION_MAP`.** A real wrong-person call
   mapped to `partial_screening` — claiming screening was attempted (it never
   started) and losing the reason the call ended. Fixed, with a test.
2. **`DECLINED` was not emitted as a disclosure signal.** A stage-2 refusal therefore
   recorded the identity disclosure as `unknown` while the transcript plainly
   contained it — the same "unobserved assertion" error in reverse: the record denied
   an event that demonstrably happened. Fixed; the record now reads `declined`.

---

## 4. The unresolved readiness gates — five, not four

**The M3.0 report was wrong.** It stated (line 368) that "the four gate items still
`UNVERIFIED`" remained. Reading `evaluate_activation()` shows **five** UNVERIFIED and
**four** BLOCKED. The miscount happened because the prose was hand-written while the
gate set was computed elsewhere, and nothing compared them.

`app/adapters/readiness_gates.py` (new) now derives the count from the gate set at
runtime, and a test reads this report and asserts the number it quotes matches the
code — so it is now stated once, here, and checked: **five gates remain unverified**
(`call_termination`, `india_eligibility`, `media_anchoring`, `consent_to_contact`,
`human_approval`), alongside the four that remain BLOCKED. The detail below is
generated from that module.

| # | Gate | Requirement | Owner | Missing evidence | Acceptance criteria | Status |
|---|---|---|---|---|---|---|
| 1 | `call_termination` | A withdrawal of consent ends the call itself | **Dograh** | Demonstration on a real call that withdrawal produces an `end_call_tool` tag and a dropped line within a bounded time | (a) withdrawal detected from the canonical result, and (b) the line drops within the recorded bound, evidenced by the provider's own call record — not by the agent's promise | `unverified` |
| 2 | `india_eligibility` | KYC, an owned Indian caller ID and DLT registration | **Vobiz** + external | Completed KYC, owned Indian number, confirmed DLT registration, settled call category | Written confirmation that this account may lawfully place outbound recruitment calls, naming permitted number type and route, plus KYC/DLT status. Self-attestation does not meet the bar | `unverified` |
| 3 | `media_anchoring` | Call media stays inside India | **Draven** (deployment) + Vobiz | Backend and Dograh hosted in an India region, routing confirmed by Vobiz | A call from an India-hosted deployment completes without a `Violates Media Anchoring` hangup cause, with the region recorded | `unverified` |
| 4 | `consent_to_contact` | A documented basis for contacting this person | **Draven** | For a real candidate: recorded consent to be contacted about a specific application, with provenance | A stored basis retrievable at the moment of dialling. Ownership satisfies it for the owner's own number only | `unverified` |
| 5 | `human_approval` | A person explicitly approved this specific call | **External confirmation** | Explicit approval for one named number for one call | A named approver authorises one call to one number, recorded before the dial. Blanket or inferred approval does not meet the bar | `unverified` |

The four **BLOCKED** gates, unchanged and not weakened:
`disclosure_contract`, `pre_consent_processing`, `recording_suppression`,
`in_memory_audio`.

### Vobiz eligibility remains unresolved

All six compliance questions in `provider_contracts.compliance_status()` are still
unconfirmed: `resolved: 0`, `all_resolved: false`, `blocked: true`,
`authorises_calling: false` — the last even when every question is passed a written
reference, because a reference proves a conversation happened, not that the other
gates passed. No account, number, subscription or call was created.

---

## 5. Tests and quality gates

### Exact before and after

| Gate | Before (`715ea1a`) | After |
|---|---|---|
| pytest | 1263 passed, 1 skipped | **1400 passed, 1 skipped** |
| ruff check | clean | clean |
| ruff format --check | clean | clean (5 new files added to the gate) |
| dependency manifest | pass | pass |
| frontend typecheck | pass | pass |
| frontend build | pass | pass |
| `backend/scripts/lint.sh` | — | **All gates passed** |

137 net new tests. The single remaining skip is the pre-existing opt-in PyPI check.
The documentation test that cross-checks this report's gate count against the code is
now live and passing, not skipped.

### New suites (137 tests)

| Suite | Tests | Covers |
|---|---|---|
| `test_m3_0_1_keyfile_protection.py` | 41 | POSIX verification, Windows ACL policy, fail-closed platform selection, provisioning, integration |
| `test_m3_0_1_disclosure_contract.py` | 34 | Versioning, required distinctions, never-inferred recording, ordering invariants, persistence, refusal of violations |
| `test_m3_0_1_consent_paths.py` | 13 | Denial, withdrawal, wrong person, successful order, derived-not-submitted |
| `test_m3_0_1_consent_gate.py` | 30 | Forgery, replay, freshness, non-grants, signature-is-not-authority, inertness |
| `test_m3_0_1_readiness_gates.py` | 19 | Blocker preserved, gates enumerated, report/code agreement, mock health |

### No test deleted, skipped or weakened

One assertion was changed: `test_the_schema_reaches_version_three` asserted
`LATEST_VERSION == 3`, which migration 4 legitimately supersedes. It is now
`test_the_schema_reaches_the_latest_version`, asserting `LATEST_VERSION == 4` **and**
`current_version() == LATEST_VERSION`. Specific and stronger, not looser.

Every other change is additive.

### Test-support changes (production code, disclosed)

`MockDograhAdapter.force_outcome()` was added so tests can exercise the refusal,
wrong-person and completed branches deterministically. The mock's branches are seeded
from the *database-assigned call id*, so a test cannot select one by choosing a phone
number; scanning seeds would be slow and would break on any reseeding. This is a test
hook in the simulated engine, matching the existing `force_completed` /
`force_withdrawal` pattern, and it rewrites the transcript as well as the outcome so
the run it produces is internally consistent.

---

## 6. Remaining external dependencies

Ordered by whether engineering or the outside world closes them.

**Cannot be closed from inside this repository**

1. **Windows NTFS DACL verification** — requires a Windows runner. The policy is
   tested; the `ctypes` calls against a real volume are not. A Windows CI job should
   run `test_m3_0_1_keyfile_protection.py` and assert `current_mechanism() == "windows-dacl"`.
2. **Pre-consent audio** — requires an external IVR/DTMF gate, independently
   verified. The contract exists; the gate does not.
3. **Every gate in §4** — the table above is the authoritative enumeration, and all
   of it is still `unverified`. In particular Vobiz lawful use needs six written
   confirmations and none has been obtained; India eligibility, media anchoring and
   consent-to-contact each need evidence only a real deployment produces; and human
   approval has not been given.
4. **Disclosure contract workflow** — no Dograh workflow emits the disclosure signal
   into a field the source returns, so on real traffic every call resolves to
   `UNKNOWN`.
5. **Call termination from the provider side** — needs a real call to bound.
6. **Disclosure durability across a mid-call crash** — the record is derived at
   reconciliation from a finished transcript, so it is written once at the end. That
   is sufficient for a simulated workflow, which runs in one pass, and is **not**
   sufficient for a live one: a process that dies after consent was given but before
   reconciliation would leave no record of it. Persisting the disclosure at the moment
   of consent requires the live path, which is blocked. Noted in the
   `call_lifecycle` docstring so the gap is not mistaken for an oversight.

**Closable once the above permit it**

7. A provisioned key file and a first encrypted credential — the code is ready and
   tested; no key exists.
8. A real workflow, agent and telephony configuration id.

---

## 7. Readiness decision

**Not ready to place a real call. The security and consent contract is closed to the
extent it can be closed without an external gate, and the blocker is honest.**

What is now true:

* The key file is protected by a **verified** platform-specific mechanism, with
  Windows failing closed rather than trusting a mode bit that means nothing there.
* Every call in the mock workflow records a **versioned** disclosure record that
  distinguishes identity disclosure, processing permission, outcome, timestamp,
  version, capture method and recording state.
* The five-stage order is **verified from the transcript**, and a record that
  contradicts the consent contract is refused rather than stored.
* Consent denial, withdrawal, wrong person and timeout each have an **explicit**
  outcome; none can be read as permission.
* The external gate has a **defined contract** whose release path is unreachable until
  the gate is independently verified.
* The unresolved gates are **enumerated from the code**, and the report's count is
  cross-checked against it — the specific defect M3.0 shipped.
* The mock workflow remains fully functional and is still the default.

What is deliberately **not** true, and must not be reported as if it were:

* No provider is activated. No call is placed. No credential, account or number
  exists.
* The real pipeline would still process audio before consent. This milestone makes
  that impossible to overlook and gives the fix a shape; it does not implement it.
* Windows DACL application has **not** been demonstrated on Windows.
* Vobiz compliance is unresolved and cannot be resolved from inside this codebase.

Final state, verified by running the application: `call_provider=mock`,
`dograh_enabled=false`, `recording_enabled=false`, verdict `not_ready`,
`may_dial=false`, no provider activated.
