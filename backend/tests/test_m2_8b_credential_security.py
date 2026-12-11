"""Credentials must not reach a log, a response, a repr, or a database column.

Three separate controls are tested here, because they fail independently:

1. **Redaction** (:mod:`app.utils.redaction`) — one predicate, and the paths that
   use it agree.
2. **Rendering** (``SecretStr`` on settings) — an accidental ``print(settings)``
   must not be enough to leak.
3. **Exposure** (API surface) — no route returns a credential, and the provider
   stack is not wired into any response.
"""

from __future__ import annotations

import json

import pytest
from pydantic import SecretStr

from app.utils.redaction import (
    ALWAYS_SECRET_FIELDS,
    REDACTED,
    SECRET_MARKERS,
    assert_no_secret_leak,
    is_secret_key,
    redact_mapping,
    scrub_text,
    secret_value,
)

#: A canary that must never appear in any output. Shaped like a real key so a
#: naive prefix check in production code would also catch it.
CANARY = "sk-live-CANARY-0123456789abcdefghijklmnop"


# --------------------------------------------------------------------------- #
# One predicate, used everywhere
# --------------------------------------------------------------------------- #
class TestSecretPredicate:
    @pytest.mark.parametrize(
        "name",
        [
            "api_key",
            "API_KEY",
            "Authorization",
            "x-api-key",
            "token",
            "access_token",
            "signature",
            "credential",
            "password",
            "secret",
            "dograh_api_key",
            "session_token",
        ],
    )
    def test_secret_shaped_names_are_detected(self, name):
        assert is_secret_key(name)

    @pytest.mark.parametrize(
        "name",
        [
            "model",
            "voice",
            "language",
            "temperature",
            "call_id",
            "status",
            "keyterm",
            "keyframes",
            "candidate_name",
            "download_url",
        ],
    )
    def test_ordinary_names_are_not_detected(self, name):
        # `keyterm` is the important one: the first shared-marker draft used a
        # bare "key" and would have redacted Deepgram's keyterm prompting config.
        assert not is_secret_key(name)

    def test_every_always_secret_field_is_detected(self):
        for name in ALWAYS_SECRET_FIELDS:
            assert is_secret_key(name)

    def test_markers_are_a_nonempty_tuple(self):
        assert SECRET_MARKERS and all(isinstance(m, str) for m in SECRET_MARKERS)


# --------------------------------------------------------------------------- #
# Redaction
# --------------------------------------------------------------------------- #
class TestRedaction:
    def test_a_credential_is_replaced_not_truncated(self):
        # A prefix of a key is still a partial key.
        out = redact_mapping({"api_key": CANARY})
        assert out["api_key"] == REDACTED
        assert CANARY[:10] not in json.dumps(out)

    def test_nested_credentials_are_reached(self):
        # The prior events.py implementation only scanned top-level keys.
        payload = {"tts": {"sarvam": {"api_key": CANARY}}, "id": 1}
        out = redact_mapping(payload)
        assert out["tts"]["sarvam"]["api_key"] == REDACTED
        assert CANARY not in json.dumps(out)

    def test_a_credential_pool_is_masked_without_hiding_its_length(self):
        out = redact_mapping({"api_key": ["k1", "k2", "k3"]})
        assert out["api_key"] == [REDACTED, REDACTED, REDACTED]

    def test_non_scalar_values_are_omitted_not_serialised(self):
        class Opaque:
            secret = CANARY

        out = redact_mapping({"client": Opaque()})
        assert out["client"] == "<omitted>"

    def test_ordinary_fields_survive_intact(self):
        payload = {
            "model": "nova-3-general",
            "language": "en-IN",
            "count": 3,
            "flag": True,
            "missing": None,
        }
        assert redact_mapping(payload) == payload

    def test_a_deeply_nested_payload_does_not_hang(self):
        payload: dict = {}
        cursor = payload
        for _ in range(50):
            cursor["child"] = {}
            cursor = cursor["child"]
        # Must return, not recurse forever.
        assert isinstance(redact_mapping(payload), dict)

    def test_lists_of_mappings_are_redacted(self):
        out = redact_mapping({"items": [{"api_key": CANARY, "id": 1}]})
        assert out["items"][0]["api_key"] == REDACTED
        assert out["items"][0]["id"] == 1


class TestScrubText:
    def test_a_secret_is_removed_from_free_text(self):
        message = f"request failed with header X-API-Key: {CANARY}"
        assert CANARY not in scrub_text(message, [CANARY])

    def test_short_values_are_ignored(self):
        # Scrubbing a 3-character "secret" would replace ordinary words and hide
        # the message for no security benefit.
        assert scrub_text("the cat sat", ["cat"]) == "the cat sat"

    def test_empty_secret_list_is_a_no_op(self):
        assert scrub_text("hello", []) == "hello"


class TestAssertNoSecretLeak:
    def test_the_helper_catches_a_leak(self):
        with pytest.raises(AssertionError):
            assert_no_secret_leak(f"key={CANARY}", [CANARY])

    def test_the_helper_passes_clean_text(self):
        assert_no_secret_leak("key=***", [CANARY])


