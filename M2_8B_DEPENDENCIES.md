# M2.8b §6 — Dependency versions, the pipecat pin decision, and reproducibility

**Date: 2026-12-10** · **Verified against pipecat-ai 1.18.0 and dograh-v1.53.0**

---

## 1. The decision, up front

**Draven does not pin `pipecat-ai`, and must not.**

The project does not depend on pipecat. It depends on **Dograh**, which depends
on pipecat. Adding `pipecat-ai==1.18.0` to `backend/requirements.txt` would be a
pin Draven does not own: it would appear to constrain the voice stack while
Dograh's own environment resolved pipecat independently, and the two could
disagree without anyone noticing.

The pin belongs **where the Dograh image is built**. What Draven can do — and
what this milestone did — is *record* the version the source facts were verified
against, and *fail* if that record and the code drift apart.

| Question | Answer |
|---|---|
| Exact tested version | **`pipecat-ai` 1.18.0** (uploaded 2026-12-05) |
| Does the project own the dependency? | **No.** Draven → Dograh → `tuner-pipecat-sdk` → pipecat |
| Should it be pinned by Draven? | **No** |
| Is it compatible with Dograh 1.53.0? | Yes — see §3 |
| Where should the pin live? | The Dograh container build, not this repository |

---

## 2. What upstream actually declares

### 2.1 Dograh

`api/requirements.txt` in `dograh-v1.53.0` contains exactly one voice-related pin:

```
tuner-pipecat-sdk==0.3.1
```

There is **no lockfile** — no `requirements.lock`, no `uv.lock`, no
`pip-compile` output, no constraints file. `pipecat-ai` is never named.

### 2.2 The SDK Dograh pins

`tuner-pipecat-sdk` 0.3.1 declares exactly one pipecat constraint:

```
pipecat-ai>=1.0.0
```

Its own runtime dependencies are `httpx>=0.27`, `loguru~=0.7.2`,
`pipecat-ai>=1.0.0`, `pydantic>=2.0`. It is an observability SDK — SIP metadata
extractors, frame deduplication, transcript builders, a LangChain bridge. **It
does not implement STT, TTS, or audio conversion.** It merely requires pipecat.

### 2.3 The consequence

```
Dograh 1.53.0  →  tuner-pipecat-sdk 0.3.1  →  pipecat-ai>=1.0.0
                                             ↑
                                    an open floor, no ceiling
```

A build of Dograh today resolves the newest `pipecat-ai` on PyPI. A build next
month resolves a different one. **`pipecat-ai>=1.0.0` admits every future major
release**, so a breaking change in pipecat 2.x would reach Dograh with no
constraint to stop it.

This is the actual reproducibility risk, and pinning it in Draven would not fix
it — Draven's `requirements.txt` does not constrain the Dograh image's
environment. It has to be pinned where the image is built, or not at all.

---

## 3. Compatibility with Dograh 1.53.0

### 3.1 Why 1.18.0 is the verified version

The source facts this milestone relied on were read from `pipecat-ai` 1.18.0 —
the current release. They include:

| Fact | Value |
|---|---|
| Sarvam TTS class | `SarvamTTSService(InterruptibleTTSService)` → `WebsocketTTSService` |
| Sarvam endpoint | `wss://api.sarvam.ai/text-to-speech/ws` |
| Sarvam output codec | `linear16` at 24 000 Hz, mono |
| Resampler | `SincStreamAudioResampler`, 90 % passband fraction |
| Default text aggregation | `SENTENCE`, ~200–300 ms added latency |
| `push_silence_after_stop` default | `False` |
| µ-law table | `>>2`, `+0x21`, XOR `0x7F`/`0xFF` |

Every one of these is now asserted against Draven's models in
`test_m2_8b_dependencies.py`, `test_m2_8b_audio_pipeline.py` and
`test_m2_8b_sarvam_streaming.py`. If a future pipecat changes one, the recorded
fact becomes stale — but no test fails automatically, because Draven cannot
import pipecat. **This is a known limitation, stated rather than papered over.**

### 3.2 The SDK shims suggest a moving target

`tuner-pipecat-sdk` 0.3.1 ships `_pipecat_compat.py`, which contains
compatibility shims for **pipecat < 1.9 and < 1.12**. That is direct evidence
that pipecat's API has broken across the 1.x line. A `>=1.0.0` floor spans every
one of those breaks.

### 3.3 Verdict

`pipecat-ai` 1.18.0 is **compatible in the sense that matters**: Dograh's own
constraint admits it, and no Dograh source contradicts it. That is *not* the same
as "tested together", and this milestone did not run Dograh against pipecat —
doing so would require running the Dograh container, which is outside this
milestone's scope and would place the stack one step from a live provider.

**The honest compatibility statement:** the constraint admits it, the source
facts were read from it, and no end-to-end Dograh-plus-pipecat run was performed.

---

## 4. Recorded versions

### 4.1 Draven's own dependencies

Fully pinned in `backend/requirements.txt`; verified by test that every non-comment
line carries `==`:

