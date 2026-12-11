"""M2.6 §4 and §13 — provider configuration and startup safeguards.

These tests assert the properties that stand between a misconfigured environment
and a real telephone call. They are deliberately written against the *settings
object*, not the adapter, so they fail if the gate ever moves somewhere a future
refactor could bypass.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import (
    ALLOWED_CALL_PROVIDERS,
    Settings,
    get_settings,
)

FULL_CONFIG = dict(
    call_provider="dograh",
    dograh_enabled=True,
    dograh_base_url="https://dograh.example.test",
    dograh_api_key="dg_key",
    dograh_workflow_uuid="9f1c2d3e-aaaa-bbbb-cccc-1234567890ab",
    dograh_workflow_id="77",
)


def build(**overrides) -> Settings:
    """Build settings directly, bypassing the cached singleton and the env file."""
    values = dict(FULL_CONFIG)
    values.update(overrides)
    return Settings(**values)


# =========================================================================== #
# 1. The default must remain the simulator
# =========================================================================== #
def test_the_default_provider_is_mock():
    assert get_settings().call_provider == "mock"


def test_dograh_is_disabled_by_default():
    assert get_settings().dograh_enabled is False


def test_the_default_configuration_is_not_activated():
    assert get_settings().dograh_is_activated is False


def test_mock_is_in_the_allow_list():
    assert "mock" in ALLOWED_CALL_PROVIDERS


# =========================================================================== #
# 2. The allow-list
# =========================================================================== #
@pytest.mark.parametrize("name", ["vapi", "twilio", "", "dog rah", "MOCK!"])
def test_an_unknown_provider_is_refused_at_startup(name):
    with pytest.raises(ValidationError):
        build(call_provider=name)


@pytest.mark.parametrize("name", ["dograh", "DOGRAH", " Dograh "])
def test_the_provider_name_is_normalised(name):
    assert build(call_provider=name).call_provider == "dograh"


def test_unsetting_the_provider_restores_the_simulator():
    assert build(call_provider="mock").call_provider == "mock"


# =========================================================================== #
# 3. Activation requires all five conditions
# =========================================================================== #
def test_a_complete_configuration_is_activated():
    assert build().dograh_is_activated is True
    assert build().dograh_configuration_problems() == []


@pytest.mark.parametrize(
    "overrides, expected_fragment",
    [
        ({"dograh_enabled": False}, "DOGRAH_ENABLED"),
        ({"dograh_base_url": ""}, "DOGRAH_BASE_URL"),
        ({"dograh_api_key": ""}, "DOGRAH_API_KEY"),
        ({"dograh_api_key": "   "}, "DOGRAH_API_KEY"),
        ({"dograh_workflow_uuid": ""}, "DOGRAH_WORKFLOW_UUID"),
        ({"dograh_workflow_id": ""}, "DOGRAH_WORKFLOW_ID"),
        ({"dograh_workflow_id": "not-an-int"}, "DOGRAH_WORKFLOW_ID"),
    ],
)
def test_a_missing_piece_blocks_activation(overrides, expected_fragment):
    settings = build(**overrides)
    assert settings.dograh_is_activated is False
    problems = settings.dograh_configuration_problems()
    assert any(expected_fragment in p for p in problems), problems


def test_the_disable_flag_alone_blocks_activation():
    """Everything else correct, one switch off — must not dial."""
    assert build(dograh_enabled=False).dograh_is_activated is False


def test_selecting_dograh_is_not_enough_on_its_own():
    """CALL_PROVIDER=dograh with defaults everywhere else must stay inert."""
    settings = build(
        dograh_enabled=False,
        dograh_base_url="",
        dograh_api_key="",
        dograh_workflow_uuid="",
        dograh_workflow_id="",
    )
    assert settings.dograh_is_activated is False
    assert len(settings.dograh_configuration_problems()) >= 4


# =========================================================================== #
# 4. Transport security
# =========================================================================== #
@pytest.mark.parametrize(
    "url", ["http://dograh.example.test", "ftp://x.test", "dograh.example.test"]
)
def test_a_non_https_base_url_blocks_activation(url):
    settings = build(dograh_base_url=url)
    assert settings.dograh_is_activated is False
    assert any("https" in p for p in settings.dograh_configuration_problems())


# =========================================================================== #
# 5. Misconfiguration is reported, not swallowed
# =========================================================================== #
def test_problems_are_human_readable():
    problems = build(dograh_api_key="").dograh_configuration_problems()
    assert all(isinstance(p, str) and p for p in problems)
    assert any("API_KEY" in p for p in problems)


def test_the_problem_list_names_every_missing_value():
    settings = Settings(call_provider="dograh")
    problems = settings.dograh_configuration_problems()
    for fragment in (
        "DOGRAH_ENABLED",
        "DOGRAH_BASE_URL",
        "DOGRAH_API_KEY",
        "DOGRAH_WORKFLOW_UUID",
        "DOGRAH_WORKFLOW_ID",
    ):
        assert any(fragment in p for p in problems), fragment


def test_no_problem_message_contains_the_api_key():
    problems = build(dograh_enabled=False).dograh_configuration_problems()
    assert all("dg_key" not in p for p in problems)


# =========================================================================== #
# 6. §13 — CORS parsing
# =========================================================================== #
def test_cors_origins_accepts_the_documented_comma_separated_form():
    """``.env.example`` ships this shape; it used to raise SettingsError."""
    settings = Settings(
        cors_origins="http://localhost:3000,http://127.0.0.1:3000"
    )
    assert settings.cors_origins == [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


def test_cors_origins_accepts_a_json_array():
    settings = Settings(cors_origins='["http://a.test", "http://b.test"]')
    assert settings.cors_origins == ["http://a.test", "http://b.test"]


def test_cors_origins_accepts_a_single_entry():
    assert Settings(cors_origins="http://only.test").cors_origins == [
        "http://only.test"
    ]


def test_cors_origins_accepts_a_real_list():
    assert Settings(cors_origins=["http://a.test"]).cors_origins == ["http://a.test"]


def test_cors_origins_default_is_unchanged():
    assert Settings().cors_origins == [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


def test_cors_origins_drops_blank_entries():
    assert Settings(cors_origins="http://a.test,,  ").cors_origins == ["http://a.test"]


# =========================================================================== #
# 7. The shipped example file must load cleanly
# =========================================================================== #
def test_the_example_env_file_produces_a_safe_configuration():
    """Copying ``.env.example`` verbatim must start the app, in simulator mode.

    This failed twice while writing M2.6: once because ``CORS_ORIGINS`` was a
    comma-separated string, and once because the optional telephony ids ship as
    ``""``. Both were invisible until someone followed the instructions, so the
    check is now a test.
    """
    from pathlib import Path

    example = Path(__file__).resolve().parent.parent / ".env.example"
    values = {}
    for line in example.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip().lower()] = value.strip().strip('"')

    settings = Settings(**values)

    assert settings.call_provider == "mock"
    assert settings.dograh_enabled is False
    assert settings.dograh_is_activated is False
    assert settings.dograh_telephony_configuration_id is None
    assert settings.dograh_from_phone_number_id is None
    assert settings.cors_origins == ["http://localhost:3000", "http://127.0.0.1:3000"]


def test_an_empty_optional_telephony_id_is_unset_not_an_error():
    settings = Settings(
        dograh_telephony_configuration_id="", dograh_from_phone_number_id=""
    )
    assert settings.dograh_telephony_configuration_id is None
    assert settings.dograh_from_phone_number_id is None
