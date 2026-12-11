"""The HTTP transport the Dograh adapter uses: one hardened client, no second path.

Design constraints that shaped this file
----------------------------------------
1. **No new dependency.** ``httpx`` is a *dev-only* requirement in this project
   (it exists for ``TestClient``). Pulling it into the runtime would change the
   deployment contract for a feature that may never be activated, so the client is
   built on the standard library, exactly as the transcript fetcher was.

2. **The URL is never assembled by the caller.** :class:`DograhHttpClient` is
   constructed with a base URL and exposes fixed operations. A caller passes path
   *segments*, which are validated and quoted by the boundary, so no code path can
   turn a provider-supplied string into an arbitrary destination.

3. **The key must not leak.** ``X-API-Key`` goes in a header and nowhere else: not
   in a URL, not in an error message, not in a log line. A dedicated test asserts
   the key never appears in an exception, a log record, or a ``repr``.

4. **Failures are categorised, not lumped together.** The adapter has to tell
   apart "the provider rejected this" (never retry), "the provider is busy"
   (retry), and "we do not know whether the call was placed" (reconcile, never
   re-dial). A single ``except Exception`` would collapse those distinctions and
   is the reason :class:`ProviderTransportError` carries ``retryable`` and
   ``status_code``.

What this module deliberately does **not** do
---------------------------------------------
It does not parse provider payloads, decide what a status means, or write to the
database. Those live in :mod:`app.adapters.dograh_boundary` and the reconciler.
This file only moves bytes and classifies what came back.
"""

from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

logger = logging.getLogger("draven.dograh_http")

#: Attempts for a transient failure, including the first. Matches the transcript
#: fetcher so a reader has one number to remember.
DEFAULT_MAX_ATTEMPTS = 3

#: Backoff between attempts, indexed by attempt number.
RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.25, 1.0)

#: Status codes worth retrying. A 4xx that is not a timeout is the caller's fault
#: and will not improve.
_TRANSIENT_STATUSES = frozenset({408, 425, 429})


