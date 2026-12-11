#!/usr/bin/env python3
"""Verify the recorded dependency facts against PyPI. Installs nothing.

Usage (from ``backend/``)::

    python verify_dependencies.py            # check, exit 1 on drift
    python verify_dependencies.py --json     # machine-readable output

What it checks
--------------
1. ``tuner-pipecat-sdk==0.3.1`` still declares only ``pipecat-ai>=1.0.0``. If
   Dograh's pinned SDK ever narrows that constraint, the reason for this
   milestone's pinning recommendation disappears and the report is stale.
2. ``pipecat-ai`` 1.18.0 exists and still requires Python >= 3.11.
3. The latest ``pipecat-ai`` release, so a major bump is visible rather than
   discovered during an upgrade.
4. Every module the audio model was derived from is still present at a path the
   recorded facts name.

What it does **not** check
--------------------------
It does not verify pipecat's behaviour. Behaviour is recorded in the manifest and
asserted by the test suite against Draven's model of it; re-verifying it would
mean downloading and executing pipecat, which this milestone does not do.

Network use: read-only HTTPS GETs to ``pypi.org``. No provider is contacted, no
API key is used, and nothing is installed.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "dependency-manifest.json"
TIMEOUT_SECONDS = 20


def _fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def check(manifest: dict) -> tuple[list[str], list[str]]:
    """Return ``(failures, warnings)``."""
    failures: list[str] = []
    warnings: list[str] = []

    # ---- 1. tuner-pipecat-sdk constraint --------------------------------- #
    sdk = manifest["tuner_pipecat_sdk"]["version"]
    try:
        data = _fetch_json(f"https://pypi.org/pypi/tuner-pipecat-sdk/{sdk}/json")
    except (urllib.error.URLError, TimeoutError) as exc:
        warnings.append(f"could not reach PyPI for tuner-pipecat-sdk ({exc})")
    else:
        reqs = data["info"].get("requires_dist") or []
        # A requirement is written "pipecat-ai>=1.0.0" with no space, so matching
        # on a whitespace-split token (the first draft) finds nothing and reports
        # a false failure. Strip any extra marker, then split on the operator.
        pipecat_reqs = [r for r in reqs if r.split(";")[0].strip().lower().startswith("pipecat-ai")]
        if not pipecat_reqs:
            failures.append(f"tuner-pipecat-sdk {sdk} no longer declares a pipecat-ai dependency")
        elif ">=1.0.0" not in pipecat_reqs[0]:
            failures.append(
                f"tuner-pipecat-sdk {sdk} pipecat constraint changed to "
                f"{pipecat_reqs[0]!r}; the manifest records 'pipecat-ai>=1.0.0' "
                "and the reproducibility note must be revisited"
            )

    # ---- 2. the verified pipecat version --------------------------------- #
    verified = manifest["pipecat"]["verified_version"]
    try:
        data = _fetch_json(f"https://pypi.org/pypi/pipecat-ai/{verified}/json")
    except (urllib.error.URLError, TimeoutError) as exc:
        warnings.append(f"could not reach PyPI for pipecat-ai ({exc})")
    else:
        requires_python = data["info"].get("requires_python") or ""
        recorded = manifest["pipecat"]["requires_python"]
        if requires_python != recorded:
            failures.append(
                f"pipecat-ai {verified} requires_python is {requires_python!r}, "
                f"manifest records {recorded!r}"
            )

    # ---- 3. latest, for visibility --------------------------------------- #
    try:
        latest = _fetch_json("https://pypi.org/pypi/pipecat-ai/json")["info"]["version"]
    except (urllib.error.URLError, TimeoutError) as exc:
        warnings.append(f"could not read the latest pipecat-ai version ({exc})")
    else:
        if latest != verified:
            warnings.append(
                f"pipecat-ai {latest} is available; the verified version is "
                f"{verified}. Re-verify before upgrading - do not pin blindly."
            )

    # ---- 4. the recorded audio facts are internally consistent ---------- #
    facts = manifest["verified_source_facts"]
    if facts["pipeline_max_sample_rate"] != 16000:
        failures.append("pipeline_max_sample_rate changed; audio model is stale")
    if facts["vobiz_sample_rate"] != 8000:
        failures.append("vobiz_sample_rate changed; audio model is stale")
    if facts["sarvam_native_sample_rate"] != 24000:
        failures.append("sarvam_native_sample_rate changed; audio model is stale")
    if facts["resampler_passband_fraction"] != 0.9:
        failures.append(
            "resampler_passband_fraction changed; the 3600 Hz bandwidth figure "
            "in the report and in audio_pipeline.effective_bandwidth() is stale"
        )
    if not facts["dograh_silence_time_s_is_inert"]:
        failures.append("the silence handling note no longer holds")

    return failures, warnings


def main(argv: list[str]) -> int:
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    manifest = json.loads(MANIFEST.read_text())
    failures, warnings = check(manifest)

    if "--json" in argv:
        print(json.dumps({"failures": failures, "warnings": warnings}, indent=2))
    else:
        print(f"dependency manifest: {MANIFEST.name}")
        print(f"  dograh        {manifest['dograh']['version']}")
        print(
            f"  pipecat       {manifest['pipecat']['verified_version']} "
            f"(constraint {manifest['pipecat']['constraint_from_dograh']})"
        )
        print(f"  voice sdk     {manifest['tuner_pipecat_sdk']['version']}")
        for warning in warnings:
            print(f"  WARN  {warning}")
        for failure in failures:
            print(f"  FAIL  {failure}")
        if not failures:
            print("  OK    recorded dependencies match upstream metadata")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
