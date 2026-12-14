"""Enforce Dograh's three configuration layers, and prove the enforcement works.

Dograh separates provider configuration into three layers, and the separation is
not a convention — pydantic rejects a violation at validation time:

===============  =========================================  ================
Layer            Holds                                      Forbids
===============  =========================================  ================
A. connection    ``api_key``, ``base_url``                  —
B. model config  model, voice, language, temperature        credential, URL
C. workflow      ``provider_connection_uuid`` + settings    credential, URL
===============  =========================================  ================

The enforcement lives in ``ServiceSettings.reject_connection_fields``, which
raises when a settings dict contains any of ``CREDENTIAL_FIELDS`` or
``CONNECTION_FIELDS``. Verified from ``api/schemas/model_connections.py``::

    CREDENTIAL_FIELDS = frozenset(
        {"api_key", "credentials", "aws_access_key", "aws_secret_key",
         "aws_session_token"}
    )
    CONNECTION_FIELDS = frozenset(
        {"base_url", "endpoint", "project_id", "location", "aws_region",
         "region", "api_version", "group_id", "bill_to"}
    )

**Why this module exists on top of that.** ``provider_stack`` already emits the
three layers and checks them with ``cross_layer_problems``. What it did not have
was a *validator* that refuses to hand back a payload at all — an emitter that
reports problems and then returns the broken payload relies on every caller
checking a list. This module wraps the emitters so the failure is an exception
at the point of construction, which is the only version that cannot be ignored.

**The allowlist, not a blocklist.** Rejecting known-bad keys catches today's
mistake and misses tomorrow's. Every emitted key is checked against a explicit
allowlist read from the pydantic field sets, so a new field cannot be emitted
until someone adds it here deliberately.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

#: Layer A / B / C, named so error messages say which one was violated.
LAYER_CONNECTION = "A:provider_connection"
LAYER_MODEL = "B:model_configuration"
LAYER_WORKFLOW = "C:workflow_override"

#: Verified from ``api/schemas/model_connections.py``. Any of these appearing in
#: a Layer B or C ``settings`` dict is rejected by Dograh itself.
CREDENTIAL_FIELDS: frozenset[str] = frozenset(
    {"api_key", "credentials", "aws_access_key", "aws_secret_key", "aws_session_token"}
)
CONNECTION_FIELDS: frozenset[str] = frozenset(
    {
        "base_url",
        "endpoint",
        "project_id",
        "location",
        "aws_region",
        "region",
        "api_version",
        "group_id",
        "bill_to",
    }
)

#: ``provider`` is also rejected by ``ServiceSettings`` — it lives on the
#: connection, not in the settings, because a settings dict that names its own
#: provider could disagree with the connection it is attached to.
PROVIDER_IDENTITY_FIELDS: frozenset[str] = frozenset({"provider"})

#: The union a settings layer may never contain.
FORBIDDEN_IN_SETTINGS: frozenset[str] = (
    CREDENTIAL_FIELDS | CONNECTION_FIELDS | PROVIDER_IDENTITY_FIELDS
)

#: Every setting key Draven is allowed to emit, per role. Read from the pydantic
#: configuration classes via ``provider_stack.SETTINGS_KEYS``; duplicated in
#: spirit here so an unknown key is a hard error rather than a silent extra.
ALLOWED_SETTINGS: dict[str, frozenset[str]] = {
    "stt": frozenset(
        {
            "model",
            "language",
            "endpointing_ms",
            "language_hints",
            "eot_threshold",
            "eager_eot_threshold",
            "eot_timeout_ms",
        }
    ),
    "llm": frozenset({"model", "temperature"}),
    "tts": frozenset({"model", "voice", "language", "speed"}),
}

#: Every key a ``provider_connections`` row may carry.
ALLOWED_CONNECTION_KEYS: frozenset[str] = frozenset(
    {"provider", "name", "credentials", "connection_settings"}
)


class ConfigLayerError(ValueError):
    """A configuration violates the layer split.

    A ``ValueError`` subclass rather than a bespoke exception so a caller that
    already handles validation failures keeps working, and so a test can assert
    on the layer name in the message.
    """

    def __init__(self, layer: str, problems: list[str]) -> None:
        self.layer = layer
        self.problems = problems
        super().__init__(f"{layer}: " + "; ".join(problems))


@dataclass
class LayerReport:
    """What was checked, so a caller can show it rather than asserting "valid"."""

    layers_checked: list[str] = field(default_factory=list)
    keys_checked: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def raise_if_invalid(self) -> None:
        if self.problems:
            raise ConfigLayerError("configuration", self.problems)


# --------------------------------------------------------------------------- #
# Validators
# --------------------------------------------------------------------------- #
def _check_settings(role: str, settings: Mapping[str, Any], layer: str) -> list[str]:
    """Reject credentials, connection fields and unknown keys in a settings map."""
    problems: list[str] = []
    keys = set(settings)

    forbidden = keys & FORBIDDEN_IN_SETTINGS
    if forbidden:
        problems.append(
            f"{layer} {role}.settings contains {sorted(forbidden)}, which Dograh's "
            "ServiceSettings.reject_connection_fields refuses"
        )

    unknown = keys - ALLOWED_SETTINGS.get(role, frozenset())
    if unknown:
        problems.append(
            f"{layer} {role}.settings contains unverified keys {sorted(unknown)}; "
            f"allowed for {role}: {sorted(ALLOWED_SETTINGS.get(role, ()))}"
        )

    # A value that *looks* like a secret is a secret, whatever the key is
    # called. This catches `{"model": "sk-live-..."}` — a copy-paste accident
    # that a key-name check alone would wave through.
    for key, value in settings.items():
        if isinstance(value, str) and _looks_like_secret(value):
            problems.append(
                f"{layer} {role}.settings[{key!r}] looks like a credential; "
                "settings must not carry secrets under any key name"
            )
    return problems


def _looks_like_secret(value: str) -> bool:
    """Heuristic for a credential pasted into an ordinary field.

    Deliberately conservative: it matches vendor key prefixes and long
    high-entropy strings, not anything merely unusual. A false positive here
    blocks a valid configuration, so the patterns are kept narrow.
    """
    prefixes = (
        "sk-",
        "sk_live_",
        "sk_test_",
        "dg_",
        "gsk_",
        "pk_",
        "Bearer ",
        "eyJ",  # a JWT header in base64
    )
    if value.startswith(prefixes):
        return True
    if " " in value:
        return False
    # A 40+ character unbroken token with mixed character classes.
    if len(value) >= 40:
        has_digit = any(c.isdigit() for c in value)
        has_alpha = any(c.isalpha() for c in value)
        return has_digit and has_alpha
    return False


def _validate_realtime_configuration(report: LayerReport, configuration: Mapping[str, Any]) -> None:
    """Validate a Layer B payload in ``realtime`` mode (M3.2, Gemini Live).

    Realtime mode is structurally different from pipeline mode: there is no separate
    STT, LLM or TTS, because one speech-to-speech model does all three. So the checks
    are inverted — the pipeline sections must be *absent*, not merely valid, because
    a payload carrying both modes is ambiguous and Dograh would pick one silently.

    The provider values are checked against
    :mod:`app.adapters.gemini_realtime`, which was derived from Dograh 1.54.0's source,
    so a typo or an unsupported language fails here rather than at first call.
    """
    from app.adapters import gemini_realtime as gem

    for role in ("stt", "llm", "tts"):
        if role in configuration:
            report.problems.append(
                f"realtime mode must not carry a '{role}' section: a speech-to-speech "
                f"model supplies it, and a payload with both is ambiguous"
            )

    section = configuration.get("realtime")
    if not isinstance(section, Mapping):
        report.problems.append("realtime section is missing or not a mapping")
        return

    stray = set(section) - {"settings"}
    if stray:
        report.problems.append(
            f"{LAYER_MODEL} realtime has keys {sorted(stray)} outside 'settings'"
        )
    settings = section.get("settings")
    if not isinstance(settings, Mapping):
        report.problems.append("realtime.settings is missing or not a mapping")
        return

    report.keys_checked += len(settings)
    allowed = {"provider", "model", "voice", "language"}
    unknown = set(settings) - allowed
    if unknown:
        report.problems.append(
            f"{LAYER_MODEL} realtime has fields Dograh 1.54.0 does not accept: {sorted(unknown)}"
        )
    for key, expected in gem.CONTRACT.model_settings.items():
        actual = settings.get(key)
        if actual != expected:
            report.problems.append(
                f"{LAYER_MODEL} realtime {key} must be {expected!r}; got {actual!r}"
            )
    # The language guard is separate from the equality check above, because the
    # tempting wrong value ('en-IN') is the one worth naming explicitly in the error.

    if isinstance(settings.get("language"), str):
        from app.adapters.gemini_realtime import (
            _validate_language as _validate_realtime_language,
            english_only_screening_ok,
        )

        problem = _validate_realtime_language(settings["language"])
        if problem:
            report.problems.append(problem)
        # Draven screens in English only. A non-English primary subtag would relax
        # that, so it is rejected here rather than discovered from a transcript.
        if not english_only_screening_ok(settings["language"]):
            report.problems.append(
                f"realtime language {settings['language']!r} is not English; the "
                "screening conversation is English-only ('en-IN' qualifies)."
            )


def validate_model_configuration(configuration: Mapping[str, Any]) -> LayerReport:
    """Validate a Layer B payload before it is stored.

    Two modes are accepted: ``pipeline`` (Deepgram → Groq → Sarvam, the M2.8 stack) and
    ``realtime`` (Gemini Live speech-to-speech, M3.2). Anything else is rejected.
    """
    report = LayerReport()
    report.layers_checked.append(LAYER_MODEL)

    mode = configuration.get("mode")
    if mode == "realtime":
        if configuration.get("version") != 3:
            report.problems.append(
                f"version must be 3 (ModelConfigurationSpec declares "
                f"Literal[3]); got {configuration.get('version')!r}"
            )
        top_level = set(configuration) - {"version", "mode", "realtime"}
        if top_level:
            report.problems.append(
                f"{LAYER_MODEL} has unverified top-level keys {sorted(top_level)}"
            )
        _validate_realtime_configuration(report, configuration)
        return report

    if mode != "pipeline":
        report.problems.append(
            f"mode must be 'pipeline' or 'realtime'; got {mode!r}. In pipeline mode "
            "ModelConfigurationSpec requires stt, llm and tts; in realtime mode it "
            "requires a single 'realtime' section and none of those three."
        )
    if configuration.get("version") != 3:
        report.problems.append(
            f"version must be 3 (ModelConfigurationSpec declares "
            f"Literal[3]); got {configuration.get('version')!r}"
        )

    for role in ("stt", "llm", "tts"):
        section = configuration.get(role)
        if not isinstance(section, Mapping):
            report.problems.append(f"{role} section is missing or not a mapping")
            continue
        stray = set(section) - {"settings"}
        if stray:
            report.problems.append(
                f"{LAYER_MODEL} {role} has keys {sorted(stray)} outside 'settings'"
            )
        settings = section.get("settings")
        if not isinstance(settings, Mapping):
            report.problems.append(f"{role}.settings is missing or not a mapping")
            continue
        report.keys_checked += len(settings)
        report.problems.extend(_check_settings(role, settings, LAYER_MODEL))

    top_level = set(configuration) - {"version", "mode", "stt", "llm", "tts"}
    if top_level:
        report.problems.append(f"{LAYER_MODEL} has unverified top-level keys {sorted(top_level)}")
    return report


def validate_workflow_override(override: Mapping[str, Any]) -> LayerReport:
    """Validate a Layer C payload before it is attached to a workflow."""
    report = LayerReport()
    report.layers_checked.append(LAYER_WORKFLOW)

    if override.get("mode") != "pipeline":
        report.problems.append("override mode must be 'pipeline'")

    for role in ("stt", "llm", "tts"):
        section = override.get(role)
        if not isinstance(section, Mapping):
            report.problems.append(f"{role} is missing or not a mapping")
            continue
        stray = set(section) - {"provider_connection_uuid", "settings"}
        if stray:
            report.problems.append(
                f"{LAYER_WORKFLOW} {role} has keys {sorted(stray)}; only "
                "'provider_connection_uuid' and 'settings' are permitted"
            )
        uuid_value = section.get("provider_connection_uuid")
        if not isinstance(uuid_value, str) or not uuid_value.strip():
            report.problems.append(
                f"{role}.provider_connection_uuid is required: a workflow override "
                "selects a connection rather than carrying credentials"
            )
        elif not _is_uuid_or_placeholder(uuid_value):
            report.problems.append(
                f"{role}.provider_connection_uuid {uuid_value!r} is neither a UUID "
                "nor an angle-bracketed placeholder"
            )
        settings = section.get("settings", {})
        if not isinstance(settings, Mapping):
            report.problems.append(f"{role}.settings is not a mapping")
            continue
        report.keys_checked += len(settings)
        report.problems.extend(_check_settings(role, settings, LAYER_WORKFLOW))
    return report


def _is_uuid_or_placeholder(value: str) -> bool:
    """Accept a real UUID or a ``<PLACEHOLDER>``; reject anything else.

    A placeholder is allowed because this milestone commits configuration that
    has no connection to point at yet, and pretending otherwise would mean
    committing a fake UUID that looks live.
    """
    import re

    stripped = value.strip()
    if stripped.startswith("<") and stripped.endswith(">"):
        return True
    return bool(
        re.fullmatch(
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
            stripped,
        )
    )


def validate_connection(spec: Mapping[str, Any], provider: str) -> LayerReport:
    """Validate a Layer A payload: the only layer that may carry a secret."""
    report = LayerReport()
    report.layers_checked.append(LAYER_CONNECTION)

    unknown = set(spec) - ALLOWED_CONNECTION_KEYS
    if unknown:
        report.problems.append(f"{LAYER_CONNECTION} has unverified keys {sorted(unknown)}")
    if spec.get("provider") != provider:
        report.problems.append(
            f"{LAYER_CONNECTION} provider {spec.get('provider')!r} does not match "
            f"the connection key {provider!r}"
        )

    credentials = spec.get("credentials")
    if not isinstance(credentials, Mapping):
        report.problems.append(f"{provider} credentials must be a mapping")
    else:
        report.keys_checked += len(credentials)
        # Only `api_key` is a credential for all three providers, verified from
        # each configuration class's field set.
        allowed = {"api_key"}
        bad = set(credentials) - allowed
        if bad:
            report.problems.append(f"{provider} credentials has unsupported keys {sorted(bad)}")
        for value in credentials.values():
            if isinstance(value, str) and "***" in value:
                # Dograh rejects these itself; catching it here gives a clearer
                # error than "incomplete or invalid".
                report.problems.append(
                    f"{provider} credentials contain a masked value; a masked key "
                    "cannot be re-submitted as a real one"
                )

    connection_settings = spec.get("connection_settings", {})
    if not isinstance(connection_settings, Mapping):
        report.problems.append(f"{provider} connection_settings must be a mapping")
    else:
        report.keys_checked += len(connection_settings)
        allowed_conn = {"base_url"} if provider == "deepgram" else set()
        bad = set(connection_settings) - allowed_conn
        if bad:
            report.problems.append(
                f"{provider} connection_settings has unsupported keys {sorted(bad)}"
            )
    return report


# --------------------------------------------------------------------------- #
# The gate
# --------------------------------------------------------------------------- #
@dataclass
class ValidatedConfiguration:
    """A configuration that has passed every layer check.

    Holding the three payloads together and constructing them only through
    :func:`build_validated_configuration` means a caller cannot accidentally get
    layer A's secrets into layer B: the constructor refuses.
    """

    connection: dict[str, dict]
    model_configuration: dict[str, Any]
    workflow_override: dict[str, Any]

    def assert_layer_separation(self) -> None:
        """Belt and braces: re-check the three payloads are clean."""
        problems: list[str] = []
        for role in ("stt", "llm", "tts"):
            for label, payload in (
                (LAYER_MODEL, self.model_configuration),
                (LAYER_WORKFLOW, self.workflow_override.get("model_configuration_override", {})),
            ):
                section = payload.get(role, {})
                settings = section.get("settings", {}) if isinstance(section, Mapping) else {}
                if set(settings) & FORBIDDEN_IN_SETTINGS:
                    problems.append(f"{label} {role} settings carry a forbidden key")
        if problems:
            raise ConfigLayerError("layer_separation", problems)


def build_validated_configuration(stack: Any) -> ValidatedConfiguration:
    """Run every layer validator over ``stack``'s emitters and return them.

    ``stack`` is a :class:`app.adapters.provider_stack.ProviderStack`. Passing it
    in rather than importing it keeps this module free of a cycle.
    """
    connections = stack.connection_spec()
    model_configuration = stack.to_dograh_configuration()
    override = stack.to_workflow_override()["model_configuration_override"]

    problems: list[str] = []

    for provider, spec in connections.items():
        problems.extend(validate_connection(spec, provider).problems)

    model_report = validate_model_configuration(model_configuration)
    problems.extend(model_report.problems)

    override_report = validate_workflow_override(override)
    problems.extend(override_report.problems)

    if problems:
        raise ConfigLayerError("configuration", problems)

    validated = ValidatedConfiguration(
        connection=connections,
        model_configuration=model_configuration,
        workflow_override={"model_configuration_override": override},
    )
    validated.assert_layer_separation()
    return validated


__all__ = [
    "ALLOWED_CONNECTION_KEYS",
    "ALLOWED_SETTINGS",
    "CONNECTION_FIELDS",
    "CREDENTIAL_FIELDS",
    "ConfigLayerError",
    "FORBIDDEN_IN_SETTINGS",
    "LAYER_CONNECTION",
    "LAYER_MODEL",
    "LAYER_WORKFLOW",
    "LayerReport",
    "PROVIDER_IDENTITY_FIELDS",
    "ValidatedConfiguration",
    "build_validated_configuration",
    "validate_connection",
    "validate_model_configuration",
    "validate_workflow_override",
]
