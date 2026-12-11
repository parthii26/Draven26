"""One definition of "this value is a secret", used everywhere.

Before this module the project had three redaction rules that disagreed:

* ``adapters/dograh_boundary.py`` matched ``token|secret|key|password|signature|credential|authorization``
* ``services/events.py`` matched ``token|secret|key|password|authorization`` — **no** ``signature``, **no** ``credential``
* ``services/audit.py`` matched ``password|token|secret|api_key`` only, as exact field names

Divergence like that is not a style problem. It means the same payload is
redacted on one path and stored verbatim on another, and which one you get
depends on which route the data happened to travel. The fix is not to make the
three lists agree by hand — that decays again the next time someone adds a key —
but to have one predicate and call it from all three.

**What redacts, and what does not.** The rule is deliberately blunt: any key
whose name *contains* one of the markers is treated as secret, because a false
positive costs a `***` in a log and a false negative costs a credential in a
database dump. Values are replaced, not truncated — a prefix of a valid key is
still a partial key, and truncation has leaked credentials before.

**What this cannot see.** A secret that arrives under a name with no matching
marker (``"value"``, ``"header"``) is not caught. This is a safety net for
accidental logging, not a substitute for not-logging.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

#: Substrings that mark a *key name* as secret-bearing. Sorted for readability;
#: order has no semantic meaning since every marker is tried.
SECRET_MARKERS: tuple[str, ...] = (
    "api_key",
    "apikey",
    # The header Dograh itself uses is `X-API-Key`, which normalises to this. It
    # was the one secret-shaped name the first marker list missed, and it is the
    # single most likely header to be logged by an HTTP client.
    "api-key",
    "authorization",
    "auth_token",
    "bearer",
    "credential",
    "password",
    "passwd",
    "private_key",
    "secret",
    "session_token",
    "signature",
    "token",
)

#: Compiled alternation over :data:`SECRET_MARKERS`. ``key`` alone is
#: intentionally *not* a marker: it would redact ``keyterm``, ``key_frame`` and
#: the LLM keyterm settings, which are ordinary configuration.
SECRET_PATTERN = re.compile(
    "|".join(re.escape(m) for m in sorted(SECRET_MARKERS, key=len, reverse=True)),
    re.IGNORECASE,
)

#: Backwards-compatible alias for the private name the pattern had before it was
#: shared. Kept so existing call sites and tests keep working.
_SECRET_RE = SECRET_PATTERN

#: What a redacted value becomes. A fixed string, not a masked prefix.
REDACTED = "***"

#: Stand-in for a non-scalar value that cannot be meaningfully serialised.
OMITTED = "<omitted>"

#: Field names that are always secret regardless of marker matching, so that a
#: rename cannot quietly un-redact them.
ALWAYS_SECRET_FIELDS: frozenset[str] = frozenset(
    {
        "api_key",
        "credentials",
        "credential_data",
        "password",
        "dograh_api_key",
        "dograh_webhook_secret",
    }
)


def is_secret_key(key: object) -> bool:
    """Whether a field name should be treated as carrying a secret."""
    name = str(key)
    if name.lower() in ALWAYS_SECRET_FIELDS:
        return True
    return SECRET_PATTERN.search(name) is not None


def redact_value(value: Any) -> Any:
    """Replace a secret value with :data:`REDACTED`, keeping the shape."""
    if isinstance(value, (list, tuple)):
        # A credential pool is a list; its length is not itself a secret but its
        # contents are, and an empty result would misreport "no pool".
        return [REDACTED for _ in value]
    return REDACTED


def redact_mapping(payload: Mapping[Any, Any], *, depth: int = 0) -> dict[str, Any]:
    """Return a copy of ``payload`` with secrets replaced.

    Recurses into nested mappings so a credential nested under
    ``{"tts": {"api_key": ...}}`` is caught, which a top-level scan misses.

    Non-scalar leaves are replaced with :data:`OMITTED` rather than passed
    through: a bytes object or a model instance that reaches a log line is how
    an unplanned serialisation dumps something unexpected.
    """
    if depth > 8:  # a self-referential payload should not hang a log call
        return {"<truncated>": "nested too deeply"}
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if is_secret_key(key):
            out[str(key)] = redact_value(value)
        elif isinstance(value, Mapping):
            out[str(key)] = redact_mapping(value, depth=depth + 1)
        elif isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value
        elif isinstance(value, (list, tuple)):
            out[str(key)] = [
                redact_mapping(item, depth=depth + 1)
                if isinstance(item, Mapping)
                else (
                    item if isinstance(item, (str, int, float, bool)) or item is None else OMITTED
                )
                for item in value
            ]
        else:
            out[str(key)] = OMITTED
    return out


def scrub_text(text: str, secrets: Iterable[str]) -> str:
    """Remove every occurrence of each known secret from a string.

    Used for exception messages and log lines, where the secret may have been
    interpolated into free text rather than sitting in a dict under a marker.
    Callers pass the actual secret values they hold; this cannot discover them.

    Short values are ignored: scrubbing a 1–3 character "secret" would replace
    ordinary words throughout the message and hide the real content for no
    security benefit, since such a value is not a plausible credential.
    """
    scrubbed = text
    for secret in secrets:
        if secret and len(secret) >= 8:
            scrubbed = scrubbed.replace(secret, REDACTED)
    return scrubbed


def secret_value(value: object) -> str:
    """Read the plaintext out of a ``SecretStr``, or accept a plain string.

    ``pydantic.SecretStr`` is a *rendering* control: it masks a value in
    ``repr``/``str``/``model_dump`` so an accidental log line cannot leak it. It
    is not a runtime type contract at every boundary, and treating it as one
    makes the code brittle in exactly the situation it is most likely to be
    bypassed — a test or an operator setting the value programmatically
    (``settings.dograh_api_key = "..."``), which skips validation entirely.

    So consumers ask for the value through this function. A missing value is the
    empty string, never ``None``, because every caller then compares it to ""
    and ``None == ""`` is the kind of false negative that disables an auth check.
    """
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        return str(getter())
    return str(value)


def assert_no_secret_leak(rendered: str, secrets: Iterable[str]) -> None:
    """Raise if any known secret appears in ``rendered``.

    Defined here so the tests that check "this string never contains a key" all
    check it the same way, rather than each re-implementing a substring test.
    """
    for secret in secrets:
        if secret and secret in rendered:
            raise AssertionError(
                "a credential appeared in rendered output; "
                "this output must be redacted before it is shown or logged"
            )


__all__ = [
    "ALWAYS_SECRET_FIELDS",
    "OMITTED",
    "REDACTED",
    "SECRET_MARKERS",
    "SECRET_PATTERN",
    "assert_no_secret_leak",
    "is_secret_key",
    "redact_mapping",
    "redact_value",
    "scrub_text",
    "secret_value",
]
