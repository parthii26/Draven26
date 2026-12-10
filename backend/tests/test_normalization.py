"""Pure-function tests: normalisation and the consent rules."""

from __future__ import annotations

import pytest

from app.domain_enums import PermissionStatus
from app.services.consent import evaluate_call_eligibility, recording_message
from app.utils.normalization import (
    normalise_email,
    normalise_phone,
    parse_float,
    slugify_field_key,
    split_skills,
)


# --------------------------------------------------------------------- #
# Phone
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "raw",
    [
        "+91 90000 00001",
        "919000000001",
        "+919000000001",
        "0091-9000000001",
        "9000000001",
        "  +91 (90000) 00001  ",
    ],
)
def test_phone_variants_collapse_to_same_key(raw):
    assert normalise_phone(raw) == "9000000001"


def test_phone_too_short_is_rejected():
    with pytest.raises(ValueError):
        normalise_phone("123")


def test_phone_too_long_is_rejected():
    with pytest.raises(ValueError):
        normalise_phone("1" * 20)


def test_phone_none_is_rejected():
    with pytest.raises(ValueError):
        normalise_phone(None)


# --------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------- #
def test_email_is_lowercased_and_trimmed():
    assert normalise_email("  Person@Example.INVALID  ") == "person@example.invalid"


def test_blank_email_is_none():
    assert normalise_email("") is None
    assert normalise_email(None) is None


def test_malformed_email_is_rejected():
    with pytest.raises(ValueError):
        normalise_email("not-an-email")


# --------------------------------------------------------------------- #
# Misc helpers
# --------------------------------------------------------------------- #
def test_split_skills_deduplicates_case_insensitively():
    assert split_skills("Python, python, SQL; Excel\nGo") == ["Python", "SQL", "Excel", "Go"]


def test_split_skills_accepts_lists():
    assert split_skills(["Python", "SQL"]) == ["Python", "SQL"]


def test_slugify_field_key():
    assert slugify_field_key("What is your Notice Period?") == "what_is_your_notice_period"


def test_parse_float_tolerates_text():
    assert parse_float("5 years", "Total experience") == 5.0
    assert parse_float("2.5", "Total experience") == 2.5
    assert parse_float(None, "Total experience") is None


def test_parse_float_rejects_garbage():
    with pytest.raises(ValueError):
        parse_float("lots", "Total experience")


# --------------------------------------------------------------------- #
# Consent rules (pure)
# --------------------------------------------------------------------- #
def test_all_granted_is_allowed():
    result = evaluate_call_eligibility(
        do_not_contact=False,
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="denied",
    )
    assert result.allowed is True
    # Recording denied does not block the call...
    assert result.recording_allowed is False
    # ...but it must block the artifact.


def test_unknown_is_not_permission():
    result = evaluate_call_eligibility(
        do_not_contact=False,
        contact_permission="unknown",
        ai_processing_permission="granted",
        recording_permission="granted",
    )
    assert result.allowed is False
    assert any("not been recorded" in reason for reason in result.block_reasons)


def test_do_not_contact_overrides_granted_permissions():
    result = evaluate_call_eligibility(
        do_not_contact=True,
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="granted",
    )
    assert result.allowed is False
    assert any("Do Not Contact" in reason for reason in result.block_reasons)


def test_garbage_permission_value_fails_closed():
    result = evaluate_call_eligibility(
        do_not_contact=False,
        contact_permission="yes-please",
        ai_processing_permission="granted",
        recording_permission="granted",
    )
    assert result.allowed is False


def test_application_status_do_not_contact_blocks():
    result = evaluate_call_eligibility(
        do_not_contact=False,
        contact_permission="granted",
        ai_processing_permission="granted",
        recording_permission="granted",
        application_status="do_not_contact",
    )
    assert result.allowed is False


def test_recording_message_is_explicit():
    assert "declined recording permission" in recording_message("denied", False)
    assert "not recorded" in recording_message("unknown", False)
    assert "placeholder file" in recording_message("granted", True)
