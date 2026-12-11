"""Job and screening-question endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import serialise_job, serialise_question
from app.db import get_db
from app.domain_enums import JobStatus
from app.schemas.common import Message, Page
from app.schemas.jobs import (
    JobCreate,
    JobDetail,
    JobOut,
    JobUpdate,
    ReorderRequest,
    ScreeningQuestionCreate,
    ScreeningQuestionOut,
    ScreeningQuestionUpdate,
)
from app.services import jobs as service

router = APIRouter(prefix="/jobs", tags=["jobs"])


# --------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------- #
@router.get("", response_model=Page[JobOut], summary="List jobs")
def list_jobs(
    db: Session = Depends(get_db),
    search: Optional[str] = Query(default=None),
    job_status: Optional[JobStatus] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> Page[JobOut]:
    items, total = service.list_jobs(
        db, search=search, status=job_status, limit=limit, offset=offset
    )
    return Page[JobOut](
        items=[serialise_job(db, job) for job in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "", response_model=JobOut, status_code=status.HTTP_201_CREATED, summary="Create a job"
)
def create_job(payload: JobCreate, db: Session = Depends(get_db)) -> JobOut:
    """Create a job. By default the standard screening questions are seeded
    as this job's own editable rows."""
    job = service.create_job(db, payload)
    return JobOut.model_validate(serialise_job(db, job))


@router.get("/{job_id}", response_model=JobDetail, summary="Get a job with its questions")
def get_job(job_id: int, db: Session = Depends(get_db)) -> JobDetail:
    detail = service.job_detail(db, job_id)
    data = serialise_job(db, detail["job"])
    data["screening_questions"] = [
        serialise_question(question) for question in detail["questions"]
    ]
    return JobDetail(**data)


@router.patch("/{job_id}", response_model=JobOut, summary="Update a job")
def update_job(job_id: int, payload: JobUpdate, db: Session = Depends(get_db)) -> JobOut:
    job = service.update_job(db, job_id, payload)
    return JobOut.model_validate(serialise_job(db, job))


@router.delete("/{job_id}", response_model=Message, summary="Delete a job")
def delete_job(job_id: int, db: Session = Depends(get_db)) -> Message:
    """Delete a job. Refused with 409 when applications exist."""
    service.delete_job(db, job_id)
    return Message(message=f"Job {job_id} deleted.")


# --------------------------------------------------------------------- #
# Screening questions (per job)
# --------------------------------------------------------------------- #
@router.get(
    "/{job_id}/questions",
    response_model=list[ScreeningQuestionOut],
    summary="List a job's screening questions",
)
def list_questions(
    job_id: int,
    db: Session = Depends(get_db),
    include_inactive: bool = Query(default=False),
) -> list[ScreeningQuestionOut]:
    questions = service.list_questions(db, job_id, include_inactive=include_inactive)
    return [ScreeningQuestionOut.model_validate(q) for q in questions]


@router.post(
    "/{job_id}/questions",
    response_model=ScreeningQuestionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add a screening question",
)
def create_question(
    job_id: int, payload: ScreeningQuestionCreate, db: Session = Depends(get_db)
) -> ScreeningQuestionOut:
    question = service.create_question(db, job_id, payload)
    return ScreeningQuestionOut.model_validate(question)


@router.post(
    "/{job_id}/questions/seed-defaults",
    response_model=Message,
    summary="Add the standard screening questions to this job",
)
def seed_defaults(job_id: int, db: Session = Depends(get_db)) -> Message:
    created = service.seed_default_questions_for_job(db, job_id)
    return Message(
        message=(
            f"{created} standard question(s) added."
            if created
            else "All standard questions are already present on this job."
        ),
        details={"created": created},
    )


@router.post(
    "/{job_id}/questions/reorder",
    response_model=list[ScreeningQuestionOut],
    summary="Reorder a job's screening questions",
)
def reorder_questions(
    job_id: int, payload: ReorderRequest, db: Session = Depends(get_db)
) -> list[ScreeningQuestionOut]:
    questions = service.reorder_questions(db, job_id, payload.question_ids)
    return [ScreeningQuestionOut.model_validate(q) for q in questions]


@router.patch(
    "/{job_id}/questions/{question_id}",
    response_model=ScreeningQuestionOut,
    summary="Update a screening question",
)
def update_question(
    job_id: int,
    question_id: int,
    payload: ScreeningQuestionUpdate,
    db: Session = Depends(get_db),
) -> ScreeningQuestionOut:
    from app.errors import NotFoundError

    question = service.get_question(db, question_id)
    if question.job_id != job_id:
        raise NotFoundError(
            f"Screening question {question_id} does not belong to job {job_id}."
        )
    updated = service.update_question(db, question_id, payload)
    return ScreeningQuestionOut.model_validate(updated)


@router.delete(
    "/{job_id}/questions/{question_id}",
    response_model=Message,
    summary="Delete a screening question",
)
def delete_question(
    job_id: int, question_id: int, db: Session = Depends(get_db)
) -> Message:
    from app.errors import NotFoundError

    question = service.get_question(db, question_id)
    if question.job_id != job_id:
        raise NotFoundError(
            f"Screening question {question_id} does not belong to job {job_id}."
        )
    service.delete_question(db, question_id)
    return Message(message=f"Screening question {question_id} deleted.")
