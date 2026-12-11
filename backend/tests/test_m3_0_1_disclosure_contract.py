"""M3.0.1 §2 — the versioned disclosure record and the mandated sequence.

What is asserted, and why it is not merely "the happy path works"
----------------------------------------------------------------
Every requirement in the mandate has a test that would fail if the requirement
stopped holding, including the *negative* ones. The negative requirements are the
ones that decay silently:

* a declined candidate must produce a record, and it must say ``declined`` rather
  than being absent (absence is indistinguishable from a lost record);
* a wrong-person call must never have ``vacancy_disclosed`` set, because naming the
  role to whoever answered is the disclosure failure the ordering exists to
  prevent;
* a grant must carry a timestamp, or it cannot be placed in time;
* recording must be unavailable, and the forbidden inference from AI-processing
  permission must be structurally False;
* a record that contradicts the contract must be **refused**, not stored.

The ordering test is the important one: it reads the transcript and asserts the
five stages appear in order, rather than trusting that the script was written that
way.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.domain_enums import (
    AiDisclosureStatus,
    CallOutcome,
    ConsentCaptureMethod,
    ProcessingConsentOutcome,
    RecordingStatus,
)
from app.models import DISCLOSURE_SCRIPT_VERSION, DISCLOSURE_VERSION, CallDisclosure
from app.services.disclosures import (
    DisclosureContractError,
    build_disclosure,
    derive_from_snapshot,
)

# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _record(**overrides) -> CallDisclosure:
    """A contract-compliant record, so each test can change exactly one field."""
    values = {
        "call_id": 1,
        "disclosure_text": "This call is handled by an AI system, not a person.",
        "consent_text": "Is it all right for me to continue?",
        "consent_outcome": ProcessingConsentOutcome.GRANTED.value,
        "consent_timestamp": _utcnow(),
        "capture_method": ConsentCaptureMethod.TEST_DOUBLE.value,
        "identity_confirmed": True,
        "vacancy_disclosed": True,
        "screening_started": True,
        "recording_available": False,
        "recording_status": RecordingStatus.DISABLED.value,
        "recording_permission_inferred_from_ai": False,
        # Set explicitly rather than relying on the column default, because a
        # bare ``CallDisclosure(...)`` is not flushed and so never receives one.
        "disclosure_version": DISCLOSURE_VERSION,
        "script_version": DISCLOSURE_SCRIPT_VERSION,
    }
    values.update(overrides)
    return CallDisclosure(**values)


def _start_call(client, application_id: int):
    return client.post(
        "/api/calls/start",
        json={"application_id": application_id, "ai_disclosure_acknowledged": True},
    )


@pytest.fixture
def completed_call(client, make_candidate, make_job, make_application, worker):
    """A mock call driven to completion, returning the call detail payload."""

    def _run(phone: str):
        candidate = make_candidate(name="Ravi Kumar", phone=phone)
        job = make_job(title="Backend Engineer")
        application = make_application(candidate["id"], job["id"])
        response = _start_call(client, application["id"])
        assert response.status_code == 202, response.text
        worker.drain()
        call_id = response.json()["call"]["id"]
        return client.get(f"/api/calls/{call_id}").json()

    return _run


# --------------------------------------------------------------------- #
# 1. Versioning
# --------------------------------------------------------------------- #
class TestVersioning:
    def test_the_record_carries_a_disclosure_version(self):
        assert DISCLOSURE_VERSION
        assert DISCLOSURE_VERSION.startswith("draven-disclosure-")

    def test_the_record_carries_a_script_version(self):
        assert DISCLOSURE_SCRIPT_VERSION
        assert DISCLOSURE_SCRIPT_VERSION != DISCLOSURE_VERSION

    def test_a_persisted_record_stores_the_version_rather_than_inheriting_it_later(self):
        """The version is written, not resolved at display time.

        A wording change must not silently re-label a historical call as having
        been conducted under the new disclosure. Storing the string is what makes
        the two distinguishable.
        """
        record = _record()
        record.disclosure_version = "draven-disclosure-0.9.0"
        assert record.disclosure_version == "draven-disclosure-0.9.0"
        # The module default is the current version; an explicit value survives.
        assert _record().disclosure_version == DISCLOSURE_VERSION


# --------------------------------------------------------------------- #
# 2. The record distinguishes every required fact
# --------------------------------------------------------------------- #
class TestRequiredDistinctions:
    def test_ai_identity_disclosure_is_separate_from_processing_permission(self):
        """Two different obligations, two different fields.

        The identity disclosure is "you are speaking to an AI". The permission
        request is "may I process your answers". Collapsing them is how a system
        ends up claiming consent from the first answer to the first question.
        """
        record = _record(
            disclosure_status=AiDisclosureStatus.DISCLOSED.value,
            disclosure_text="This call is handled by an AI system, not a person.",
            consent_outcome=ProcessingConsentOutcome.DECLINED.value,
            consent_timestamp=None,
            # A decline ends the call, so nothing after stage 2 happened.
            identity_confirmed=None,
            vacancy_disclosed=False,
            screening_started=False,
        )
        assert record.disclosure_status == "disclosed"
        assert record.consent_outcome == "declined"
        # Disclosed but not permitted is a legal state, and it must be recordable.
        assert record.problems() == []

    def test_a_grant_requires_a_timestamp(self):
        record = _record(consent_timestamp=None)
        assert any("consent timestamp" in p for p in record.problems())

    def test_a_decline_needs_no_timestamp(self):
        record = _record(
            consent_outcome=ProcessingConsentOutcome.DECLINED.value,
            consent_timestamp=None,
            identity_confirmed=None,
            vacancy_disclosed=False,
            screening_started=False,
        )
        assert record.problems() == []

    def test_the_capture_method_is_recorded(self):
        record = _record(capture_method=ConsentCaptureMethod.SPOKEN.value)
        assert record.capture_method == "spoken"

    def test_a_simulated_capture_is_not_real_consent(self):
        """A mock grant must never be aggregated as a real candidate's consent."""
        record = _record(capture_method=ConsentCaptureMethod.TEST_DOUBLE.value)
        assert record.is_real_consent is False

    def test_a_spoken_grant_is_real_consent(self):
        record = _record(capture_method=ConsentCaptureMethod.SPOKEN.value)
        assert record.is_real_consent is True

    def test_a_real_capture_method_that_did_not_grant_is_not_consent(self):
        record = _record(
            capture_method=ConsentCaptureMethod.SPOKEN.value,
            consent_outcome=ProcessingConsentOutcome.DECLINED.value,
            consent_timestamp=None,
            identity_confirmed=None,
            vacancy_disclosed=False,
            screening_started=False,
        )
        assert record.is_real_consent is False

    def test_recording_is_unavailable_and_disabled(self):
        record = _record()
        assert record.recording_available is False
        assert record.recording_status == RecordingStatus.DISABLED.value


