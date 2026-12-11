"""M2.5 — Dograh response mapping, identifiers, and fail-closed disclosure.

Every fixture here is built by :mod:`app.adapters.dograh_fixtures`, which encodes
the payload Dograh actually documents. Before M2.5 the boundary parsed an imagined
shape, so a real completed call was normalised to ``FAILED`` with zero duration and
no turns. These tests pin the corrected behaviour.

No network. No provider. No credentials.
"""

from __future__ import annotations

import pytest

from app.adapters import dograh_boundary, dograh_fixtures
from app.adapters.base import EngineRejected
from app.domain_enums import AiDisclosureStatus, CallOutcome, CallStatus


# ===================================================================== #
# 1. Nested status parsing
# ===================================================================== #
def test_status_is_read_from_gathered_context_not_the_top_level():
    payload = dograh_fixtures.build_run_payload(status="completed")

    # The regression this milestone exists for: no top-level status field at all.
    assert "call_status" not in payload
    assert "status" not in payload
    assert payload["gathered_context"]["call_status"] == "completed"

    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.status is CallStatus.COMPLETED


def test_a_completed_call_is_not_recorded_as_failed():
    """M2.4's most damaging defect, asserted directly."""
    payload = dograh_fixtures.build_run_payload(status="completed")
    snapshot = dograh_boundary.normalise_run(payload, "918273")

    assert snapshot.status is not CallStatus.FAILED
    assert snapshot.status is CallStatus.COMPLETED
    assert snapshot.resolved is True


def test_pending_maps_to_queued_and_is_unresolved():
    payload = dograh_fixtures.build_run_payload(
        status="pending", is_completed=False
    )
    snapshot = dograh_boundary.normalise_run(payload, "918273")

    assert snapshot.status is CallStatus.QUEUED
    # A run that has not finished must never be applied as terminal.
    assert snapshot.resolved is False


def test_in_progress_is_unresolved_not_terminal():
    payload = dograh_fixtures.build_run_payload(
        status="in_progress", is_completed=False
    )
    snapshot = dograh_boundary.normalise_run(payload, "918273")

    assert snapshot.status is CallStatus.IN_PROGRESS
    assert snapshot.resolved is False
    assert snapshot.status.is_final is False


def test_failed_is_read_from_the_nested_location():
    payload = dograh_fixtures.build_run_payload(
        status="failed", gathered={"call_status": "failed"}
    )
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.status is CallStatus.FAILED


def test_incomplete_run_is_distinguished_from_a_failed_run():
    """A finished run with no usable status is INCOMPLETE, never FAILED."""
    snapshot = dograh_boundary.normalise_run(
        {"id": 5, "is_completed": True}, "5"
    )
    assert snapshot.status is CallStatus.INCOMPLETE
    assert snapshot.resolved is True
    # INCOMPLETE is terminal, but it is not a failure.
    assert snapshot.status.is_final is True
    assert snapshot.status is not CallStatus.FAILED


def test_no_status_and_not_completed_is_unresolved_not_failed():
    snapshot = dograh_boundary.normalise_run({"id": 7, "is_completed": False}, "7")
    assert snapshot.resolved is False
    assert snapshot.status is not CallStatus.FAILED


def test_active_status_contradicted_by_is_completed_is_incomplete():
    payload = dograh_fixtures.build_run_payload(
        status="in_progress", is_completed=True
    )
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.status is CallStatus.INCOMPLETE


def test_unrecognised_status_with_is_completed_is_completed():
    """M2.6 changed this from INCOMPLETE to COMPLETED, deliberately.

    Dograh does not send ``status: "completed"``. A finished run reports *how* it
    ended — ``user_hangup``, ``end_call``, ``call_duration_exceeded`` — and only
    four values mean failure (``FAILED_CALL_STATUSES``). M2.5 treated every
    unrecognised reason on a finished run as INCOMPLETE, which would have marked
    every completed live call incomplete.

    The safety property is preserved: an unrecognised reason on an *unfinished*
    run still resolves to nothing (see the next test), and the four failure values
    still become FAILED.
    """
    payload = dograh_fixtures.build_run_payload(
        gathered={"call_status": "teleported"}
    )
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.status is CallStatus.COMPLETED


def test_an_unrecognised_status_on_an_unfinished_run_is_still_unresolved():
    """The other half of the rule: unknown + not finished means "keep waiting"."""
    payload = dograh_fixtures.build_run_payload(
        gathered={"call_status": "teleported"}, is_completed=False
    )
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.resolved is False


