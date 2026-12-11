"""M2.5.1 — security tests for transcript retrieval and identifier validation.

Most of the URL-shape rules were already covered in
``test_m2_5_transcript_fetch.py``. This file covers what M2.5.1 added and what was
missing:

* resolved-destination validation (DNS rebinding) — a hostname that passes every
  string check can still resolve to ``127.0.0.1`` or a cloud metadata address;
* redirects, including a hop *into* private space;
* the strict port default, asserted to be unreachable from configuration;
* query-string secrets never reaching a log;
* opaque run/workflow identifier validation.

The fixture server lives on loopback, so the transport is given an explicit
``allow_private_resolution=True``. The tests below that check the *guard* never
pass that flag — which is the point: the guard is what stops the fixture's own
address family from being reachable in production.
"""

from __future__ import annotations

import logging

import pytest

from app.adapters import dograh_boundary, transcript_fetch
from app.adapters.base import EngineRejected, EngineRunSnapshot
from app.adapters.transcript_fetch import (
    DEFAULT_TLS_PORTS,
    MAX_TRANSCRIPT_BYTES,
    TranscriptFetchFailed,
    TranscriptUrlRejected,
    assert_resolved_destination_is_public,
    validate_transcript_url,
)
from app.services import transcript_retrieval
from tests.fixture_transcript_server import FIXTURE_HOST, FixtureServer

ALLOWED = [FIXTURE_HOST]


# ===================================================================== #
# 1. Resolved-destination guard (DNS rebinding)
# ===================================================================== #
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",          # loopback
        "127.0.0.53",         # loopback, another form
        "10.0.0.1",           # private
        "172.16.0.1",         # private
        "192.168.1.1",        # private
        "169.254.169.254",    # link-local: cloud metadata
        "0.0.0.0",            # unspecified
        "::1",                # IPv6 loopback
        "fe80::1",            # IPv6 link-local
        "::ffff:127.0.0.1",   # IPv4 loopback in IPv6 clothing
        "fd00::1",            # IPv6 private
    ],
)
def test_a_private_destination_is_refused_even_for_an_allowed_host(address):
    """The hostname is allow-listed; the *address* is not allowed."""
    with pytest.raises(TranscriptUrlRejected) as excinfo:
        assert_resolved_destination_is_public(FIXTURE_HOST, resolver=lambda h, p: [address])
    assert excinfo.value.detail.startswith("resolved_private")


def test_a_public_destination_is_accepted():
    assert_resolved_destination_is_public(
        FIXTURE_HOST, resolver=lambda h, p: ["93.184.216.34"]
    )


def test_one_private_answer_among_public_ones_is_enough_to_refuse():
    """A split-horizon name must not be used just because one answer is public."""
    with pytest.raises(TranscriptUrlRejected):
        assert_resolved_destination_is_public(
            FIXTURE_HOST, resolver=lambda h, p: ["93.184.216.34", "127.0.0.1"]
        )


def test_the_resolution_guard_is_not_retryable():
    """A private resolution is a security failure, not a blip."""
    with pytest.raises(TranscriptUrlRejected) as excinfo:
        assert_resolved_destination_is_public(FIXTURE_HOST, resolver=lambda h, p: ["10.1.2.3"])
    assert excinfo.value.retryable is False


def test_the_production_transport_refuses_a_host_resolving_to_loopback():
    """The exact rebinding scenario: allowed name, address inside our network.

    Note this uses the real transport with a resolver that returns loopback and
    **without** the test-only escape hatch, so the guard must fire before any
    connection is made.
    """
    fetch = transcript_fetch.make_http_fetch(resolver=lambda host, port: ["127.0.0.1"])
    with pytest.raises(TranscriptUrlRejected) as excinfo:
        fetch(f"https://{FIXTURE_HOST}/t", 1.0)
    assert excinfo.value.detail.startswith("resolved_private")


def test_the_production_transport_refuses_metadata_address_resolution():
    fetch = transcript_fetch.make_http_fetch(resolver=lambda host, port: ["169.254.169.254"])
    with pytest.raises(TranscriptUrlRejected):
        fetch(f"https://{FIXTURE_HOST}/transcript", 1.0)


# ===================================================================== #
# 2. The port rule is strict by default and unreachable from config
# ===================================================================== #
def test_the_default_port_allowance_is_only_none_and_443():
    assert DEFAULT_TLS_PORTS == (None, 443)


def test_a_non_default_port_is_refused_by_default():
    with pytest.raises(TranscriptUrlRejected) as excinfo:
        validate_transcript_url(f"https://{FIXTURE_HOST}:8443/t", ALLOWED)
    assert excinfo.value.detail == "port:8443"


def test_the_settings_object_cannot_widen_the_port_rule():
    """There must be no configuration path that relaxes the port check.

    The escape hatch is a keyword-only function argument, and nothing in the
    application layer passes it. This test asserts the settings have no field
    that could be mistaken for one.
    """
    from app.config import Settings

    fields = set(Settings.model_fields)
    forbidden = {
        "transcript_allowed_ports",
        "transcript_ports",
        "allow_any_port",
        "transcript_fetch_any_port",
    }
    assert not (fields & forbidden), fields & forbidden


