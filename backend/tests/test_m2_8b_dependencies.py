"""Dependency reproducibility: the manifest, the code, and upstream must agree.

Two layers of test:

* **Offline** (always runs): the recorded manifest is internally consistent and
  matches the constants the code actually uses. This is what catches a version
  bump applied to one file and not the other.
* **Online** (opt-in via ``DRAVEN_CHECK_PYPI=1``): the manifest still matches
  PyPI. Off by default because the ordinary suite must not depend on the network
  — a test suite that fails on an aeroplane is a test suite people disable.

The point of the split is that the offline half catches the common drift (code
and record disagree) while the online half catches the rare drift (upstream
changed), and neither is silently skipped without saying so.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
MANIFEST_PATH = BACKEND / "dependency-manifest.json"


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text())


class TestManifestExistsAndParses:
    def test_the_manifest_is_valid_json(self, manifest):
        assert isinstance(manifest, dict)

    def test_it_records_the_dograh_version_the_providers_were_verified_against(self, manifest):
        # Everything in provider_stack and audio_pipeline was read from this tree.
        assert manifest["dograh"]["version"] == "1.53.0"

    def test_it_records_that_dograh_does_not_pin_pipecat(self, manifest):
        assert manifest["dograh"]["pins_pipecat"] is False
        assert manifest["dograh"]["lockfile_for_pipecat_chain"] is None

    def test_the_pipecat_constraint_is_recorded_as_an_open_floor(self, manifest):
        assert manifest["pipecat"]["constraint_from_dograh"] == "pipecat-ai>=1.0.0"
        assert manifest["pipecat"]["is_pinned_by_dograh"] is False


class TestManifestMatchesCode:
    """The record and the constants must not drift apart."""

    def test_verified_pipecat_version_matches_the_code_constant(self, manifest):
        from app.adapters.provider_stack import PIPECAT_VERIFIED_VERSION

        assert manifest["pipecat"]["verified_version"] == PIPECAT_VERIFIED_VERSION

    def test_pipeline_sample_rate_matches(self, manifest):
        from app.adapters.audio_pipeline import PIPELINE_RATE

        assert manifest["verified_source_facts"]["pipeline_max_sample_rate"] == PIPELINE_RATE

    def test_vobiz_sample_rate_matches(self, manifest):
        from app.adapters.audio_pipeline import VOBIZ_RATE

        assert manifest["verified_source_facts"]["vobiz_sample_rate"] == VOBIZ_RATE

    def test_sarvam_native_rate_matches(self, manifest):
        from app.adapters.audio_pipeline import SARVAM_OUTPUT_RATE

        assert manifest["verified_source_facts"]["sarvam_native_sample_rate"] == SARVAM_OUTPUT_RATE

    def test_passband_fraction_matches(self, manifest):
        from app.adapters.audio_pipeline import PASSBAND_FLATNESS_FRACTION

        assert (
            manifest["verified_source_facts"]["resampler_passband_fraction"]
            == PASSBAND_FLATNESS_FRACTION
        )

    def test_sentence_aggregation_latency_matches(self, manifest):
        from app.adapters.provider_stack import SENTENCE_AGGREGATION_LATENCY_MS

        assert (
            tuple(manifest["verified_source_facts"]["sentence_aggregation_latency_ms"])
            == SENTENCE_AGGREGATION_LATENCY_MS
        )

    def test_the_resampler_class_name_is_recorded(self, manifest):
        # The audio model was written to match this class's stated behaviour. If
        # pipecat swaps resamplers the 90% figure may no longer hold.
        assert manifest["verified_source_facts"]["resampler_class"] == "SincStreamAudioResampler"


class TestPinsMatchRequirementsFile:
    def test_every_runtime_dependency_is_pinned_in_requirements(self, manifest):
        text = (BACKEND / "requirements.txt").read_text()
        for name, version in manifest["draven"]["runtime_dependencies"].items():
            assert f"{name}=={version}" in text, f"{name}=={version} not in requirements.txt"

    def test_no_unpinned_runtime_dependency_sneaks_in(self, manifest):
        # Every non-comment, non-blank line must carry '=='.
        lines = [
            line.strip()
            for line in (BACKEND / "requirements.txt").read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for line in lines:
            assert "==" in line, f"unpinned dependency: {line}"

    def test_httpx_is_recorded_as_dev_only(self, manifest):
        assert "httpx" in manifest["draven"]["dev_dependencies"]
        assert "httpx" not in manifest["draven"]["runtime_dependencies"]

    def test_ruff_is_recorded_as_dev_only(self, manifest):
        assert "ruff" in manifest["draven"]["dev_dependencies"]
        assert "ruff" not in manifest["draven"]["runtime_dependencies"]


class TestVerificationScript:
    def test_the_script_exists_and_runs_offline_to_usage_text(self):
        # --help must work with no network, so the script is discoverable.
        result = subprocess.run(
            [sys.executable, str(BACKEND / "verify_dependencies.py"), "--help"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0
        assert "Installs nothing" in result.stdout

    def test_the_script_installs_nothing(self):
        source = (BACKEND / "verify_dependencies.py").read_text()
        for forbidden in ("pip install", 'subprocess.run(["pip', "uv pip", "poetry add"):
            assert forbidden not in source, forbidden

    @pytest.mark.skipif(
        os.environ.get("DRAVEN_CHECK_PYPI") != "1",
        reason="set DRAVEN_CHECK_PYPI=1 to verify against PyPI (network)",
    )
    def test_manifest_matches_pypi(self):
        result = subprocess.run(
            [sys.executable, str(BACKEND / "verify_dependencies.py")],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
