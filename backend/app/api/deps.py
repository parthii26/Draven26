"""Shared FastAPI dependencies and response serialisers."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Application, Call, Job, ScreeningAnswer, ScreeningQuestion
from app.schemas.calls import CallOut, ScreeningAnswerOut
from app.schemas.candidates import ApplicationOut, CandidateOut
from app.schemas.jobs import JobOut, ScreeningQuestionOut


def serialise_candidate(candidate) -> dict[str, Any]:
    """Candidate -> CandidateOut-compatible dict."""
    return CandidateOut.model_validate(candidate).model_dump()


def serialise_job(db: Session, job: Job) -> dict[str, Any]:
    """Job -> JobOut with derived counts."""
    questions = db.scalars(
        select(ScreeningQuestion).where(ScreeningQuestion.job_id == job.id)
    ).all()
    application_count = (
        db.scalar(
            select(func.count()).select_from(Application).where(Application.job_id == job.id)
        )
        or 0
    )
    data = JobOut.model_validate(job).model_dump()
    data.update(
        {
            "question_count": len(questions),
            "active_question_count": sum(1 for q in questions if q.is_active),
            "application_count": int(application_count),
        }
    )
    return data


def serialise_question(question: ScreeningQuestion) -> dict[str, Any]:
    return ScreeningQuestionOut.model_validate(question).model_dump()


def serialise_application(db: Session, application: Application) -> dict[str, Any]:
    from app.services.applications import application_view

    view = application_view(db, application)
    data = ApplicationOut.model_validate(application).model_dump()
    data.update(
        {
            "candidate_name": view["candidate_name"],
            "candidate_phone": view["candidate_phone"],
            "job_title": view["job_title"],
            "call_count": view["call_count"],
            "last_call_id": view["last_call_id"],
            "last_call_status": view["last_call_status"],
        }
    )
    return data


def serialise_call(db: Session, call: Call) -> dict[str, Any]:
    from app.services.calls import call_view

    view = call_view(db, call)
    data = CallOut.model_validate(call).model_dump()
    data.update(
        {
            "candidate_name": view["candidate_name"],
            "job_title": view["job_title"],
            "answer_count": view["answer_count"],
            "corrected_answer_count": view["corrected_answer_count"],
        }
    )
    return data


def serialise_answer(answer: ScreeningAnswer) -> dict[str, Any]:
    data = ScreeningAnswerOut.model_validate(answer).model_dump()
    data["effective_answer"] = answer.effective_answer
    data["is_corrected"] = answer.is_corrected
    return data
