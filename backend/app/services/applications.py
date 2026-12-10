"""Application service: linking candidates to jobs and the status machine.

Status machine
--------------
Every transition is validated against an explicit allow-list, so a status
change cannot skip through an illegal path. ``DO_NOT_CONTACT`` is a one-way
door at the application level: leaving it requires the candidate's
do-not-contact flag to be cleared separately, and is recorded as a distinct,
audited event.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain_enums import RecruitmentStatus, ScreeningReviewState
from app.errors import ConflictError, NotFoundError, StateError, ValidationError
from app.models import Application, Call, Candidate, Job
from app.schemas.candidates import ApplicationCreate, StatusChangeRequest
from app.services.audit import record_audit

logger = logging.getLogger("draven.applications")

S = RecruitmentStatus

#: Allowed transitions. ``None`` means "any non-outcome status".
ALLOWED_TRANSITIONS: dict[RecruitmentStatus, frozenset[RecruitmentStatus]] = {
    S.NEW: frozenset(
        {
            S.CALL_SCHEDULED,
            S.CALLING,
            S.CALL_BACK_REQUESTED,
            S.SCREENING_COMPLETED,
            S.HR_REVIEW_PENDING,
            S.NOT_INTERESTED,
            S.REJECTED,
            S.DO_NOT_CONTACT,
        }
    ),
    S.CALL_SCHEDULED: frozenset(
        {
            S.NEW,
            S.CALLING,
            S.NO_ANSWER,
            S.BUSY,
            S.CALL_FAILED,
            S.CALL_BACK_REQUESTED,
            S.NOT_INTERESTED,
            S.DO_NOT_CONTACT,
        }
    ),
    S.CALLING: frozenset(
        {
            S.NO_ANSWER,
            S.BUSY,
            S.CALL_FAILED,
            S.CALL_BACK_REQUESTED,
            S.SCREENING_COMPLETED,
            S.HR_REVIEW_PENDING,
            S.DO_NOT_CONTACT,
        }
    ),
    S.NO_ANSWER: frozenset(
        {S.CALL_SCHEDULED, S.CALLING, S.CALL_BACK_REQUESTED, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.BUSY: frozenset(
        {S.CALL_SCHEDULED, S.CALLING, S.CALL_BACK_REQUESTED, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.CALL_FAILED: frozenset(
        {S.CALL_SCHEDULED, S.CALLING, S.CALL_BACK_REQUESTED, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.CALL_BACK_REQUESTED: frozenset(
        {S.CALL_SCHEDULED, S.CALLING, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.SCREENING_COMPLETED: frozenset(
        {S.HR_REVIEW_PENDING, S.SHORTLISTED, S.REJECTED, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.HR_REVIEW_PENDING: frozenset(
        {S.SHORTLISTED, S.REJECTED, S.NOT_INTERESTED, S.CALL_BACK_REQUESTED, S.DO_NOT_CONTACT}
    ),
    # Outcomes can be revised by HR, but only deliberately.
    S.SHORTLISTED: frozenset(
        {S.HR_REVIEW_PENDING, S.REJECTED, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.REJECTED: frozenset(
        {S.HR_REVIEW_PENDING, S.SHORTLISTED, S.NOT_INTERESTED, S.DO_NOT_CONTACT}
    ),
    S.NOT_INTERESTED: frozenset(
        {S.HR_REVIEW_PENDING, S.SHORTLISTED, S.REJECTED, S.DO_NOT_CONTACT}
    ),
    # Leaving DO_NOT_CONTACT is possible only by clearing the candidate flag.
    S.DO_NOT_CONTACT: frozenset({S.NEW, S.HR_REVIEW_PENDING}),
}


# --------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------- #
def get_application(db: Session, application_id: int) -> Application:
    application = db.get(Application, application_id)
    if application is None:
        raise NotFoundError(f"Application {application_id} was not found.")
    return application


def find_application_for_pair(
    db: Session, candidate_id: int, job_id: int
) -> Optional[Application]:
    return db.scalars(
        select(Application).where(
            Application.candidate_id == candidate_id, Application.job_id == job_id
        )
    ).first()


def resolve_application(
    db: Session,
    *,
    application_id: Optional[int] = None,
    candidate_id: Optional[int] = None,
    job_id: Optional[int] = None,
) -> Application:
    """Resolve an application from an id, or from a candidate/job pair."""
    if application_id is not None:
        return get_application(db, application_id)
    if candidate_id is None or job_id is None:
        raise ValidationError(
            "Provide either application_id, or both candidate_id and job_id."
        )
    application = find_application_for_pair(db, candidate_id, job_id)
    if application is None:
        raise NotFoundError(
            f"Candidate {candidate_id} has no application for job {job_id}. "
            "Create the application first."
        )
    return application


# --------------------------------------------------------------------- #
# Create / read
# --------------------------------------------------------------------- #
def create_application(db: Session, payload: ApplicationCreate) -> Application:
    candidate = db.get(Candidate, payload.candidate_id)
    if candidate is None:
        raise NotFoundError(f"Candidate {payload.candidate_id} was not found.")
    job = db.get(Job, payload.job_id)
    if job is None:
        raise NotFoundError(f"Job {payload.job_id} was not found.")

    existing = find_application_for_pair(db, payload.candidate_id, payload.job_id)
    if existing is not None:
        raise ConflictError(
            f"{candidate.full_name} is already linked to '{job.title}' "
            f"(application #{existing.id}).",
            details={"existing_application_id": existing.id},
        )

    initial_status = RecruitmentStatus.NEW
    if candidate.do_not_contact:
        initial_status = RecruitmentStatus.DO_NOT_CONTACT

    application = Application(
        candidate_id=payload.candidate_id,
        job_id=payload.job_id,
        recruitment_status=initial_status.value,
        hr_notes=payload.hr_notes,
        screening_review_state=ScreeningReviewState.NOT_STARTED.value,
        status_changed_at=datetime.now(timezone.utc),
    )
    db.add(application)
    db.flush()

    record_audit(
        db,
        entity_type="application",
        entity_id=application.id,
        action="application.created",
        change_summary={
            "candidate_id": {"from": None, "to": payload.candidate_id},
            "job_id": {"from": None, "to": payload.job_id},
            "recruitment_status": {"from": None, "to": initial_status.value},
        },
        entity_label=f"{candidate.full_name} → {job.title}",
    )
    return application


def list_applications(
    db: Session,
    *,
    job_id: Optional[int] = None,
    candidate_id: Optional[int] = None,
    status: Optional[RecruitmentStatus] = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[Sequence[Application], int]:
    stmt = select(Application)
    count_stmt = select(func.count()).select_from(Application)

    conditions = []
    if job_id is not None:
        conditions.append(Application.job_id == job_id)
    if candidate_id is not None:
        conditions.append(Application.candidate_id == candidate_id)
    if status is not None:
        conditions.append(Application.recruitment_status == status.value)

    for condition in conditions:
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)

    total = db.scalar(count_stmt) or 0
    stmt = (
        stmt.order_by(Application.updated_at.desc(), Application.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return db.scalars(stmt).all(), int(total)


def application_view(db: Session, application: Application) -> dict[str, Any]:
    """Flatten an application with its candidate and job context."""
    candidate = db.get(Candidate, application.candidate_id)
    job = db.get(Job, application.job_id)
    calls = db.scalars(
        select(Call).where(Call.application_id == application.id).order_by(Call.id)
    ).all()
    last_call = calls[-1] if calls else None
    return {
        "application": application,
        "candidate_name": candidate.full_name if candidate else None,
        "candidate_phone": candidate.phone_number if candidate else None,
        "job_title": job.title if job else None,
        "call_count": len(calls),
        "last_call_id": last_call.id if last_call else None,
        "last_call_status": last_call.call_status if last_call else None,
    }


# --------------------------------------------------------------------- #
# Status machine
# --------------------------------------------------------------------- #
def can_transition(
    current: RecruitmentStatus, target: RecruitmentStatus
) -> tuple[bool, Optional[str]]:
    """Return ``(allowed, reason)`` for a proposed transition."""
    if current is target:
        return False, f"The application is already '{target.label}'."
    allowed_targets = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed_targets:
        allowed_labels = ", ".join(
            sorted(t.label for t in allowed_targets)
        ) or "none"
        return (
            False,
            f"Cannot move from '{current.label}' to '{target.label}'. "
            f"Allowed next statuses: {allowed_labels}.",
        )
    return True, None


def change_status(
    db: Session,
    application: Application,
    payload: StatusChangeRequest,
    *,
    actor: str = "local-hr-user",
) -> Application:
    """Validate and apply a status transition."""
    current = RecruitmentStatus(application.recruitment_status)
    target = payload.status

    allowed, reason = can_transition(current, target)
    if not allowed:
        raise StateError(reason or "Invalid status transition.")

    candidate = db.get(Candidate, application.candidate_id)

    # Moving into DO_NOT_CONTACT must be reflected on the candidate too,
    # otherwise the block would exist on the application but not the person.
    if target is RecruitmentStatus.DO_NOT_CONTACT:
        if not payload.set_do_not_contact:
            raise ValidationError(
                "Moving an application to 'Do not contact' requires "
                "set_do_not_contact=true so the candidate-level block is "
                "recorded as well.",
                details={"required_flag": "set_do_not_contact"},
            )
        if candidate is not None and not candidate.do_not_contact:
            candidate.do_not_contact = True
            candidate.do_not_contact_reason = payload.reason or "Set from application status change."
            candidate.do_not_contact_set_at = datetime.now(timezone.utc)
            record_audit(
                db,
                entity_type="candidate",
                entity_id=candidate.id,
                action="candidate.do_not_contact_set",
                change_summary={
                    "do_not_contact": {"from": False, "to": True},
                    "source": {"from": None, "to": "application_status_change"},
                },
                entity_label=candidate.full_name,
                actor=actor,
            )

    # Leaving DO_NOT_CONTACT requires the candidate flag to be cleared first.
    if current is RecruitmentStatus.DO_NOT_CONTACT and candidate is not None:
        if candidate.do_not_contact:
            raise ConflictError(
                "This candidate is still marked Do Not Contact. Clear the "
                "candidate-level flag before moving the application out of "
                "'Do not contact'.",
                details={"candidate_id": candidate.id},
            )

    previous = application.recruitment_status
    application.recruitment_status = target.value
    application.status_changed_at = datetime.now(timezone.utc)

    record_audit(
        db,
        entity_type="application",
        entity_id=application.id,
        action="application.status_changed",
        change_summary={
            "recruitment_status": {"from": previous, "to": target.value},
            "reason": {"from": None, "to": payload.reason},
        },
        entity_label=_application_label(db, application),
        actor=actor,
    )
    db.flush()
    return application


def update_notes(db: Session, application: Application, hr_notes: Optional[str]) -> Application:
    if application.hr_notes == hr_notes:
        return application
    previous = application.hr_notes
    application.hr_notes = hr_notes
    record_audit(
        db,
        entity_type="application",
        entity_id=application.id,
        action="application.notes_updated",
        change_summary={"hr_notes": {"from": previous, "to": hr_notes}},
        entity_label=_application_label(db, application),
    )
    db.flush()
    return application


def _application_label(db: Session, application: Application) -> str:
    candidate = db.get(Candidate, application.candidate_id)
    job = db.get(Job, application.job_id)
    name = candidate.full_name if candidate else f"candidate {application.candidate_id}"
    title = job.title if job else f"job {application.job_id}"
    return f"{name} → {title}"
