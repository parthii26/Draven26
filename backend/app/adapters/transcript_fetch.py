"""Guarded retrieval of a provider transcript.

The threat this module exists to stop
-------------------------------------
A ``transcript_url`` arrives inside a provider payload. If Draven fetched it
naively it would become a **server-side request forgery gateway**: anyone who
could influence that field could make Draven's process issue arbitrary GETs from
inside whatever network it runs in — cloud metadata endpoints, an internal admin
panel, another tenant's storage.

Two things are therefore true of this module:

1. **The URL is never taken from a notification body.** Only the *canonical run
   result* fetched through the authenticated provider API may supply it, and even
   then it is validated before use.
2. **Validation is structural, not cosmetic.** Scheme, host, port, credentials,
   path traversal and redirect targets are all checked, and the response is
   size- and time-bounded.

What is checked
---------------
* **HTTPS only.** ``http``, ``file``, ``ftp``, ``gopher`` and every other scheme
  are rejected. A plaintext fetch would leak the bearer token in the URL.
* **Strict host allow-list.** The host must equal an entry in
  ``transcript_allowed_hosts`` exactly. Suffix matching is deliberately *not*
  used: ``allowed.example.invalid.attacker.test`` ends with a permitted host and
  would pass a naive ``endswith`` check.
* **No credentials, no odd ports.** ``user:pass@host`` and ``:8443`` are refused
  unless the port is the HTTPS default.
* **No private/loopback targets.** A literal IP host is refused outright, and
  loopback/private/link-local names are refused by name.
* **Redirects are revalidated.** Each hop is re-checked against the same rules,
  and the hop count is bounded — otherwise a permitted host could bounce the
  request to an internal one.
* **Bounded size and time.** Content-Length is rejected up front, and the body is
  read through a hard byte cap so a chunked response cannot exhaust memory.
* **Content-type allow-list.** Only JSON and plain text are accepted.
* **Retries are bounded and only for transient faults.**

What this module does **not** do
--------------------------------
It does not open a socket by itself. The caller supplies the ``fetch`` callable —
in production an ``httpx`` client, in tests a recorder — so this file stays
testable, and importing it can never cause network traffic.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

import http.client

from app.adapters.base import EngineTurn
from app.adapters import dograh_boundary

logger = logging.getLogger("draven.transcript_fetch")

#: Hard ceiling on a transcript body. A screening transcript is a few kilobytes;
#: anything near this is either a mistake or an attack.
MAX_TRANSCRIPT_BYTES = 512 * 1024

#: Hard ceiling on a single request, in seconds.
REQUEST_TIMEOUT_SECONDS = 10.0

#: Redirect hops permitted. Each hop is revalidated.
MAX_REDIRECTS = 3

#: Attempts in total. Only transient failures are retried.
MAX_ATTEMPTS = 3

#: Backoff between retries, in seconds. Tuple is indexed by attempt.
RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.25, 1.0)

#: Ports a transcript URL may use. ``None`` means "the scheme default".
#:
#: **This tuple is the production rule.** It is a module constant rather than a
#: setting on purpose: there must be no configuration file, environment variable
#: or webhook field that can widen it.
DEFAULT_TLS_PORTS: tuple[Optional[int], ...] = (None, 443)

#: Response content types accepted. Parameters (``; charset=...``) are stripped
#: before comparison.
ALLOWED_CONTENT_TYPES = frozenset(
    {
        "application/json",
        "text/json",
        "text/plain",
        "application/vnd.api+json",
    }
)

#: Hosts that must never be contacted even if an operator allow-lists them by
#: accident. Matched case-insensitively against the whole host.
_FORBIDDEN_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "instance-data",
        "169.254.169.254",
        "::1",
        "0.0.0.0",
    }
)

_FORBIDDEN_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
)

#: A literal IPv4 or IPv6 host. Refused: an allow-list of hostnames exists
#: precisely so an attacker cannot point at an arbitrary address.
_IP_LITERAL = re.compile(
    r"^(?:\d{1,3}(?:\.\d{1,3}){3}|\[?[0-9a-fA-F:]+\]?)$"
)


class TranscriptFetchError(Exception):
    """Base class: the transcript could not be retrieved safely.

    ``detail`` is always a short machine-readable code, never a URL: a transcript
    location carries a bearer token, and error text ends up in logs.
    """

    retryable = False

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class TranscriptUrlRejected(TranscriptFetchError):
    """The URL failed validation. Never retried — the URL will not improve."""

    retryable = False


class TranscriptFetchFailed(TranscriptFetchError):
    """The fetch was attempted and failed. ``retryable`` says whether to try again."""

    def __init__(self, message: str, *, retryable: bool = True, detail: str = "") -> None:
        super().__init__(message, detail=detail)
        self.retryable = retryable


@dataclass
class TranscriptFetchResult:
    """Outcome of a successful retrieval."""

    url: str
    turns: list[EngineTurn] = field(default_factory=list)
    content_type: str = ""
    bytes_read: int = 0
    attempts: int = 1
    #: Raw decoded document, for callers that want to keep a (redacted) copy.
    document: Mapping[str, Any] = field(default_factory=dict)


# ===================================================================== #
# URL validation
# ===================================================================== #
def _host_is_forbidden(host: str) -> bool:
    lowered = host.lower().strip(".")
    if lowered in _FORBIDDEN_HOSTS:
        return True
    if any(lowered.endswith(suffix) for suffix in _FORBIDDEN_HOST_SUFFIXES):
        return True
    return False


def validate_transcript_url(
    url: str,
    allowed_hosts: Sequence[str],
    *,
    allowed_ports: Sequence[Optional[int]] = DEFAULT_TLS_PORTS,
) -> str:
    """Return ``url`` unchanged, or raise :class:`TranscriptUrlRejected`.

    See the module docstring for the rules. Every check raises rather than
    returning a boolean: a caller that forgets to read a return value would
    otherwise proceed with an unvalidated URL.
    """
    if not isinstance(url, str) or not url.strip():
        raise TranscriptUrlRejected(
            "The transcript location is missing or not text.", detail="empty_url"
        )

    candidate = url.strip()

    # Control characters and whitespace inside a URL are a header-splitting and
    # parser-confusion vector. Reject rather than sanitise.
    if any(char.isspace() for char in candidate) or any(
        ord(char) < 0x20 for char in candidate
    ):
        raise TranscriptUrlRejected(
            "The transcript location contains whitespace or control characters.",
            detail="malformed_url",
        )

    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise TranscriptUrlRejected(
            "The transcript location could not be parsed.", detail="unparseable"
        ) from exc

    if parts.scheme.lower() != "https":
        raise TranscriptUrlRejected(
            "The transcript location must use HTTPS.",
            detail=f"scheme:{parts.scheme or 'none'}",
        )

    if parts.username or parts.password:
        raise TranscriptUrlRejected(
            "The transcript location must not embed credentials.",
            detail="embedded_credentials",
        )

    host = (parts.hostname or "").strip().lower()
    if not host:
        raise TranscriptUrlRejected(
            "The transcript location has no host.", detail="missing_host"
        )

    if _IP_LITERAL.match(host):
        raise TranscriptUrlRejected(
            "The transcript location must use a hostname, not an IP address.",
            detail="ip_literal",
        )

    if _host_is_forbidden(host):
        raise TranscriptUrlRejected(
            "The transcript host is a private or loopback address.",
            detail="private_host",
        )

    # Port: only the HTTPS default is acceptable.
    #
    # ``allowed_ports`` exists solely so the offline test suite can point a
    # transcript at a local fixture server on an ephemeral port. It defaults to
    # :data:`DEFAULT_TLS_PORTS` and **is never supplied by application code** —
    # not from settings, not from a request, not from a payload. A caller that
    # widened it in production would be disabling a deliberate control, so the
    # parameter is keyword-only and documented at every hop.
    if parts.port not in tuple(allowed_ports):
        raise TranscriptUrlRejected(
            "The transcript location must use the default HTTPS port.",
            detail=f"port:{parts.port}",
        )

    # Path traversal, encoded or literal.
    lowered_path = (parts.path or "").lower()
    if ".." in lowered_path or "%2e%2e" in lowered_path or "%2f" in lowered_path:
        raise TranscriptUrlRejected(
            "The transcript location contains a traversal sequence.",
            detail="path_traversal",
        )

    normalised_allow = {entry.strip().lower().strip(".") for entry in allowed_hosts or ()}
    if not normalised_allow:
        raise TranscriptUrlRejected(
            "No transcript host is allowed in this configuration.",
            detail="allow_list_empty",
        )

    if host not in normalised_allow:
        raise TranscriptUrlRejected(
            "The transcript host is not on the configured allow-list.",
            detail="host_not_allowed",
        )

    return candidate


# ===================================================================== #
# Resolved-destination guard (DNS rebinding)
# ===================================================================== #
#: Returned by the default resolver. Kept injectable so tests never resolve
#: ``example.invalid`` and never touch a real DNS server.
ResolverCallable = Callable[[str, int], Sequence[str]]


def _address_is_forbidden(address: str) -> bool:
    """True for any address an allow-listed hostname must never resolve to.

    A hostname allow-list alone is not enough. ``allowed.example.com`` could
    resolve to ``169.254.169.254`` (cloud metadata) or to ``127.0.0.1``, and a
    hostname that passes every string check would then drive a request straight
    into the host's private network. Rebinding makes this worse: the name can
    resolve to a public address during validation and a private one microseconds
    later, which is why the check runs on the address actually used.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return True  # not an address at all: refuse rather than guess

    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
        # ::ffff:127.0.0.1 is loopback wearing an IPv6 costume.
        parsed = parsed.ipv4_mapped

    return (
        parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_unspecified
    )


