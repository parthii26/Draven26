#!/usr/bin/env bash
# Every gate M2.8b requires, in one command, with no silently-skipped step.
#
#   backend/scripts/lint.sh            # run everything
#   backend/scripts/lint.sh --pytest   # pytest only
#
# Exits non-zero on the first failure. Nothing here installs a package or
# contacts a provider: ruff and pytest are already in backend/.venv.
#
# Why a script and not a Makefile: the gates span two trees (backend and
# frontend) with two toolchains, and this milestone must not add build
# infrastructure to an application it is forbidden from rebuilding.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
BACKEND="$PWD"
FRONTEND="$PWD/../frontend"

FAILED=0
run() {
    local name="$1"
    shift
    printf '\n\033[1m== %s ==\033[0m\n' "$name"
    if "$@"; then
        printf '\033[32mPASS\033[0m %s\n' "$name"
    else
        printf '\033[31mFAIL\033[0m %s\n' "$name"
        FAILED=1
    fi
}

# Files this milestone created. The format gate covers these; see ruff.toml.
M2_8B_FILES=(
    app/utils/redaction.py
    app/adapters/audio_pipeline.py
    app/adapters/indic_screening.py
    app/adapters/config_layers.py
    app/adapters/sarvam_stream.py
    verify_dependencies.py
    tests/test_m2_8b_audio_pipeline.py
    tests/test_m2_8b_indic_screening.py
    tests/test_m2_8b_config_layers.py
    tests/test_m2_8b_credential_security.py
    tests/test_m2_8b_dependencies.py
    tests/test_m2_8b_regression.py
    tests/test_m2_8b_sarvam_streaming.py
    tests/test_m2_9_screening_journey.py
    # M3.0 — provider readiness, credential encryption, consent integrity.
    app/security/credentials.py
    app/adapters/provider_contracts.py
    tests/test_m3_0_provider_contracts.py
    tests/test_m3_0_credential_at_rest.py
    tests/test_m3_0_failure_fallback.py
    tests/test_m3_0_consent_integrity.py
    # M3.0.1 — key-file protection, disclosure contract, consent gate, gates.
    app/security/keyfile.py
    app/adapters/consent_gate.py
    app/adapters/readiness_gates.py
    app/services/disclosures.py
    app/services/call_lifecycle.py
    tests/test_m3_0_1_keyfile_protection.py
    tests/test_m3_0_1_disclosure_contract.py
    tests/test_m3_0_1_consent_paths.py
    tests/test_m3_0_1_consent_gate.py
    tests/test_m3_0_1_readiness_gates.py
    # M3.0.2 — durable consent events and the real Windows ACL test path.
    app/services/consent_events.py
    tests/test_m3_0_2_consent_events.py
    tests/test_m3_0_2_reconciliation_events.py
    tests/test_m3_0_2_windows_acl_real.py
    scripts/verify_windows_acl.py
)

ONLY="${1:-}"

if [[ "$ONLY" != "--pytest" ]]; then
    run "ruff check (whole backend)" .venv/bin/ruff check app/ tests/ verify_dependencies.py
    run "ruff format --check (M2.8b files)" .venv/bin/ruff format --check "${M2_8B_FILES[@]}"
    run "dependency manifest" .venv/bin/python verify_dependencies.py
fi

run "pytest (full suite)" .venv/bin/python -m pytest tests/ -q

if [[ "$ONLY" != "--pytest" && -d "$FRONTEND" ]]; then
    run "frontend typecheck" bash -c "cd '$FRONTEND' && npm run --silent typecheck"
    run "frontend build" bash -c "cd '$FRONTEND' && npm run --silent build"
fi

if [[ "$FAILED" -ne 0 ]]; then
    printf '\n\033[31mOne or more gates failed.\033[0m\n'
    exit 1
fi
printf '\n\033[32mAll gates passed.\033[0m\n'
