# DRAVEN — M3.2 Gemini Live Integration

**Scope of this milestone:** connect Google Gemini Live (`gemini-3.8-live`) as Draven's
speech-to-speech realtime model, through the existing Dograh orchestration and Vobiz
telephony, holding the stack frozen and dialing disabled.

**What was not done, deliberately:** no live telephone call, no dialing activation, no
change to `may_dial=false`, no Google project or key creation, no paid tier, and no large
new test suite.

---

## 1. Dograh version and Gemini compatibility

| Item | Finding |
|---|---|
| Draven's pinned Dograh before this milestone | `1.53.0` (`provider_contracts.py`) |
| Dograh latest upstream | `1.54.0`, tag `dograh-v1.54.0`, commit `b78ad73`, released 2026-12-12 |
| Pin after this milestone | **`1.54.0`** |

### Was the bump actually required for `gemini-3.8-live`? No.

This was checked against the source tree, not the release notes — the release notes alone
would have produced the wrong answer.

I cloned tag `dograh-v1.54.0` and read the configuration surface directly:

* `api/services/configuration/options/google.py` — `GOOGLE_REALTIME_MODELS` lists
  `gemini-3.8-live`, `gemini-4-live`, `gemini-3.1-flash-live-preview`.
* `api/services/configuration/registry.py` — `GoogleRealtimeLLMConfiguration` has
  `default="gemini-3.8-live"`.
* `api/services/pipecat/service_factory.py:1810` — constructs
  `DograhGeminiLiveLLMService` for `ServiceProviders.GOOGLE_REALTIME`.
* `api/services/pipecat/realtime/gemini_live.py` — the Dograh subclass of pipecat's
  Gemini Live service.

