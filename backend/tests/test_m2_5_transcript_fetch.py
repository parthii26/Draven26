"""M2.5 — transcript retrieval must never become a generic fetch proxy.

A ``transcript_url`` arrives inside a provider payload. Fetching it naively would
turn Draven into an SSRF gateway: anything able to influence that field could make
the process issue GETs against cloud metadata, an internal admin panel, or another
tenant's storage.

These tests drive the validator and the fetcher with a **recording fake transport**.
Nothing opens a socket; ``files.example.invalid`` is reserved by RFC 2606 and can
never resolve, so even a mistake here cannot reach the network.
"""

from __future__ import annotations

import pytest

from app.adapters import dograh_fixtures, transcript_fetch
from app.adapters.transcript_fetch import (
    MAX_TRANSCRIPT_BYTES,
    TranscriptFetchFailed,
    TranscriptUrlRejected,
    fetch_transcript,
    validate_transcript_url,
)

ALLOWED = [dograh_fixtures.FIXTURE_TRANSCRIPT_HOST]


class FakeTransport:
    """Records every call. Returns queued responses."""

    def __init__(self, responses=None):
        self.calls: list[str] = []
        self.responses = list(responses or [])

    def __call__(self, url: str, timeout: float):
        self.calls.append(url)
        if not self.responses:
            return {"status_code": 200, "headers": {"content-type": "application/json"}, "body": b"{}"}
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _json_response(document, *, status_code=200, content_type="application/json"):
    import json

    return {
        "status_code": status_code,
        "headers": {"content-type": content_type},
        "body": json.dumps(document).encode("utf-8"),
    }


# ===================================================================== #
# 1. Scheme
# ===================================================================== #
@pytest.mark.parametrize(
    "url",
    [
        "http://files.example.invalid/t.txt",
        "ftp://files.example.invalid/t.txt",
        "file:///etc/passwd",
        "gopher://files.example.invalid/t.txt",
        "data:text/plain;base64,SGk=",
        "//files.example.invalid/t.txt",
        "files.example.invalid/t.txt",
    ],
)
def test_non_https_schemes_are_refused(url):
    with pytest.raises(TranscriptUrlRejected):
        validate_transcript_url(url, ALLOWED)


def test_https_is_accepted():
    url = dograh_fixtures.make_transcript_url()
    assert validate_transcript_url(url, ALLOWED) == url


# ===================================================================== #
# 2. Host allow-list
# ===================================================================== #
def test_an_unlisted_host_is_refused():
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(
            "https://evil.example.test/transcript.txt", ALLOWED
        )
    assert exc.value.detail in {"host_not_allowed"} or "allow" in str(exc.value).lower()


def test_a_suffix_lookalike_host_is_refused():
    """``endswith`` would let this through; exact matching must not."""
    with pytest.raises(TranscriptUrlRejected):
        validate_transcript_url(
            f"https://{dograh_fixtures.FIXTURE_TRANSCRIPT_HOST}.evil.test/t.txt",
            ALLOWED,
        )


def test_a_prefixed_lookalike_host_is_refused():
    with pytest.raises(TranscriptUrlRejected):
        validate_transcript_url(
            f"https://not{dograh_fixtures.FIXTURE_TRANSCRIPT_HOST}/t.txt", ALLOWED
        )


def test_an_empty_allow_list_refuses_everything():
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(dograh_fixtures.make_transcript_url(), [])
    assert exc.value.detail == "allow_list_empty"


# ===================================================================== #
# 3. Credentials, ports, IP literals, private hosts
# ===================================================================== #
def test_embedded_credentials_are_refused():
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(
            f"https://user:pass@{dograh_fixtures.FIXTURE_TRANSCRIPT_HOST}/t.txt",
            ALLOWED,
        )
    assert exc.value.detail == "embedded_credentials"