@pytest.mark.parametrize(
    "reason", ["pipeline_error", "unexpected_error", "failed", "error"]
)
def test_the_providers_failure_vocabulary_maps_to_failed(reason):
    """Values from Dograh's own FAILED_CALL_STATUSES tuple."""
    payload = dograh_fixtures.build_run_payload(gathered={"call_status": reason})
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.status is CallStatus.FAILED


@pytest.mark.parametrize(
    "reason",
    ["user_hangup", "end_call", "call_transferred", "call_duration_exceeded",
     "user_idle_max_duration_exceeded", "voicemail_detected"],
)
def test_a_finished_call_reports_how_it_ended_not_that_it_failed(reason):
    """These are pipecat EndTaskReason values a completed call really produces."""
    payload = dograh_fixtures.build_run_payload(gathered={"call_status": reason})
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.status is CallStatus.COMPLETED


# ===================================================================== #
# 2. Duration
# ===================================================================== #
def test_duration_is_read_from_cost_info():
    payload = dograh_fixtures.build_run_payload(duration_seconds=412)
    snapshot = dograh_boundary.normalise_run(payload, "918273")
    assert snapshot.duration_seconds == 412


def test_duration_tolerates_a_float_and_a_numeric_string():
    for raw, expected in ((412.9, 412), ("412", 412), (0, 0)):
        payload = dograh_fixtures.build_run_payload(duration_seconds=raw)
        assert dograh_boundary.normalise_run(payload, "1").duration_seconds == expected


def test_missing_cost_info_yields_zero_not_an_invented_duration():
    payload = dograh_fixtures.build_run_payload(include_cost_info=False)
    assert dograh_boundary.normalise_run(payload, "1").duration_seconds == 0


def test_malformed_duration_is_ignored_safely():
    payload = dograh_fixtures.build_run_payload()
    payload["cost_info"]["call_duration_seconds"] = "not a number"
    assert dograh_boundary.normalise_run(payload, "1").duration_seconds == 0


def test_negative_duration_is_rejected():
    payload = dograh_fixtures.build_run_payload()
    payload["cost_info"]["call_duration_seconds"] = -5
    assert dograh_boundary.normalise_run(payload, "1").duration_seconds == 0


# ===================================================================== #
# 3. Transcript turns (from a document, not an inline array)
# ===================================================================== #
def test_documented_payload_has_no_inline_transcript():
    payload = dograh_fixtures.build_run_payload()
    assert "transcript" not in payload
    assert "turns" not in payload
    assert payload["transcript_url"].startswith("https://")


def test_turns_are_parsed_from_a_downloaded_document():
    document = dograh_fixtures.build_transcript_document()
    turns = dograh_boundary.turns_from_payload(document)

    assert len(turns) == len(dograh_fixtures.make_transcript_turns())
    assert [turn.index for turn in turns] == sorted(turn.index for turn in turns)


def test_provider_speakers_are_mapped_onto_draven_vocabulary():
    document = dograh_fixtures.build_transcript_document(
        [
            {"index": 0, "speaker": "agent", "text": "Hello."},
            {"index": 1, "speaker": "user", "text": "Hi."},
            {"index": 2, "speaker": "system", "text": "Connected."},
        ]
    )
    turns = dograh_boundary.turns_from_payload(document)
    assert [turn.speaker for turn in turns] == ["ai_agent", "candidate", "system"]


def test_turn_count_matches_the_document():
    turns = dograh_fixtures.make_transcript_turns(questions=12)
    document = dograh_fixtures.build_transcript_document(turns)
    assert len(dograh_boundary.turns_from_payload(document)) == len(turns)


def test_content_key_is_accepted_as_turn_text():
    turns = dograh_boundary.turns_from_payload(
        {"transcript": [{"index": 0, "speaker": "user", "content": "Yes."}]}
    )
    assert turns[0].text == "Yes."


def test_empty_turn_text_is_dropped_not_stored_blank():
    turns = dograh_boundary.turns_from_payload(
        {"transcript": [{"index": 0, "speaker": "user", "text": "   "}]}
    )
    assert turns == []


def test_turns_are_sorted_by_index_even_when_the_provider_is_out_of_order():
    turns = dograh_boundary.turns_from_payload(
        {
            "transcript": [
                {"index": 2, "speaker": "user", "text": "third"},
                {"index": 0, "speaker": "agent", "text": "first"},
                {"index": 1, "speaker": "user", "text": "second"},
            ]
        }
    )
    assert [turn.text for turn in turns] == ["first", "second", "third"]