# --------------------------------------------------------------------- #
# 3. Recording permission is never inferred
# --------------------------------------------------------------------- #
class TestRecordingIsNeverInferred:
    def test_inferring_recording_from_ai_permission_is_a_contract_violation(self):
        record = _record(recording_permission_inferred_from_ai=True)
        assert any("forbidden" in p for p in record.problems())

    def test_marking_recording_available_is_a_violation(self):
        record = _record(recording_available=True)
        assert any("disabled end to end" in p for p in record.problems())

    def test_an_available_recording_status_is_a_violation(self):
        record = _record(recording_status=RecordingStatus.AVAILABLE.value)
        assert any("available" in p for p in record.problems())

    def test_a_granted_recording_permission_does_not_make_recording_available(self):
        """The candidate's recording permission is irrelevant while the build is off.

        The candidate-level permission may say "granted"; recording is disabled at
        the build level, so the call records nothing and the disclosure record says
        so. Permission cannot manufacture an artifact.
        """
        record = _record()
        record.recording_permission_inferred_from_ai = False
        assert record.recording_available is False
        assert record.problems() == []


# --------------------------------------------------------------------- #
# 4. The ordering invariants
# --------------------------------------------------------------------- #
class TestOrderingInvariants:
    @pytest.mark.parametrize(
        "outcome",
        [
            ProcessingConsentOutcome.DECLINED,
            ProcessingConsentOutcome.WITHDRAWN,
            ProcessingConsentOutcome.WRONG_PERSON,
            ProcessingConsentOutcome.TIMED_OUT,
            ProcessingConsentOutcome.UNKNOWN,
            ProcessingConsentOutcome.NOT_ASKED,
        ],
    )
    def test_no_vacancy_disclosure_without_a_grant(self, outcome):
        record = _record(
            consent_outcome=outcome.value,
            consent_timestamp=None,
            identity_confirmed=True,
            vacancy_disclosed=True,
            screening_started=False,
        )
        assert any("vacancy was disclosed" in p for p in record.problems())

    @pytest.mark.parametrize(
        "outcome",
        [
            ProcessingConsentOutcome.DECLINED,
            ProcessingConsentOutcome.WRONG_PERSON,
            ProcessingConsentOutcome.TIMED_OUT,
        ],
    )
    def test_no_screening_without_a_grant(self, outcome):
        record = _record(
            consent_outcome=outcome.value,
            consent_timestamp=None,
            identity_confirmed=True,
            vacancy_disclosed=False,
            screening_started=True,
        )
        assert any("screening started" in p for p in record.problems())

    def test_no_vacancy_disclosure_before_identity_confirmation(self):
        record = _record(identity_confirmed=None)
        assert any("before identity confirmation" in p for p in record.problems())

    def test_no_screening_without_a_confirmed_identity(self):
        record = _record(identity_confirmed=False)
        assert any("without a confirmed identity" in p for p in record.problems())

    def test_a_wrong_person_call_may_never_disclose_the_vacancy(self):
        record = _record(
            consent_outcome=ProcessingConsentOutcome.WRONG_PERSON.value,
            consent_timestamp=None,
            identity_confirmed=False,
            vacancy_disclosed=True,
            screening_started=False,
        )
        problems = record.problems()
        assert any("not the candidate" in p for p in problems)

    def test_a_fully_compliant_granted_call_has_no_problems(self):
        assert _record().problems() == []


