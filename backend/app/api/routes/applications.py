"""Application tracking endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import serialise_application
from app.db import get_db
from app.domain_enums import RecruitmentStatus
from app.schemas.candidates import (
    ApplicationCreate,
    ApplicationOut,
    ApplicationUpdate,
    StatusChangeRequest,
)
from app.schemas.common import Page
from app.services import applications as service

router = APIRouter(prefix="/applications", tags=["applications"])


@router.get("", response_model=Page[ApplicationOut], summary="List applications")
def list_applications(
    db: Session = Depends(get_db),
    job_id: Optional[int] = Query(default=None),
    candidate_id: Optional[int] = Query(default=None),
    app_status: Optional[RecruitmentStatus] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> Page[ApplicationOut]:
    items, total = service.list_applications(
        db,
        job_id=job_id,
        candidate_id=candidate_id,
        status=app_status,
        limit=limit,
        offset=offset,
    )
    return Page[ApplicationOut](
        items=[serialise_application(db, application) for application in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=ApplicationOut,
    status_code=status.HTTP_201_CREATED,
    summary="Link a candidate to a job",
)
def create_application(
    payload: ApplicationCreate, db: Session = Depends(get_db)
) -> ApplicationOut:
    """Create an application. Refused with 409 if the pair already exists.

    If the candidate is marked Do Not Contact, the application is created
    directly in the ``do_not_contact`` state.
    """
    application = service.create_application(db, payload)
    return ApplicationOut.model_validate(serialise_application(db, application))


@router.get(
    "/{application_id}", response_model=ApplicationOut, summary="Get an application"
)
def get_application(application_id: int, db: Session = Depends(get_db)) -> ApplicationOut:
    application = service.get_application(db, application_id)
    return ApplicationOut.model_validate(serialise_application(db, application))


@router.patch(
    "/{application_id}", response_model=ApplicationOut, summary="Update HR notes"
)
def update_application(
    application_id: int, payload: ApplicationUpdate, db: Session = Depends(get_db)
) -> ApplicationOut:
    application = service.get_application(db, application_id)
    updated = service.update_notes(db, application, payload.hr_notes)
    return ApplicationOut.model_validate(serialise_application(db, updated))


@router.post(
    "/{application_id}/status",
    response_model=ApplicationOut,
    summary="Change recruitment status",
    responses={409: {"description": "Illegal transition for the current status"}},
)
def change_status(
    application_id: int, payload: StatusChangeRequest, db: Session = Depends(get_db)
) -> ApplicationOut:
    """Apply a validated status transition.

    Illegal transitions return **409** with the list of permitted next statuses.
    Moving to ``do_not_contact`` additionally requires
    ``set_do_not_contact=true`` so the candidate-level block is set too.
    """
    application = service.get_application(db, application_id)
    updated = service.change_status(db, application, payload)
    return ApplicationOut.model_validate(serialise_application(db, updated))