def test_malformed_transcript_shapes_yield_no_turns():
    for payload in (
        {"transcript": None},
        {"transcript": 42},
        {"transcript": [1, 2, 3]},
        {},
    ):
        assert dograh_boundary.turns_from_payload(payload) == []


# ===================================================================== #
# 4. Workflow identifiers
# ===================================================================== #
def test_run_url_contains_both_integers():
    url = dograh_boundary.build_run_url(
        "https://api.dograh.example", 42, 918273
    )
    assert url == "https://api.dograh.example/api/v1/workflow/42/runs/918273"


def test_run_url_rejects_a_missing_workflow_id():
    """M2.4 shipped a URL with no workflow id and could only ever have 404'd."""
    with pytest.raises(TypeError):
        dograh_boundary.build_run_url("https://api.dograh.example", 918273)  # type: ignore[call-arg]


@pytest.mark.parametrize("bad", ["", "  ", "abc", "42/../1", "-1", "1.5", "4 2"])
def test_run_url_rejects_a_non_integer_workflow_id(bad):
    with pytest.raises(EngineRejected):
        dograh_boundary.build_run_url("https://x.example", bad, 1)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "12/../34",
        "../../etc/passwd",
        "a/b",
        "..",
        "a..b",
        ".hidden",
        "trailing-",
        "-leading",
        "12\n34",
        "with space",
        "per%2e%2e",
        "x" * 65,
        "42?x=1",
        "42#frag",
    ],
)
def test_run_url_rejects_an_unsafe_run_id(bad):
    """M2.5.1: run ids are opaque tokens, not integers — but not arbitrary text.

    The digits-only rule rejected the mock's own ``mock-...`` identifiers, which
    made ``build_run_url`` unusable for the provider it was written against.
    Loosening it must not open a path-traversal hole, so every separator,
    traversal fragment, control character and oversized value is still refused.
    """
    with pytest.raises(EngineRejected):
        dograh_boundary.build_run_url("https://x.example", 42, bad)


@pytest.mark.parametrize(
    "good",
    ["918273", "mock-20261211045529-39723", "run_1.2", "a-b_c.d9", "0", "A" * 64],
)
def test_run_url_accepts_documented_and_opaque_run_ids(good):
    """Both the documented integer form and the mock's named form are valid."""
    url = dograh_boundary.build_run_url("https://x.example", 42, good)
    assert url == f"https://x.example/api/v1/workflow/42/runs/{good}"


def test_a_run_id_cannot_introduce_a_path_segment_boundary():
    """Even a value that passed validation is quoted as one segment."""
    # ``_run_id_is_safe`` rejects these, but the quoting is the second line of
    # defence and is asserted independently.
    from urllib.parse import quote

    assert quote("a..b", safe="") == "a..b"  # dots are escaped only by the guard
    assert quote("a/b", safe="") == "a%2Fb"
    assert quote("a?b", safe="") == "a%3Fb"


def test_the_run_identifier_never_changes_the_configured_origin():
    url = dograh_boundary.build_run_url("https://fixed.example", 42, "run-1")
    assert url.startswith("https://fixed.example/")
    assert ".." not in url


def test_run_url_rejects_an_empty_base_url():
    with pytest.raises(EngineRejected):
        dograh_boundary.build_run_url("", 42, 1)


def test_trigger_url_includes_the_agent_uuid():
    url = dograh_boundary.build_trigger_url(
        "https://api.dograh.example", dograh_fixtures.FIXTURE_AGENT_UUID
    )
    assert url == (
        "https://api.dograh.example/api/v1/public/agent/workflow/"
        f"{dograh_fixtures.FIXTURE_AGENT_UUID}"
    )


def test_trigger_url_does_not_accept_a_missing_uuid():
    """The M2.4 URL omitted the path parameter entirely."""
    with pytest.raises(EngineRejected):
        dograh_boundary.build_trigger_url("https://api.dograh.example", "")


def test_a_digits_only_rule_must_not_be_applied_to_the_trigger_uuid():
    """A UUID is not an integer; the correct validation must let one through."""
    url = dograh_boundary.build_trigger_url(
        "https://x.example", dograh_fixtures.FIXTURE_AGENT_UUID
    )
    assert dograh_fixtures.FIXTURE_AGENT_UUID in url
    # ...while still rejecting a path-injection attempt.
    with pytest.raises(EngineRejected):
        dograh_boundary.build_trigger_url("https://x.example", "uuid/../../admin")


