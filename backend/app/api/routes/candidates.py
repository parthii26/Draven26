"""Candidate endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import serialise_application, serialise_candidate
from app.config import settings
from app.db import get_db
from app.domain_enums import CandidateSource, PermissionStatus
from app.errors import ImportError_
from app.schemas.candidates import (
    CandidateCreate,
    CandidateDetail,
    CandidateListItem,
    CandidateOut,
    CandidateUpdate,
    ConsentUpdate,
    DoNotContactUpdate,
)
from app.schemas.common import Message, Page
from app.services import candidates as service
from app.services import excel

router = APIRouter(prefix="/candidates", tags=["candidates"])


@router.get("", response_model=Page[CandidateListItem], summary="List candidates")
def list_candidates(
    db: Session = Depends(get_db),
    search: Optional[str] = Query(default=None, description="Name, phone, email or location"),
    do_not_contact: Optional[bool] = Query(default=None),
    contact_permission: Optional[PermissionStatus] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> Page[CandidateListItem]:
    items, total = service.list_candidates(
        db,
        search=search,
        do_not_contact=do_not_contact,
        permission_contact=contact_permission,
        limit=limit,
        offset=offset,
    )

    from sqlalchemy import func, select

    from app.models import Application, Call

    payload = []
    for candidate in items:
        data = serialise_candidate(candidate)
        application_count = (
            db.scalar(
                select(func.count())
                .select_from(Application)
                .where(Application.candidate_id == candidate.id)
            )
            or 0
        )
        latest_call = db.scalars(
            select(Call)
            .where(Call.candidate_id == candidate.id)
            .order_by(Call.id.desc())
            .limit(1)
        ).first()
        data.update(
            {
                "application_count": int(application_count),
                "active_screening_state": (
                    latest_call.screening_review_state if latest_call else None
                ),
                "latest_call_status": latest_call.call_status if latest_call else None,
            }
        )
        payload.append(data)

    return Page[CandidateListItem](
        items=payload, total=total, limit=limit, offset=offset
    )


@router.post(
    "",
    response_model=CandidateOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a candidate",
    responses={409: {"description": "Duplicate candidate (phone or email)"}},
)
def create_candidate(payload: CandidateCreate, db: Session = Depends(get_db)) -> CandidateOut:
    """Create a candidate.

    Refuses with **409** when the phone number or email already exists, and
    returns the existing record so the UI can offer to open it instead.
    """
    candidate = service.create_candidate(db, payload)
    return CandidateOut.model_validate(candidate)


@router.get("/{candidate_id}", response_model=CandidateDetail, summary="Get a candidate")
def get_candidate(candidate_id: int, db: Session = Depends(get_db)) -> CandidateDetail:
    detail = service.get_candidate_detail(db, candidate_id)
    data = CandidateOut.model_validate(detail["candidate"]).model_dump()
    data.update(
        {
            "applications": [
                serialise_application(db, application)
                for application in detail["applications"]
            ],
            "call_count": detail["call_count"],
            "can_be_called": detail["can_be_called"],
            "call_block_reasons": detail["call_block_reasons"],
        }
    )
    return CandidateDetail(**data)


@router.patch("/{candidate_id}", response_model=CandidateOut, summary="Update a candidate")
def update_candidate(
    candidate_id: int, payload: CandidateUpdate, db: Session = Depends(get_db)
) -> CandidateOut:
    candidate = service.update_candidate(db, candidate_id, payload)
    return CandidateOut.model_validate(candidate)


@router.delete("/{candidate_id}", response_model=Message, summary="Delete a candidate")
def delete_candidate(candidate_id: int, db: Session = Depends(get_db)) -> Message:
    service.delete_candidate(db, candidate_id)
    return Message(message=f"Candidate {candidate_id} deleted.")


@router.put(
    "/{candidate_id}/consent",
    response_model=CandidateOut,
    summary="Update consent / permissions",
)
def update_consent(
    candidate_id: int, payload: ConsentUpdate, db: Session = Depends(get_db)
) -> CandidateOut:
    """Update each permission independently.

    Omitted fields are unchanged. Contact permission and recording permission
    are separate decisions and are never inferred from one another.
    """
    candidate = service.update_consent(db, candidate_id, payload)
    return CandidateOut.model_validate(candidate)


@router.put(
    "/{candidate_id}/do-not-contact",
    response_model=CandidateOut,
    summary="Set or clear Do Not Contact",
)
def set_do_not_contact(
    candidate_id: int, payload: DoNotContactUpdate, db: Session = Depends(get_db)
) -> CandidateOut:
    """Apply the absolute Do Not Contact flag. Blocks every future call."""
    candidate = service.set_do_not_contact(db, candidate_id, payload)
    return CandidateOut.model_validate(candidate)


# --------------------------------------------------------------------- #
# Excel
# --------------------------------------------------------------------- #
@router.post(
    "/import",
    summary="Import candidates from Excel",
    description=(
        "Upload an .xlsx workbook. Required columns: Full Name and Phone "
        "Number (any documented alias). Invalid rows are reported individually "
        "and are never silently discarded. Duplicate phone/email rows are "
        "skipped and reported."
    ),
)
async def import_candidates(
    db: Session = Depends(get_db),
    file: UploadFile = File(..., description="An .xlsx workbook"),
    column_mapping: Optional[str] = Form(
        default=None,
        description=(
            'Optional JSON object mapping canonical field to exact header text, '
            'e.g. {"full_name": "Candidate"}'
        ),
    ),
) -> dict:
    import json

    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise ImportError_(
            "Please upload an .xlsx file. Legacy .xls files are not supported.",
            details={"filename": file.filename},
        )

    contents = await file.read()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(contents) > max_bytes:
        raise ImportError_(
            f"The file exceeds the {settings.max_upload_mb} MB limit.",
            details={"size_bytes": len(contents), "limit_bytes": max_bytes},
        )
    if not contents:
        raise ImportError_("The uploaded file is empty.")

    mapping = None
    if column_mapping:
        try:
            mapping = json.loads(column_mapping)
            if not isinstance(mapping, dict):
                raise ValueError("column_mapping must be a JSON object")
        except (ValueError, json.JSONDecodeError) as exc:
            raise ImportError_(
                "column_mapping must be a valid JSON object.", details={"error": str(exc)}
            ) from exc

    import io

    summary = excel.import_candidates(
        db,
        io.BytesIO(contents),
        filename=file.filename,
        column_mapping=mapping,
        default_source=CandidateSource.EXCEL_IMPORT,
    )
    return summary.to_dict()


@router.get(
    "/import/template",
    summary="Download the import template",
    response_class=Response,
)
def download_template() -> Response:
    """Download a starter workbook with documented headers and example rows."""
    content = excel.build_import_template()
    return Response(
        content=content,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="draven-candidate-import-template.xlsx"'
        },
    )


@router.get("/export/workbook", summary="Export candidates (and screening) to Excel")
def export_workbook(
    db: Session = Depends(get_db),
    job_id: Optional[int] = Query(default=None, description="Restrict to one job"),
    include_screening: bool = Query(default=True),
) -> Response:
    """Export candidates, plus a per-answer screening sheet."""
    content = excel.export_candidates_workbook(
        db, job_id=job_id, include_screening=include_screening
    )
    suffix = f"-job-{job_id}" if job_id else ""
    return Response(
        content=content,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": (
                f'attachment; filename="draven-candidates{suffix}.xlsx"'
            )
        },
    )