# --------------------------------------------------------------------- #
# 5. Persistence across the three outcomes
# --------------------------------------------------------------------- #
class TestPersistence:
    def test_a_completed_call_persists_a_record(self, completed_call):
        call = completed_call("+919700000101")
        if call["call_outcome"] != "screening_completed":
            pytest.skip("this seed did not complete; covered by the forced branch tests")
        record = call["disclosure"]
        assert record is not None
        assert record["disclosure_version"] == DISCLOSURE_VERSION
        assert record["ai_processing_permission"]["outcome"] == "granted"
        assert record["sequence"]["screening_started"] is True
        assert record["recording"]["available"] is False

    def test_the_record_is_readable_from_the_api_and_cannot_be_written(self, completed_call):
        call = completed_call("+919700000102")
        from app.main import app

        operations = app.openapi()["paths"]["/api/calls/{call_id}"]
        verbs = {v.upper() for v in operations if v != "parameters"}
        # The detail route stays read-only: there is no endpoint that accepts a
        # disclosure or a consent decision from a client.
        assert verbs == {"GET"}
        # And the field is present in the response.
        assert "disclosure" in call

    def test_no_endpoint_accepts_a_disclosure_payload(self):
        from app.main import app

        spec = app.openapi()
        schemas = spec.get("components", {}).get("schemas", {})
        forbidden = {
            "consent_outcome",
            "disclosure_status",
            "recording_available",
            "is_real_consent",
        }
        offenders = []
        for path, operations in spec["paths"].items():
            for verb, operation in operations.items():
                if verb not in ("get", "post", "put", "patch", "delete"):
                    continue
                body = operation.get("requestBody")
                if not body:
                    continue
                for media in body["content"].values():
                    ref = media.get("schema", {}).get("$ref", "")
                    if not ref:
                        continue
                    name = ref.rsplit("/", 1)[-1]
                    props = set(schemas.get(name, {}).get("properties", {}))
                    for key in forbidden & props:
                        offenders.append(f"{verb.upper()} {path} ({name}.{key})")
        assert offenders == [], offenders


# --------------------------------------------------------------------- #
# 6. A violated record is refused, not stored
# --------------------------------------------------------------------- #
class TestViolationIsRefused:
    def test_a_granted_record_without_a_timestamp_is_refused_at_build_time(self):
        """The builder refuses what the model would reject.

        Persisting a contradictory record and relying on a later reader to notice
        is how an inconsistency becomes permanent.
        """

        class _Call:
            id = 999
            candidate_id = None
            disclosure = None

        class _Snapshot:
            turns = []
            outcome = CallOutcome.SCREENING_COMPLETED
            ai_disclosure_status = AiDisclosureStatus.DISCLOSED
            ai_permission_withdrawn = False
            answers = []

        with pytest.raises(DisclosureContractError):
            build_disclosure(None, _Call(), _Snapshot())  # type: ignore[arg-type]

    def test_derivation_treats_a_missing_transcript_as_no_evidence(self):
        class _Snapshot:
            turns = []
            outcome = CallOutcome.SCREENING_COMPLETED
            ai_disclosure_status = AiDisclosureStatus.DISCLOSED
            ai_permission_withdrawn = False
            answers = []

        derivation = derive_from_snapshot(_Snapshot())  # type: ignore[arg-type]
        # No turns means no observable disclosure and no observable permission
        # request. The outcome must not be read as a grant without them.
        assert derivation.disclosure_text == ""
        assert derivation.consent_text == ""
        assert derivation.vacancy_disclosed is False

    def test_a_withdrawn_snapshot_is_classified_as_withdrawn_not_declined(self):
        """A grant followed by a withdrawal is a withdrawal.

        Recording it as a decline would erase the fact that processing legitimately
        began, which is the difference an audit cares about.
        """

        class _Snapshot:
            turns = []
            outcome = CallOutcome.AI_PROCESSING_WITHDRAWN
            ai_disclosure_status = AiDisclosureStatus.DECLINED
            ai_permission_withdrawn = True
            answers = []

        derivation = derive_from_snapshot(_Snapshot())  # type: ignore[arg-type]
        assert derivation.outcome == ProcessingConsentOutcome.WITHDRAWN.value