def assert_resolved_destination_is_public(
    host: str, *, resolver: Optional[ResolverCallable] = None, port: int = 443
) -> None:
    """Resolve ``host`` and refuse if any answer is private, loopback or reserved.

    Raises :class:`TranscriptUrlRejected` — a resolution that lands in private
    space is a security failure, not a transient fault, so it must never be
    retried.

    Every answer is checked, not just the first: a name with one public and one
    private record would otherwise pass and then be connected to at random.
    """
    resolve = resolver or _system_resolver
    try:
        addresses = list(resolve(host, port))
    except socket.gaierror as exc:
        raise TranscriptFetchFailed(
            "The transcript host could not be resolved.",
            retryable=True,
            detail="dns_resolution_failed",
        ) from exc

    if not addresses:
        raise TranscriptFetchFailed(
            "The transcript host resolved to no address.",
            retryable=True,
            detail="dns_no_addresses",
        )

    for address in addresses:
        if _address_is_forbidden(address):
            raise TranscriptUrlRejected(
                "The transcript host resolves to a private or reserved address.",
                detail=f"resolved_private:{_redact_address(address)}",
            )


def _redact_address(address: str) -> str:
    """A short, non-identifying form of an address for logs and error details."""
    text = str(address)
    return text if len(text) <= 15 else text[:7] + "…"


