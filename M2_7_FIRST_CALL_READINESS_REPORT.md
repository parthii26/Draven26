# Fast-Track — First Real Telephone Call: Readiness Report

**Date:** 2026-12-11
**Baseline:** M2.6 (`7a0a9e2`, `f125ce1`)

## Verdict: NOT READY

No controlled test call may be attempted. Four gates are blocked by provider
limitations or unbuilt components, and five more are unverified because no account,
number, KYC, hosting or demonstrated workflow exists.

Reported honestly rather than worked around. No call was made, no account created,
no credential issued, no number purchased, nothing deployed, nothing pushed.

| | |
|---|---|
| Dograh version checked | **v1.53.0** (still latest stable; no newer release) |
| Backend tests | **677 passed**, 0 failed, 0 skipped (was 581) |
| TypeScript | exit 0 |
| Frontend build | exit 0 |
| Python / Node | 3.11.2 / v22.22.3 |
| Deliverable | `backend/app/adapters/activation_gate.py`, `disclosure_contract.py`, `workflows/draven_recruitment_screening.v1.json` |

---

## 1. Dograh version checked

**v1.53.0**, tag `dograh-v1.53.0`, published 2026-11-30. Confirmed from
`api/pyproject.toml` in the source tree. The GitHub releases API shows no later
stable release and no prereleases. All findings below are from that version's
source plus its own `docs/` directory.

---

## 2. End Call test results

**The M2.6 blocker was wrong in an important way, and I am correcting it.**

M2.6 concluded "withdrawal cannot stop a live call". That was true of the *API* and
false of the *system*.

Verified termination path in v1.53.0:

1. The model invokes the `end_call` tool
   (`pipecat_engine_custom_tools.py:300`).
2. The handler sets the disposition, plays the configured goodbye, then calls
   `end_call_with_reason(EndTaskReason.END_CALL, abort_immediately=...)`.
3. `_end_call` (`pipecat_engine.py:1642`) closes the opening, cancels playback,
   mutes the pipeline, cancels tools, records `call_status`, and **queues a
   `CancelFrame` (abort) or `EndFrame` (graceful) onto the pipeline**.
4. That frame reaches the transport and **the line drops**.

It also terminates on failure: the tool's own `except` calls
`end_call_with_reason(UNEXPECTED_ERROR, abort_immediately=True)`. A
`TerminationFunnelProcessor` guarantees in-pipeline cancellations route through the
same teardown.

**So the transport-level capability exists.** What remains unproven is whether the
model *reliably* invokes it when a caller revokes permission. That is prompt
compliance, not a missing API — an honest downgrade of a blocker from "impossible"
to "unverified", reflected in the gate as `UNVERIFIED` rather than `BLOCKED`.

There is still no way for **Draven** to hang up a call. `cancel()` continues to
refuse, correctly: there is no endpoint, and the builder cancel route is not
telephony.

**Test result: the termination path exists and terminates. Reliability is unproven
and untestable without a call.**

---

## 3. Disclosure workflow results

**Status: drafted, not deployable, contract unverified.**

A complete draft exists at `workflows/draven_recruitment_screening.v1.json`: eight
nodes covering fixed AI disclosure, explicit consent, screening questions,
interruption handling, immediate End Call on withdrawal, structured extraction, and
a final disclosure/close. It is a specification, not a working deployment.

What is verified:

- **A fixed greeting is genuinely fixed.** `queue_node_opening` is called with
  `generate_if_no_greeting=True`, so a configured greeting is spoken verbatim via
  TTS and the LLM is only consulted when none is configured. That is the only
  mechanism that guarantees identical disclosure wording on every call.
- **Nothing is marked complete merely because a greeting was generated.** The
  contract module requires an explicit `ai_disclosure_status` value *and* a
  separate `ai_processing_consent` value. A missing greeting produces no field, so
  nothing is marked complete. Tested.
- **The fields are a claim, not proof.** `extraction_variables` values are produced
  by an LLM reading the transcript. A workflow that always emitted
  `acknowledged` would pass every check here and still be lying. That is why the
  gate demands a demonstrated contract — a recorded call whose transcript shows
  the clause spoken and answered — and not merely a well-formed one.

What is unverified: whether webhook nodes fire on every termination path (a call
ended mid-graph by the tool may never reach the webhook node), and whether
`customMessage`/`messageType` on the tool config match the current schema. Both are
flagged in the workflow file.

---

## 4. Pre-consent audio processing findings

**This is the most serious finding, and it is new.**

The question asked was whether consent can be collected by IVR/DTMF before STT and
LLM processing. **It cannot.**

- **No IVR or DTMF collection exists.** The node types are `startCall`, `endCall`,
  `agentNode`, `globalNode`, `trigger`, `webhook`, `qa`. "IVR" appears in the source
  only as something to *detect* (to hang up on an automated menu), never to collect
  from. DTMF appears in exactly one provider serializer (`Dial`), not in any node
  or tool.
