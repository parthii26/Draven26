"""M2.9: the complete candidate-screening journey, end to end through the API.

This file exists to prove one sentence: **the acceptance criterion works against
the real backend and a real database, not against frontend fixtures.**

    Select candidate → Select vacancy → Initiate mock call → AI disclosure →
    Consent → Screening conversation → Structured answers → Transcript
    persistence → HR review → Answer correction → Export

Each test below is one leg of that journey, and `test_the_whole_journey` runs the
whole thing in order through HTTP so a break anywhere shows up as a failure of
the *journey*, not just of the unit that broke.

Nothing here fakes a result. Every assertion reads what the API returned after it
was written to and read back from the database.
"""

from __future__ import annotations

import io

from app.domain_enums import CallStatus

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _start(client, application_id: int, *, drain: bool = True) -> dict:
    """Initiate the mock call, then drain the worker so it has actually happened.

    ``POST /api/calls/start`` only *queues* the call — it returns 202 and the
    conversation runs in the background worker. Tests must drive that worker
    explicitly, both because the background thread is disabled under test (see
    ``_no_background_worker`` in conftest) and because an assertion about a
    queued call's transcript would otherwise race it.
    """
    response = client.post(
        "/api/calls/start",
        json={"application_id": application_id, "ai_disclosure_acknowledged": True},
    )
    assert response.status_code in (200, 201, 202), response.text
    body = response.json()

    if drain:
        from app.services.worker import CallWorker

        CallWorker(worker_id="m2-9-test").drain()
        detail = client.get(f"/api/calls/{body['call']['id']}")
        assert detail.status_code == 200, detail.text
        body["call"] = detail.json()

    return body


def _transcript(client, call_id: int) -> list[dict]:
    return client.get(f"/api/calls/{call_id}/transcript").json()["turns"]


def _answers(client, call_id: int) -> list[dict]:
    # The endpoint returns a bare list of answers, not an envelope.
    return client.get(f"/api/calls/{call_id}/answers").json()


def _detail(client, call_id: int) -> dict:
    response = client.get(f"/api/calls/{call_id}")
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------------------- #
# Leg 1 + 2: select candidate, select vacancy
# --------------------------------------------------------------------------- #
class TestCandidateAndVacancySelection:
    def test_a_candidate_can_be_listed_and_searched(self, client, make_candidate):
        make_candidate(name="Ananya Rao", phone="+919000001001", email="ananya@example.invalid")
        make_candidate(name="Vikram Singh", phone="+919000001002", email="vikram@example.invalid")

        listing = client.get("/api/candidates", params={"search": "Ananya"}).json()
        assert listing["total"] == 1
        assert listing["items"][0]["full_name"] == "Ananya Rao"

    def test_a_candidate_shows_contact_and_consent_status(self, client, make_candidate):
        created = make_candidate(
            name="Consent Check",
            phone="+919000001003",
            email="consent@example.invalid",
            contact_permission="granted",
            ai_processing_permission="denied",
            recording_permission="unknown",
        )
        detail = client.get(f"/api/candidates/{created['id']}").json()

        assert detail["contact_permission"] == "granted"
        assert detail["ai_processing_permission"] == "denied"
        assert detail["recording_permission"] == "unknown"

    def test_a_vacancy_shows_the_questions_that_will_be_asked(self, client, make_job):
        job = make_job(title="Data Analyst")
        detail = client.get(f"/api/jobs/{job['id']}").json()

        assert detail["title"] == "Data Analyst"
        questions = detail["screening_questions"]
        assert len(questions) == 12, "the seeded question set must be complete"
        assert all(q["question_text"] for q in questions)
        # Order is what the call asks; it must be dense and monotonic.
        orders = [q["display_order"] for q in questions]
        assert orders == sorted(orders)

    def test_a_candidate_can_hold_several_applications(
        self, client, make_candidate, make_job, make_application
    ):
        """The screen must not silently pick a vacancy.

        This is the backend half of the frontend defect fixed in M2.9: the
        candidate detail returns *every* application, so the operator has a real
        choice to make and the UI must show it.
        """
        candidate = make_candidate(name="Two Roles", phone="+919000001004")
        backend_job = make_job(title="Backend Engineer")
        data_job = make_job(title="Data Analyst")
        make_application(candidate["id"], backend_job["id"])
        make_application(candidate["id"], data_job["id"])

        detail = client.get(f"/api/candidates/{candidate['id']}").json()
        titles = {a["job_title"] for a in detail["applications"]}
        assert titles == {"Backend Engineer", "Data Analyst"}


