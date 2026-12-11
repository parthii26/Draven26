"""Pytest fixtures.

The environment is configured **before** any ``app.*`` import, because
``app.config.settings`` is instantiated at import time. Each test session gets
its own temporary SQLite file and storage directory, so tests never touch the
developer's real database.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

# --------------------------------------------------------------------- #
# Environment MUST be set before importing the application.
# --------------------------------------------------------------------- #
_TEMP_ROOT = Path(tempfile.mkdtemp(prefix="draven-tests-"))
_DB_PATH = _TEMP_ROOT / "test.db"
_STORAGE = _TEMP_ROOT / "storage"
_EXPORTS = _TEMP_ROOT / "exports"

os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH.as_posix()}"
os.environ["STORAGE_ROOT"] = str(_STORAGE)
os.environ["EXPORT_ROOT"] = str(_EXPORTS)
os.environ["APP_ENV"] = "test"
os.environ["CALL_PROVIDER"] = "mock"
os.environ["LOG_LEVEL"] = "WARNING"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.schema import init_db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _prepare_database():
    """Create the schema once for the session."""
    init_db(verbose=False)
    yield
    engine.dispose()
    shutil.rmtree(_TEMP_ROOT, ignore_errors=True)


@pytest.fixture()
def client() -> TestClient:
    """Test HTTP client bound to the app."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db():
    """Direct session for arranging or inspecting state."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _clean_tables():
    """Truncate every table and clear call artifacts between tests for isolation.

    Both are needed: truncating the tables resets the calls' integer ids, so
    without clearing the storage tree a later test inherits a previous test's
    ``call-000001`` artifact directory and asserts against stale files.
    """
    yield
    session = SessionLocal()
    try:
        from app.models import (
            Application,
            AuditEvent,
            Call,
            CallDisclosure,
            CallEvent,
            CallJob,
            CallStateTransition,
            Candidate,
            Job,
            ScreeningAnswer,
            ScreeningQuestion,
            TranscriptEntry,
        )

        # M3.0.2: consent events are append-only, enforced by SQLite triggers, so
        # a cascade from ``Call`` would abort and the ORM listener would refuse the
        # delete. Truncation goes through the one sanctioned bypass rather than
        # re-deriving it here. The guard exists to stop the *application* rewriting
        # history; a fixture resetting a test database is not that.
        from app.schema import purge_consent_events

        purge_consent_events(session.connection())

        # Delete children before parents. The M2 tables must come before Call:
        # they carry foreign keys into it, and SQLite enforces them.
        for model in (
            CallStateTransition,
            CallEvent,
            TranscriptEntry,
            CallJob,
            ScreeningAnswer,
            CallDisclosure,
            Call,
            Application,
            ScreeningQuestion,
            Job,
            Candidate,
            AuditEvent,
        ):
            session.query(model).delete()
        session.commit()
    finally:
        session.close()

    # Remove artifact directories so call ids restarting at 1 cannot inherit
    # a previous test's transcript/recording files.
    from app.config import settings

    calls_dir = settings.storage_path / "calls"
    if calls_dir.exists():
        shutil.rmtree(calls_dir, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_background_worker(monkeypatch):
    """Never let the polling thread run during tests.

    The thread would race every assertion about intermediate states: a test that
    wants to observe a *queued* call cannot do so if a worker drains the queue
    between the request and the assertion. Tests that want work to happen call
    ``worker.drain()`` explicitly, which also makes failures reproducible.
    """
    from app.config import settings

    monkeypatch.setattr(settings, "call_worker_enabled", False, raising=False)

    from app.services import worker as worker_module

    worker_module.reset_worker()
    yield
    worker_module.reset_worker()


@pytest.fixture()
def worker():
    """A worker bound to the test database, for driving jobs by hand."""
    from app.services.worker import CallWorker

    return CallWorker(worker_id="test-worker")


@pytest.fixture(autouse=True)
def _reset_mock_engine():
    """Clear the mock provider's in-process run store between tests."""
    from app.adapters.mock_dograh import (
        reset_adapter_singleton,
        reset_mock_store,
        set_mock_transcript_base_url,
    )

    reset_mock_store()
    reset_adapter_singleton()
    set_mock_transcript_base_url(None)
    yield
    # Restore in-process transcript mode: a test that switched to URL mode must
    # not leave the next test talking to a fixture server that has been torn down.
    set_mock_transcript_base_url(None)
    reset_mock_store()
    reset_adapter_singleton()


# --------------------------------------------------------------------- #
# Factory helpers
# --------------------------------------------------------------------- #
@pytest.fixture()
def make_candidate(client):
    """Create a candidate, returning the JSON body."""

    def _make(
        name: str = "Test Candidate",
        phone: str = "+919000000001",
        email: str | None = "test.candidate@example.invalid",
        contact_permission: str = "granted",
        ai_processing_permission: str = "granted",
        recording_permission: str = "granted",
        **extra,
    ) -> dict:
        payload = {
            "full_name": name,
            "phone_number": phone,
            "email": email,
            "current_location": "Bengaluru, Karnataka",
            "total_experience_years": 5.0,
            "relevant_experience_years": 3.0,
            "skills": ["Python", "SQL"],
            "contact_permission": contact_permission,
            "ai_processing_permission": ai_processing_permission,
            "recording_permission": recording_permission,
        }
        payload.update(extra)
        response = client.post("/api/candidates", json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    return _make


@pytest.fixture()
def make_job(client):
    """Create a job (with the standard questions seeded)."""

    def _make(title: str = "Backend Engineer", seed_questions: bool = True, **extra) -> dict:
        payload = {
            "title": title,
            "department": "Engineering",
            "description": "Test vacancy.",
            "required_skills": ["Python", "FastAPI"],
            "required_experience_years": 3.0,
            "location": "Bengaluru, Karnataka",
            "employment_type": "full_time",
            "status": "open",
            "seed_default_questions": seed_questions,
        }
        payload.update(extra)
        response = client.post("/api/jobs", json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    return _make


@pytest.fixture()
def make_application(client):
    """Link a candidate to a job."""

    def _make(candidate_id: int, job_id: int) -> dict:
        response = client.post(
            "/api/applications",
            json={"candidate_id": candidate_id, "job_id": job_id},
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _make