@pytest.mark.parametrize("port", [8080, 8443, 22, 6379])
def test_non_default_ports_are_refused(port):
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(
            f"https://{dograh_fixtures.FIXTURE_TRANSCRIPT_HOST}:{port}/t.txt", ALLOWED
        )
    assert exc.value.detail.startswith("port:")


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/t.txt",
        "https://10.0.0.5/t.txt",
        "https://[::1]/t.txt",
    ],
)
def test_ip_literal_hosts_are_refused(url):
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(url, ALLOWED)
    assert exc.value.detail == "ip_literal"


@pytest.mark.parametrize(
    "host", ["localhost", "metadata.google.internal", "printer.local"]
)
def test_private_and_loopback_names_are_refused_even_if_allow_listed(host):
    """An operator must not be able to allow-list their way into a private target."""
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(f"https://{host}/t.txt", [host])
    assert exc.value.detail == "private_host"


# ===================================================================== #
# 4. Malformed URLs and traversal
# ===================================================================== #
@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "https://files.example.invalid/t.txt\nX-Injected: 1",
        "https://files.example.invalid/t .txt",
        "https:///t.txt",
    ],
)
def test_malformed_locations_are_refused(url):
    with pytest.raises(TranscriptUrlRejected):
        validate_transcript_url(url, ALLOWED)


@pytest.mark.parametrize(
    "path", ["/../etc/passwd", "/%2e%2e/secret", "/a/../../b", "/x%2fy"]
)
def test_path_traversal_is_refused(path):
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(
            f"https://{dograh_fixtures.FIXTURE_TRANSCRIPT_HOST}{path}", ALLOWED
        )
    assert exc.value.detail == "path_traversal"


def test_a_non_string_location_is_refused():
    with pytest.raises(TranscriptUrlRejected):
        validate_transcript_url(None, ALLOWED)  # type: ignore[arg-type]


# ===================================================================== #
# 5. Successful retrieval
# ===================================================================== #
def test_a_documented_transcript_document_is_parsed():
    transport = FakeTransport([_json_response(dograh_fixtures.build_transcript_document())])
    result = fetch_transcript(
        dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
    )

    assert result.turns
    assert len(result.turns) == len(dograh_fixtures.make_transcript_turns())
    assert result.attempts == 1
    assert transport.calls == [dograh_fixtures.make_transcript_url()]


def test_plain_text_transcript_is_accepted():
    transport = FakeTransport(
        [
            {
                "status_code": 200,
                "headers": {"content-type": "text/plain"},
                "body": b"agent: Hello.\nuser: Hi.",
            }
        ]
    )
    result = fetch_transcript(
        dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
    )
    assert [turn.text for turn in result.turns] == ["agent: Hello.", "user: Hi."]


def test_a_json_array_document_is_accepted():
    import json

    transport = FakeTransport(
        [
            {
                "status_code": 200,
                "headers": {"content-type": "application/json"},
                "body": json.dumps(
                    [{"index": 0, "speaker": "agent", "text": "Hello."}]
                ).encode(),
            }
        ]
    )
    result = fetch_transcript(
        dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
    )
    assert result.turns[0].text == "Hello."


# ===================================================================== #
# 6. Oversized and wrong-type responses
# ===================================================================== #
def test_a_declared_oversize_response_is_refused_before_reading():
    transport = FakeTransport(
        [
            {
                "status_code": 200,
                "headers": {
                    "content-type": "application/json",
                    "content-length": str(MAX_TRANSCRIPT_BYTES + 1),
                },
                "body": b"{}",
            }
        ]
    )
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.retryable is False
    assert "declared_bytes" in exc.value.detail


def test_an_undeclared_oversize_body_is_refused():
    transport = FakeTransport(
        [
            {
                "status_code": 200,
                # No content-length, so only the byte cap can catch it.
                "headers": {"content-type": "application/json"},
                "body": b"x" * (MAX_TRANSCRIPT_BYTES + 10),
            }
        ]
    )
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.retryable is False
    assert "bytes:" in exc.value.detail


@pytest.mark.parametrize(
    "content_type", ["text/html", "application/octet-stream", "image/png"]
)
def test_an_unexpected_content_type_is_refused(content_type):
    transport = FakeTransport(
        [
            {
                "status_code": 200,
                "headers": {"content-type": content_type},
                "body": b"<html></html>",
            }
        ]
    )
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.detail.startswith("content_type:")


