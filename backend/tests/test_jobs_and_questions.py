"""Job CRUD and per-job screening question configuration."""

from __future__ import annotations


def test_job_created_with_default_questions(client, make_job):
    job = make_job(title="Seeded Job")
    questions = client.get(f"/api/jobs/{job['id']}/questions").json()

    assert len(questions) == 12
    keys = {q["field_key"] for q in questions}
    assert "current_employment_status" in keys
    assert "interview_availability" in keys
    # Ordering must be stable.
    assert [q["display_order"] for q in questions] == list(range(1, 13))


def test_job_can_be_created_without_default_questions(client, make_job):
    job = make_job(title="Empty Job", seed_questions=False)
    assert client.get(f"/api/jobs/{job['id']}/questions").json() == []


def test_questions_are_per_job_not_shared(client, make_job):
    job_a = make_job(title="Job A")
    job_b = make_job(title="Job B")

    # Customise job A only.
    question = client.get(f"/api/jobs/{job_a['id']}/questions").json()[0]
    client.patch(
        f"/api/jobs/{job_a['id']}/questions/{question['id']}",
        json={"question_text": "Customised question for Job A only."},
    )

    questions_b = client.get(f"/api/jobs/{job_b['id']}/questions").json()
    assert all("Customised question" not in q["question_text"] for q in questions_b)


def test_add_custom_question(client, make_job):
    job = make_job(title="Custom Question Job")
    response = client.post(
        f"/api/jobs/{job['id']}/questions",
        json={
            "question_text": "Do you hold a valid driving licence?",
            "field_key": "driving_licence",
            "is_required": False,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["field_key"] == "driving_licence"
    assert body["is_required"] is False
    assert body["is_active"] is True


def test_field_key_is_derived_when_omitted(client, make_job):
    job = make_job(title="Derived Key Job")
    body = client.post(
        f"/api/jobs/{job['id']}/questions",
        json={"question_text": "What is your highest qualification?"},
    ).json()
    assert body["field_key"] == "what_is_your_highest_qualification"


def test_duplicate_field_key_in_same_job_is_refused(client, make_job):
    job = make_job(title="Duplicate Key Job")
    response = client.post(
        f"/api/jobs/{job['id']}/questions",
        json={"question_text": "Another notice period question?", "field_key": "notice_period"},
    )
    assert response.status_code == 409


def test_deactivate_and_reactivate_question(client, make_job):
    job = make_job(title="Toggle Job")
    question = client.get(f"/api/jobs/{job['id']}/questions").json()[0]

    client.patch(
        f"/api/jobs/{job['id']}/questions/{question['id']}", json={"is_active": False}
    )

    active = client.get(f"/api/jobs/{job['id']}/questions").json()
    all_questions = client.get(
        f"/api/jobs/{job['id']}/questions", params={"include_inactive": True}
    ).json()

    assert len(all_questions) == 12
    assert len(active) == 11


def test_reorder_questions(client, make_job):
    job = make_job(title="Reorder Job")
    questions = client.get(f"/api/jobs/{job['id']}/questions").json()
    reversed_ids = [q["id"] for q in reversed(questions)]

    response = client.post(
        f"/api/jobs/{job['id']}/questions/reorder",
        json={"question_ids": reversed_ids},
    )
    assert response.status_code == 200
    reordered = response.json()
    assert [q["id"] for q in reordered] == reversed_ids


def test_reorder_rejects_foreign_question_ids(client, make_job):
    job_a = make_job(title="Reorder A")
    job_b = make_job(title="Reorder B")
    foreign = client.get(f"/api/jobs/{job_b['id']}/questions").json()[0]["id"]

    response = client.post(
        f"/api/jobs/{job_a['id']}/questions/reorder", json={"question_ids": [foreign]}
    )
    assert response.status_code == 422


def test_delete_question(client, make_job):
    job = make_job(title="Delete Question Job")
    question = client.get(f"/api/jobs/{job['id']}/questions").json()[0]

    assert client.delete(
        f"/api/jobs/{job['id']}/questions/{question['id']}"
    ).status_code == 200
    assert len(client.get(f"/api/jobs/{job['id']}/questions").json()) == 11


def test_question_from_wrong_job_returns_404(client, make_job):
    job_a = make_job(title="Wrong Job A")
    job_b = make_job(title="Wrong Job B")
    question = client.get(f"/api/jobs/{job_b['id']}/questions").json()[0]

    response = client.patch(
        f"/api/jobs/{job_a['id']}/questions/{question['id']}",
        json={"question_text": "Should fail"},
    )
    assert response.status_code == 404


def test_update_job_fields(client, make_job):
    job = make_job(title="Updatable Job")
    response = client.patch(
        f"/api/jobs/{job['id']}",
        json={"title": "Renamed Job", "status": "on_hold"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Renamed Job"
    assert body["status"] == "on_hold"


def test_job_with_applications_cannot_be_deleted(client, make_candidate, make_job, make_application):
    candidate = make_candidate(phone="+919000070001")
    job = make_job(title="Protected Job")
    make_application(candidate["id"], job["id"])

    response = client.delete(f"/api/jobs/{job['id']}")
    assert response.status_code == 409
    assert "cannot be deleted" in response.json()["error"]["message"]


def test_seed_defaults_endpoint_is_idempotent(client, make_job):
    job = make_job(title="Idempotent Seed", seed_questions=False)
    first = client.post(f"/api/jobs/{job['id']}/questions/seed-defaults").json()
    second = client.post(f"/api/jobs/{job['id']}/questions/seed-defaults").json()

    assert first["details"]["created"] == 12
    assert second["details"]["created"] == 0
