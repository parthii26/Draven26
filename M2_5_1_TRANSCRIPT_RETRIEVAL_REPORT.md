# M2.5.1 — Transcript Retrieval & Provider Fidelity Closure

**Verdict: PASS (conditional).** Transcript retrieval is wired end to end and proven over a real TLS socket. The condition is unchanged and is provider-side, not Draven-side: live Dograh compatibility is still unproven because no real API was ever contacted, and three Dograh-side gaps from M2.5 remain open.

₹0 spent. No Dograh account, no Vobiz account, no API key, no telephone call, no recording, no Docker, no deployment, no push.

---

## 1. Commits

| | |
|---|---|
| Starting commit | `74763f7` — *M2.5: provider fidelity, disclosure fail-closed gate, withdrawal policy* |
| Baseline | 355 tests passing |
| Final commit | see `git log -1`; all files in §2 committed together |
| Branch | `arena/f7ef523c-draven26` (local only, never pushed) |

**Test totals: 355 → 451 (+96).** No existing test was deleted, skipped or weakened.

---

## 2. Files modified

### Modified (10)

| File | Change |
|---|---|
| `backend/app/config.py` | `transcript_allowed_hosts` (allow-list), `transcript_fetch_enabled`, plus a sanitiser that drops wildcards/schemes/ports |
| `backend/app/adapters/transcript_fetch.py` | Resolved-destination guard, stdlib HTTPS transport with address pinning, CA-bundle support, strict port allow-list, keyword-only test escape hatches |
| `backend/app/adapters/dograh_boundary.py` | Opaque run-id validation replacing digits-only; URL-quoted path segments; `transcript_url` surfaced through `normalise_run` |
| `backend/app/adapters/base.py` | `EngineRunSnapshot.transcript_url` |
| `backend/app/adapters/mock_dograh.py` | URL mode: canonical result carries a real URL and withholds inline turns |
| `backend/app/services/reconciliation.py` | Retrieval seam before ingestion; `transcript_state=failed` on rejection; retrieval outcome in `ReconcileResult.details` |
| `backend/app/services/worker.py` | Single `_transcript_options()` resolver used by **both** reconcile paths; injectable overrides |
| `backend/app/api/routes/calls.py` | Manual reconcile passes the retrieval settings |
| `backend/tests/conftest.py` | Resets mock URL mode between tests |
| `backend/tests/test_m2_5_provider_mapping.py` | Run-id contract updated (§5) |
| `backend/.env.example` | Documents the new settings |

### Added (4)

| File | Lines | Purpose |
|---|---:|---|
| `backend/app/services/transcript_retrieval.py` | 178 | Policy layer: when to fetch, what to do with each failure class |
| `backend/tests/fixture_transcript_server.py` | 240 | Real local HTTPS server with generated cert |
| `backend/tests/test_m2_5_1_transcript_retrieval.py` | 470 | 12 end-to-end tests incl. the real-socket primary test |
| `backend/tests/test_m2_5_1_security.py` | 430 | 67 security tests |

`backend/app/services/jobs.py` remains **byte-identical** to `08ab54d`.

---

## 3. Host allow-list

`TRANSCRIPT_ALLOWED_HOSTS` is a comma-separated list, exact match, case-insensitive.

- **No wildcards.** An entry containing `*` is dropped at load time. `*.evil.test` → not an entry at all.
- **No suffix matching.** `allowed.example.com.attacker.test` would pass an `endswith` check and is explicitly refused.
- **Malformed entries are dropped, not repaired.** A scheme, path or port in an entry (`https://x`, `a/b`, `a:443`) is discarded.
- **Empty list means fetch nothing.** If everything is dropped the result is `[]`, and an empty allow-list refuses every URL.
- **Default is `files.example.invalid`** — RFC 2606 reserved, can never resolve. The mock path is exercisable without opening any real destination.

One implementation note worth recording: the field uses `Annotated[List[str], NoDecode]`. Without `NoDecode`, `pydantic-settings` JSON-decodes list fields *before* validators run, so `"a.test,b.test"` raises a parse error rather than being split. `cors_origins` has the same latent bug; it was left alone as out of scope.