- **STT runs before consent.** Verified processor order in
  `pipeline_builder.build_pipeline`:

  ```
  transport.input() → termination_funnel → stt → answer_supervisor
                    → user_context_aggregator → answer_supervisor.llm_gate() → …
  ```

  The consent gate (`llm_gate`) sits *after* STT. Its own docstring says
  **"Only inference is gated"**. The candidate's speech is transcribed from the
  moment the call connects.
- **Audio is buffered for the whole call regardless of the recording flag.**
  `CallAudioBufferProcessor` is added to the pipeline unconditionally
  (`pipeline_builder.py:94`) and `register_audio_data_handler` is registered
  unconditionally (`run_pipeline.py:1339`). `ENABLE_CALL_RECORDING_UPLOAD=false`
  skips only the *upload* — the buffers still fill with mixed, user and bot audio
  during the call.

**Consequence:** anything the candidate says before answering the consent question
has already been transcribed, and their audio has already been held in memory. No
configuration changes this. It requires either an explicit, counsel-approved
acceptance of the residual risk, or a consent step outside Dograh (carrier IVR or a
screening leg) — neither of which is implemented.

I have modelled this as a hard `BLOCKED` gate with an `accepted` escape hatch, so a
future decision to proceed is a recorded decision rather than a silent default.

---

## 5. Recording suppression findings

**Recording cannot currently be shown to be off on either system.**

### Dograh side

- **One control only:** the server-wide `ENABLE_CALL_RECORDING_UPLOAD`
  environment variable, **default `true`** (`api/constants.py:147`).
- **No workflow-level, node-level or tool-level switch exists.** Verified by
  searching the workflow schema and the tool schemas: the only "recording" fields
  in `api/schemas/tool.py` are a reference to an *organization-owned audio file*
  used as a message, which is unrelated.
- **The flag skips upload, not capture** (§4).
- **No retention setting exists** for recordings or transcripts.

### Vobiz side

- Recording is enabled **per trunk** (Outbound/Inbound SIP trunks → Call Recording,
  a master switch with a 30-day retention) and per XML `<Record>` verb, and it is
  **on by default** in several integrations.
- **Dograh sends Vobiz no recording parameter at all.** Its outbound request body
  is `{from, to, answer_url, answer_method}` plus optional hangup/ring callbacks.
  So carrier recording is entirely a function of account and trunk configuration
  that has never been inspected.
- Vobiz's own documentation warns that recording must be announced where required,
  explicitly citing TRAI rules in India.

### What remains unverified

Whether any documented API can prove suppression *for a specific call*. A null
`recording_url` is consistent with suppression and is not proof of it. The last
step — one test call, then a check that **no artifact exists anywhere** — is the
only real verification, and it requires a call, which is forbidden until the gates
pass. The circularity is real and is why the verdict cannot be READY.

---

## 6. Vobiz India eligibility

| Question | Finding |
|---|---|
| **Eligible at all?** | Only India-registered businesses may rent Indian numbers or use domestic routes. Individuals may verify with Aadhaar + PAN. |
| **Promotional or service?** | **Unsettled, and the answer decides everything else.** Generally, a recruitment screening call to someone who applied is *neither* TCCCPR category — it falls outside commercial-communication scope, because consent exists via the application and nothing is sold. But a call to a sourced/purchased list is **cold calling, which Vobiz states is prohibited in India**, and any cross-sell in the script makes the whole call promotional. **This must be confirmed with Vobiz for the specific use case before dialling.** |
| **Caller ID series** | Must be a Vobiz-rented Indian number. `140` = promotional, DLT-registered, 9 AM–9 PM. `1600` = service/transactional for BFSI/government entities only. `1601` = service/transactional for other sectors, being phased in from Aug 2026. Local STD and `92`-series are for general use. **Do not assume a series is permitted**; a number used for the wrong call type is blocked. |
| **KYC** | Mandatory before renting numbers or calling. |
| **DLT** | Required for promotional traffic and for 140-series. Genuine service calls sit outside that apparatus but may still need an A2P declaration and CLI declaration. Unregistered 140 traffic is silently dropped. |
| **Consent** | Must be documented, purpose-specific, with provenance (when, where, how). Revocation must be honoured. Purchased lists without a consent trail must be assumed non-callable. |
| **Calling hours** | 9 AM – 9 PM, recipient's local time. Not enforceable by software — the carrier routes regardless — so it must be enforced at the campaign level. |
| **Cost** | **₹0.42–0.45/minute** for India inbound and outbound, INR billing with GST invoice; numbers **₹600/month** standard, ~₹900–1,000/month for 92/140/1600 series. Per-second billing, no setup fee, no minimum. **Confirm with a written quote** — the public pages have been inconsistent and Vobiz's own SIP pricing page lists India as "on request". |
| **Media anchoring** | **Enforced.** Both legs must stay in India. Bridging to an international leg fails with hangup cause *"Violates Media Anchoring"*. **Dograh and Draven must be hosted in India.** |

---

## 7. Exact required business documents

**For a registered company:**
- Company PAN
- GST registration certificate
- CIN if incorporated
- Authorised signatory's Aadhaar, verified through DigiLocker