class ProviderTransportError(Exception):
    """A request to the provider did not produce a usable response.

    ``retryable`` distinguishes "try again" from "this will never work".
    ``status_code`` is retained for the operator; it is never used to guess
    whether a call was placed — that decision belongs to the adapter, which knows
    which endpoint was called.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        retryable: bool = True,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.detail = detail


@dataclass
class ProviderResponse:
    """A decoded provider response."""

    status_code: int
    body: Mapping[str, Any] = field(default_factory=dict)
    #: Raw bytes, for diagnostics that must not be re-serialised.
    raw: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300


def _is_transient_status(status_code: int) -> bool:
    return status_code in _TRANSIENT_STATUSES or status_code >= 500


class DograhHttpClient:
    """A small, fixed-destination JSON client for the Dograh API.

    Every request goes to the configured origin. There is no redirect following:
    a 3xx is surfaced as an error, because a provider that suddenly redirects is
    either misconfigured or compromised, and following it would send the API key
    to a host nobody approved.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        timeout: float = 15.0,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        ca_file: Optional[str] = None,
    ) -> None:
        if not base_url:
            raise ValueError("DograhHttpClient requires a base URL.")
        parts = urlsplit(base_url.strip())
        if parts.scheme.lower() != "https":
            # Refused at construction rather than at request time: an API key on a
            # plaintext connection is compromised the moment it is sent.
            raise ValueError(
                "The Dograh base URL must use https:// — the API key would "
                "otherwise travel in plaintext."
            )
        if not parts.hostname:
            raise ValueError("The Dograh base URL has no host.")
        if parts.query or parts.fragment:
            raise ValueError("The Dograh base URL must not carry a query or fragment.")

        self._scheme = parts.scheme.lower()
        self._host = parts.hostname
        self._port = parts.port or 443
        # Everything after the origin, without a trailing slash, so joining a path
        # cannot produce '//'.
        self._base_path = (parts.path or "").rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._max_attempts = max(1, int(max_attempts))
        self._ca_file = ca_file

    # ------------------------------------------------------------------ #
    # Introspection (never includes the key)
    # ------------------------------------------------------------------ #
    @property
    def origin(self) -> str:
        return f"{self._scheme}://{self._host}:{self._port}{self._base_path}"

    def __repr__(self) -> str:  # pragma: no cover - trivial
        # Deliberately excludes the API key. A stray repr() in a log or a test
        # failure message must not be enough to leak a credential.
        return f"DograhHttpClient(origin={self.origin!r}, configured={bool(self._api_key)})"

    # ------------------------------------------------------------------ #
    # Requests
    # ------------------------------------------------------------------ #
    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Draven/dograh-adapter",
        }
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        return headers

    def _request_once(
        self, method: str, path: str, body: Optional[Mapping[str, Any]]
    ) -> ProviderResponse:
        """One attempt. No retry, no redirect following."""
        if not path.startswith("/"):
            raise ValueError("Provider paths must be absolute and start with '/'.")

        payload = (
            json.dumps(dict(body)).encode("utf-8") if body is not None else None
        )

        context = ssl.create_default_context(cafile=self._ca_file)
        connection = http.client.HTTPSConnection(
            self._host, self._port, timeout=self._timeout, context=context
        )
        try:
            connection.request(
                method, f"{self._base_path}{path}", body=payload, headers=self._headers()
            )
            response = connection.getresponse()
            raw = response.read()
            status = response.status
        finally:
            connection.close()

        if 300 <= status < 400:
            # Never followed. Reported as a hard failure; the redirect target is
            # not even recorded in detail, because it may contain the API key.
            raise ProviderTransportError(
                "The provider answered with a redirect, which is not followed.",
                status_code=status,
                retryable=False,
                # The Location header is deliberately not recorded: a
                # provider that echoes the request may put the key in it.
                detail=f"redirect:{status}",
            )

        decoded: Mapping[str, Any] = {}
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
            except (ValueError, TypeError):
                # A body that is not JSON is a provider fault, not a transport
                # one. It is not retried: a broken payload will still be broken.
                # `from None`: the JSONDecodeError's message can quote a fragment
                # of the provider body, which may contain call data. The
                # replacement error is complete on its own.
                raise ProviderTransportError(
                    "The provider response was not valid JSON.",
                    status_code=status,
                    retryable=False,
                    detail=f"invalid_json:{status}",
                ) from None
            if isinstance(parsed, Mapping):
                decoded = parsed
            else:
                raise ProviderTransportError(
                    "The provider response was not a JSON object.",
                    status_code=status,
                    retryable=False,
                    detail=f"json_shape:{status}",
                )

        return ProviderResponse(status_code=status, body=decoded, raw=raw)

    def request(
        self, method: str, path: str, *, body: Optional[Mapping[str, Any]] = None
    ) -> ProviderResponse:
        """Perform a request, retrying only transient failures.

        Returns the response for any status, including 4xx: interpreting it is the
        adapter's job, and a 404 from a run-details lookup means something
        different from a 404 on a trigger.
        """
        attempt = 0
        last: Optional[ProviderTransportError] = None

        while attempt < self._max_attempts:
            attempt += 1
            try:
                response = self._request_once(method, path, body)
            except ProviderTransportError as exc:
                if not exc.retryable or attempt >= self._max_attempts:
                    raise
                last = exc
                logger.warning(
                    "Provider request %s %s failed (%s); retrying",
                    method,
                    # The path is safe to log: it contains identifiers, never the
                    # key, and never a query string (callers never pass one).
                    path,
                    exc.detail or "transport",
                )
                time.sleep(
                    RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                )
                continue
            except (socket.timeout, TimeoutError) as exc:
                last = ProviderTransportError(
                    "The provider did not respond in time.",
                    retryable=True,
                    detail="timeout",
                )
                if attempt >= self._max_attempts:
                    raise last from exc
                time.sleep(
                    RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                )
                continue
            except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
                last = ProviderTransportError(
                    "The provider could not be reached.",
                    retryable=True,
                    detail=f"network:{type(exc).__name__}",
                )
                if attempt >= self._max_attempts:
                    raise last from exc
                time.sleep(
                    RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                )
                continue

            if _is_transient_status(response.status_code):
                last = ProviderTransportError(
                    "The provider is temporarily unavailable.",
                    status_code=response.status_code,
                    retryable=True,
                    detail=f"status:{response.status_code}",
                )
                if attempt >= self._max_attempts:
                    raise last
                time.sleep(
                    RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
                )
                continue

            return response

        raise last or ProviderTransportError(  # pragma: no cover - loop always returns/raises
            "The provider request failed.", retryable=False
        )

    # ------------------------------------------------------------------ #
    # Origin-checked requests
    # ------------------------------------------------------------------ #
    def request_url(
        self, method: str, url: str, *, body: Optional[Mapping[str, Any]] = None
    ) -> ProviderResponse:
        """Perform a request to a **full** URL that must be on this client's origin.

        The URL builders in :mod:`app.adapters.dograh_boundary` are the single
        source of truth for what a provider URL looks like, so the adapter builds
        one and hands it here. This method is what keeps that from becoming a hole:
        the URL's origin must match the configured one exactly, so a builder bug —
        or a caller passing something it constructed itself — cannot redirect the
        request, and the API key, to another host.

        Path and query are taken from the URL; scheme, host and port are taken from
        configuration. A mismatch raises rather than falls back.
        """
        parts = urlsplit(url)
        if parts.scheme.lower() != self._scheme:
            raise ProviderTransportError(
                "The provider URL uses a different scheme than the configured base.",
                retryable=False,
                detail="origin_mismatch:scheme",
            )
        if (parts.hostname or "").lower() != self._host.lower():
            raise ProviderTransportError(
                "The provider URL points at a different host than the configured base.",
                retryable=False,
                detail="origin_mismatch:host",
            )
        if (parts.port or 443) != self._port:
            raise ProviderTransportError(
                "The provider URL uses a different port than the configured base.",
                retryable=False,
                detail="origin_mismatch:port",
            )

        path = parts.path or "/"
        if self._base_path:
            if not path.startswith(self._base_path + "/") and path != self._base_path:
                raise ProviderTransportError(
                    "The provider URL is outside the configured base path.",
                    retryable=False,
                    detail="origin_mismatch:path",
                )
            path = path[len(self._base_path):]

        if parts.query:
            # No caller supplies a query string today. Refusing one keeps the key
            # out of logs and the URL canonical.
            raise ProviderTransportError(
                "The provider URL must not carry a query string.",
                retryable=False,
                detail="unexpected_query",
            )

        return self.request(method, path, body=body)


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "DograhHttpClient",
    "ProviderResponse",
    "ProviderTransportError",
    "RETRY_BACKOFF_SECONDS",
]