---

## 4. Transcript retrieval integration

The chain, with the file responsible for each step:

1. **Webhook received** → `services/events.py`. The body is never read for content; it only enqueues a job.
2. **Authentication** → existing receiver check (`DOGRAH_WEBHOOK_SECRET`).
3. **Canonical workflow-run details fetched** → `adapter.fetch_run`.
4. **Workflow ownership and identifiers validated** → `reconcile_call` identity guard (from M2.5).
5. **Canonical transcript URL extracted** → `normalise_run` → `EngineRunSnapshot.transcript_url`. The URL is read from the *fetched result*, never the notification.
6. **URL validated against the allow-list** → `validate_transcript_url`.
7. **Retrieved securely** → `fetch_transcript` with the stdlib transport.
8. **Response structure validated** → `_parse_body`.
9. **Turns normalised** → `turns_from_payload` (speaker mapping, dense reindexing).
10. **Ingested idempotently** → `transcripts.ingest_transcript`, unchanged.
11. **Reconciliation status updated** → `ReconcileResult.details["retrieval"]`, `call.transcript_state`.

**Inline mock transcripts still work.** If a provider returns turns inline, no network call happens at all — the policy layer returns `skipped/inline_turns`. A test asserts the transport is never even constructed in that case.

**Two bugs found and fixed while wiring:**

- **Only one of the two reconcile paths was wired.** The post-dial path got the retrieval options; `_execute_reconcile`, which is the path a *webhook job* takes, silently did not. Both now go through one `_transcript_options()` resolver so they cannot drift again.
- **A rejected URL was reported as `skipped`, not `failed`.** The early "should we fetch?" short-circuit returned before validation ran, so a security rejection looked like "nothing to do". An operator reading `skipped` would have concluded the transcript was absent. The short-circuit is gone; the policy layer decides.

---

## 5. SSRF protections

**Already present in M2.5** (52 tests, unchanged): HTTPS-only; exact host allow-list; no credentials; no odd ports; no IP literals; loopback/private/link-local names refused by name; path traversal refused (literal and percent-encoded); control characters refused; bounded size (512 KB, checked against `Content-Length` and against the actual body); content-type allow-list (JSON/plain text); bounded retries (3) for transient statuses only; redirects re-validated per hop with a hop cap; error messages never contain the URL.

**Added in M2.5.1:**

- **Resolved-destination validation (DNS rebinding).** An allow-listed *name* can resolve to `127.0.0.1` or `169.254.169.254`. `assert_resolved_destination_is_public` resolves the name and refuses if **any** answer is private, loopback, link-local, multicast, reserved or unspecified. IPv4-mapped IPv6 (`::ffff:127.0.0.1`) is unwrapped before the check. A private resolution raises `TranscriptUrlRejected`, not a retryable error — it is a security failure, not a blip.
- **Address pinning.** `PinnedHTTPSConnection` connects to the *vetted address*, not to a re-resolved name, while still presenting the original hostname as SNI and `Host`. This closes the rebinding window between "we checked the DNS answer" and "the socket connected somewhere else".
- **Real transport.** `make_http_fetch()` uses only the standard library, so **no new dependency** — important because `httpx` is a *dev-only* requirement and pulling it into runtime would have changed the deployment contract. It performs one GET, never follows redirects itself, reads at most `MAX_TRANSCRIPT_BYTES + 1` bytes, and cannot have verification disabled by any flag or environment variable.
- **Redirect-to-private is refused.** A permitted host redirecting to an internal name is rejected, and the target is never contacted.

### One deliberate, documented control change

The sandbox is rootless with no `CAP_NET_BIND_SERVICE` and no `setcap`, so **port 443 cannot be bound**. Rather than relax the "default HTTPS port only" rule for everyone — which would have been the easy path — the port check now reads a module constant `DEFAULT_TLS_PORTS = (None, 443)` and takes a **keyword-only** `allowed_ports` override that only test code supplies.

Guards protecting that override:

