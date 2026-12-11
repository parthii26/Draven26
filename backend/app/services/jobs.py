"""Job and screening-question services."""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.domain_enums import JobStatus
from app.errors import ConflictError, NotFoundError, ValidationError
from app.models import Application, Job, ScreeningQuestion
from app.schemas.jobs import (
    JobCreate,
    JobUpdate,
    ScreeningQuestionCreate,
    ScreeningQuestionUpdate,
)
from app.seed_data import add_default_questions
from app.services.audit import record_audit

logger = logging.getLogger("draven.jobs")

_JOB_AUDITED_FIELDS = (
    "title",
    "department",
    "description",
    "required_skills",
    "required_experience_years",
    "location",
    "employment_type",
    "status",
)


# --------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------- #
def get_job(db: Session, job_id: int) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} was not found.")
    return job


def list_jobs(
    db: Session,
    *,
    search: Optional[str] = None,
    status: Optional[JobStatus] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[Sequence[Job], int]:
    stmt = select(Job)
    count_stmt = select(func.count()).select_from(Job)

    conditions = []
    if search:
        term = f"%{search.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Job.title).like(term),
                func.lower(func.coalesce(Job.department, "")).like(term),
                func.lower(func.coalesce(Job.location, "")).like(term),
            )
        )
    if status is not None:
        conditions.append(Job.status == status.value)

    for condition in conditions:
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)

    total = db.scalar(count_stmt) or 0
    stmt = stmt.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit).offset(offset)
    return db.scalars(stmt).all(), int(total)


def create_job(db: Session, payload: JobCreate) -> Job:
    job = Job(
        title=payload.title,
        department=payload.department,
        description=payload.description,
        required_skills=list(payload.required_skills or []),
        required_experience_years=payload.required_experience_years,
        location=payload.location,
        employment_type=payload.employment_type.value,
        status=payload.status.value,
    )
    db.add(job)
    db.flush()

    if payload.seed_default_questions:
        add_default_questions(db, job)

    record_audit(
        db,
        entity_type="job",
        entity_id=job.id,
        action="job.created",
        change_summary={
            "title": {"from": None, "to": job.title},
            "status": {"from": None, "to": job.status},
        },
        entity_label=job.title,
    )
    logger.info("Created job %s (%s)", job.id, job.title)
    return job


def update_job(db: Session, job_id: int, payload: JobUpdate) -> Job:
    job = get_job(db, job_id)
    update_data = payload.model_dump(exclude_unset=True)
    if not update_data:
        return job

    before = {field: getattr(job, field) for field in _JOB_AUDITED_FIELDS}

    for field in (
        "title",
        "department",
        "description",
        "required_experience_years",
        "location",
    ):
        if field in update_data:
            setattr(job, field, update_data[field])

    if "required_skills" in update_data and update_data["required_skills"] is not None:
        job.required_skills = list(update_data["required_skills"])

    if "employment_type" in update_data and update_data["employment_type"]:
        job.employment_type = update_data["employment_type"].value

    if "status" in update_data and update_data["status"]:
        job.status = update_data["status"].value

    after = {field: getattr(job, field) for field in _JOB_AUDITED_FIELDS}
    changes = {
        field: {"from": before[field], "to": after[field]}
        for field in _JOB_AUDITED_FIELDS
        if before[field] != after[field]
    }
    if changes:
        record_audit(
            db,
            entity_type="job",
            entity_id=job.id,
            action="job.updated",
            change_summary=changes,
            entity_label=job.title,
        )
    db.flush()
    return job


def delete_job(db: Session, job_id: int) -> None:
    """Delete a job. Refused when applications exist, to protect records."""
    job = get_job(db, job_id)
    application_count = db.scalar(
        select(func.count()).select_from(Application).where(Application.job_id == job_id)
    ) or 0
    if application_count:
        raise ConflictError(
            f"This job has {application_count} application(s) and cannot be "
            "deleted. Close the job instead so historical records are preserved.",
            details={"application_count": int(application_count)},
        )

    label = job.title
    db.delete(job)
    db.flush()
    record_audit(
        db,
        entity_type="job",
        entity_id=job_id,
        action="job.deleted",
        change_summary={"title": {"from": label, "to": None}},
        entity_label=label,
    )


def job_detail(db: Session, job_id: int) -> dict[str, Any]:
    job = get_job(db, job_id)
    questions = db.scalars(
        select(ScreeningQuestion)
        .where(ScreeningQuestion.job_id == job_id)
        .order_by(ScreeningQuestion.display_order, ScreeningQuestion.id)
    ).all()
    application_count = db.scalar(
        select(func.count()).select_from(Application).where(Application.job_id == job_id)
    ) or 0
    return {
        "job": job,
        "questions": questions,
        "application_count": int(application_count),
    }


# --------------------------------------------------------------------- #
# Screening questions
# --------------------------------------------------------------------- #
def get_question(db: Session, question_id: int) -> ScreeningQuestion:
    question = db.get(ScreeningQuestion, question_id)
    if question is None:
        raise NotFoundError(f"Screening question {question_id} was not found.")
    return question


def list_questions(
    db: Session, job_id: int, *, include_inactive: bool = False
) -> Sequence[ScreeningQuestion]:
    get_job(db, job_id)  # 404 if the job is missing
    stmt = select(ScreeningQuestion).where(ScreeningQuestion.job_id == job_id)
    if not include_inactive:
        stmt = stmt.where(ScreeningQuestion.is_active.is_(True))
    return db.scalars(
        stmt.order_by(ScreeningQuestion.display_order, ScreeningQuestion.id)
    ).all()


