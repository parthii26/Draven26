# Draven — Sample Demonstration Report

**What this is:** a demonstration of the HR recruitment workflow using entirely
fictional data, prepared so that a controlled real telephone call can be placed the
moment the external prerequisites in §5 are satisfied.

**What this is not:** evidence that a telephone call occurred. **No real call was
placed, and none can be placed with the current configuration.**

---

## 1. What is implemented

| Piece | Status |
|---|---|
| Isolated demonstration database | Built — separate file, enforced by a guard |
| Fictional vacancy | Seeded — `Quality Inspector (DEMO)` |
| Fictional candidate | Seeded — `Demo Candidate 001`, no real number |
| Ten vacancy-specific screening questions | Seeded — carried into the call automatically |
| HR interface for all of it | Reused — no redesign, existing screens |
| Truthful real-vs-simulated labelling | Fixed — see §2 |
| Real provider path | Integrated in M3.1, **not activated** |

Only two code changes were needed beyond the new seed module, and both are about
honesty rather than features (see §2).

---

## 2. Two labels that would have lied

The console hardcoded "SIMULATION MODE — no real calls are placed in this build" and
"Start simulated call". Those strings are correct today and become **false** the moment
`CALL_PROVIDER` is switched to Vobiz — a console that stamps "simulated" on a real call
is the single worst mislabelling this product can produce, and it is exactly the failure
the milestone rules forbid.

All of them now derive from the backend instead of a constant:

- the sidebar banner reads `health.simulated_calls_only`;
- the call console reads the same flag (title, button, hint, in-progress heading);
- the call detail page reads **the call's own `call_provider`** — a per-call fact, so a
  real call is never stamped with a simulation banner even if the build default changed.

The fallback, when health cannot be read, is deliberately to show the simulated label:
understating a real call is bad, but claiming realness that does not exist is worse.

---

## 3. Data protection

**Nothing real was requested, imported, or inspected.** No company JD, candidate
record, telephone number, or employee data was read while building this.

- **Fictional employer:** "Demo Manufacturing Ltd." — invented; describes no real
  organisation and makes no claim about one.
- **Fictional candidate:** `Demo Candidate 001`, `demo.candidate.001@example.invalid`
  (`.invalid` is RFC 2606 reserved and can never resolve).
- **No telephone number is seeded.** The candidate column is `NOT NULL`, so a value must
  exist; it is `NO-NUMBER-ENTER-YOUR-OWN`. That is not a phone number — it holds 4
  digits, below the 7-digit floor `normalise_phone` accepts, so any code path that tried
  to dial it would fail validation rather than reach a carrier. A plausible-looking
  sample number is precisely the kind of thing that gets dialled by accident and reaches
  a real person.
- **Isolation is enforced, not documented.** `cli.py demo-seed` refuses to run unless
  `DATABASE_URL` names a *demo* database:

  ```
  ERROR  Refusing to seed demo data into sqlite:///./data/draven.db.
  ```

  Verified: the production database still holds 84 candidates and **zero** demo rows.
  Demo records live in `data/draven-demo.db`, which is gitignored.

  A separate file was chosen over a `is_demo` column because a column requires every
  future query to remember to filter on it. The failure mode of forgetting is production
  mixing into a demo, which this milestone explicitly forbids.

---

## 4. What was demonstrated — with simulated data

Run against the isolated demo database, through the real API surface:

**Setup, as HR would see it**

```
Vacancy    : Quality Inspector (DEMO) · 3 yrs · Pune (DEMO)
Candidate  : Demo Candidate 001 · Pune (DEMO) · 3.0 yrs total / 2.5 relevant
Questions  : 10
Phone      : none yet — enter your own authorised number in the candidate screen
```

The ten questions are the exact set requested, in order: currently working · total
experience · inspection experience · engineering drawings · measuring instruments ·
non-conformance reports · current CTC · expected CTC · notice period · current location.

**The gates, tested in sequence**

| Attempt | Result |
|---|---|
| Call with no permissions recorded | **403** — "Contact permission has not been recorded" |
| HR enters an authorised test number (`PATCH`) | 200, stored |
| Call with contact permission only | **403** — "AI processing permission has not been recorded" |
| Call with AI permission recorded by HR | **422** — "The AI disclosure step must be acknowledged" |
| Call with disclosure acknowledged | **202** — queued, dispatched |

Each refusal was recorded on the audit trail before raising, so a blocked call is
explainable afterwards.

**The completed simulated call**

```
status: completed · outcome: screening_completed
provider: mock · recording: disabled · disclosure: disclosed
```

Ten answers were extracted and mapped to the Quality Inspector fields, for example:

```
 2. How many years of total experience ... -> I have around 6 years of total professio...
 7. What is your current CTC?             -> My current CTC is approximately 24 lakh...
 9. What is your notice period?           -> I have a 60-day notice period with my cu...
10. Where are you currently located?      -> I am currently based in Bengaluru.
```