- A test asserts `DEFAULT_TLS_PORTS == (None, 443)` and that a `:8443` URL is refused by default.
- A test asserts the `Settings` object has **no** field resembling a port override.
- A test greps all of `app/` for `allow_private_resolution=True` and fails if it appears — production code cannot opt out of the rebinding guard.
- The `allow_private_resolution` flag on the transport is likewise keyword-only, defaults `False`, and is documented at each hop as disabling a control.

The fixture server prefers 443 and only falls back to an ephemeral port when 443 is unavailable, so the URL shape tested matches production as closely as the sandbox allows.

---

## 6. Run-ID and workflow-ID validation

`_RUN_ID_PATTERN` was `^[0-9]{1,19}$`, which rejected `mock-20261211045529-39723` — the mock's own identifier. `build_run_url` was therefore unusable for the provider it was written against; it had never mattered only because the URL was never built.

**Run IDs are now treated as opaque tokens**, validated by:

- 1–64 characters; ASCII alphanumerics plus `-`, `_`, `.` only;
- must begin and end alphanumeric (`-leading`, `trailing-`, `.hidden` refused);
- no `..` anywhere — a regex cannot express this cleanly, so `_run_id_is_safe` checks it explicitly (`a..b`, `..`, `a.b..c` refused);
- no control characters, spaces, slashes, `?`, `#`, `;` — excluded by the character class rather than a deny-list, so an unanticipated encoding cannot slip through;
- every accepted value is still `quote()`-ed as a single path segment with `safe=""`.

**Workflow IDs are validated separately** and remain integer-only, because the documented run-details route takes an integer and no competing format exists. A test asserts a value valid as a run id is still refused as a workflow id.

The origin comes from configuration and is never derived from the value; tests assert the identifier cannot introduce a scheme, host, query or fragment.

**This required changing one existing test.** `test_run_url_rejects_a_non_integer_run_id` asserted `abc` and `1e5` were invalid. Under the new contract they are legitimate opaque identifiers, so the test was **replaced, not deleted**, by `test_run_url_rejects_an_unsafe_run_id` (16 genuinely hostile values) plus `test_run_url_accepts_documented_and_opaque_run_ids` (6 valid forms). Every attack case from the original is retained.

---

## 7. End-to-end URL-based retrieval

**Live, against a real uvicorn server and a real TLS fixture server:**

```
call status     : completed
outcome         : screening_completed
duration        : 606 s
disclosure      : disclosed
workflow id     : 42
transcript turns: 12   (system/ai_agent/candidate, correct order)
answers         : 12/12
audio files     : 0
```

Server log, abridged:

```
mock call initiated ... outcome=screening_completed turns=44
ingested 12 transcript entr(ies)
stored 12 answer(s) (replaced 0)
```

The fixture document was built with exactly 4 questions → 12 turns, and exactly 12 turns landed. The document could only have come from the HTTPS server: in URL mode the mock withholds inline turns, so if retrieval had not run the call would have had zero.

**The integration test does not fake the fetch.** `test_the_worker_retrieves_a_transcript_over_real_https` starts a real HTTPS server, puts the mock in URL mode, and drives the real worker → real reconciler → real transport → real guard. It asserts the server received exactly one request whose path begins `/api/v1/public/download/workflow/tok_mock-`, and that the resulting rows have the right count, speakers and ordering. Only the resolver (RFC 2606 host mapped to loopback) and the CA bundle (fixture self-signed cert) are substituted; certificate verification is never disabled.

Also covered: retrieval-disabled fetches nothing; empty allow-list fetches nothing; unlisted host is never contacted and records `failed`; inline transcripts never touch the transport; re-reconciling re-fetches but does **not** duplicate rows.

---

## 8. Security test results

**67 new tests in `test_m2_5_1_security.py`, all passing.**