def _next_display_order(db: Session, job_id: int) -> int:
    highest = db.scalar(
        select(func.max(ScreeningQuestion.display_order)).where(
            ScreeningQuestion.job_id == job_id
        )
    )
    return int(highest or 0) + 1


def create_question(
    db: Session, job_id: int, payload: ScreeningQuestionCreate
) -> ScreeningQuestion:
    get_job(db, job_id)

    field_key = payload.field_key
    if not field_key:
        # Derive from the question text when the caller left it blank.
        from app.utils.normalization import slugify_field_key

        field_key = slugify_field_key(payload.question_text)

    existing = db.scalars(
        select(ScreeningQuestion).where(
            ScreeningQuestion.job_id == job_id,
            ScreeningQuestion.field_key == field_key,
        )
    ).first()
    if existing is not None:
        raise ConflictError(
            f"This job already has a question with the field key "
            f"'{field_key}'. Field keys must be unique within a job.",
            details={"existing_question_id": existing.id, "field_key": field_key},
        )

    order = payload.display_order or _next_display_order(db, job_id)

    question = ScreeningQuestion(
        job_id=job_id,
        question_text=payload.question_text,
        field_key=field_key,
        display_order=order,
        is_required=payload.is_required,
        is_active=payload.is_active,
        help_text=payload.help_text,
    )
    db.add(question)
    db.flush()

    record_audit(
        db,
        entity_type="screening_question",
        entity_id=question.id,
        action="screening_question.created",
        change_summary={
            "question_text": {"from": None, "to": question.question_text},
            "field_key": {"from": None, "to": question.field_key},
        },
        entity_label=question.field_key,
    )
    return question


def update_question(
    db: Session, question_id: int, payload: ScreeningQuestionUpdate
) -> ScreeningQuestion:
    question = get_question(db, question_id)
    update_data = payload.model_dump(exclude_unset=True)
    if not update_data:
        return question

    before = {
        field: getattr(question, field)
        for field in (
            "question_text",
            "field_key",
            "display_order",
            "is_required",
            "is_active",
            "help_text",
        )
    }

    if "field_key" in update_data and update_data["field_key"]:
        new_key = update_data["field_key"]
        if new_key != question.field_key:
            clash = db.scalars(
                select(ScreeningQuestion).where(
                    ScreeningQuestion.job_id == question.job_id,
                    ScreeningQuestion.field_key == new_key,
                    ScreeningQuestion.id != question.id,
                )
            ).first()
            if clash is not None:
                raise ConflictError(
                    f"Field key '{new_key}' is already used by another question "
                    "on this job.",
                    details={"existing_question_id": clash.id},
                )
        question.field_key = new_key

    for field in ("question_text", "display_order", "is_required", "is_active", "help_text"):
        if field in update_data:
            setattr(question, field, update_data[field])

    after = {
        field: getattr(question, field)
        for field in (
            "question_text",
            "field_key",
            "display_order",
            "is_required",
            "is_active",
            "help_text",
        )
    }
    changes = {
        field: {"from": before[field], "to": after[field]}
        for field in before
        if before[field] != after[field]
    }
    if changes:
        record_audit(
            db,
            entity_type="screening_question",
            entity_id=question.id,
            action="screening_question.updated",
            change_summary=changes,
            entity_label=question.field_key,
        )
    db.flush()
    return question


def delete_question(db: Session, question_id: int) -> None:
    question = get_question(db, question_id)
    label = question.field_key
    job_id = question.job_id
    db.delete(question)
    db.flush()
    record_audit(
        db,
        entity_type="screening_question",
        entity_id=question_id,
        action="screening_question.deleted",
        change_summary={"field_key": {"from": label, "to": None}, "job_id": {"from": job_id, "to": job_id}},
        entity_label=label,
    )


def reorder_questions(db: Session, job_id: int, question_ids: list[int]) -> Sequence[ScreeningQuestion]:
    """Set display order from the supplied id order."""
    get_job(db, job_id)
    questions = {
        q.id: q
        for q in db.scalars(
            select(ScreeningQuestion).where(ScreeningQuestion.job_id == job_id)
        ).all()
    }
    missing = [qid for qid in question_ids if qid not in questions]
    if missing:
        raise ValidationError(
            "Some question ids do not belong to this job.",
            details={"unknown_ids": missing},
        )

    for position, question_id in enumerate(question_ids, start=1):
        questions[question_id].display_order = position

    record_audit(
        db,
        entity_type="job",
        entity_id=job_id,
        action="job.questions_reordered",
        change_summary={"question_ids": {"from": None, "to": question_ids}},
        entity_label=f"job {job_id}",
    )
    db.flush()
    return list_questions(db, job_id, include_inactive=True)


def seed_default_questions_for_job(db: Session, job_id: int) -> int:
    """Add any missing standard questions to an existing job."""
    job = get_job(db, job_id)
    created = add_default_questions(db, job)
    if created:
        record_audit(
            db,
            entity_type="job",
            entity_id=job.id,
            action="job.default_questions_seeded",
            change_summary={"created": {"from": 0, "to": created}},
            entity_label=job.title,
        )
    return created