def test_the_application_never_passes_a_relaxed_port_allowance():
    """Grep-level assertion: production code must not mention the escape hatch."""
    import pathlib

    app_dir = pathlib.Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for path in app_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "allow_private_resolution=True" in text:
            offenders.append(str(path))
    assert not offenders, f"production code relaxed the rebinding guard: {offenders}"


# ===================================================================== #
# 3. Redirects
# ===================================================================== #
def test_a_redirect_into_private_space_is_refused():
    """A permitted host must not be able to bounce the request inside."""
    responses = [
        {
            "status_code": 302,
            "headers": {"location": "https://internal.example.invalid/secret"},
            "body": b"",
        }
    ]
    calls = []

    def transport(url, timeout):
        calls.append(url)
        return responses.pop(0)

    with pytest.raises(TranscriptUrlRejected):
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t", allowed_hosts=ALLOWED, fetch=transport
        )
    assert len(calls) == 1, "the redirect target must not be requested"


def test_a_redirect_to_a_different_allowed_host_is_revalidated():
    responses = [
        {"status_code": 302, "headers": {"location": f"https://{FIXTURE_HOST}/other"}, "body": b""},
        {"status_code": 200, "headers": {"content-type": "application/json"}, "body": b'{"transcript": []}'},
    ]

    def transport(url, timeout):
        return responses.pop(0)

    result = transcript_fetch.fetch_transcript(
        f"https://{FIXTURE_HOST}/t", allowed_hosts=ALLOWED, fetch=transport
    )
    assert result.url.endswith("/other")


def test_a_redirect_loop_is_bounded_not_infinite():
    def transport(url, timeout):
        return {"status_code": 302, "headers": {"location": f"https://{FIXTURE_HOST}/loop"}, "body": b""}

    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t", allowed_hosts=ALLOWED, fetch=transport
        )
    assert excinfo.value.detail == "too_many_redirects"
    assert excinfo.value.retryable is False


def test_a_real_redirect_to_an_unapproved_host_is_refused_end_to_end():
    """Same rule, but through a real socket and the real transport."""
    with FixtureServer(document={"transcript": []}) as server:
        server.redirect_to = "https://attacker.invalid/steal"
        fetch = transcript_fetch.make_http_fetch(
            resolver=lambda h, p: ["127.0.0.1"],
            ca_file=server.ca_bundle,
            allow_private_resolution=True,
        )
        outcome = transcript_retrieval.retrieve_transcript(
            EngineRunSnapshot(
                external_call_id="r",
                status=None,
                transcript_url=server.transcript_url("r"),
            ),
            enabled=True,
            allowed_hosts=[FIXTURE_HOST],
            fetch=fetch,
            allowed_ports=(None, 443, server.bound_port),
        )

    assert outcome.state == "failed"
    assert outcome.retryable is False, "a redirect to an unapproved host is final"
    # The fixture server saw exactly one request: the redirect was not followed.
    assert len(server.requests) == 1


# ===================================================================== #
# 4. Response handling
# ===================================================================== #
def _transport_returning(status_code, body=b"", headers=None):
    def transport(url, timeout):
        return {"status_code": status_code, "headers": headers or {}, "body": body}

    return transport


def test_an_oversized_body_is_refused():
    body = b'{"transcript": "' + b"x" * (MAX_TRANSCRIPT_BYTES + 10) + b'"}'
    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t",
            allowed_hosts=ALLOWED,
            fetch=_transport_returning(200, body, {"content-type": "application/json"}),
        )
    assert "bytes" in excinfo.value.detail


def test_an_oversized_declared_length_is_refused_before_reading():
    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t",
            allowed_hosts=ALLOWED,
            fetch=_transport_returning(
                200, b"{}", {"content-type": "application/json", "content-length": str(MAX_TRANSCRIPT_BYTES + 1)}
            ),
        )
    assert excinfo.value.detail.startswith("declared_bytes")


def test_invalid_json_is_refused_not_silently_empty():
    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t",
            allowed_hosts=ALLOWED,
            fetch=_transport_returning(200, b'{"transcript": [', {"content-type": "application/json"}),
        )
    assert excinfo.value.detail == "invalid_json"


def test_an_unexpected_content_type_is_refused():
    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t",
            allowed_hosts=ALLOWED,
            fetch=_transport_returning(200, b"<html/>", {"content-type": "text/html"}),
        )
    assert excinfo.value.detail.startswith("content_type")


def test_a_permanent_failure_is_not_retried():
    attempts = {"n": 0}

    def transport(url, timeout):
        attempts["n"] += 1
        return {"status_code": 403, "headers": {}, "body": b""}

    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t", allowed_hosts=ALLOWED, fetch=transport
        )
    assert excinfo.value.retryable is False
    assert attempts["n"] == 1, "403 will not improve with retries"