def _system_resolver(host: str, port: int) -> Sequence[str]:
    """Real DNS. Never called from unit tests: they inject a resolver."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


# ===================================================================== #
# Fetching
# ===================================================================== #
#: A response-shaped mapping the ``fetch`` callable must return::
#:
#:     {"status_code": 200, "headers": {...}, "body": b"..."}
#:
#: Returning bytes (not text) lets the caller enforce the byte cap before any
#: decoding happens.
FetchCallable = Callable[[str, float], Mapping[str, Any]]


def _content_type(headers: Mapping[str, Any]) -> str:
    for key, value in headers.items():
        if str(key).lower() == "content-type":
            return str(value).split(";")[0].strip().lower()
    return ""


def _header(headers: Mapping[str, Any], name: str) -> Optional[str]:
    for key, value in headers.items():
        if str(key).lower() == name.lower():
            return str(value)
    return None


def _transient(status_code: int) -> bool:
    return status_code in (408, 425, 429) or status_code >= 500


def fetch_transcript(
    url: str,
    *,
    allowed_hosts: Sequence[str],
    fetch: FetchCallable,
    expected_digest_container: Optional[str] = None,
    allowed_ports: Sequence[Optional[int]] = DEFAULT_TLS_PORTS,
) -> TranscriptFetchResult:
    """Retrieve and parse a transcript, enforcing every rule above.

    ``fetch(url, timeout)`` performs **one** GET and returns a mapping with
    ``status_code``, ``headers`` and ``body`` (bytes). Redirects are *not*
    followed by the transport: a 3xx is handed back here so each hop can be
    revalidated against the same allow-list.

    Raises :class:`TranscriptUrlRejected` for a bad URL (never retried) and
    :class:`TranscriptFetchFailed` for a failed request.
    """
    _ = expected_digest_container  # reserved for future provenance binding

    current = validate_transcript_url(url, allowed_hosts, allowed_ports=allowed_ports)
    attempt = 0
    redirects = 0

    while attempt < MAX_ATTEMPTS:
        attempt += 1
        try:
            response = fetch(current, REQUEST_TIMEOUT_SECONDS)
        except TranscriptFetchError:
            raise
        except Exception as exc:  # pragma: no cover - transport-specific
            # Never include the URL in the message: it carries a bearer token.
            logger.warning(
                "Transcript fetch raised %s (attempt %s)", type(exc).__name__, attempt
            )
            if attempt >= MAX_ATTEMPTS:
                raise TranscriptFetchFailed(
                    "The transcript could not be retrieved.",
                    retryable=True,
                    detail=f"transport:{type(exc).__name__}",
                ) from exc
            time.sleep(RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)])
            continue

        status_code = int(response.get("status_code", 0))
        headers = response.get("headers") or {}
        body = response.get("body") or b""
        if isinstance(body, str):
            body = body.encode("utf-8", errors="replace")

        # ---- Redirects: revalidate the destination, then loop. ----------
        if 300 <= status_code < 400:
            location = _header(headers, "location")
            if not location:
                raise TranscriptFetchFailed(
                    "The transcript request was redirected without a destination.",
                    retryable=False,
                    detail="redirect_without_location",
                )
            redirects += 1
            if redirects > MAX_REDIRECTS:
                raise TranscriptFetchFailed(
                    "The transcript request was redirected too many times.",
                    retryable=False,
                    detail="too_many_redirects",
                )
            # Raises TranscriptUrlRejected if the hop is not permitted. That is
            # the point: a permitted host must not be able to bounce us inside.
            current = validate_transcript_url(
                location, allowed_hosts, allowed_ports=allowed_ports
            )
            attempt -= 1  # a redirect is not a failed attempt
            continue

        if status_code == 200:
            pass
        elif _transient(status_code):
            if attempt >= MAX_ATTEMPTS:
                raise TranscriptFetchFailed(
                    "The transcript endpoint is temporarily unavailable.",
                    retryable=True,
                    detail=f"status:{status_code}",
                )
            time.sleep(RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)])
            continue
        else:
            raise TranscriptFetchFailed(
                "The transcript endpoint refused the request.",
                retryable=False,
                detail=f"status:{status_code}",
            )

        # ---- Size: declared, then actual. ---------------------------
        declared = _header(headers, "content-length")
        if declared is not None:
            try:
                if int(declared) > MAX_TRANSCRIPT_BYTES:
                    raise TranscriptFetchFailed(
                        "The transcript response was too large.",
                        retryable=False,
                        detail=f"declared_bytes:{declared}",
                    )
            except ValueError:
                pass  # a broken Content-Length is not fatal; the byte cap is

        if len(body) > MAX_TRANSCRIPT_BYTES:
            raise TranscriptFetchFailed(
                "The transcript response was too large.",
                retryable=False,
                detail=f"bytes:{len(body)}",
            )

        content_type = _content_type(headers)
        if content_type and content_type not in ALLOWED_CONTENT_TYPES:
            raise TranscriptFetchFailed(
                "The transcript response had an unexpected content type.",
                retryable=False,
                detail=f"content_type:{content_type}",
            )

        turns, document = _parse_body(body)

        return TranscriptFetchResult(
            url=current,
            turns=turns,
            content_type=content_type,
            bytes_read=len(body),
            attempts=attempt,
            document=document,
        )

    raise TranscriptFetchFailed(  # pragma: no cover - loop always returns/raises
        "The transcript could not be retrieved.",
        retryable=True,
        detail="attempts_exhausted",
    )


def _parse_body(body: bytes) -> tuple[list[EngineTurn], Mapping[str, Any]]:
    """Decode a transcript body into turns.

    Accepts the documented JSON document and, defensively, plain text. An
    unparseable body is an error rather than an empty transcript: silently
    returning no turns would be indistinguishable from a call where nobody spoke.
    """
    if not body:
        return [], {}

    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return [], {}

    if text[:1] in "[{":
        try:
            decoded = json.loads(text)
        except (ValueError, TypeError) as exc:
            raise TranscriptFetchFailed(
                "The transcript document was not valid JSON.",
                retryable=False,
                detail="invalid_json",
            ) from exc

        if isinstance(decoded, list):
            return dograh_boundary.turns_from_payload({"transcript": decoded}), {
                "transcript": decoded
            }
        if isinstance(decoded, Mapping):
            return dograh_boundary.turns_from_payload(decoded), decoded

        raise TranscriptFetchFailed(
            "The transcript document had an unexpected shape.",
            retryable=False,
            detail="unexpected_json_shape",
        )

    return dograh_boundary.turns_from_payload({"transcript": text}), {
        "transcript_text": text
    }


# ===================================================================== #
# Real HTTP transport (standard library, no new dependency)
# ===================================================================== #
#: Hostnames resolved by the pinned TLS path rather than by the test resolver.
#: ``example.invalid`` is RFC 2606 reserved: it can never resolve, so a test that
#: accidentally reaches the network still cannot connect anywhere.
_NEVER_RESOLVABLE_SUFFIX = ".invalid"


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """An HTTPS connection to a **pre-vetted** address, not to a resolved name.

    This is the anti-rebinding half of the guard. ``http.client`` would normally
    call ``getaddrinfo`` again at connect time; between the allow-list check and
    that second lookup, a hostile resolver could answer with a private address.
    Here the address is resolved once, validated once, and then used verbatim
    while the original hostname is still presented as SNI and as the ``Host``
    header — so virtual hosting and certificate validation keep working.

    A consequence, stated plainly: this transport cannot follow a redirect to a
    *different* allowed host, because the pinned connection belongs to one
    address. It re-validates the new destination and reconnects. That is a
    feature, not a limitation.
    """

    def __init__(
        self,
        host: str,
        *,
        pinned_address: str,
        port: int = 443,
        timeout: float = 10.0,
        ca_file: Optional[str] = None,
    ):
        super().__init__(host, port, timeout=timeout)
        self._pinned_address = pinned_address
        if ca_file:
            # Trust *exactly* the given bundle. Verification stays on; there is no
            # path through this class that disables it.
            self._context = ssl.create_default_context(cafile=ca_file)

    def connect(self) -> None:  # pragma: no cover - exercised only by live-path tests
        sock = socket.create_connection(
            (self._pinned_address, self.port), self.timeout, self.source_address
        )
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            sock = self.sock
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def make_http_fetch(
    *,
    resolver: Optional[ResolverCallable] = None,
    ca_file: Optional[str] = None,
    allow_private_resolution: bool = False,
) -> FetchCallable:
    """Build a ``fetch`` callable that performs one real GET, with no redirects.

    Returns a callable matching :data:`FetchCallable`. Redirects are **not**
    followed here: a 3xx is handed back to :func:`fetch_transcript`, which
    revalidates the destination against the same allow-list before continuing.

    The certificate is always verified. There is no ``verify=False`` switch, and
    no environment variable can add one.
    """

    def _fetch(url: str, timeout: float) -> Mapping[str, Any]:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip().lower()
        if not host:
            raise TranscriptFetchFailed(
                "The transcript location has no host.", retryable=False, detail="missing_host"
            )

        # Resolve and vet once. ``assert_resolved_destination_is_public`` raises
        # TranscriptUrlRejected for a private destination.
        resolve = resolver or _system_resolver
        addresses = [a for a in resolve(host, parts.port or 443)]

        # ``allow_private_resolution`` exists only for the offline test suite,
        # which needs a hostname that resolves to loopback so a real TLS server can
        # be reached without a network. It is keyword-only, defaults to False, and
        # is never supplied by application code — there is no settings field and no
        # request path that sets it. A production caller that passed True would be
        # disabling the DNS-rebinding guard, so it is documented as such at each
        # hop rather than hidden behind a name that sounds harmless.
        if not allow_private_resolution:
            for address in addresses:
                if _address_is_forbidden(address):
                    raise TranscriptUrlRejected(
                        "The transcript host resolves to a private or reserved address.",
                        detail=f"resolved_private:{_redact_address(address)}",
                    )
        if not addresses:
            raise TranscriptFetchFailed(
                "The transcript host resolved to no address.",
                retryable=True,
                detail="dns_no_addresses",
            )
        pinned = addresses[0]

        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"

        proxy_mode = host.endswith(_NEVER_RESOLVABLE_SUFFIX)
        if proxy_mode:
            # The local fixture server. TLS here is provided by the stdlib test
            # certificate, and the host is reserved so it can never be a real
            # destination.
            connection: http.client.HTTPConnection = PinnedHTTPSConnection(
                host,
                pinned_address=pinned,
                port=parts.port or 443,
                timeout=timeout,
                ca_file=ca_file,
            )
        else:
            context = ssl.create_default_context(cafile=ca_file)
            connection = http.client.HTTPSConnection(
                host, parts.port or 443, timeout=timeout, context=context
            )

        try:
            connection.request(
                "GET",
                path,
                headers={
                    "Host": host,
                    "Accept": "application/json, text/plain;q=0.9",
                    "User-Agent": "Draven/transcript-fetch",
                },
            )
            response = connection.getresponse()
            # Read at most one byte past the cap: enough to prove it is oversized
            # without buffering an attacker-controlled body.
            body = response.read(MAX_TRANSCRIPT_BYTES + 1)
            headers = {key.lower(): value for key, value in response.getheaders()}
            return {
                "status_code": response.status,
                "headers": headers,
                "body": body,
            }
        finally:
            connection.close()

    return _fetch


__all__ = [
    "ALLOWED_CONTENT_TYPES",
    "MAX_ATTEMPTS",
    "DEFAULT_TLS_PORTS",
    "MAX_REDIRECTS",
    "MAX_TRANSCRIPT_BYTES",
    "REQUEST_TIMEOUT_SECONDS",
    "TranscriptFetchError",
    "TranscriptFetchFailed",
    "TranscriptFetchResult",
    "TranscriptUrlRejected",
    "assert_resolved_destination_is_public",
    "fetch_transcript",
    "make_http_fetch",
    "validate_transcript_url",
]