| Package | Version |
|---|---|
| fastapi | 0.166.0 |
| uvicorn[standard] | 0.56.0 |
| sqlalchemy | 2.1.10 |
| pydantic | 2.14.4 |
| pydantic-settings | 2.16.4 |
| python-multipart | 0.0.34 |
| openpyxl | 3.1.5 |

Dev-only: `httpx` 0.29.0 (TestClient), `pytest` 9.2.0, `ruff` 0.17.7.
`httpx` is deliberately not a runtime dependency — the Dograh client uses the
standard library, so production has no HTTP-transport dependency.

### 4.2 The interpreter

| | |
|---|---|
| Target (project standard) | Python **3.12.10** |
| Used for verification | Python **3.11.2** |
| pipecat 1.18.0 requires | `>=3.11` |
| tuner-pipecat-sdk 0.3.1 requires | `<3.14,>=3.11` |

The sandbox runs 3.11.2 while the project targets 3.12.10. Every dependency
declares `>=3.11`, so the pin set resolves on both — but **the suite has not been
run on 3.12**, and that is recorded rather than assumed away.

---

## 5. Reproducibility

### 5.1 What exists now

| Artifact | Purpose |
|---|---|
| `backend/dependency-manifest.json` | Records every version and every verified source fact |
| `backend/verify_dependencies.py` | Checks the manifest against PyPI; installs nothing |
| `backend/tests/test_m2_8b_dependencies.py` | 17 offline tests + 1 opt-in network test |
| `backend/scripts/lint.sh` | Runs every gate in one command |

### 5.2 The manifest is checked against the code, not just against PyPI

The offline tests assert that the manifest's recorded values **equal the
constants in the source**:

```python
assert manifest["pipecat"]["verified_version"] == PIPECAT_VERIFIED_VERSION
assert manifest["verified_source_facts"]["pipeline_max_sample_rate"] == PIPELINE_RATE
assert manifest["verified_source_facts"]["vobiz_sample_rate"] == VOBIZ_RATE
assert manifest["verified_source_facts"]["sarvam_native_sample_rate"] == SARVAM_OUTPUT_RATE
assert manifest["verified_source_facts"]["resampler_passband_fraction"] == PASSBAND_FLATNESS_FRACTION
```

So bumping a constant in the code without updating the record **fails the
suite**. That is the drift this milestone can actually prevent.

### 5.3 The network check is opt-in

```bash
cd backend
.venv/bin/python verify_dependencies.py          # checks PyPI, exits 1 on drift
DRAVEN_CHECK_PYPI=1 .venv/bin/python -m pytest tests/test_m2_8b_dependencies.py
```

Off by default because a test suite that fails without a network is a test suite
people disable. The offline half still catches the common drift; the network half
catches upstream changes and is run deliberately.

**A false failure found and fixed:** the first version parsed
`requires_dist` by whitespace, so `pipecat-ai>=1.0.0` (no space before `>=`)
never matched and the script reported that the SDK had dropped pipecat. The
operator is now stripped before matching.

### 5.4 Repeating an install

```bash
cd backend
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install pytest httpx ruff    # dev only, not pinned in requirements.txt
```

Draven's side is fully reproducible: seven exact pins, no ranges. **Dograh's side
is not**, and cannot be made so from this repository — that is §2.3's finding.

---

## 6. Upgrade procedure

For a future pipecat upgrade, in the Dograh image:

1. **Read the diff, not the changelog alone.** The shims in
   `tuner-pipecat-sdk/_pipecat_compat.py` are the most reliable signal of which
   boundaries broke.
2. **Re-verify the seven facts in §3.1** against the new source. They are not
   cosmetic: the resampler's 90 % passband fraction is the basis of the 3 600 Hz
   bandwidth claim, and `push_silence_after_stop`'s default is the basis of the
   "no silence is inserted" correction.
3. **Update `dependency-manifest.json`** and the corresponding constants. The
   tests will fail if only one is changed, which is the point.
4. **Run the full suite.** Then run Dograh against a mock transport before any
   live provider.
5. **Do not pin the latest because it is latest.** §3.2 exists because pipecat
   has broken across 1.x before.

For a Draven dependency upgrade: bump the pin in `requirements.txt`, run
`scripts/lint.sh`, and the manifest test fails if the recorded version is stale.

---

## 7. Remaining blockers

| Blocker | Effect |
|---|---|
| Dograh has no pipecat lockfile | Cannot guarantee any two builds use the same pipecat |
| `pipecat-ai>=1.0.0` has no ceiling | A future major reaches Dograh unpinned |
| No end-to-end Dograh + pipecat run | Compatibility is constraint-level, not observed |
| Suite runs on 3.11.2, not 3.12.10 | Pins resolve, but 3.12 is unexercised |
| Draven cannot import pipecat | Stale source facts are not caught automatically |

None of these is fixable without building and running the Dograh image, which is
outside M2.8b and would move the stack toward a live provider.

---

## 8. Verification

```bash
cd backend
.venv/bin/python verify_dependencies.py                      # OK, exit 0
.venv/bin/python -m pytest tests/test_m2_8b_dependencies.py -q  # 17 passed, 1 skipped
```

The skip is the network test, and it says so when it skips.