The 1.54.0 changelog entry that mentions the model is
`fix(config): replace retired Vertex realtime default with gemini-3.8-live` (#1004). That
is a **Vertex-provider default** fix. Draven uses the **Google AI Studio** realtime
provider (`google_realtime`), not Vertex, and the model was already selectable there.

This matches Dograh issue #1125 (2026-12-13), which reports that self-hosted 1.53.0
already runs `gemini-3.8-live` on Vertex and that 1.54.0 ships the same adapter file and
node-transition logic.

**Decision:** the pin moved to `1.54.0` because that is the version this configuration was
verified against and the current release — not because 1.54.0 is what makes Gemini Live
work. Nothing else was upgraded: no Pipecat bump, no unrelated dependency changes.
`DOGRAH_FROZEN_VERSION` is the only version change, and `provider_status` now reads it
from the constant instead of a second hardcoded literal.

---

## 2. Exact configuration implemented

Dograh 1.54.0's `GoogleRealtimeLLMConfiguration` accepts exactly four fields. This is the
whole surface — there is no `system_instruction`, no turn-detection field and no
`speech_config` field to set:

```json
{
  "version": 3,
  "mode": "realtime",
  "realtime": {
    "settings": {
      "provider": "google_realtime",
      "model": "gemini-3.8-live",
      "voice": "Kore",
      "language": "en"
    }
  }
}
```

`voice` is set to `Kore` explicitly rather than left at Dograh's default `Puck`: a voice
that reaches a candidate's ear should be a reviewed choice, not an inherited default.

### The Indian English finding — read this before trusting any accent claim

The milestone specifies **en-IN**. Dograh 1.54.0 **cannot express it**:

* The field is declared `language: str = Field(default="en", description="ISO 639-1
  language code.")`.
* `GOOGLE_REALTIME_LANGUAGES` contains `en`, `hi`, `ta`, `te`, `kn`, `ml`, `bn`, `gu`,
  `mr` — and **not** `en-IN`, and no regional variant of any language.

Google's own Gemini 3.8 Live migration notes say regional accents are preserved only via
`speech_config.language_code` (e.g. `en-GB`, `en-AU`); without it the voice falls back to
US English. Dograh passes `language` through to pipecat's `GoogleLLMSettings` and exposes
no separate `speech_config` field.

So writing `en-IN` into that field would either be rejected or normalised to `en`, while
the configuration *appeared* to ask for Indian English. Instead:

* `language` is set to `"en"` — what is genuinely expressible.
* `asks_for_indian_english` reports **`false`** in `/api/providers/status`.
* The accent is listed as **unverified**, to be judged on a real call, not assumed.

This is a real gap in the requested capability, not a documentation detail. It is the one
place this milestone does not deliver what was asked, and it cannot be closed without
either a Dograh change or an explicit custom `speech_config` path.

### Fields deliberately omitted

Each is a hard error or unsupported on `gemini-3.8-live`, so none appear in the setup frame:

| Omitted | Why |
|---|---|
| `thinking_level` / `thinking_config` | Not supported on 3.8 Live — must be absent, not set to a default |
| `proactive_audio: false` | Setting it to `false` errors; proactive audio is permanently on |
| `enable_affective_dialog` | Removed from the model |

Response modality is `["AUDIO"]` only. Input and output audio transcription are enabled,
which is what produces a transcript from an audio-only session.

### Audio rates and codec conversion

| Boundary | Rate | Format |
|---|---|---|
| Vobiz media leg | 8 000 Hz | G.711 µ-law |
| Gemini input | 16 000 Hz | 16-bit LE mono PCM |
| Gemini output | 24 000 Hz | mono PCM |

Inbound: µ-law → linear16, then upsample 8 kHz → 16 kHz.
Outbound: downsample 24 kHz → 8 kHz, then linear16 → µ-law.

Neither direction is pass-through. The telephone leg remains the bottleneck at
**~3.6 kHz** effective bandwidth: upsampling to 16 kHz does not widen a band-limited
carrier signal, and Gemini's 24 kHz output is downsampled to 8 kHz before the caller hears
it, discarding the extra bandwidth. The extra model bandwidth is not delivered to the
phone.

Stage definitions live in `audio_pipeline.py` (`GEMINI_INBOUND_PATH`,
`GEMINI_OUTBOUND_PATH`) so the rates have a single source of truth; `gemini_realtime.py`
re-exports them rather than restating them.

---

## 3. Where the user enters the API key

A **local CLI**, so the key never travels through a browser, an HTTP response, a chat
message or a shell history line:

```bash
cd backend

# 1. Create the encryption key that protects stored credentials. Once.
python cli.py provision-key
#    -> writes data/credentials.key, mode 0600, protection verified

# 2. Store the Gemini key. Input is hidden (getpass).
python cli.py set-credential
#    Provider (deepgram, dograh, gemini, groq, sarvam, vobiz): gemini
#    Credential (api_key): api_key
#    Paste the gemini/api_key value (input is hidden):

# 3. Confirm it is stored, without seeing it.
python cli.py credentials

# 4. Test the key against the real Gemini Live endpoint.
python cli.py check-gemini
```

If `DRAVEN_CREDENTIAL_KEY_FILE` is set, the key file is read from there; otherwise it
defaults to `credentials.key` beside the database.

### Storage guarantees

* **Encrypted at rest** in `provider_credentials.ciphertext`, a Fernet token
  (`draven-fernet-v1:…`). Verified: the plaintext does not appear anywhere in the stored
  row.
* **Not readable through the API.** No HTTP route imports the decrypt path. The only
  caller of `get_credential()` is the CLI. `/api/providers/status` returns slot state and
  a fingerprint, nothing more.
* **Not in logs.** Verified by capturing log output while storing: the line reads
  `Stored encrypted credential gemini/api_key (hint sha256:8d…)` and the value is absent.
* **Fingerprint, not fragment.** The display value is `sha256:<16 hex>`. An earlier
  implementation printed the first four characters, which is harmless for a Google key
  (`AIza` is a constant prefix) but exposes real key material for a random Vobiz token —
  and `provider_status` already forbids "a credential fragment, or its length". The hash
  still lets an operator confirm the installed value by hashing locally.
* **Refuses to overwrite the key file**, because replacing it would render every stored
  credential undecryptable.

Verified end to end: `set-credential` → encrypted row, `contains plaintext: False`,
`credentials` shows `yes` with the fingerprint, and the encryption key file is created
`-rw-------`.

---

## 4. Does the Gemini connection succeed?

**Not demonstrated. This is the one acceptance item I cannot close, and it is an
environment limit, not a code result.**

`cli.py check-gemini` performs a real WebSocket connection to
`wss://generativelanguage.googleapis.com/ws/…BidiGenerateContent`, sends the same setup
frame Dograh uses, and waits for `setupComplete`. Run here it reports:

```
error kind    network_blocked
detail        Connection to generativelanguage.googleapis.com was closed during the
              TLS/WebSocket handshake with no HTTP response, and no error text. That
              pattern means this network path cannot reach Google's Live API, not that
              the key was rejected.
```

I confirmed this is the sandbox and not the key: TCP to `:443` connects, but plain HTTPS
to the same host fails with `SSLZeroReturnError` — TLS is closed during handshake even for
a non-WebSocket request with a deliberately invalid key. No Google endpoint is reachable
from this environment.

**Consequence:** whether the user's real key opens a session is **unverified**. The
command is ready and will answer it on a machine where Google is reachable. Do not read
the green test suite as evidence that Gemini works.

The check was written so it cannot mislead in the other direction either: a connection
that dies before any HTTP status is classified `network_blocked`, never "your key is
invalid", because telling an operator to rotate a good credential is its own failure.

---

## 5. Is audio streaming connected?

**No.** The conversion stages, rates and codecs are implemented and verified as data:

```
inbound : vobiz_wire_in 8000Hz mulaw -> 8000Hz linear16
          in_to_gemini  8000Hz linear16 -> 16000Hz linear16
outbound: gemini_to_out 24000Hz linear16 -> 8000Hz linear16
          vobiz_wire_out 8000Hz linear16 -> 8000Hz mulaw
```

Nothing has streamed through them. A WebSocket connecting to Gemini would not have proved
the media bridge works — sample rates and codec conversion are the actual risk — and in
any case the WebSocket does not connect from here.

---

## 6. Pre-consent blocker: preserved, and changed shape

The DTMF consent gateway is untouched: `ConsentGateBoundary`, `GATE_REQUIREMENTS` and the
83 consent tests all pass unchanged. `gate_status()` still reports
`configured: false`, `ready: false`, all six requirements unresolved.

`realtime_session_preconditions()` was added because realtime mode **changes the shape**
of the blocker in a way worth stating explicitly:

> In pipeline mode the caller's audio is transcribed by Deepgram, and the LLM sees text —
> so a gate that withholds forwarding withholds speech content. In realtime mode the model
> consumes the caller's **audio directly**; there is no separate STT stage to sit in front
> of. Connecting the session *is* the disclosure.

So the function treats "the gate has released the call" as a precondition of **connecting**,
not of sending the first frame. With the gate unreleased it returns the unmet precondition;
the only path to `releases_call=True` remains a signed grant from an
independently-verified gate, and no gate has been verified.

Consent events are unchanged: a `source=simulated, capture=test_double` grant still cannot
authorise anything.

---

## 7. What was built, and what was not rebuilt

Preserved unchanged: candidate/vacancy management, the 10 screening questions, durable
consent events, transcript persistence, HR answer correction, call lifecycle, the Vobiz
adapter and its callbacks. Nothing was redesigned; there is no UI work in this milestone.

Added:

| File | Purpose |
|---|---|
| `app/adapters/gemini_realtime.py` | The Gemini Live contract, derived from Dograh 1.54.0 source: model, voice, language, rates, `describe()`, `describe_bridge()`, `realtime_session_preconditions()` |
| `app/adapters/gemini_live_check.py` | Real `BidiGenerateContent` connection check, with key scrubbing and honest error classification |
| `app/services/provider_credentials.py` | Encrypted credential store; the single decrypt path, reachable only from the CLI |
| `app/models.py`, `app/schema.py` | `ProviderCredential` model and migration 7 (`provider_credentials`) |
| `cli.py` | `provision-key`, `set-credential`, `credentials`, `check-gemini` |
| `config_layers.py` | `realtime` mode accepted in Layer B validation, alongside `pipeline` |
| `audio_pipeline.py` | Gemini inbound/outbound stage paths |
| `provider_status.py` | Reports `realtime` config, bridge stages and credential slots |

`config_layers.py` previously **hard-rejected any mode except `pipeline`** ("this stack
has no realtime service"). That was the structural blocker to integration. Realtime
validation is inverted from pipeline: the `stt`/`llm`/`tts` sections must be *absent*, so
a payload cannot silently carry both modes. The pipeline path is unchanged and its tests
still pass.

---

## 8. Remaining real-call blockers

Dialing stays disabled. All five gates are still open:

1. **Gemini key not verified** — no Google endpoint is reachable from this environment, so
   neither the key nor session setup has been proven.
2. **Consent gate unconfigured** — no secret, no verified external gate, zero of six
   requirements resolved. This is unchanged from M3.1.
3. **No public HTTPS callback** for Vobiz.
4. **Vobiz account/calling route** not confirmed.
5. **No authorised test participant** and no test number stored.

Additional, specific to realtime mode:

6. **Indian English cannot be requested** through Dograh 1.54.0 — configured `en`;
   accent unverified.
7. **Audio streaming unproven** — rates and codecs are defined, never exercised.
8. **Session lifecycle untested** — Gemini's practical limits (audio-only session ≈15 min,
   connection ≈10 min, resumption token valid 2 h) are documented upstream and not
   exercised here.

---

## 9. Cost and privacy

Kept on Google AI Studio **Free Tier**: no billing activation, no credits, no paid
subscription. No Google project or key was created; the user's existing key is the one the
CLI stores.

Google's unpaid-service terms allow using submitted data to improve their products, so
this integration must not carry real company JDs or candidate data, and free-tier testing
must not be represented as approved for confidential recruitment processing. All testing
used fictional DEMO data only.

---

## 10. Verification

| Check | Result |
|---|---|
| Backend test suite | **1449 passed, 17 skipped** |
| `ruff check` | clean |
| `tsc --noEmit` | clean |
| Production DB | untouched — 84 candidates, still schema 6 (migration applies on next start) |
| Migration 7 on a schema-6 copy | 6 → 7, `provider_credentials` created, 1 candidate and 10 questions preserved |
| Credential plaintext in DB | **False** |
| Credential plaintext in logs | **False** |
| Gemini connection | **`network_blocked` — not proven** |
| Dialing state | `ready_to_dial: False`, `real_calling_enabled: False`, `may_dial_automatically: False` |

The one test that failed during this work was a guard asserting that no route module
imports a readiness module — tripped by importing `audio_pipeline` into `provider_status`.
Rather than exempting it, the bridge description was moved into `gemini_realtime.py`,
which is permitted, and the stage definitions are reused from `audio_pipeline`. The guard
is intact and still meaningful.

Three test fixtures were updated for the version bump. One initially asserted the wrong
thing — the "wrong Dograh version is rejected" test had been pointed at `1.54.0`, the new
correct value — and was corrected to use `1.53.0`, a real version Draven no longer
accepts.

---

## 11. Bottom line

The Gemini Live integration is **configured and wired as far as this environment allows,
and unproven end to end**. The model, voice, provider, transcription and audio-conversion
paths are pinned to values read from Dograh's own source. The API key has a secure local
entry point and is encrypted at rest with no route able to read it back.

Three things are not true and should not be presented as true:

* **The Gemini connection was not verified.** The sandbox cannot reach Google.
* **Indian English is not configured**, because Dograh 1.54.0 cannot express it. `en` is
  set and the accent is unverified.
* **No audio has streamed.** The bridge is defined, not exercised.

Dialing remains disabled. Nothing in this milestone changes that.