def test_a_real_timeout_is_bounded():
    """The server delays past the timeout; the fetch must not hang."""
    with FixtureServer(document={"transcript": []}) as server:
        server.delay_seconds = 3.0
        fetch = transcript_fetch.make_http_fetch(
            resolver=lambda h, p: ["127.0.0.1"],
            ca_file=server.ca_bundle,
            allow_private_resolution=True,
        )
        import time

        started = time.monotonic()
        # The transport surfaces a socket timeout as its own exception; the
        # fetcher wraps it. Here the transport is called directly, so the socket
        # error is the expected outcome — what matters is that it is *bounded*.
        with pytest.raises((TimeoutError, OSError, TranscriptFetchFailed)):
            fetch(server.transcript_url("r"), 0.4)  # short timeout, one call
        elapsed = time.monotonic() - started

    assert elapsed < 2.5, f"the request was not bounded (took {elapsed:.1f}s)"


def test_a_timeout_through_the_fetcher_becomes_a_retryable_failure():
    """The wrapper must never leak a raw socket error to the reconciler."""
    attempts = {"n": 0}

    def slow_transport(url, timeout):
        attempts["n"] += 1
        raise TimeoutError("The read operation timed out")

    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(
            f"https://{FIXTURE_HOST}/t", allowed_hosts=ALLOWED, fetch=slow_transport
        )

    assert excinfo.value.retryable is True
    assert excinfo.value.detail == "transport:TimeoutError"
    assert attempts["n"] == transcript_fetch.MAX_ATTEMPTS, "bounded retries"


# ===================================================================== #
# 5. Secrets must never reach a log
# ===================================================================== #
def test_a_query_string_secret_never_appears_in_a_log(caplog):
    """The URL carries a bearer token. It must not be logged, ever."""
    secret = "tok_SUPERSECRET_9f3a2b"
    url = f"https://{FIXTURE_HOST}/transcript?token={secret}"

    caplog.set_level(logging.DEBUG)
    for name in list(logging.root.manager.loggerDict):
        logging.getLogger(name).setLevel(logging.DEBUG)

    def transport(_url, _timeout):
        return {"status_code": 500, "headers": {}, "body": b""}

    with pytest.raises(TranscriptFetchFailed):
        transcript_fetch.fetch_transcript(url, allowed_hosts=ALLOWED, fetch=transport)

    assert secret not in caplog.text


def test_a_rejected_url_does_not_put_its_token_in_the_error_detail():
    secret = "tok_LEAKCHECK_4c1d"
    with pytest.raises(TranscriptUrlRejected) as excinfo:
        validate_transcript_url(
            f"https://attacker.invalid/t?token={secret}", ALLOWED
        )
    assert secret not in str(excinfo.value)
    assert secret not in excinfo.value.detail


def test_a_fetch_failure_message_never_contains_the_url():
    secret = "tok_NOPE_77aa"
    url = f"https://{FIXTURE_HOST}/t?key={secret}"

    def transport(_url, _timeout):
        return {"status_code": 503, "headers": {}, "body": b""}

    with pytest.raises(TranscriptFetchFailed) as excinfo:
        transcript_fetch.fetch_transcript(url, allowed_hosts=ALLOWED, fetch=transport)
    assert secret not in str(excinfo.value)
    assert secret not in excinfo.value.detail


# ===================================================================== #
# 6. Identifier validation
# ===================================================================== #
@pytest.mark.parametrize(
    "bad",
    [
        "",
        " ",
        "a/b",
        "../..",
        "..",
        "a..b",
        ".hidden",
        "-leading",
        "trailing-",
        "a b",
        "a\tb",
        "a\nb",
        "a\x00b",
        "%2e%2e%2f",
        "42?x=1",
        "42#f",
        "42;x",
        "x" * 65,
        "http://evil.test",
    ],
)
def test_unsafe_run_ids_are_rejected(bad):
    with pytest.raises(EngineRejected):
        dograh_boundary.build_run_url("https://fixed.example", 42, bad)


@pytest.mark.parametrize("good", ["918273", "mock-20261211045529-39723", "run_1.2", "A" * 64])
def test_supported_run_ids_are_accepted(good):
    url = dograh_boundary.build_run_url("https://fixed.example", 42, good)
    assert url == f"https://fixed.example/api/v1/workflow/42/runs/{good}"


@pytest.mark.parametrize("bad", ["", "abc", "42/1", "-1", "4 2", "1.5", "x" * 20, "%2e%2e"])
def test_unsafe_workflow_ids_are_rejected(bad):
    with pytest.raises(EngineRejected):
        dograh_boundary.build_run_url("https://fixed.example", bad, "run-1")


def test_workflow_and_run_ids_are_validated_separately():
    """A value valid as a run id must not automatically be valid as a workflow id."""
    assert dograh_boundary.build_run_url("https://x.example", 42, "abc-1")
    with pytest.raises(EngineRejected):
        dograh_boundary.build_run_url("https://x.example", "abc-1", "999")


def test_an_identifier_can_never_change_the_origin_or_prefix():
    url = dograh_boundary.build_run_url("https://fixed.example", 42, "run-1")
    assert url.startswith("https://fixed.example/api/v1/workflow/42/runs/")
    # No scheme, host, query or fragment can be introduced by the identifier.
    assert url.count("://") == 1
    assert "?" not in url and "#" not in url