**For an individual / sole proprietor:**
- Aadhaar (DigiLocker e-KYC)
- PAN

**Additionally, for 140/160/1601/92-series numbers:**
- Carrier approval, and support contact with the stated use case

**Additionally, for promotional traffic:**
- DLT Principal Entity registration
- Registered sender header (6 characters) and content templates
- Telemarketer registration where a third party places calls

KYC is typically near-instant (minutes) when documents are clean and can take weeks
when they are not, so it should be started well before any target date.

---

## 8. India calling costs

| Item | Cost | Confidence |
|---|---|---|
| Outbound India, per minute | ₹0.42–0.45 | Medium — public pages disagree; get a quote |
| Inbound India, per minute | ₹0.42–0.45 | Medium |
| Standard local number, per month | ~₹600 | Medium |
| 92 / 140 / 1600 series, per month | ~₹900–1,000 | Low — "on request" |
| Setup fee / minimum | none | High |
| Billing increment | per second | High |
| GST | 18%, invoice in INR, ITC claimable | Medium |
| Dograh | self-hosted, no per-minute fee; hosting cost only | High |

**A single two-minute test call costs well under ₹10.** The real cost is the
monthly number rental and the compliance work.

---

## 9. Remaining blockers

### Blocked — cannot be fixed by paperwork

1. **Disclosure contract not demonstrated.** No workflow built or demonstrated, so
   every call resolves to UNKNOWN and no screening can complete.
2. **Pre-consent STT.** No IVR/DTMF collection exists; transcription begins when the
   line connects. Unfixable in v1.53.0 without an external consent step.
3. **Recording not proven off on either system.** No per-workflow switch, upload
   flag skips upload only, carrier setting never inspected.
4. **In-memory audio buffering.** Unconditional in v1.53.0; configurable off no
   more than the previous item.

### Unverified — requires a human act

5. **Termination reliability.** The tool terminates; whether the model invokes it
   promptly is unproven.
6. **India eligibility.** No KYC, no number, no DLT, call category unsettled.
7. **Media anchoring.** Host is not in India.
8. **Consent to contact.** Satisfied for the owner's own number by ownership; for a
   real candidate it would need recorded, purpose-specific consent.
9. **Human approval.** None given; this report explicitly does not give it.

---

## 10. First-call readiness verdict

# NOT READY

Not "conditionally ready with caveats". Four gates are blocked by capability gaps,
and the blocking ones are exactly the ones that protect the person on the other end
of the line: they are not told reliably that they are speaking to an AI, their
speech is processed before they agree, and the call may be recorded.

### What was actually built this milestone

Preparation only, and it is real:

- `disclosure_contract.py` — the field names, vocabulary and fail-closed verifier a
  workflow must satisfy. Fixed and separate consent vocabulary: being told you are
  talking to an AI is not permission to be assessed.
- `activation_gate.py` — nine gates, three verdicts, computed rather than
  configured. `may_dial` is hard-coded `False`; a READY verdict permits one
  *manually* initiated call after human approval and never automated dialling.
- Reconciliation now requires **both** disclosure and consent before a screening can
  complete. The simulated workflow emits the same contract, so the second gate is on
  the ordinary call path and covered by the whole suite.
- `/api/health` publishes the verdict and the blocked/unverified keys.
- The workflow draft, with its unsupported requirements declared in the file itself.

### What I will not claim

- That the blockers are resolved. Two of the M2.6 blockers narrowed and one was
  corrected (§2), but nothing was cleared.
- That a well-formed contract is a truthful one.
- That "recording disabled by configuration" means "nothing was captured".
- That any of this makes a live call lawful today.

### Path to CONDITIONALLY READY

Achievable, roughly in order: accept or engineer around pre-consent STT; turn
recording off on both systems and attest it; complete KYC and rent a number; settle
the call category with Vobiz and register DLT if required; host in India; build the
workflow and demonstrate the contract on one supervised call.

Even then, seven of nine gates passing means one supervised call — not production.

---

## Appendix — exact files

**Added:**
- `backend/app/adapters/disclosure_contract.py`
- `backend/app/adapters/activation_gate.py`
- `backend/tests/test_m2_7_activation_gates.py` (30 tests)
- `backend/tests/test_m2_7_disclosure_contract.py` (66 tests)
- `workflows/draven_recruitment_screening.v1.json`
- `M2_7_FIRST_CALL_PROCEDURE.md`
- `M2_7_FIRST_CALL_READINESS_REPORT.md`

**Modified:**
- `backend/app/adapters/base.py` — `consent_contract` on the snapshot
- `backend/app/adapters/dograh_boundary.py` — contract verified in `normalise_run`
- `backend/app/adapters/mock_dograh.py` — simulator emits the contract
- `backend/app/services/reconciliation.py` — consent gate beside the disclosure gate
- `backend/app/config.py` — recording-control settings
- `backend/app/schemas/common.py`, `backend/app/api/routes/health.py` — verdict exposed
- `backend/.env.example` — documents the new settings