The transcript opens with the mandated verbatim disclosure and is stamped
`SIMULATED SCREENING CALL — NO REAL TELEPHONE CALL OCCURRED`.

**The consent boundary held.** The six consent events from this call are all:

```
source: simulated · capture: test_double
```

A simulated grant is structurally incapable of authorising a real call — which is the
property M3.1 was built around, and it survived this milestone untouched.

---

## 5. What is connected to real providers

The Vobiz pre-consent DTMF gateway, Dograh handoff, and the frozen
Deepgram/Groq/Sarvam stack are implemented and verified in-process (M3.1), and remain
**unwired by configuration**. The real path exists and is refused at the gate:

| Layer | State |
|---|---|
| Vobiz telephony client + DTMF consent gateway | Implemented, verified in-process |
| Dograh v1.53.0 handoff | Implemented; no instance reachable |
| Deepgram `nova-3-general` / `en-IN` | Frozen constant; no key |
| Groq `openai/gpt-oss-120b` / 0.1 | Frozen constant; no key |
| Sarvam `bulbul:v4-flash` / `simran_en_conversation` | Frozen constant; no key |

`GET /api/providers/status` reports `ready_to_dial: false`. `CALL_PROVIDER` is `mock`;
the activation gate returns `may_dial: false`, verdict `NOT_READY`. Recording is
disabled. Nothing was substituted and no mock fallback exists on the real path — a failed
real call is reported failed.

---

## 6. Did an actual telephone call occur?

**No.**

No telephone call was placed, in either the simulated or the real path. No provider
account was created, no number was purchased, no charge was incurred, and no credential
was invented. The simulated call above is a transcript generated by the local mock engine
and is labelled as such in its own content.

I did not claim a real conversation, and I will not until one happens.

### A note on browser verification

Playwright's Chromium cannot run in this environment: the browser CDN and the Debian
package mirrors are both unreachable, and the downloaded binary needs `libnspr4`/`libnss3`
which are absent. Rather than assert a UI test that did not run, verification was done
against the live production build via its HTTP surface and the rendered Next.js bundle
(confirmed present: the new label strings are in the emitted chunks). The dev-mode jsdom
run successfully drove the call console through all four stages including the verbatim
disclosure. The `jobs/[id]` and `candidates/[id]` pages are client-rendered and could not
be exercised under jsdom because a lazy chunk fails to load; their data was verified
through the API directly (`/api/jobs/1` returns the vacancy with all 10 questions).

This is a real limitation, stated rather than hidden.

---

## 7. Remaining external blockers

From `cli.py demo-seed`, printed at seed time:

1. **Vobiz/telephony configuration incomplete** — `CALL_PROVIDER` is not `vobiz`; auth
   id, token, and a Vobiz-owned from-number are all absent.
2. **Dograh orchestration not configured** — no base URL, API key, or workflow id.
3. **No public HTTPS callback endpoint** — the consent webhooks are fetched by Vobiz and
   must be reachable from the internet (`PUBLIC_BASE_URL`).
4. **Vobiz eligibility unconfirmed in writing** — that the account may place outbound
   recruitment calls in India, and that DTMF + transfer is enabled. Nothing here is
   recorded as approved on assumption.
5. **Participant agreement and an authorised number** — to be entered by the
   demonstrator, never seeded.
6. **Explicit human authorisation for the specific call.**

Per M3.0 §8, none of these is marked resolved. Absent written confirmation, they stay
open.

---

## 8. The exact next action

```bash
# 1. Point at the isolated demo workspace (never the production DB)
export DATABASE_URL=sqlite:///./data/draven-demo.db
python cli.py demo-seed                    # idempotent

# 2. Enter your own authorised number — do not add it to any file
PATCH /api/candidates/1  {"phone_number": "+91XXXXXXXXXX"}

# 3. Record the participant's contact permission
PUT   /api/candidates/1/consent
      {"contact_permission": "granted", ...}

# 4. Supply the real prerequisites, then:
export CALL_PROVIDER=vobiz
export PUBLIC_BASE_URL=https://<public-https-host>
#    ... VOBIZ_AUTH_ID, VOBIZ_AUTH_TOKEN, VOBIZ_FROM_NUMBER,
#        CONSENT_WEBHOOK_SECRET, DOGRAH_*, DEEPGRAM_API_KEY,
#        GROQ_API_KEY, SARVAM_API_KEY

# 5. Confirm the stack is ready
GET /api/providers/status        # must report ready_to_dial: true

# 6. Place ONE authorised call, recording disabled.
```

Until step 4 is complete, the system refuses to dial — correctly.

---

## 9. Verification summary

- `pytest`: **1449 passed, 17 skipped** (Windows-only ACL tests).
- `ruff check` clean; `ruff format` clean on touched files.
- `tsc --noEmit` clean; `next build` succeeds, all 15 routes.
- Demo isolation verified: production DB 84 candidates, 0 demo rows.
- Seed idempotent: re-running creates 0 duplicate questions.
- Four pre-existing tests still pass; **no test was skipped, weakened, or deleted.**