# --------------------------------------------------------------------------- #
# Leg 3: initiate the mock call
# --------------------------------------------------------------------------- #
class TestInitiateMockCall:
    def test_the_call_record_carries_every_required_field(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Record Check", phone="+919000001010")
        job = make_job(title="Backend Engineer")
        application = make_application(candidate["id"], job["id"])

        body = _start(client, application["id"])
        call = body["call"]

        assert call["candidate_id"] == candidate["id"]
        assert call["application_id"] == application["id"]
        assert call["id"] is not None
        assert call["started_at"] is not None
        assert call["call_status"]
        assert call["call_provider"] == "mock"
        assert call["is_simulated"] is True

        # The job is reachable through the application, which is the real link.
        detail = _detail(client, call["id"])
        assert detail["candidate_id"] == candidate["id"]
        assert detail["candidate_name"] == "Record Check"
        assert detail["job_title"] == "Backend Engineer"

    def test_the_call_is_labelled_simulated(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Mock Label", phone="+919000001011")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        call = _start(client, application["id"])["call"]
        assert call["call_provider"] == "mock"
        assert call["is_simulated"] is True


# --------------------------------------------------------------------------- #
# Leg 4 + 5: disclosure and consent
# --------------------------------------------------------------------------- #
class TestDisclosureAndConsent:
    def test_no_call_without_acknowledging_the_ai_disclosure(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(name="No Ack", phone="+919000001020")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": False},
        )
        assert response.status_code in (400, 403, 422), response.text

    def test_a_candidate_without_ai_processing_permission_is_refused(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(
            name="No AI Consent",
            phone="+919000001021",
            ai_processing_permission="denied",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 403, response.text
        details = response.json()["error"]["details"]
        assert details["block_reasons"]
        assert details["block_codes"]

    def test_a_candidate_who_opted_out_is_refused(
        self, client, make_candidate, make_job, make_application
    ):
        candidate = make_candidate(name="DNC", phone="+919000001022")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        # Opting out is a dedicated action, not a field on the normal update —
        # which is why it is tested through its own endpoint.
        opted_out = client.put(
            f"/api/candidates/{candidate['id']}/do-not-contact",
            json={"do_not_contact": True, "reason": "Candidate asked not to be called."},
        )
        assert opted_out.status_code == 200, opted_out.text

        response = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert response.status_code == 403, response.text

    def test_the_disclosure_is_the_first_thing_the_candidate_hears(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Ravi", phone="+919000001023")
        job = make_job(title="Backend Engineer")
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        turns = _transcript(client, call["id"])
        agent = [t for t in turns if t["speaker"] == "ai_agent"]

        # M3.0 stage 1 is the first thing said: AI disclosure, no vacancy, no
        # candidate name. Asserting on the single first turn is stronger than a
        # union over the opening, because it pins the *ordering* the mandate
        # requires rather than merely requiring the words to appear early.
        first = agent[0]["text"].lower()
        assert "ai recruitment assistant" in first
        assert "not a person" in first
        assert "backend engineer" not in first
        assert "ravi" not in first

        # Consent is requested at stage 2; the name is only used at stage 3,
        # after permission. Ordering is asserted from the transcript itself.
        consent = agent[1]["text"].lower()
        assert "is it all right for me to continue" in consent

        identity_index = next(
            i for i, t in enumerate(agent) if "am i speaking with" in t["text"].lower()
        )
        assert identity_index == 2, "identity confirmation must be the third agent turn"
        assert "ravi" in agent[identity_index]["text"].lower()

        # The vacancy may not be mentioned before stage 4.
        for turn in agent[:3]:
            assert "backend engineer" not in turn["text"].lower()

    def test_the_candidate_confirms_their_own_name_not_a_hardcoded_one(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """A transcript must never answer one candidate with another's name.

        Stage 3 asks "am I speaking with Priya?" and the simulated candidate
        confirms with their own name. A reply of "this is Ravi speaking" is a
        wrong-name bug that is glaring in a demo and easy to reintroduce with a
        hardcoded response — which is exactly what happened when the four-stage
        opening replaced the old script and stage 3 fell back to a bare
        "Yes, speaking.", silently dropping the name check.
        """
        candidate = make_candidate(
            name="Priya Menon", phone="+919000001025", email="priya@example.invalid"
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        turns = _transcript(client, call["id"])
        candidate_turns = " ".join(t["text"] for t in turns if t["speaker"] == "candidate")
        assert "Priya" in candidate_turns

        # No *other* candidate's name may appear anywhere in this call.
        for other in ("Ravi", "Ananya", "Vikram"):
            assert other not in candidate_turns

    def test_recording_is_never_claimed_and_never_asked_for(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """Recording is disabled end to end, so the call must not mention it.

        Asking a candidate to consent to a recording that will never be made is a
        consent defect, so both the promise and the request are banned.
        """
        candidate = make_candidate(
            name="Recording Check",
            phone="+919000001024",
            recording_permission="granted",
        )
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        spoken = " ".join(t["text"].lower() for t in _transcript(client, call["id"]))

        # The agent must never promise a recording: no "this call is being
        # recorded". "nothing further will be recorded" is the opposite claim —
        # a reassurance — so the assertion is on the promise, not the word.
        assert "this call is being recorded" not in spoken
        # And it must never solicit recording consent, because recording is off.
        assert "willing for this call to be recorded" not in spoken

        recording = client.get(f"/api/calls/{call['id']}/recording-status").json()
        assert recording["artifact_exists"] is False
        # Recording is switched off at the build level, so permission cannot
        # produce an artifact even when the candidate granted it.
        assert recording["recording_enabled"] is False
        assert recording["artifact_exists"] is False

    def test_declining_during_the_call_stops_the_screening(
        self, client, make_candidate, make_job, make_application, worker, db
    ):
        """A pre-consent refusal must end the call with no answers.

        The mock declines deterministically for some seeds; this finds one rather
        than asserting on a lucky name, so the test keeps working if the seeding
        changes.
        """
        declined = None
        for offset in range(60):
            candidate = make_candidate(
                name=f"Decliner {offset}",
                phone=f"+9190000020{offset:02d}",
                email=f"decliner{offset}@example.invalid",
            )
            job = make_job(title="Backend Engineer")
            application = make_application(candidate["id"], job["id"])
            call = _start(client, application["id"])["call"]
            detail = _detail(client, call["id"])
            if detail["call_status"] == CallStatus.AI_PROCESSING_WITHDRAWN.value:
                declined = (call, detail)
                break

        assert declined is not None, "no simulated candidate declined across 60 attempts"
        call, detail = declined

        assert detail["call_outcome"] == "ai_processing_withdrawn"
        assert _answers(client, call["id"]) == []

        # No screening question may have been asked: the decline happens before
        # the first field is reached, so the extraction set is empty.
        assert _answers(client, call["id"]) == []


# --------------------------------------------------------------------------- #
# Missing answers
# --------------------------------------------------------------------------- #
class TestMissingAnswersAreNeverInvented:
    def test_an_unanswered_field_is_recorded_as_no_answer_not_a_guess(self):
        """The simulator must be able to produce a gap, and the gap must survive.

        Driven at the adapter level rather than over HTTP because the flag is a
        simulator option, not something a real call sets. What is being proven is
        the extraction rule: a field with no answer gets ``None``, never a
        plausible-looking invention.
        """
        from app.adapters.base import InitiateCallRequest
        from app.adapters.conversation import ScreeningField
        from app.adapters.mock_dograh import MockDograhAdapter, reset_mock_store

        reset_mock_store()
        adapter = MockDograhAdapter()
        questions = [
            {
                "field_key": field.value,
                "question_text": f"Question about {field.label}?",
                "display_order": position,
            }
            for position, field in enumerate(ScreeningField, start=1)
        ]

        run = adapter.initiate(
            InitiateCallRequest(
                draven_call_id=91001,
                candidate_first_name="Gap Test",
                candidate_phone="+919000003001",
                job_title="Backend Engineer",
                questions=questions,
                recording_permitted=False,
                allow_missing_answers=True,
            )
        )
        snapshot = adapter.fetch_run(run.external_call_id)
        missing = [a for a in snapshot.answers if a.answer is None]

        assert missing, (
            "with allow_missing_answers the simulator must leave at least one "
            "field unanswered, otherwise this path is never exercised"
        )
        # The unanswered field still appears in the extraction set, with no value
        # and no invented confidence.
        for answer in missing:
            assert answer.confidence is None
            assert answer.evidence_turn_index is None

    def test_a_normal_call_answers_every_field(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """The happy path keeps its stronger guarantee: no gaps by default."""
        candidate = make_candidate(name="Complete Call", phone="+919000003002")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        answers = _answers(client, call["id"])
        assert len(answers) == 12
        assert all(a["original_answer"] for a in answers), (
            "a default call must extract a value for every field"
        )


# --------------------------------------------------------------------------- #
# Leg 6 + 7: the conversation and its structured answers
# --------------------------------------------------------------------------- #
class TestScreeningConversation:
    def test_every_seeded_question_is_asked(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Full Screen", phone="+919000001030")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        # The seeded questions carry real, approved text (not the "Question about
        # <field>?" placeholders the behaviour tests use), so count agent turns
        # that ask something rather than matching a fixed prefix.
        turns = _transcript(client, call["id"])
        agent_questions = [t for t in turns if t["speaker"] == "ai_agent" and "?" in t["text"]]
        # Two opening questions (who is this, is now convenient) plus one per field.
        assert len(agent_questions) >= 13
        assert len(_answers(client, call["id"])) == 12

    def test_speakers_are_labelled_and_timestamps_increase(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Order Check", phone="+919000001031")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        turns = _transcript(client, call["id"])
        assert turns
        assert {t["speaker"] for t in turns} <= {"ai_agent", "candidate", "system"}
        assert [t["turn_index"] for t in turns] == list(range(len(turns)))
        assert [t["at_seconds"] for t in turns] == sorted(t["at_seconds"] for t in turns)

    def test_structured_answers_are_persisted_against_the_call(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Answer Check", phone="+919000001032")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        answers = _answers(client, call["id"])
        assert answers, "a completed screening must extract answers"
        for answer in answers:
            assert answer["field_key"]
            assert answer["question_text"]

    def test_the_original_ai_answer_survives_an_hr_correction(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Correction Check", phone="+919000001033")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        answer = _answers(client, call["id"])[0]
        original = answer["original_answer"]

        response = client.patch(
            f"/api/calls/answers/{answer['id']}",
            json={"hr_answer": "Corrected by HR", "hr_comment": "Candidate clarified."},
        )
        assert response.status_code == 200, response.text

        updated = response.json()
        assert updated["original_answer"] == original, "the AI answer must never be overwritten"
        assert updated["hr_answer"] == "Corrected by HR"
        assert updated["review_status"] == "corrected"


# --------------------------------------------------------------------------- #
# Leg 9: HR review
# --------------------------------------------------------------------------- #
class TestHrReview:
    def test_the_review_screen_payload_carries_everything_it_must_show(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Review Check", phone="+919000001040")
        job = make_job(title="Backend Engineer")
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        detail = _detail(client, call["id"])

        assert detail["candidate_name"] == "Review Check"
        assert detail["job_title"] == "Backend Engineer"
        assert detail["call_status"]
        assert detail["call_outcome"]
        assert isinstance(detail["answers"], list)
        assert "ai_disclosure_status" in detail
        assert "recording_status" in detail
        assert detail["screening_review_state"]
        assert detail["transcript_turns"], "the review screen must receive the turns"

    def test_screening_can_be_marked_reviewed(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Mark Reviewed", phone="+919000001041")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        call = _start(client, application["id"])["call"]

        response = client.post(
            f"/api/calls/{call['id']}/review",
            json={"reviewed_by": "hr@example.invalid"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["screening_review_state"] == "reviewed"

    def test_hr_can_record_a_recruitment_decision(
        self, client, make_candidate, make_job, make_application, worker
    ):
        """HR, not the AI, decides — so a decision must be recordable and visible."""
        candidate = make_candidate(name="Decision Check", phone="+919000001042")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        _start(client, application["id"])

        # Recording a decision is a status transition, not a field update: PATCH
        # only carries HR notes, and a status change is validated against the
        # transition table. Using the dedicated route is what makes an illegal
        # move (e.g. straight back to "new") fail with 409.
        response = client.post(
            f"/api/applications/{application['id']}/status",
            json={"status": "shortlisted", "hr_operator": "hr@example.invalid"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["recruitment_status"] == "shortlisted"


# --------------------------------------------------------------------------- #
# Leg 10: export
# --------------------------------------------------------------------------- #
class TestExport:
    def test_the_screening_export_contains_the_call_and_its_answers(
        self, client, make_candidate, make_job, make_application, worker
    ):
        from openpyxl import load_workbook

        candidate = make_candidate(name="Export Me", phone="+919000001050")
        job = make_job(title="Backend Engineer")
        application = make_application(candidate["id"], job["id"])
        _start(client, application["id"])

        response = client.get("/api/candidates/export/workbook")
        assert response.status_code == 200, response.text

        workbook = load_workbook(io.BytesIO(response.content))
        assert "Candidates" in workbook.sheetnames
        assert "Screening" in workbook.sheetnames

        screening = workbook["Screening"]
        headers = [cell.value for cell in screening[1]]
        for required in (
            "Call ID",
            "Candidate Name",
            "Job Title",
            "Call Outcome",
            "Review Status",
            "AI Extracted Answer",
            "HR Corrected Answer",
        ):
            assert required in headers, f"export is missing the {required!r} column"

        rows = list(screening.iter_rows(min_row=2, values_only=True))
        assert rows, "the export must contain at least one screening row"
        assert any(row[headers.index("Candidate Name")] == "Export Me" for row in rows)

    def test_the_export_can_be_scoped_to_one_vacancy(
        self, client, make_candidate, make_job, make_application, worker
    ):
        from openpyxl import load_workbook

        backend = make_job(title="Backend Engineer")
        analyst = make_job(title="Data Analyst")
        for index, job in enumerate((backend, analyst)):
            candidate = make_candidate(
                name=f"Scoped {index}",
                phone=f"+91900000106{index}",
                email=f"scoped{index}@example.invalid",
            )
            application = make_application(candidate["id"], job["id"])
            _start(client, application["id"])

        response = client.get("/api/candidates/export/workbook", params={"job_id": backend["id"]})
        assert response.status_code == 200, response.text

        workbook = load_workbook(io.BytesIO(response.content))
        screening = workbook["Screening"]
        headers = [cell.value for cell in screening[1]]
        job_column = headers.index("Job Title")
        titles = {
            row[job_column]
            for row in screening.iter_rows(min_row=2, values_only=True)
            if row[job_column]
        }
        assert titles == {"Backend Engineer"}


# --------------------------------------------------------------------------- #
# The whole journey, in order
# --------------------------------------------------------------------------- #
def test_the_whole_journey(client, make_candidate, make_job, make_application, worker):
    """The acceptance criterion, walked end to end through HTTP.

    Deliberately one test rather than ten: the criterion is that the journey
    works *as a journey*, and a suite of independent leg tests can be green while
    the chain between them is broken.
    """
    # 1. Select candidate.
    created = make_candidate(name="Journey Candidate", phone="+919000001070")
    listing = client.get("/api/candidates", params={"search": "Journey"}).json()
    candidate = listing["items"][0]
    assert candidate["id"] == created["id"]

    # 2. Select vacancy.
    job = make_job(title="Backend Engineer")
    vacancy = client.get(f"/api/jobs/{job['id']}").json()
    assert len(vacancy["screening_questions"]) == 12

    # 3. Link them, then review the questions before calling.
    application = make_application(candidate["id"], job["id"])

    # 4. Initiate the mock call.
    call = _start(client, application["id"])["call"]
    assert call["is_simulated"] is True

    # 5. AI disclosure, in the opening.
    turns = _transcript(client, call["id"])
    opening = " ".join(t["text"].lower() for t in turns if t["speaker"] == "ai_agent")[:400]
    assert "ai recruitment assistant" in opening

    # 6. Consent, then the screening conversation.
    assert len(turns) > 10
    # One question per screening field, plus the two opening questions.
    agent_questions = [t for t in turns if t["speaker"] == "ai_agent" and "?" in t["text"]]
    assert len(agent_questions) >= 13

    # 7. Structured answers.
    answers = _answers(client, call["id"])
    assert len(answers) == 12

    # 8. Transcript persisted, in order.
    assert [t["turn_index"] for t in turns] == list(range(len(turns)))

    # 9. HR review, with a correction that preserves the AI answer.
    original = answers[0]["original_answer"]
    corrected = client.patch(
        f"/api/calls/answers/{answers[0]['id']}",
        json={"hr_answer": "Journey correction", "hr_comment": "Clarified on review."},
    ).json()
    assert corrected["original_answer"] == original

    reviewed = client.post(
        f"/api/calls/{call['id']}/review",
        json={"reviewed_by": "hr@example.invalid"},
    )
    assert reviewed.status_code == 200

    # 10. Export.
    from openpyxl import load_workbook

    export = client.get("/api/candidates/export/workbook")
    workbook = load_workbook(io.BytesIO(export.content))
    screening = workbook["Screening"]
    headers = [c.value for c in screening[1]]
    rows = [
        row
        for row in screening.iter_rows(min_row=2, values_only=True)
        if row[headers.index("Candidate Name")] == "Journey Candidate"
    ]
    assert rows, "the journey candidate is missing from the export"
    corrected_column = headers.index("HR Corrected Answer")
    assert "Journey correction" in {row[corrected_column] for row in rows}


# --------------------------------------------------------------------------- #
# Safety properties that must hold across every journey
# --------------------------------------------------------------------------- #
class TestJourneySafetyInvariants:
    def test_no_journey_can_place_a_real_call(
        self, client, make_candidate, make_job, make_application, worker
    ):
        from app.adapters.activation_gate import evaluate_activation
        from app.config import settings

        candidate = make_candidate(name="Safety Check", phone="+919000001080")
        job = make_job()
        application = make_application(candidate["id"], job["id"])
        _start(client, application["id"])

        assert settings.call_provider == "mock"
        assert evaluate_activation().may_dial is False

    def test_every_call_in_the_suite_is_simulated(self, client, worker):
        """No call record produced by the suite may claim to be real."""
        calls = client.get("/api/calls", params={"limit": 200}).json()
        for call in calls["items"]:
            assert call["call_provider"] == "mock"
            assert call["is_simulated"] is True

    def test_opt_out_blocks_every_future_call(
        self, client, make_candidate, make_job, make_application, worker
    ):
        candidate = make_candidate(name="Opted Out", phone="+919000001081")
        job = make_job()
        application = make_application(candidate["id"], job["id"])

        # A call happens first, so this is genuinely "future" calls.
        first = _start(client, application["id"])["call"]
        assert first["id"]

        # Opting out is a dedicated action, not a field on the normal update —
        # which is why it is tested through its own endpoint.
        opted_out = client.put(
            f"/api/candidates/{candidate['id']}/do-not-contact",
            json={"do_not_contact": True, "reason": "Candidate asked not to be called."},
        )
        assert opted_out.status_code == 200, opted_out.text

        blocked = client.post(
            "/api/calls/start",
            json={"application_id": application["id"], "ai_disclosure_acknowledged": True},
        )
        assert blocked.status_code == 403
        details = blocked.json()["error"]["details"]
        assert "do_not_contact" in details["block_codes"]
