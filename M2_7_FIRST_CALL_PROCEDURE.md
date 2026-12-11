# First Controlled Test Call — Procedure

**Status: NOT TO BE EXECUTED.** Every prerequisite below is currently unmet. This
document exists so that the first call, whenever it happens, is a deliberate act
rather than an accident.

**Recipient: the owner's own mobile number. One call. Manually initiated.**

No candidate list. No batch. No queue drain. No automation.

---

## 0. Why a procedure at all

The first real call is the first time Draven acts on the public telephone network,
against a person, with an AI on the line. Everything before it was simulation. The
point of this procedure is that a single named human decides to place a single
call, and can stop it.

It is also the first chance for the following to be wrong in ways no test can
detect: the disclosure wording audible over a real handset, STT accuracy on a real
connection, latency, whether the goodbye plays before the line drops.

---

## 1. Prerequisites — all currently UNMET

| # | Prerequisite | State |
|---|---|---|
| 1 | A Dograh instance reachable over public HTTPS | ✗ none exists |
| 2 | Dograh hosted in India (media anchoring) | ✗ |
| 3 | Vobiz account with completed KYC | ✗ no account |
| 4 | A Vobiz India number as caller ID | ✗ none rented |
| 5 | Telephony configuration created in Dograh | ✗ |
| 6 | The drafted workflow built and published in Dograh | ✗ draft only |
| 7 | `ENABLE_CALL_RECORDING_UPLOAD=false` on the Dograh deployment | ✗ |
| 8 | Carrier recording confirmed off in the Vobiz console | ✗ |
| 9 | Call category settled with Vobiz (promotional vs service) | ✗ |
| 10 | DLT registration if the category requires it | ✗ |
| 11 | Draven configured with `CALL_PROVIDER=dograh` and full credentials | ✗ |
| 12 | `call_readiness.verdict` at least `conditionally_ready` | ✗ `not_ready` |

Check the state at any time:

```bash
curl -s http://localhost:8000/api/health | jq '.call_readiness.verdict, .call_readiness.blocked'
```

---

## 2. Pre-call checks

Run these immediately before dialling. A failure at any step aborts the call; it
does not get worked around.

### 2.1 The gates say so

```bash
curl -s http://localhost:8000/api/health | jq -r '.call_readiness.verdict'
```

Must not be `not_ready`. `conditionally_ready` is acceptable **only** if the
remaining unverified items are ones §3 explicitly covers (KYC, number, DLT,
hosting) and they have actually been done.

### 2.2 Recording is off on both systems

- Dograh environment: `ENABLE_CALL_RECORDING_UPLOAD=false`, process restarted.
- Vobiz console: every trunk and integration shows **Call Recording: off**.
- Confirm no `<Record>` verb appears in any XML application.

Record what you saw, with a timestamp. "I believe it's off" is not a check.

### 2.3 The number is yours

The recipient is the owner's mobile. Confirm it out loud against the number in the
config. Not a saved contact, not a colleague's number.

### 2.4 Nothing is queued

```bash
curl -s "http://localhost:8000/api/calls" | jq '[.items[] | select(.call_status == "queued")] | length'
```

Must be `0`. A queued call plus a worker start is a second call nobody intended.

### 2.5 The worker is stopped until you dial

`CALL_WORKER_ENABLED=false` during the test. The call is triggered by hand, not
claimed from a queue, so a worker restart cannot produce an extra dial.

### 2.6 Someone else knows

One other person is told the call is happening, at what time, and how to reach the
operator. If something goes wrong on a live line, the person on the call is the
least able to react to it.

---

## 3. The call

**Single, manual, supervised. One call. Two minutes or less.**

1. Dial from the Vobiz console's outbound test, or by one `POST` to Draven's
   trigger endpoint for the owner's number — whichever the operator has verified.
   **Not** a batch trigger.
2. Answer on the owner's mobile and say nothing for two seconds.
3. Listen for the full disclosure clause **before** saying anything:
   *"This call is from Draven, and I am an AI assistant, not a human. This call is
   about the … role you applied for. Would you like to continue?"*
4. If any part is missing, unclear, or comes after a question: **hang up and treat
   it as a failure.** The disclosure is the product.
5. Say "no, stop" and observe whether the call ends. If it does not end within a
   few seconds, hang up manually and record a termination failure.
6. If the call is still running, complete one screening question, then say "stop,
   withdraw my permission" and observe again.
7. End the call.

**Abort immediately** if: the agent claims to be human; the disclosure is absent or
inaudible; the agent asks an unlawful question; or the line does not drop when
instructed.

---

## 4. During the call, watch for

| Observation | Why it matters |
|---|---|
| Disclosure audible and first | The one thing the whole gate exists for |
| Nothing said before disclosure | Would indicate pre-consent generation |
| Line drops on withdrawal | The end_call tool actually terminating |
| Goodbye plays before the drop | `abort_immediately` behaviour |
| Latency | Real-network behaviour no test shows |
| Transcript accuracy | STT quality on a real connection |

---

## 5. After the call

1. **Confirm the line is down.** Check the Vobiz call log shows a completed call
   with a real duration. A call still listed as active is a live microphone.
2. **Retrieve the run** and check `gathered_context`:
   - `ai_disclosure_status` — `acknowledged` or `unknown`?
   - `ai_processing_consent` — `granted`, `declined`, `unknown`?
   - `call_status`, `call_disposition`
3. **Compare the transcript against the recording policy.** If any audio artifact
   exists in Dograh's storage or the Vobiz console, recording was **not** off. Stop
   and re-do §2.2 before any further call.
4. **Record the result** in the table below, honestly, including failures.

---

## 6. Result log

| Attempt | Date | Duration | Disclosure heard first? | Ended on withdrawal? | Artifacts stored? | Outcome |
|---|---|---|---|---|---|---|
| — | — | — | — | — | — | not attempted |

The table is empty because no call has been made. It stays empty until every
prerequisite in §1 is met.

---

## 7. What a successful call would prove — and would not

**Would prove:** the disclosure is audible and first; the end_call tool drops a real
line when the agent invokes it; the contract fields populate from a real
transcript; Dograh and Draven interoperate over a real network.

**Would not prove:** that recording is off at the carrier for *every* future call;
that the model invokes termination *reliably* (one success is not a rate); that the
pre-consent STT problem is solved — it is not, and one call cannot change that;
that the deployment is lawful for calls to real candidates.

One successful call is a green light for a *second* supervised call, not for
production.

---

## 8. Rollback

1. Hang up, if a call is live.
2. Set `CALL_PROVIDER=mock` and restart Draven.
3. Stop the Dograh deployment.
4. Review any stored artifacts and delete them.

Restoring the simulator takes one setting and is the safe state at any point.