# --------------------------------------------------------------------------- #
# Settings rendering
# --------------------------------------------------------------------------- #
class TestSettingsDoNotRenderSecrets:
    @pytest.fixture
    def settings_with_secrets(self, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "dograh_api_key", SecretStr(CANARY), raising=False)
        monkeypatch.setattr(
            settings, "dograh_webhook_secret", SecretStr("whsec-CANARY"), raising=False
        )
        return settings

    def test_repr_does_not_leak(self, settings_with_secrets):
        assert CANARY not in repr(settings_with_secrets)

    def test_str_does_not_leak(self, settings_with_secrets):
        assert CANARY not in str(settings_with_secrets)

    def test_model_dump_does_not_leak(self, settings_with_secrets):
        assert CANARY not in str(settings_with_secrets.model_dump())

    def test_model_dump_json_does_not_leak(self, settings_with_secrets):
        assert CANARY not in settings_with_secrets.model_dump_json()

    def test_the_value_is_still_readable_through_the_accessor(self, settings_with_secrets):
        assert settings_with_secrets.dograh_api_key.get_secret_value() == CANARY

    def test_the_field_type_is_secretstr_not_str(self):
        # If this regresses to `str`, every test above passes for the wrong
        # reason (the monkeypatched value) while production leaks.
        from app.config import Settings

        assert Settings.model_fields["dograh_api_key"].annotation is SecretStr
        assert Settings.model_fields["dograh_webhook_secret"].annotation is SecretStr


class TestSecretValueHelper:
    def test_reads_a_secretstr(self):
        assert secret_value(SecretStr(CANARY)) == CANARY

    def test_accepts_a_plain_string(self):
        # A test or an operator setting the attribute directly bypasses pydantic,
        # so consumers must tolerate it rather than raising AttributeError.
        assert secret_value(CANARY) == CANARY

    def test_none_becomes_empty_string_not_none(self):
        # `None == ""` is False, and a comparison that quietly stops matching is
        # how an auth check gets disabled by an unset value.
        assert secret_value(None) == ""

    def test_empty_secretstr_stays_empty(self):
        assert secret_value(SecretStr("")) == ""


# --------------------------------------------------------------------------- #
# The API surface
# --------------------------------------------------------------------------- #
class TestNoApiResponseLeaks:
    def test_the_health_endpoint_carries_no_credential(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        body = response.text
        assert CANARY not in body
        for marker in ("api_key", "dograh_api_key", "webhook_secret", "credentials"):
            assert marker not in body, marker

    def test_the_health_endpoint_does_not_expose_provider_configuration(self, client):
        # The provider stack is a build-time artefact. It must not appear in an
        # API response, even for an operator.
        body = client.get("/api/health").text.lower()
        for marker in ("sarvam", "deepgram", "groq", "bulbul", "nova-3"):
            assert marker not in body, marker

    def test_no_route_returns_provider_credentials(self, client):
        for path in ("/api/health", "/api/calls", "/api/candidates", "/api/jobs"):
            response = client.get(path)
            if response.status_code == 200:
                assert CANARY not in response.text, path
                assert "sk-live" not in response.text, path

    def test_the_provider_stack_is_not_imported_by_any_route_module(self):
        # A static check, so this fails when someone wires it in rather than only
        # when they wire it in *and* leak it.
        import pathlib

        routes = pathlib.Path(__file__).resolve().parents[1] / "app" / "api"
        for path in routes.rglob("*.py"):
            source = path.read_text()
            for module in ("provider_stack", "provider_costs", "config_layers"):
                assert module not in source, f"{path} imports {module}"


# --------------------------------------------------------------------------- #
# The three historical redaction paths now agree
# --------------------------------------------------------------------------- #
class TestRedactionPathsAgree:
    """The audit found three implementations with different marker lists."""

    def test_events_and_boundary_agree_on_signature(self):
        from app.adapters.dograh_boundary import redact_payload
        from app.services.events import _safe_body

        payload = {"signature": "abc123", "credential": "xyz", "id": 1}
        boundary = redact_payload(payload)
        stored = _safe_body(payload)
        # Both must mask both keys. Previously events.py masked neither.
        assert boundary["signature"] != "abc123"
        assert stored["signature"] == REDACTED
        assert stored["credential"] == REDACTED

    def test_audit_redacts_signature_like_the_others(self):
        # audit.py used an exact-name set {password, token, secret, api_key} and
        # would have recorded a signature verbatim.
        from app.services.audit import _is_redacted

        assert _is_redacted("signature")
        assert _is_redacted("credential")
        assert _is_redacted("authorization")
        assert not _is_redacted("model")

    def test_the_boundary_still_matches_secrets_inside_values(self):
        # dograh_boundary inspects string *values* for markers, which is how a
        # signed URL is caught even under a neutral key like "download_url".
        from app.adapters.dograh_boundary import redact_payload

        payload = {"download_url": "https://x/y?token=abc123"}
        assert redact_payload(payload)["download_url"] != payload["download_url"]

    def test_keyterm_survives_the_boundary_redactor(self):
        # The regression the shared marker list was chosen to avoid.
        from app.adapters.dograh_boundary import redact_payload

        assert redact_payload({"keyterm": "Java"})["keyterm"] == "Java"