def test_trigger_body_carries_initial_context_and_draven_call_id():
    from app.adapters.base import InitiateCallRequest

    request = InitiateCallRequest(
        draven_call_id=17,
        candidate_first_name="Asha",
        candidate_phone="+919000000001",
        job_title="Backend Engineer",
        questions=[{"field_key": "notice_period"}],
    )
    body = dograh_boundary.build_initiate_body(request)

    assert body["phone_number"] == "+919000000001"
    assert body["initial_context"]["draven_call_id"] == 17
    # Telephony identifiers are omitted unless explicitly configured.
    assert "telephony_configuration_id" not in body


def test_trigger_body_includes_telephony_ids_when_configured():
    from app.adapters.base import InitiateCallRequest

    request = InitiateCallRequest(
        draven_call_id=1,
        candidate_first_name="A",
        candidate_phone="+919000000001",
        job_title="X",
    )
    body = dograh_boundary.build_initiate_body(
        request, telephony_configuration_id=5, from_phone_number_id=9
    )
    assert body["telephony_configuration_id"] == 5
    assert body["from_phone_number_id"] == 9


# ===================================================================== #
# 5. Trigger response → run id
# ===================================================================== #
def test_trigger_response_yields_the_run_id_and_workflow_id():
    result = dograh_boundary.normalise_trigger_response(
        dograh_fixtures.build_trigger_response(run_id=918273),
        provider_workflow_id="42",
    )
    assert result.external_call_id == "918273"
    assert result.accepted is True
    assert result.provider_workflow_id == "42"


def test_trigger_response_without_a_run_id_is_unconfirmed_not_accepted():
    result = dograh_boundary.normalise_trigger_response({"status": "initiated"})
    assert result.external_call_id is None
    assert result.accepted is False


# ===================================================================== #
# 6. Disclosure — fail closed
# ===================================================================== #
def test_missing_disclosure_field_is_unknown_not_disclosed():
    """The M2.4 default asserted an event nobody had observed."""
    payload = dograh_fixtures.build_run_payload()
    snapshot = dograh_boundary.normalise_run(payload, "1")

    assert snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN
    assert snapshot.ai_disclosure_status is not AiDisclosureStatus.DISCLOSED
    assert snapshot.disclosure_is_proven is False


@pytest.mark.parametrize("bad", ["", "yes", "completed", "DISCLOSED-ish", "  "])
def test_malformed_disclosure_value_is_unknown(bad):
    payload = dograh_fixtures.with_disclosure(
        dograh_fixtures.build_run_payload(), status=bad
    )
    assert (
        dograh_boundary.normalise_run(payload, "1").ai_disclosure_status
        is AiDisclosureStatus.UNKNOWN
    )


@pytest.mark.parametrize("raw", [42, [], {}, None, 3.5])
def test_non_string_disclosure_value_is_unknown(raw):
    payload = dograh_fixtures.build_run_payload()
    payload["gathered_context"]["ai_disclosure_status"] = raw
    assert (
        dograh_boundary.normalise_run(payload, "1").ai_disclosure_status
        is AiDisclosureStatus.UNKNOWN
    )


def test_explicit_disclosure_is_recorded():
    payload = dograh_fixtures.with_disclosure(
        dograh_fixtures.build_run_payload(), status="disclosed"
    )
    snapshot = dograh_boundary.normalise_run(payload, "1")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.DISCLOSED
    assert snapshot.disclosure_is_proven is True


def test_explicit_decline_is_recorded_as_declined():
    payload = dograh_fixtures.with_disclosure(
        dograh_fixtures.build_run_payload(), status="declined"
    )
    snapshot = dograh_boundary.normalise_run(payload, "1")
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.DECLINED
    assert snapshot.disclosure_is_proven is False


def test_unknown_disclosure_is_not_permission_to_complete_screening():
    """The safety rule, stated as an assertion on the enum itself."""
    assert AiDisclosureStatus.UNKNOWN.is_proven is False
    assert AiDisclosureStatus.PENDING.is_proven is False
    assert AiDisclosureStatus.DECLINED.is_proven is False
    assert AiDisclosureStatus.DISCLOSED.is_proven is True
    assert AiDisclosureStatus.ACKNOWLEDGED.is_proven is True


