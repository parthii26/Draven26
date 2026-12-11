"""Keep the consent-gate secret out of access logs.

The gate authenticates Vobiz's DTMF callback with a per-call secret in the URL path,
because Vobiz fetches a fixed URL per call and offers no way to attach a header or a
body field to that fetch. A path segment is therefore the only carrier available.

The cost is that the secret is part of the request line, and the request line is
what every HTTP server logs by default. Uvicorn writes::

    INFO: 127.0.0.1 - "GET /api/telephony/vobiz/consent/{uuid}/{secret}/prompt ..."

This middleware runs before routing and replaces the secret segment with a stable
redaction marker in ``scope["path"]``, ``scope["raw_path"]`` and ``scope["query_string"]``,
so anything downstream that logs the request — uvicorn's access logger, a future
exception reporter, a tracing hook — records the redacted form. The route itself keeps
working: :mod:`app.api.routes.telephony` no longer takes the secret from the path
parameter, it takes it from the ``X-Draven-Gate-Secret`` header that this middleware
extracts and adds while the original value is still available.

Two independent things had to be true for this to be worth doing:

* The redaction must not break the callback. It does not, because the header carries
  the secret and the route reads it from there.
* The redaction must not weaken the check. It does not, because the secret still has
  to match the value committed before the dial; removing it from the log changes who
  can read it, not who can use it.

What this does not protect
--------------------------
The secret is still in the URL that Vobiz fetches, so it is visible to Vobiz and to
anyone who can observe that request. That is inherent to URL-borne authentication.
The mitigation is scope: one call, one purpose, rotated per call, useless after the
call reaches a terminal decision.
"""

from __future__ import annotations

import re
from collections.abc import MutableMapping

#: The header the middleware adds so the route can authenticate without the path.
GATE_SECRET_HEADER = "x-draven-gate-secret"

#: Path prefix owned by the consent gate. Nothing else is rewritten.
_GATE_PREFIX = "/api/telephony/vobiz/consent/"

#: ``/consent/{uuid}/{secret}/{prompt|decision|hangup}``
_GATE_PATH = re.compile(
    r"(?P<head>/api/telephony/vobiz/consent/(?P<uuid>[^/]+))/"
    r"(?P<secret>[^/]+)"
    r"(?P<tail>/(?:prompt|decision|hangup))"
)

_REDACTED = "[redacted]"


def redact_gate_path(path: str) -> str:
    """Return ``path`` with the gate secret segment replaced.

    Public and pure so the property is testable without a request.
    """
    return _GATE_PATH.sub(lambda m: f"{m.group('head')}/{_REDACTED}{m.group('tail')}", path)


def extract_gate_secret(path: str) -> str | None:
    """Return the secret carried by ``path``, or ``None`` if it is not a gate path."""
    match = _GATE_PATH.fullmatch(path)
    return match.group("secret") if match else None


class ConsentSecretRedactionMiddleware:
    """ASGI middleware: lift the gate secret into a header, redact it from the path."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope: MutableMapping, receive, send) -> None:
        if scope.get("type") == "http":
            path = scope.get("path") or ""
            if path.startswith(_GATE_PREFIX):
                secret = extract_gate_secret(path)
                if secret is not None:
                    redacted = redact_gate_path(path)
                    scope["path"] = redacted
                    scope["raw_path"] = redacted.encode("latin-1")
                    # The secret is not expected in the query string; scrub it there
                    # too in case a client mirrors it, so no route is a leak path.
                    query = scope.get("query_string") or b""
                    if secret.encode() in query:
                        scope["query_string"] = query.replace(secret.encode(), _REDACTED.encode())
                    # Hand the real value to the route. ``headers`` is a list of
                    # (name, value) byte pairs; append rather than replace so a
                    # client-supplied header of the same name cannot win.
                    headers = [
                        (k, v)
                        for (k, v) in scope.get("headers", [])
                        if k.lower() != GATE_SECRET_HEADER.encode()
                    ]
                    headers.append((GATE_SECRET_HEADER.encode(), secret.encode()))
                    scope["headers"] = headers
        await self.app(scope, receive, send)


__all__ = [
    "GATE_SECRET_HEADER",
    "ConsentSecretRedactionMiddleware",
    "extract_gate_secret",
    "redact_gate_path",
]
