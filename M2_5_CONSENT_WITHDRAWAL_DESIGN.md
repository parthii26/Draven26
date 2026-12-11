# M2.5 — Consent Withdrawal: Design Note

**Status: DESIGN ONLY. Not a working live capability.**
**Date:** 2026-12-10 · **Baseline commit:** `08ab54d` · **Provider:** `MockDograhAdapter` only

---

## 1. Why this note exists

M2.5 approved a product policy (stop AI processing, terminate the call, persist
withdrawal, block future calls) but explicitly forbade presenting it as a solved
live capability. This note records precisely:

- what **is** implemented and provable today,
- what **cannot** be proven against Dograh, and why,
- what a real workflow must emit for the policy to fire, and
- how that would be validated.

The short version: **Draven's side of withdrawal is implemented and tested.
Dograh's side does not exist in the documented API surface.** The gap is not a bug
in Draven — it is a missing signal in the provider.

---

## 2. What is implemented and verifiable (Draven side)

`app/services/withdrawal.py` implements the approved sequence:

| # | Policy step | Implemented | How it is proven |
|---|---|---|---|
| 1 | Stop AI processing immediately | ✅ | `extraction.purge_answers()`; transcript state set `SKIPPED` |
| 2 | Cancel pending model responses | ✅ (as far as Draven owns any) | `call_jobs.cancel_jobs_for_call()` cancels queued/claimed/running jobs |
| 3 | Stop further audio transmission to AI services | ⚠️ **engine-side** | Draven sends `adapter.cancel(...)`; the outcome is recorded honestly |
| 4 | Invoke call termination (≡ `End Call`) | ⚠️ **engine-side** | Recorded as `accepted` / `refused` / `not_attempted` / `not_supported` |
| 5 | Persist AI-processing permission as `withdrawn` | ✅ | `Candidate.ai_processing_permission`; asserted in tests |
| 6 | Mark the call `AI Processing Withdrawn` | ✅ | Lifecycle transition, terminal and absorbing |
| 7 | Persistent audit event | ✅ | `call.ai_permission_withdrawn` + `candidate.ai_permission_withdrawn` |
| 8 | Block future AI calls until permission is granted again | ✅ | `consent.evaluate_call_eligibility()` refuses; asserted end to end |

Steps 1, 2, 5, 6, 7, 8 are entirely inside Draven and are **guaranteed**. They are
covered by:

- `tests/test_m2_5_integration.py::test_withdrawal_stops_the_call_erases_content_and_blocks_the_next_dial`
- `tests/test_m2_5_integration.py::test_withdrawal_does_not_set_do_not_contact`
- `tests/test_m2_5_integration.py::test_a_withdrawal_termination_request_is_recorded_honestly`
- `tests/test_m2_5_integration.py::test_a_second_call_is_blocked_after_withdrawal`
- `tests/test_m2_acceptance.py::test_15_withdrawal_mid_call_stops_everything`

### Separations that must never be collapsed

| Permission | Effect of an AI-processing withdrawal |
|---|---|
| `contact_permission` | **Unchanged** |
| `recording_permission` | **Unchanged** |
| `do_not_contact` | **Unchanged** (never auto-set) |

The candidate said "not with an AI", not "never contact me". A test asserts each
of these explicitly.

---

## 3. What is **not** implemented, and must not be claimed

### 3.1 The blocking gap: Dograh reports no withdrawal

Dograh's documented webhook payload variables are:

```
workflow_run_id · workflow_run_name · workflow_id · workflow_name · campaign_id
call_time · initial_context · gathered_context{call_status, call_disposition,
mapped_call_disposition} · cost_info{call_duration_seconds} · annotations
recording_url · transcript_url
```

There is **no withdrawal field, no consent field, and no disclosure field**.
`gathered_context` carries values the agent extracted from the conversation; it
does not carry call-control state.

Consequences, stated plainly:

1. On real Dograh traffic, `normalise_run()` sees no withdrawal signal, so
   `ai_permission_withdrawn` is `False` **for every call**.
2. Therefore `withdraw_ai_processing()` is **never reached on live traffic**.
3. Therefore **a candidate who says "stop" on a real Dograh call would be
   ignored** — their transcript and answers would be stored.

This is a **hard blocker for live activation**. It is a legal and ethical defect,
not a technical inconvenience.

### 3.2 Steps 3 and 4 cannot be verified from here

Draven can *request* termination. It cannot observe whether the engine stopped
talking, stopped streaming audio to a model provider, or cancelled an in-flight
LLM response. Those are engine internals.

Accordingly the termination outcome is recorded as one of:

- `accepted` — the engine confirmed;
- `refused` — the engine declined or raised;
- `not_attempted` — no adapter, or no run id;
- `not_supported` — the engine has no termination action.

`accepted` means **"the engine said it stopped the call"**, not "audio provably
ceased". The distinction is preserved in the audit payload so nobody can mistake
one for the other later.

### 3.3 `End Call` is a workflow design element, not an API call