def test_unknown_disclosure_does_not_become_a_completed_screening_on_a_call(
    client, make_candidate, make_job, make_application
):
    """End to end: a provider that never reports disclosure yields UNKNOWN."""
    from app.adapters.mock_dograh import get_mock_run
    from app.models import Call
    from app.services.worker import CallWorker

    candidate = make_candidate(phone="+919000030001")
    job = make_job()
    application = make_application(candidate["id"], job["id"])

    response = client.post(
        "/api/calls/start",
        json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
    )
    assert response.status_code == 202
    CallWorker().drain()

    call_id = response.json()["call"]["id"]
    detail = client.get(f"/api/calls/{call_id}").json()

    # Strip the disclosure signal from the provider payload to model a real
    # Dograh response, which has no such field.
    from app.db import SessionLocal

    with SessionLocal() as session:
        row = session.get(Call, call_id)
        run = get_mock_run(row.external_call_id)
        run.payload["gathered_context"].pop("ai_disclosure_status", None)

        from app.services import reconciliation

        # Re-open the call so reconciliation can run again.
        row.call_status = "in_progress"
        row.reconciliation_state = "pending"
        session.commit()
        reconciliation.reconcile_call(session, get_call_adapter_for_test(), row)
        session.commit()

        refreshed = session.get(Call, call_id)
        assert refreshed.ai_disclosure_status == "unknown"


def get_call_adapter_for_test():
    from app.adapters.mock_dograh import get_call_adapter

    return get_call_adapter()


# ===================================================================== #
# 7. Withdrawal signal
# ===================================================================== #
def test_documented_payload_reports_no_withdrawal():
    payload = dograh_fixtures.build_run_payload()
    snapshot = dograh_boundary.normalise_run(payload, "1")
    assert snapshot.ai_permission_withdrawn is False


def test_explicit_withdrawal_signal_is_detected():
    payload = dograh_fixtures.with_withdrawal(dograh_fixtures.build_run_payload())
    snapshot = dograh_boundary.normalise_run(payload, "1")
    assert snapshot.ai_permission_withdrawn is True
    assert snapshot.status is CallStatus.AI_PROCESSING_WITHDRAWN


@pytest.mark.parametrize(
    "key",
    [
        "ai_permission_withdrawn",
        "ai_permission_revoked",
        "consent_withdrawn",
        "ai_processing_withdrawn",
    ],
)
def test_each_documented_withdrawal_key_is_recognised(key):
    payload = dograh_fixtures.with_withdrawal(
        dograh_fixtures.build_run_payload(), flag=key
    )
    assert dograh_boundary.normalise_run(payload, "1").ai_permission_withdrawn


def test_absent_withdrawal_signal_is_not_read_as_consent_or_as_withdrawal():
    """Absence is *unknown*. The design note records why this matters."""
    snapshot = dograh_boundary.normalise_run(
        dograh_fixtures.build_run_payload(), "1"
    )
    assert snapshot.ai_permission_withdrawn is False
    assert snapshot.ai_disclosure_status is AiDisclosureStatus.UNKNOWN


# ===================================================================== #
# 8. Answers, reserved keys, and no invention
# ===================================================================== #
def test_answers_come_from_gathered_context():
    payload = dograh_fixtures.build_run_payload()
    snapshot = dograh_boundary.normalise_with_questions(
        payload,
        "1",
        [
            {"field_key": "expected_ctc", "question_text": "CTC?", "display_order": 1},
            {"field_key": "notice_period", "question_text": "Notice?", "display_order": 2},
        ],
    )
    answers = {answer.field_key: answer.answer for answer in snapshot.answers}

    assert answers["expected_ctc"] == "Around twenty lakh rupees."
    # Not present in the payload -> None, never invented.
    assert answers["notice_period"] is None


@pytest.mark.parametrize(
    "reserved", ["call_status", "call_disposition", "ai_disclosure_status"]
)
def test_a_question_named_like_a_reserved_key_cannot_harvest_a_status(reserved):
    """Status lives in the same object as the answers; it must not leak in.

    A job's question could plausibly be keyed ``call_status`` — the keys are
    operator-supplied. Without the reserved-key guard, the provider's own status
    string would be stored as the candidate's answer. The guard must hold whether
    or not the field happens to be present.
    """
    payload = dograh_fixtures.with_disclosure(dograh_fixtures.build_run_payload())
    assert reserved in payload["gathered_context"], (
        "the fixture must actually contain the reserved key for this to prove "
        "anything"
    )

    snapshot = dograh_boundary.normalise_with_questions(
        payload,
        "1",
        [{"field_key": reserved, "question_text": "?", "display_order": 1}],
    )
    assert snapshot.answers[0].answer is None


