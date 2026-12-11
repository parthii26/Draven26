"""Health and metadata endpoints."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import __version__
from app.adapters.activation_gate import current_activation_state
from app.adapters.conversation import SCRIPT_VERSION, disclosure_text
from app.api import deps  # noqa: F401  (kept for symmetry / future use)
from app.config import settings
from app.db import get_db
from app.domain_enums import (
    AiDisclosureStatus,
    CallOutcome,
    CallStatus,
    CandidateSource,
    EmploymentType,
    JobStatus,
    PermissionStatus,
    RecordingStatus,
    RecruitmentStatus,
    ReviewStatus,
    ScreeningReviewState,
    label_map,
)
from app.schema import current_version, health_check
from app.schemas.common import EnumOption, HealthResponse, MetadataResponse

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse, summary="Health check")
def health(db: Session = Depends(get_db)) -> HealthResponse:
    """Report application health, database reachability and the schema version.

    ``simulated_calls_only`` is always true in M1 and is surfaced so a client
    cannot mistake this deployment for one that places real calls.
    """
    database = "ok"
    schema_version = 0
    try:
        health_check()
        schema_version = current_version()
    except Exception as exc:  # noqa: BLE001 - health must report degraded, never 500
        database = f"error: {exc}"

    return HealthResponse(
        status="ok" if database == "ok" else "degraded",
        app_name=settings.app_name,
        version=__version__,
        environment=settings.app_env,
        database=database,
        schema_version=schema_version,
        call_provider=settings.call_provider,
        simulated_calls_only=True,
        authentication=(
            "disabled (local development only)" if not settings.auth_enabled else "enabled"
        ),
        # The gate set is computed, not configured: it reflects verified provider
        # capability, so it cannot be flipped to "ready" by an environment variable.
        call_readiness=current_activation_state().to_dict(),
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/metadata",
    response_model=MetadataResponse,
    summary="Enum vocabulary for the frontend",
)
def metadata() -> MetadataResponse:
    """Return every enum value with its display label.

    Keeping labels server-side means the UI never hardcodes status wording.
    """
    from app.seed_data import DEFAULT_SCREENING_QUESTIONS

    def options(enum_cls) -> list[EnumOption]:
        return [
            EnumOption(value=value, label=label)
            for value, label in label_map(enum_cls).items()
        ]

    return MetadataResponse(
        recruitment_statuses=options(RecruitmentStatus),
        job_statuses=options(JobStatus),
        employment_types=options(EmploymentType),
        candidate_sources=options(CandidateSource),
        call_statuses=options(CallStatus),
        call_outcomes=options(CallOutcome),
        permission_statuses=options(PermissionStatus),
        review_statuses=options(ReviewStatus),
        recording_statuses=options(RecordingStatus),
        ai_disclosure_statuses=options(AiDisclosureStatus),
        screening_review_states=options(ScreeningReviewState),
        default_screening_fields=[
            EnumOption(value=q.field_key, label=q.field_key.replace("_", " ").title())
            for q in DEFAULT_SCREENING_QUESTIONS
        ],
        # Sourced from the conversation script itself, not restated here. If the
        # script changes, the text HR acknowledges changes with it.
        disclosure_text=disclosure_text(""),
        script_version=SCRIPT_VERSION,
        recording_enabled=settings.recording_enabled,
        provider_recording_suppression_verified=settings.provider_recording_suppression_verified,
    )
