"""M2.5.1 — transcript retrieval wired into reconciliation, over real HTTPS.

The distinction this file exists to enforce
-------------------------------------------
M2.5 shipped a hardened fetcher with 52 tests and never called it. Every one of
those tests used a recording fake, so nothing had ever executed the transport, the
TLS handshake, the byte cap, or a redirect revalidation against a real socket, and
the guard was dead code on the reconciliation path.

So the primary test here does not fake the fetch. It:

1. starts a real HTTPS server on loopback, serving a transcript in the documented
   shape, with a certificate generated for ``files.example.invalid``;
2. puts the mock provider into URL mode, so its canonical result carries a
   ``transcript_url`` and **no** inline turns;
3. drives the real worker, which calls the real reconciler, which calls the real
   production transport through the real SSRF guard.

The only substitutions are the resolver (the reserved host is mapped to loopback,
because RFC 2606 guarantees the real answer is "nothing")
     and the CA bundle (the
fixture's self-signed certificate). Certificate verification is never disabled.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.adapters import dograh_fixtures, transcript_fetch
from app.adapters.base import EngineRunSnapshot
from app.adapters.transcript_fetch import TranscriptUrlRejected
from app.adapters import mock_dograh
from app.services import transcript_retrieval
from tests.fixture_transcript_server import FIXTURE_HOST, FixtureServer

#: The port allowance the *tests* pass explicitly. Production never supplies one;
#: see ``DEFAULT_TLS_PORTS`` and the tests in ``test_m2_5_1_security.py`` that pin
#: the strict default.
def _ports(server: FixtureServer):
    return (None, 443, server.bound_port)


def _fixture_fetch(server: FixtureServer):
    """The real production transport, pointed at the local fixture server."""
    return transcript_fetch.make_http_fetch(
        resolver=lambda host, port: ["127.0.0.1"],
        ca_file=server.ca_bundle,
        allow_private_resolution=True,
    )


def _transcript_document(questions: int = 3):
    turns = dograh_fixtures.make_transcript_turns(questions=questions)
    return {"transcript": turns}


# ===================================================================== #
# 1. The primary path: real HTTPS, real worker, real reconciler
# ===================================================================== #
def test_the_worker_retrieves_a_transcript_over_real_https(client, make_candidate, make_job, make_application, db):
    """Mock run -> canonical result with a URL -> HTTPS fetch -> ingest.

    This is the test M2.5 was missing: if retrieval is not wired, the call lands
    with zero turns and this fails.
    """
    from app.models import Call, TranscriptEntry

    document = _transcript_document(questions=3)
    expected_turns = len(dograh_fixtures.make_transcript_turns(questions=3))

    with FixtureServer(document=document) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())

        candidate, job, application = _ready(
        make_candidate, make_job, make_application, phone="+919000080001"
    )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        CallWorker(
            worker_id="retrieval-worker",
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=[FIXTURE_HOST],
            transcript_fetch=_fixture_fetch(server),
            transcript_allowed_ports=_ports(server),
        ).drain()

        row = db.get(Call, call["id"])
        db.refresh(row)

        # The provider really served a document over TLS.
        assert len(server.requests) == 1, server.requests
        assert server.requests[0]["path"].startswith(
            "/api/v1/public/download/workflow/tok_mock-"
        )

        # ...and it became transcript rows.
        entries = (
            db.query(TranscriptEntry)
            .filter(TranscriptEntry.call_id == row.id)
            .order_by(TranscriptEntry.turn_index)
            .all()
        )
        assert len(entries) == expected_turns
        assert row.call_status == "completed"
        assert row.call_outcome == "screening_completed"

        # Speaker mapping came from the provider spellings.
        speakers = [entry.speaker for entry in entries]
        assert "ai_agent" in speakers
        assert "candidate" in speakers
        # Ordering is by conversation position, not insertion order.
        assert [entry.turn_index for entry in entries] == list(range(expected_turns))


def test_retrieval_records_its_outcome_on_the_reconcile_result(client, make_candidate, make_job, make_application, db):
    from app.services import reconciliation
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call

    with FixtureServer(document=_transcript_document()) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())
        candidate, job, application = _ready(
            make_candidate, make_job, make_application, phone="+919000080002"
        )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        CallWorker(
            worker_id="w",
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=[FIXTURE_HOST],
            transcript_fetch=_fixture_fetch(server),
            transcript_allowed_ports=_ports(server),
        ).drain()

        row = db.get(Call, call["id"])
        row.call_status = "in_progress"
        row.reconciliation_state = "pending"
        db.flush()

        result = reconciliation.reconcile_call(
            db,
            get_call_adapter(),
            row,
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=[FIXTURE_HOST],
            transcript_fetch=_fixture_fetch(server),
            transcript_allowed_ports=_ports(server),
        )

    assert result.details["retrieval"]["state"] == "retrieved"
    assert result.details["retrieval"]["detail"] == "ok"


# ===================================================================== #
# 2. Retrieval is genuinely gated, not merely available
# ===================================================================== #
def test_a_url_alone_yields_no_turns_when_retrieval_is_disabled(client, make_candidate, make_job, make_application, db):
    """The fetch is opt-in. Disabled means no request, and no invented turns."""
    from app.models import Call, TranscriptEntry

    with FixtureServer(document=_transcript_document()) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())
        candidate, job, application = _ready(
            make_candidate, make_job, make_application, phone="+919000080003"
        )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        CallWorker(worker_id="w").drain()

        row = db.get(Call, call["id"])
        entries = db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()

    assert server.requests == [], "retrieval was disabled; nothing may be fetched"
    assert entries == 0
    # The call still reconciles: a missing transcript is not a failed call.
    assert row.call_status == "completed"


def test_an_empty_allow_list_refuses_to_fetch_even_when_enabled(client, make_candidate, make_job, make_application, db):
    from app.models import Call, TranscriptEntry

    with FixtureServer(document=_transcript_document()) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())
        candidate, job, application = _ready(
            make_candidate, make_job, make_application, phone="+919000080011"
        )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        CallWorker(
            worker_id="w",
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=[],          # misconfiguration
            transcript_fetch=_fixture_fetch(server),
            transcript_allowed_ports=_ports(server),
        ).drain()

        entries = db.query(TranscriptEntry).filter(
            TranscriptEntry.call_id == call["id"]
        ).count()

    assert server.requests == [], "an empty allow-list must fetch nothing"
    assert entries == 0


def test_a_host_that_is_not_allow_listed_is_never_contacted(client, make_candidate, make_job, make_application, db):
    from app.models import Call, TranscriptEntry

    with FixtureServer(document=_transcript_document()) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())
        candidate, job, application = _ready(
            make_candidate, make_job, make_application, phone="+919000080005"
        )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        CallWorker(
            worker_id="w",
            transcript_fetch_enabled=True,
            # The real provider host is deliberately absent.
            transcript_allowed_hosts=["storage.somewhere-else.invalid"],
            transcript_fetch=_fixture_fetch(server),
            transcript_allowed_ports=_ports(server),
        ).drain()

        row = db.get(Call, call["id"])
        entries = db.query(TranscriptEntry).filter(
            TranscriptEntry.call_id == row.id
        ).count()

    assert server.requests == []
    assert entries == 0
    assert row.transcript_state == "failed"


# ===================================================================== #
# 3. Inline transcripts must keep working (no regression)
# ===================================================================== #
def test_an_inline_transcript_is_used_without_any_network_call(client, make_candidate, make_job, make_application, db):
    """A provider that inlines its turns must not trigger a fetch."""
    from app.models import Call, TranscriptEntry

    candidate, job, application = _ready(
        make_candidate, make_job, make_application, phone="+919000080006")
    
    call = _queue_call(client, application["id"])

    from app.services.worker import CallWorker

    def _explode(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("the transport must not be used for an inline transcript")
    

    CallWorker(
        worker_id="w",
        transcript_fetch_enabled=True,
        transcript_allowed_hosts=[FIXTURE_HOST],
        transcript_fetch=_explode,
    ).drain()

    row = db.get(Call, call["id"])
    entries = db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
    assert entries > 0
    assert row.call_status == "completed"


# ===================================================================== #
# 4. Idempotency: a retried reconciliation cannot duplicate lines
# ===================================================================== #
def test_retrieving_the_same_transcript_twice_does_not_duplicate_turns(client, make_candidate, make_job, make_application, db):
    from app.services import reconciliation
    from app.adapters.mock_dograh import get_call_adapter
    from app.models import Call, TranscriptEntry

    with FixtureServer(document=_transcript_document()) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())
        candidate, job, application = _ready(
            make_candidate, make_job, make_application, phone="+919000080007"
        )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        fetch = _fixture_fetch(server)
        CallWorker(
            worker_id="w",
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=[FIXTURE_HOST],
            transcript_fetch=fetch,
            transcript_allowed_ports=_ports(server),
        ).drain()

        row = db.get(Call, call["id"])
        first = db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()
        assert first > 0

        # Force a second full pass over the same provider result.
        row.call_status = "in_progress"
        row.reconciliation_state = "pending"
        db.flush()
        reconciliation.reconcile_call(
            db,
            get_call_adapter(),
            row,
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=[FIXTURE_HOST],
            transcript_fetch=fetch,
            transcript_allowed_ports=_ports(server),
        )

        second = db.query(TranscriptEntry).filter(TranscriptEntry.call_id == row.id).count()

    assert first == second, "re-ingesting the same run duplicated transcript rows"
    assert len(server.requests) == 2, "each reconciliation fetched once"


# ===================================================================== #
# 5. Failure handling
# ===================================================================== #
def test_a_rejected_url_fails_the_transcript_without_retrying(client, make_candidate, make_job, make_application, db):
    """A security rejection is final: the URL will not improve.

    Here the payload's URL is on a host that is not allow-listed, which is caught
    structurally — the transport is never reached and no request is made.
    """
    from app.models import Call, TranscriptEntry

    with FixtureServer(document=_transcript_document()) as server:
        mock_dograh.set_mock_transcript_base_url(server.base_url())
        candidate, job, application = _ready(
            make_candidate, make_job, make_application, phone="+919000080042"
        )
        call = _queue_call(client, application["id"])

        from app.services.worker import CallWorker

        CallWorker(
            worker_id="w",
            transcript_fetch_enabled=True,
            transcript_allowed_hosts=["somewhere-else.invalid"],
            transcript_fetch=_fixture_fetch(server),
            transcript_allowed_ports=_ports(server),
        ).drain()

        row = db.get(Call, call["id"])
        entries = db.query(TranscriptEntry).filter(
            TranscriptEntry.call_id == row.id
        ).count()

    assert entries == 0
    assert server.requests == [], "a rejected host must never be contacted"
    assert row.transcript_state == "failed"
    # The call is still reconciled: only the conversation is missing.
    assert row.call_status == "completed"


def test_a_transient_failure_is_reported_as_retryable():
    """500 from the endpoint: bounded retries, then a retryable failure."""
    attempts = {"count": 0}

    def flaky(url, timeout):
        attempts["count"] += 1
        return {"status_code": 500, "headers": {}, "body": b""}

    outcome = transcript_retrieval.retrieve_transcript(
        EngineRunSnapshot(
            external_call_id="r", status=None, transcript_url=f"https://{FIXTURE_HOST}/t"
        ),
        enabled=True,
        allowed_hosts=[FIXTURE_HOST],
        fetch=flaky,
    )

    assert outcome.state == "failed"
    assert outcome.retryable is True
    assert attempts["count"] == transcript_fetch.MAX_ATTEMPTS


def test_a_rejected_url_is_never_retried():
    attempts = {"count": 0}

    def should_not_run(url, timeout):  # pragma: no cover - must not be called
        attempts["count"] += 1
        raise AssertionError("a rejected URL must not reach the transport")
    

    outcome = transcript_retrieval.retrieve_transcript(
        EngineRunSnapshot(
            external_call_id="r",
            status=None,
            transcript_url="https://attacker.test/transcript",
        ),
        enabled=True,
        allowed_hosts=[FIXTURE_HOST],
        fetch=should_not_run,
    )

    assert outcome.state == "failed"
    assert outcome.retryable is False
    assert attempts["count"] == 0
    assert outcome.detail.startswith("rejected:")
    


# ===================================================================== #
# 6. URL mode actually withholds inline turns
# ===================================================================== #
def test_url_mode_withholds_inline_turns_so_the_fetch_is_required():
    mock_dograh.set_mock_transcript_base_url("https://files.example.invalid")
    
    try:
        adapter = mock_dograh.get_call_adapter()
        from app.adapters.base import InitiateCallRequest

        request = InitiateCallRequest(
            draven_call_id=1,
            candidate_first_name="Ada",
            candidate_phone="+919000080009",
            job_title="Backend Engineer",
            questions=[{"field_key": "notice_period", "question_text": "?"}],
            recording_permitted=False,
        )
        result = adapter.initiate(request)
        fetched = adapter.fetch_run(result.external_call_id)

        assert fetched.turns == [], "URL mode must not also inline the turns"
        assert fetched.transcript_url.startswith("https://files.example.invalid/")
    
        assert "tok_" + result.external_call_id in fetched.transcript_url
    finally:
        mock_dograh.set_mock_transcript_base_url(None)


def test_in_process_mode_still_inlines_turns():
    from app.adapters.base import InitiateCallRequest

    adapter = mock_dograh.get_call_adapter()
    request = InitiateCallRequest(
        draven_call_id=1,
        candidate_first_name="Ada",
        candidate_phone="+919000080010",
        job_title="Backend Engineer",
        questions=[{"field_key": "notice_period", "question_text": "?"}],
        recording_permitted=False,
    )
    result = adapter.initiate(request)
    fetched = adapter.fetch_run(result.external_call_id)
    assert fetched.turns, "in-process mode must still return the conversation"


# --------------------------------------------------------------------- #
# Helpers (kept local so this file has no import-order surprises)
# --------------------------------------------------------------------- #
#: Local helper, matching the convention in ``test_m2_5_integration.py``.
def _ready(make_candidate, make_job, make_application, *, phone: str = "+919000080000"):
    candidate = make_candidate(phone=phone)
    job = make_job(title="Backend Engineer")
    application = make_application(candidate["id"], job["id"])
    return candidate, job, application


def _queue_call(client, application_id: int):
    response = client.post(
        "/api/calls/start",
        json={"application_id": application_id, "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202, response.text
    return response.json()["call"]
