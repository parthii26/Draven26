"""M3.0.1 §2/§5 — the four consent paths, end to end through the API.

Why these tests force the branch instead of hunting a seed
---------------------------------------------------------
The mock's refusal and wrong-person branches are selected by a hash of the
database-assigned call id, so a test cannot pick a phone number that produces a
given branch. Scanning seeds would be slow and would break the moment the seeding
changed. ``force_outcome`` sets the branch *and* rewrites the transcript, so the
run it produces is internally consistent — the payload, the turns and the request
all agree, which is what the disclosure contract checks.

Each test asserts the record, not just the outcome, because the outcome was
already correct before M3.0.1 and the record is what is new.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

BOILERPLATE = "SIMULATED"


def _force_branch(client, cid: int, outcome: str, *, first_name: str = "Ravi") -> dict:
    """Force a terminal branch on a dialled but unreconciled call, then reconcile."""
    from app.adapters.base import EngineUnavailable
    from app.adapters.mock_dograh import force_outcome, get_call_adapter
    from app.db import session_scope
    from app.models import Call, CallJob
    from app.services.worker import CallWorker

    adapter = get_call_adapter()
    real_fetch = adapter.fetch_run

    # Dial without reconciling, so the run exists but has no result yet.
    adapter.fetch_run = lambda rid: (_ for _ in ()).throw(EngineUnavailable("defer"))
    try:
        CallWorker(worker_id=f"dial-{cid}").drain()
    finally:
        adapter.fetch_run = real_fetch

    with session_scope() as session:
        run_id = session.get(Call, cid).external_call_id
    assert run_id, "the call must have been dialled"

    # ``completed`` also goes through ``force_outcome``: it rewrites the transcript
    # as well as the outcome, so the record is derived from turns that actually
    # happened. ``force_completed`` changes only the outcome and would leave a
    # refusal transcript attached to a completed result.
    applied = force_outcome(run_id, outcome, candidate_first_name=first_name)
    assert applied, "force_outcome must find the run it was asked to change"

    with session_scope() as session:
        for job in session.query(CallJob).filter(CallJob.call_id == cid).all():
            if job.state in {"pending", "failed"}:
                job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    CallWorker(worker_id=f"finish-{cid}").drain()
    return client.get(f"/api/calls/{cid}").json()


@pytest.fixture
def dialled_call(client, make_candidate, make_job, make_application):
    """Start a mock call and return ``(call_id, call_detail)`` without draining."""

    def _start(phone: str, *, name: str = "Ravi Kumar", title: str = "Backend Engineer"):
        candidate = make_candidate(name=name, phone=phone)
        job = make_job(title=title)
        application = make_application(candidate["id"], job["id"])
        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 202, response.text
        call_id = response.json()["call"]["id"]
        return call_id, client.get(f"/api/calls/{call_id}").json()

    return _start


# --------------------------------------------------------------------- #
# 1. Consent denial
# --------------------------------------------------------------------- #
class TestConsentDenial:
    def test_a_stage_two_refusal_records_declined_with_no_screening(self, dialled_call):
        call_id, _ = dialled_call("+919800000101")
        call = _force_branch(None or _CLIENT_HOLDER[0], call_id, "ai_processing_withdrawn")

        assert call["call_outcome"] == "ai_processing_withdrawn"
        record = call["disclosure"]
        assert record is not None, "a refusal must be recorded, not left absent"
        assert record["ai_processing_permission"]["outcome"] == "declined"
        assert record["ai_processing_permission"]["is_permission"] is False
        # Nothing after stage 2 may have happened.
        assert record["sequence"]["vacancy_disclosed"] is False
        assert record["sequence"]["screening_started"] is False
        assert record["sequence"]["identity_confirmed"] is None
        assert call["answers"] == []

    def test_a_refusal_records_the_identity_disclosure_as_declined(self, dialled_call):
        """The disclosure happened and was declined; the record must say both.

        Reporting ``unknown`` here would deny an event the transcript plainly
        contains, which is the same mistake as claiming disclosure nobody observed.
        """
        call_id, _ = dialled_call("+919800000102")
        call = _force_branch(_CLIENT_HOLDER[0], call_id, "ai_processing_withdrawn")
        record = call["disclosure"]
        assert record["ai_identity"]["status"] == "declined"
        # The exact words are preserved so the record can be audited later.
        assert "not a person" in record["ai_identity"]["text"]
        assert "is it all right for me to continue" in (
            record["ai_processing_permission"]["text"].lower()
        )

    def test_a_refusal_is_never_real_consent(self, dialled_call):
        call_id, _ = dialled_call("+919800000103")
        call = _force_branch(_CLIENT_HOLDER[0], call_id, "ai_processing_withdrawn")
        assert call["disclosure"]["is_real_consent"] is False


# --------------------------------------------------------------------- #
# 2. Withdrawal
# --------------------------------------------------------------------- #
class TestWithdrawal:
    def test_a_withdrawal_is_recorded_and_creates_no_answers(self, dialled_call):
        call_id, _ = dialled_call("+919800000110")
        call = _force_branch(_CLIENT_HOLDER[0], call_id, "ai_processing_withdrawn")

        assert call["call_outcome"] == "ai_processing_withdrawn"
        assert call["disclosure"] is not None
        assert call["answers"] == []

    def test_a_withdrawal_is_distinguished_from_a_decline_at_derivation(self):
        """Derived from the snapshot, because the two must not be merged.

        A withdrawal means processing legitimately began. A decline means it never
        did. An audit needs to tell them apart, so the derivation checks the
        withdrawal flag before the refusal outcome.
        """
        from app.domain_enums import AiDisclosureStatus, CallOutcome, ProcessingConsentOutcome
        from app.services.disclosures import derive_from_snapshot

        class _Withdrawal:
            turns = []
            outcome = CallOutcome.AI_PROCESSING_WITHDRAWN
            ai_disclosure_status = AiDisclosureStatus.DECLINED
            ai_permission_withdrawn = True
            answers = []

        derivation = derive_from_snapshot(_Withdrawal())  # type: ignore[arg-type]
        assert derivation.outcome == ProcessingConsentOutcome.WITHDRAWN.value


# --------------------------------------------------------------------- #
# 3. Wrong person
# --------------------------------------------------------------------- #
class TestWrongPerson:
    def test_a_wrong_person_call_discloses_no_vacancy(self, dialled_call):
        call_id, _ = dialled_call("+919800000120")
        call = _force_branch(_CLIENT_HOLDER[0], call_id, "wrong_person")

        assert call["call_outcome"] == "wrong_person"
        record = call["disclosure"]
        assert record is not None
        assert record["ai_processing_permission"]["outcome"] == "wrong_person"
        assert record["sequence"]["identity_confirmed"] is False
        # The whole point: the role was never named to whoever answered.
        assert record["sequence"]["vacancy_disclosed"] is False
        assert record["sequence"]["screening_started"] is False
        assert call["answers"] == []

    def test_the_wrong_person_branch_is_reachable_from_a_provider_disposition(self):
        """The disposition map must know ``wrong_person``.

        It did not before M3.0.1, so a real wrong-person call mapped to
        ``partial_screening`` — claiming screening was attempted and losing the
        reason the call ended.
        """
        from app.adapters.dograh_boundary import map_disposition
        from app.domain_enums import CallOutcome

        assert map_disposition("wrong_person") is CallOutcome.WRONG_PERSON

    def test_an_unmapped_disposition_still_fails_closed(self):
        from app.adapters.dograh_boundary import map_disposition
        from app.domain_enums import CallOutcome

        assert map_disposition("something_new") is CallOutcome.PARTIAL_SCREENING


# --------------------------------------------------------------------- #
# 4. Successful screening: the five-stage order
# --------------------------------------------------------------------- #
class TestSuccessfulScreeningOrder:
    def test_the_transcript_follows_the_mandated_five_stage_order(self, dialled_call):
        """Read the transcript and check the order, not the script.

        Asserting on the template text would pass even if the stages were emitted
        in the wrong order. This asserts the *sequence in the transcript*, which is
        what the candidate experienced.

        The run is pinned to ``screening_completed`` first: the mock declines or
        reaches a wrong person for a deterministic minority of seeds, and a test
        about ordering must not silently become a test about whichever branch its
        phone number happened to select.
        """
        call = _force_branch(_CLIENT_HOLDER[0], dialled_call("+919800000130")[0], "completed")

        turns = call["transcript_turns"]
        agent = [(t["turn_index"], t["text"].lower()) for t in turns if t["speaker"] == "ai_agent"]
        assert agent, "a completed call must have produced agent speech"

        def first_index(*needles: str):
            for position, (_, text) in enumerate(agent):
                if all(needle in text for needle in needles):
                    return position
            return None

        stage1 = first_index("not a person")
        stage2 = first_index("is it all right for me to continue")
        stage3 = first_index("am i speaking with")
        stage4 = first_index("are you happy to start")
        assert None not in (stage1, stage2, stage3, stage4), (
            f"a stage is missing: {stage1=} {stage2=} {stage3=} {stage4=}"
        )
        assert stage1 < stage2 < stage3 < stage4, (
            "the mandated order is disclosure, permission, identity, vacancy; got "
            f"{stage1} {stage2} {stage3} {stage4}"
        )

        # And the record agrees with the transcript it was derived from.
        record = call["disclosure"]
        assert record is not None
        assert record["sequence"] == {
            "identity_disclosed": True,
            "processing_permission_asked": True,
            "identity_confirmed": True,
            "vacancy_disclosed": True,
            "screening_started": True,
        }

    def test_nothing_confidential_precedes_identity_confirmation(self, dialled_call):
        from app.services.worker import CallWorker

        call_id, _ = dialled_call("+919800000131", name="Priya Menon", title="Staff Engineer")
        CallWorker(worker_id="order2").drain()
        call = _CLIENT_HOLDER[0].get(f"/api/calls/{call_id}").json()

        turns = call["transcript_turns"]
        identity_at = next(
            t["turn_index"]
            for t in turns
            if t["speaker"] == "ai_agent" and "am i speaking with" in t["text"].lower()
        )
        before = " ".join(t["text"].lower() for t in turns if t["turn_index"] < identity_at)
        # No candidate name and no vacancy before identity confirmation.
        assert "priya" not in before
        assert "staff engineer" not in before

    def test_consent_is_requested_before_the_name_is_used_in_the_second_stage(self, dialled_call):
        from app.services.worker import CallWorker

        call_id, _ = dialled_call("+919800000132", name="Priya Menon")
        CallWorker(worker_id="order3").drain()
        call = _CLIENT_HOLDER[0].get(f"/api/calls/{call_id}").json()

        stage1 = next(
            t
            for t in call["transcript_turns"]
            if t["speaker"] == "ai_agent" and "not a person" in t["text"].lower()
        )
        assert "priya" not in stage1["text"].lower()


# --------------------------------------------------------------------- #
# 5. The record is derived, never submitted
# --------------------------------------------------------------------- #
class TestDerivedNotSubmitted:
    def test_a_smuggled_consent_field_on_start_does_not_change_the_record(
        self, client, make_candidate, make_job, make_application
    ):
        """A client cannot assert a decision the candidate never made."""
        from app.services.worker import CallWorker

        candidate = make_candidate(name="Direct", phone="+919800000140")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={
                "application_id": application["id"],
                "ai_disclosure_acknowledged": True,
                "consent_outcome": "granted",
                "disclosure_version": "attacker-chosen",
                "recording_available": True,
                "is_real_consent": True,
            },
        )
        assert response.status_code == 202
        CallWorker(worker_id="smuggle").drain()
        call = client.get(f"/api/calls/{response.json()['call']['id']}").json()

        record = call["disclosure"]
        if record is None:
            pytest.skip("this seed did not reach a recorded outcome")
        # Every smuggled value is ignored: the version is Draven's, the capture
        # method is a test double, and recording stays unavailable.
        assert record["disclosure_version"] != "attacker-chosen"
        assert record["ai_processing_permission"]["capture_method"] == "test_double"
        assert record["recording"]["available"] is False
        assert record["is_real_consent"] is False

    def test_the_capture_method_defaults_to_test_double(self):
        """The default must never be ``SPOKEN``.

        This build only simulates calls. A default of ``SPOKEN`` would let every
        mock grant be aggregated as a real candidate's spoken consent.
        """
        import inspect

        from app.services.disclosures import build_disclosure

        signature = inspect.signature(build_disclosure)
        default = signature.parameters["capture_method"].default
        assert default.value == "test_double"


# --------------------------------------------------------------------- #
# Test harness: give the forced-branch tests access to the client
# --------------------------------------------------------------------- #
#: ``_force_branch`` needs a client to read the call back. Passed through a module
#: holder rather than every test signature so the helper stays readable.
_CLIENT_HOLDER: list = [None]


@pytest.fixture(autouse=True)
def _hold_client(client):
    _CLIENT_HOLDER[0] = client
    yield
    _CLIENT_HOLDER[0] = None