Dograh exposes `End Call` as a **node** in the workflow graph and a **tool** the
agent may invoke. It is configured in the builder; it is not an endpoint Draven
can address with a run id. So "invoke `End Call`" is really "the workflow must be
built so the agent ends the call when the candidate objects" — a design
requirement on the agent, not an integration call Draven makes.

---

## 4. What a real workflow must emit for the policy to fire

Three candidate mechanisms, in order of preference. **None is currently documented
as available**; each must be confirmed against a running Dograh instance before it
can be relied on.

### Option A — a `gathered_context` value (simplest, most likely to work)

Dograh already returns `gathered_context` from the post-call webhook. If the agent
is instructed to record a field when the candidate objects — for example a
workflow variable `ai_consent_status` set to `withdrawn` — then
`gathered_context.ai_consent_status` would appear in the webhook and in the run
detail.

The boundary already recognises several spellings (`ai_permission_withdrawn`,
`ai_permission_revoked`, `consent_withdrawn`, `ai_processing_withdrawn`, and
`ai_processing_permission: "withdrawn"`). If a workflow emits
`gathered_context.ai_permission_withdrawn = true`, **the existing code path works
with no change**.

*Limitation:* `gathered_context` is populated **after** the call. It is a
post-call signal, not a live one. It can prove the policy was applied after the
fact; it cannot stop the conversation mid-sentence. For the "stop immediately"
requirement this is insufficient on its own.

### Option B — an `End Call` node with a disposition (mid-call, self-service)

The workflow's agent node is prompted to detect an objection, play the withdrawal
acknowledgement, and route to an `End Call` node. The call then genuinely ends
promptly, because the engine ends it.

Dograh's disposition mechanism (`call_disposition` /
`mapped_call_disposition`) can be configured per workflow to carry a business
outcome. If a workflow maps its withdrawal disposition to a known code, the
post-call payload carries it, and the boundary can map that disposition onto
`AI_PROCESSING_WITHDRAWN`.

*What this buys:* the conversation actually stops, which is the most important
part, and it does so without any new API surface.
*What it does not buy:* a signed, tamper-evident record that the objection
happened — it is the agent's own report of its own behaviour.

### Option C — a webhook node with a custom template (most explicit)

A workflow `webhook` node can be given an arbitrary `payload_template`, rendered
from the run's context. If the workflow records the objection in a variable, the
template can send:

```json
{
  "run_id": "{{workflow_run_id}}",
  "event_type": "consent_withdrawn",
  "ai_permission_withdrawn": true
}
```

`events.extract_event_type()` already recognises event types, and
`events._RUN_ID_KEYS` already reads `workflow_run_id`. A `consent_withdrawn`
notification would queue a reconciliation, and the canonical fetch would confirm
the state.

*Critical caveat:* Draven's design says a webhook is **a hint, never a result**.
So this notification may only *trigger* a lookup. The canonical run must
independently report the withdrawal, otherwise a forged notification would be able
to terminate a call and burn a candidate's consent state. Option C therefore does
not remove the need for Option A or B — it only makes the trigger prompt.

### Recommendation

**Use Option B for the call to stop, and Option A to make it provable.** The agent
ends the call because it is instructed to; the workflow records why; the run
payload carries the record; the boundary reads it. Option C is an optimisation for
latency, not a substitute for either.

---

## 5. How this would be validated (when a real instance exists)

Not performed in M2.5 by design. The validation plan:

1. Build a test workflow with a greeting that includes the disclosure, an agent
   node instructed to detect an objection, an `End Call` node, and a workflow
   variable `ai_permission_withdrawn`.
2. Run a **Dograh web-call** (browser, no telephony, no carrier cost) and say
   "no, I don't want to talk to an AI".
3. Inspect the run detail: does `gathered_context` carry the variable? Does
   `call_status` end as `completed`?
4. Confirm the post-call webhook contains the variable in `gathered_context`.
5. Only then enable a live withdrawal path, and re-run
   `test_15_withdrawal_mid_call_stops_everything` against a recorded payload
   shape.

Until steps 3–4 have been observed on a real instance, **live withdrawal
detection is UNVERIFIED** and must be described as such.

---

## 6. Residual risks

| Risk | Mitigation in place |
|---|---|
| A real call withdraws and is ignored | **None. This is the blocker.** Live activation must not proceed without §5. |
| Forged webhook terminates a call | Reconciliation re-fetches canonically; a notification alone cannot set withdrawal |
| Withdrawal erases data needed for an audit | The audit event survives; the transcript and answers are erased by design |
| Withdrawal silently blocks a candidate forever | `block_future_ai_calls` is reversible: recording permission again restores eligibility. Asserted. |
| Do Not Contact set by mistake | Never set from a call outcome; asserted in three tests |

---

## 7. Statement of limitation

> Draven implements the withdrawal policy completely and proves it against the
> simulated provider. Dograh's documented API exposes no withdrawal or consent
> signal, so on real Dograh calls the policy has no trigger and cannot be
> exercised. Live activation remains blocked on obtaining that signal and
> validating it as described in §5.

*End of design note.*
