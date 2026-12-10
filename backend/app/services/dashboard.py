"""Dashboard aggregate metrics.

Every figure is computed directly from the database so the numbers on screen
always reflect stored records.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain_enums import (
    CallStatus,
    JobStatus,
    PermissionStatus,
    RecruitmentStatus,
    ScreeningReviewState,
)
from app.models import Application, Call, Candidate, Job


def dashboard_summary(db: Session) -> dict[str, Any]:
    """Compute the overview metrics."""
    total_candidates = db.scalar(select(func.count()).select_from(Candidate)) or 0

    active_jobs = (
        db.scalar(
            select(func.count()).select_from(Job).where(Job.status == JobStatus.OPEN.value)
        )
        or 0
    )
    total_jobs = db.scalar(select(func.count()).select_from(Job)) or 0

    calls_completed = (
        db.scalar(
            select(func.count())
            .select_from(Call)
            .where(Call.call_status == CallStatus.COMPLETED.value)
        )
        or 0
    )
    total_calls = db.scalar(select(func.count()).select_from(Call)) or 0

    screening_completed = (
        db.scalar(
            select(func.count())
            .select_from(Application)
            .where(
                Application.recruitment_status.in_(
                    [
                        RecruitmentStatus.SCREENING_COMPLETED.value,
                        RecruitmentStatus.HR_REVIEW_PENDING.value,
                        RecruitmentStatus.SHORTLISTED.value,
                        RecruitmentStatus.REJECTED.value,
                    ]
                )
            )
        )
        or 0
    )

    hr_reviews_pending = (
        db.scalar(
            select(func.count())
            .select_from(Application)
            .where(
                Application.recruitment_status == RecruitmentStatus.HR_REVIEW_PENDING.value
            )
        )
        or 0
    )

    # "Requires follow-up": needs action from HR.
    needs_follow_up = (
        db.scalar(
            select(func.count())
            .select_from(Application)
            .where(
                Application.recruitment_status.in_(
                    [
                        RecruitmentStatus.NO_ANSWER.value,
                        RecruitmentStatus.BUSY.value,
                        RecruitmentStatus.CALL_FAILED.value,
                        RecruitmentStatus.CALL_BACK_REQUESTED.value,
                        RecruitmentStatus.CALL_SCHEDULED.value,
                        RecruitmentStatus.NEW.value,
                    ]
                )
            )
        )
        or 0
    )

    do_not_contact_count = (
        db.scalar(
            select(func.count())
            .select_from(Candidate)
            .where(Candidate.do_not_contact.is_(True))
        )
        or 0
    )

    # Candidates who cannot be called because consent is missing/denied.
    blocked_by_consent = (
        db.scalar(
            select(func.count())
            .select_from(Candidate)
            .where(
                Candidate.do_not_contact.is_(False),
                Candidate.contact_permission != PermissionStatus.GRANTED.value,
            )
        )
        or 0
    )

    total_applications = db.scalar(select(func.count()).select_from(Application)) or 0

    return {
        "total_candidates": int(total_candidates),
        "active_jobs": int(active_jobs),
        "total_jobs": int(total_jobs),
        "calls_completed": int(calls_completed),
        "total_calls": int(total_calls),
        "screening_completed": int(screening_completed),
        "hr_reviews_pending": int(hr_reviews_pending),
        "needs_follow_up": int(needs_follow_up),
        "do_not_contact_count": int(do_not_contact_count),
        "blocked_by_consent": int(blocked_by_consent),
        "total_applications": int(total_applications),
        "status_breakdown": _status_breakdown(db),
        "recent_calls": _recent_calls(db),
    }


def _status_breakdown(db: Session) -> list[dict[str, Any]]:
    """Application counts per recruitment status, in enum order."""
    rows = db.execute(
        select(Application.recruitment_status, func.count())
        .group_by(Application.recruitment_status)
    ).all()
    counts = {str(status): int(count) for status, count in rows}
    return [
        {
            "status": status.value,
            "label": status.label,
            "count": counts.get(status.value, 0),
        }
        for status in RecruitmentStatus
    ]


def _recent_calls(db: Session, limit: int = 8) -> list[dict[str, Any]]:
    calls = db.scalars(
        select(Call).order_by(Call.created_at.desc(), Call.id.desc()).limit(limit)
    ).all()

    results: list[dict[str, Any]] = []
    for call in calls:
        candidate = db.get(Candidate, call.candidate_id)
        application = db.get(Application, call.application_id)
        job = db.get(Job, application.job_id) if application else None
        results.append(
            {
                "call_id": call.id,
                "candidate_id": call.candidate_id,
                "candidate_name": candidate.full_name if candidate else None,
                "job_title": job.title if job else None,
                "call_status": call.call_status,
                "call_outcome": call.call_outcome,
                "duration_seconds": call.duration_seconds,
                "recording_status": call.recording_status,
                "screening_review_state": call.screening_review_state,
                "created_at": call.created_at.isoformat() if call.created_at else None,
            }
        )
    return results