| Area | Cases |
|---|---|
| Resolved destination | 11 private/loopback/link-local/reserved addresses refused; public accepted; one-private-among-public refused; not retryable; transport refuses loopback and metadata resolution |
| Port rule | default is `(None, 443)`; `:8443` refused; no settings field can widen it; no production code mentions the escape hatch |
| Redirects | redirect to unapproved host refused and **not requested**; redirect to another allowed host revalidated and followed; loop bounded (`too_many_redirects`, not retryable); real-socket redirect to `attacker.invalid` served exactly one request |
| Response | oversized body refused; oversized declared length refused pre-read; invalid JSON refused; unexpected content-type refused; 403 not retried; real timeout bounded under 2.5 s; timeout through the fetcher becomes a retryable `transport:TimeoutError` with bounded attempts |
| Secrets | query-string token absent from `caplog` at DEBUG for all loggers; token absent from rejection message and detail; token absent from fetch-failure message |
| Identifiers | 18 unsafe run ids refused; 4 valid forms accepted; 8 unsafe workflow ids refused; separate validation proven; origin/prefix immutable |

Every previously existing URL-shape test in `test_m2_5_transcript_fetch.py` still passes unchanged (52).

---

## 9. Backend totals

**451 passed, 32.79 s.** 355 baseline + 96 new (12 retrieval + 67 security + 17 added to the provider-mapping suite).

M2.5 safeguard suites individually re-run and unchanged: integration **33**, provider mapping **114**, transcript fetch **52**. A targeted run over restart-recovery, duplicate-event, withdrawal and disclosure tests: **55 passed**.

---

## 10. Frontend

`tsc --noEmit` exit 0. `npm run build` exit 0, **15 routes**. No frontend code was changed in M2.5.1.

---

## 11. Environment

Debian GNU/Linux 12 (bookworm), x86_64. **Python 3.11.2**, Node **v22.22.3**, SQLite 3.40.1. Not Docker, not WSL. Rootless (no `CAP_NET_BIND_SERVICE`).

No lint/format tool is configured in this repo (`ruff`, `black`, `flake8` are all absent from `requirements-dev.txt`), so none was run.

---

## 12. Remaining live-provider blockers

**Unchanged from M2.5 — all provider-side:**

1. **No consent/withdrawal field or End Call API in Dograh.** The withdrawal policy has no live trigger.
2. **No disclosure field in Dograh.** Every live call resolves to `UNKNOWN` and no live screening can be completed until a workflow emits `ai_disclosure_status`.
3. **Recording cannot be suppressed per workflow.** Server-wide only (`ENABLE_CALL_RECORDING_UPLOAD=false`), no retention control, unverified at source.
4. **Vobiz India compliance.** Domestic numbers only; India-registered business + KYC; DLT registration; media anchoring; India pricing on request.

**Closed in M2.5.1:**

- ~~`transcript_fetch.py` is not wired~~ — wired through both reconcile paths, proven over a real socket.
- ~~`transcript_allowed_hosts` config absent~~ — added with a sanitiser and a safe default.
- ~~`_RUN_ID_PATTERN` digits-only~~ — replaced with validated opaque identifiers.

**Newly identified, not blocking:**

5. **`cors_origins` has the same JSON-decode problem** as `transcript_allowed_hosts` had. A comma-separated env value would fail to parse. Out of scope here; worth a one-line fix under `NoDecode` when something next touches CORS.
6. **`build_run_url` is still not called by application code.** It is now correct and tested, but the mock never builds a run URL — it serves `fetch_run` from its in-process store. Wiring it is part of the real-provider adapter, not this task.
7. **`storage.write_transcript` still hardcodes `"simulated": True`.** Correct today; wrong the moment a real provider is used.

---

## 13. What is *not* claimed

- **Live Dograh compatibility is not proven.** No Dograh request was made. Payload shapes come from published documentation.
- **The fixture server is not the Dograh download API.** It reproduces the documented URL path and the polling semantics; it does not reproduce Dograh's auth, its bucket layout, or its rate limits.
- **Live withdrawal and live disclosure are still unsolved**, and the disclosure gate will correctly refuse to complete a live screening until a workflow emits the field.
- **No recording suppression has been verified at source level.**
- **No real telephone call was made. ₹0 was spent.**

**M2.5.1 stops here.** Awaiting approval before M2.6 or any live provider activation.