# ===================================================================== #
# 7. Redirects
# ===================================================================== #
def test_a_redirect_to_an_allowed_host_is_followed_and_revalidated():
    transport = FakeTransport(
        [
            {
                "status_code": 302,
                "headers": {
                    "location": f"https://{dograh_fixtures.FIXTURE_TRANSCRIPT_HOST}/v2/t.txt"
                },
                "body": b"",
            },
            _json_response(dograh_fixtures.build_transcript_document()),
        ]
    )
    result = fetch_transcript(
        dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
    )
    assert len(transport.calls) == 2
    assert result.turns


def test_a_redirect_to_a_foreign_host_is_refused():
    """The permitted host must not be able to bounce the request inside."""
    transport = FakeTransport(
        [
            {
                "status_code": 302,
                "headers": {"location": "https://169.254.169.254/latest/meta-data/"},
                "body": b"",
            }
        ]
    )
    with pytest.raises(TranscriptUrlRejected):
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    # The foreign destination must never have been requested.
    assert len(transport.calls) == 1


def test_a_redirect_loop_is_bounded():
    responses = [
        {
            "status_code": 302,
            "headers": {"location": dograh_fixtures.make_transcript_url()},
            "body": b"",
        }
        for _ in range(10)
    ]
    transport = FakeTransport(responses)
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.detail == "too_many_redirects"


# ===================================================================== #
# 8. Failures and retries
# ===================================================================== #
def test_a_transport_exception_is_retried_then_reported():
    transport = FakeTransport([OSError("boom")] * 5)
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.retryable is True
    # Bounded: never unbounded retries.
    assert len(transport.calls) == transcript_fetch.MAX_ATTEMPTS


def test_a_transient_5xx_is_retried_and_can_succeed():
    transport = FakeTransport(
        [
            {"status_code": 503, "headers": {}, "body": b""},
            _json_response(dograh_fixtures.build_transcript_document()),
        ]
    )
    result = fetch_transcript(
        dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
    )
    assert result.attempts == 2


def test_a_404_is_not_retried():
    transport = FakeTransport(
        [{"status_code": 404, "headers": {}, "body": b""} for _ in range(5)]
    )
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.retryable is False
    assert len(transport.calls) == 1


def test_invalid_json_is_refused_rather_than_silently_empty():
    transport = FakeTransport(
        [
            {
                "status_code": 200,
                "headers": {"content-type": "application/json"},
                "body": b'{"transcript": [',
            }
        ]
    )
    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(
            dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
        )
    assert exc.value.detail == "invalid_json"


def test_an_empty_body_yields_no_turns_rather_than_an_error():
    transport = FakeTransport(
        [{"status_code": 200, "headers": {"content-type": "application/json"}, "body": b""}]
    )
    result = fetch_transcript(
        dograh_fixtures.make_transcript_url(), allowed_hosts=ALLOWED, fetch=transport
    )
    assert result.turns == []


# ===================================================================== #
# 9. No credentials leaked into errors or logs
# ===================================================================== #
def test_error_messages_never_contain_the_url():
    """A transcript URL carries a bearer token; an error must not echo it."""
    url = dograh_fixtures.make_transcript_url(run_id=918273)
    transport = FakeTransport([OSError("boom")] * 5)

    with pytest.raises(TranscriptFetchFailed) as exc:
        fetch_transcript(url, allowed_hosts=ALLOWED, fetch=transport)

    assert "tok_" not in str(exc.value)
    assert "example.invalid" not in str(exc.value)


def test_rejection_details_never_contain_the_full_url():
    url = "https://evil.example.test/transcript-tok_SECRETVALUE.txt"
    with pytest.raises(TranscriptUrlRejected) as exc:
        validate_transcript_url(url, ALLOWED)
    assert "SECRETVALUE" not in str(exc.value)
    assert "SECRETVALUE" not in exc.value.detail