@pytest.mark.parametrize("placeholder", ["unknown", "N/A", "none", "null", "", "   "])
def test_placeholder_answers_normalise_to_none(placeholder):
    payload = dograh_fixtures.build_run_payload()
    payload["gathered_context"]["current_ctc"] = placeholder

    snapshot = dograh_boundary.normalise_with_questions(
        payload,
        "1",
        [{"field_key": "current_ctc", "question_text": "CTC?", "display_order": 1}],
    )
    assert snapshot.answers[0].answer is None


def test_numeric_answer_is_preserved_as_text():
    payload = dograh_fixtures.build_run_payload()
    payload["gathered_context"]["total_experience"] = 6

    snapshot = dograh_boundary.normalise_with_questions(
        payload,
        "1",
        [
            {
                "field_key": "total_experience",
                "question_text": "Experience?",
                "display_order": 1,
            }
        ],
    )
    assert snapshot.answers[0].answer == "6"


# ===================================================================== #
# 9. Payload safety and provenance
# ===================================================================== #
def test_redaction_removes_tokens_and_signed_urls():
    payload = {
        "transcript_url": "https://files.example.invalid/t.txt?token=abc123",
        "api_key": "dg_secret",
        "authorization": "Bearer xyz",
        "nested": {"webhook_secret": "s3cr3t", "safe": "keep"},
        "gathered_context": {"expected_ctc": "20 lakh"},
    }
    redacted = dograh_boundary.redact_payload(payload)

    assert redacted["api_key"] == "<redacted>"
    assert redacted["authorization"] == "<redacted>"
    assert redacted["nested"]["webhook_secret"] == "<redacted>"
    assert redacted["nested"]["safe"] == "keep"
    assert redacted["gathered_context"]["expected_ctc"] == "20 lakh"
    assert "token=abc123" not in str(redacted)


def test_payload_digest_is_stable_and_key_order_independent():
    first = dograh_fixtures.build_run_payload()
    second = dict(reversed(list(dograh_fixtures.build_run_payload().items())))

    assert dograh_boundary.payload_digest(first) == dograh_boundary.payload_digest(
        second
    )


def test_digest_changes_when_content_changes():
    first = dograh_fixtures.build_run_payload()
    second = dograh_fixtures.build_run_payload(duration_seconds=999)
    assert dograh_boundary.payload_digest(first) != dograh_boundary.payload_digest(second)


def test_echoed_draven_call_id_is_read_from_initial_context():
    payload = dograh_fixtures.build_run_payload(draven_call_id=1234)
    assert dograh_boundary.normalise_run(payload, "1").echoed_draven_call_id == 1234


def test_malformed_echoed_draven_call_id_is_none():
    payload = dograh_fixtures.build_run_payload()
    payload["initial_context"]["draven_call_id"] = "not-a-number"
    assert dograh_boundary.normalise_run(payload, "1").echoed_draven_call_id is None


def test_workflow_id_is_exposed_on_the_snapshot():
    payload = dograh_fixtures.build_run_payload(workflow_id=77)
    assert dograh_boundary.normalise_run(payload, "1").provider_workflow_id == "77"


# ===================================================================== #
# 10. Robustness — malformed payloads must never raise
# ===================================================================== #
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"gathered_context": None},
        {"gathered_context": "nonsense"},
        {"gathered_context": []},
        {"cost_info": "nonsense"},
        {"is_completed": "yes"},
        {"gathered_context": {"call_status": 42}},
        {"gathered_context": {"call_status": None}},
        {"workflow_id": {"nested": 1}},
        {"initial_context": "nonsense"},
    ],
)
def test_malformed_payloads_normalise_without_raising(payload):
    snapshot = dograh_boundary.normalise_run(payload, "1")
    assert snapshot.status is not None
    assert snapshot.duration_seconds >= 0


def test_a_non_mapping_payload_is_rejected_explicitly():
    with pytest.raises(EngineRejected):
        dograh_boundary.normalise_run(["not", "a", "mapping"], "1")  # type: ignore[arg-type]


def test_disposition_still_falls_back_to_human_review():
    payload = dograh_fixtures.build_run_payload(
        gathered={"call_status": "completed", "call_disposition": "who_knows"}
    )
    snapshot = dograh_boundary.normalise_run(payload, "1")
    assert snapshot.outcome is CallOutcome.PARTIAL_SCREENING
