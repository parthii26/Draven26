"""Candidate service: CRUD, duplicate prevention, consent and do-not-contact.

Duplicate policy
----------------
A new candidate collides with an existing one when **either** the normalised
phone number **or** the normalised email matches. On collision the service
raises :class:`DuplicateCandidateError` (HTTP 409) carrying the existing
candidate's id, name and phone so the UI can offer "open existing record".

An existing record is **never** silently overwritten or merged.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.domain_enums import PermissionStatus, RecruitmentStatus
from app.errors import DuplicateCandidateError, NotFoundError, ValidationError
from app.models import Application, Call, Candidate
from app.schemas.candidates import (
    CandidateCreate,
    CandidateUpdate,
    ConsentUpdate,
    DoNotContactUpdate,
)
from app.services.audit import record_audit
from app.services.consent import evaluate_call_eligibility
from app.utils.normalization import normalise_email, normalise_phone

logger = logging.getLogger("draven.candidates")

_AUDITED_FIELDS = (
    "full_name",
    "phone_number",
    "email",
    "current_location",
    "total_experience_years",
    "relevant_experience_years",
    "skills",
    "candidate_source",
    "contact_permission",
    "ai_processing_permission",
    "recording_permission",
    "do_not_contact",
)


# --------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------- #
def get_candidate(db: Session, candidate_id: int) -> Candidate:
    candidate = db.get(Candidate, candidate_id)
    if candidate is None:
        raise NotFoundError(f"Candidate {candidate_id} was not found.")
    return candidate


def find_duplicate(
    db: Session,
    *,
    phone_number: Optional[str] = None,
    email: Optional[str] = None,
    exclude_id: Optional[int] = None,
) -> Optional[Candidate]:
    """Return an existing candidate matching the phone or email, if any."""
    clauses = []
    if phone_number:
        # An unparseable phone is not an error here: it simply produces no filter,
        # and the search returns nothing rather than raising at the boundary.
        with contextlib.suppress(ValueError):
            clauses.append(Candidate.normalized_phone == normalise_phone(phone_number))
    if email:
        try:
            normalised = normalise_email(email)
        except ValueError:
            normalised = None
        if normalised:
            clauses.append(Candidate.normalized_email == normalised)

    if not clauses:
        return None

    stmt = select(Candidate).where(or_(*clauses))
    if exclude_id is not None:
        stmt = stmt.where(Candidate.id != exclude_id)
    return db.scalars(stmt.limit(1)).first()


def _duplicate_summary(candidate: Candidate) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "full_name": candidate.full_name,
        "phone_number": candidate.phone_number,
        "email": candidate.email,
    }


def _raise_duplicate(existing: Candidate, *, attempted_phone: str) -> None:
    try:
        same_phone = normalise_phone(attempted_phone) == existing.normalized_phone
    except ValueError:
        same_phone = False
    which = "phone number" if same_phone else "email address"
    raise DuplicateCandidateError(
        f"A candidate with this {which} already exists: "
        f"#{existing.id} {existing.full_name}.",
        existing=_duplicate_summary(existing),
    )


# --------------------------------------------------------------------- #
# Write operations
# --------------------------------------------------------------------- #
def create_candidate(db: Session, payload: CandidateCreate) -> Candidate:
    """Create a candidate, refusing silent duplicates."""
    try:
        norm_phone = normalise_phone(payload.phone_number)
        norm_email = normalise_email(payload.email)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    existing = find_duplicate(db, phone_number=payload.phone_number, email=payload.email)
    if existing is not None:
        _raise_duplicate(existing, attempted_phone=payload.phone_number)

    now = datetime.now(timezone.utc)
    permissions_given = any(
        permission is not PermissionStatus.UNKNOWN
        for permission in (
            payload.contact_permission,
            payload.ai_processing_permission,
            payload.recording_permission,
        )
    )

    candidate = Candidate(
        full_name=payload.full_name,
        phone_number=payload.phone_number.strip(),
        normalized_phone=norm_phone,
        email=payload.email,
        normalized_email=norm_email,
        current_location=payload.current_location,
        total_experience_years=payload.total_experience_years,
        relevant_experience_years=payload.relevant_experience_years,
        skills=list(payload.skills or []),
        resume_file_name=payload.resume_file_name,
        resume_file_path=payload.resume_file_path,
        candidate_source=payload.candidate_source.value,
        contact_permission=payload.contact_permission.value,
        ai_processing_permission=payload.ai_processing_permission.value,
        recording_permission=payload.recording_permission.value,
        permission_notes=payload.permission_notes,
        permission_recorded_at=now if permissions_given else None,
        do_not_contact=payload.do_not_contact,
        do_not_contact_reason=payload.do_not_contact_reason,
        do_not_contact_set_at=now if payload.do_not_contact else None,
    )
    db.add(candidate)
    db.flush()

    record_audit(
        db,
        entity_type="candidate",
        entity_id=candidate.id,
        action="candidate.created",
        change_summary={
            "full_name": {"from": None, "to": candidate.full_name},
            "phone_number": {"from": None, "to": candidate.phone_number},
            "candidate_source": {"from": None, "to": candidate.candidate_source},
        },
        entity_label=candidate.full_name,
    )
    logger.info("Created candidate %s (%s)", candidate.id, candidate.full_name)
    return candidate


def update_candidate(
    db: Session, candidate_id: int, payload: CandidateUpdate
) -> Candidate:
    """Apply a partial update, with duplicate re-check on identity fields."""
    candidate = get_candidate(db, candidate_id)
    update_data = payload.model_dump(exclude_unset=True)

    if not update_data:
        return candidate

    before: dict[str, Any] = {
        field: getattr(candidate, field) for field in _AUDITED_FIELDS
    }

    # --- Identity fields need re-normalisation and a duplicate re-check ---
    if "phone_number" in update_data and update_data["phone_number"]:
        try:
            norm_phone = normalise_phone(update_data["phone_number"])
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        clash = find_duplicate(
            db, phone_number=update_data["phone_number"], exclude_id=candidate.id
        )
        if clash is not None:
            _raise_duplicate(clash, attempted_phone=update_data["phone_number"])
        candidate.normalized_phone = norm_phone
        candidate.phone_number = update_data["phone_number"].strip()

    if "email" in update_data:
        new_email = update_data["email"]
        try:
            norm_email = normalise_email(new_email)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        if norm_email:
            clash = db.scalars(
                select(Candidate).where(
                    Candidate.normalized_email == norm_email,
                    Candidate.id != candidate.id,
                )
            ).first()
            if clash is not None:
                _raise_duplicate(clash, attempted_phone=candidate.phone_number)
        candidate.email = new_email
        candidate.normalized_email = norm_email

    # --- Plain fields ---
    for field in (
        "full_name",
        "current_location",
        "total_experience_years",
        "relevant_experience_years",
        "resume_file_name",
        "resume_file_path",
    ):
        if field in update_data:
            setattr(candidate, field, update_data[field])

    if "skills" in update_data and update_data["skills"] is not None:
        candidate.skills = list(update_data["skills"])

    if "candidate_source" in update_data and update_data["candidate_source"]:
        value = update_data["candidate_source"]
        candidate.candidate_source = getattr(value, "value", value)

    after: dict[str, Any] = {
        field: getattr(candidate, field) for field in _AUDITED_FIELDS
    }

    changes = {
        field: {"from": before[field], "to": after[field]}
        for field in _AUDITED_FIELDS
        if before[field] != after[field]
    }
    if changes:
        record_audit(
            db,
            entity_type="candidate",
            entity_id=candidate.id,
            action="candidate.updated",
            change_summary=changes,
            entity_label=candidate.full_name,
        )

    db.flush()
    return candidate


def update_consent(
    db: Session, candidate_id: int, payload: ConsentUpdate
) -> Candidate:
    """Update permission flags independently.

    Each omitted field is left untouched. Every change is audited individually
    so the consent history is auditable.
    """
    candidate = get_candidate(db, candidate_id)
    changes: dict[str, dict[str, Any]] = {}
    now = datetime.now(timezone.utc)

    for field in (
        "contact_permission",
        "ai_processing_permission",
        "recording_permission",
    ):
        new_value = getattr(payload, field)
        if new_value is None:
            continue
        current = getattr(candidate, field)
        if current == new_value.value:
            continue
        changes[field] = {"from": current, "to": new_value.value}
        setattr(candidate, field, new_value.value)

    if (
        payload.permission_notes is not None
        and candidate.permission_notes != payload.permission_notes
    ):
        changes["permission_notes"] = {
            "from": candidate.permission_notes,
            "to": payload.permission_notes,
        }
        candidate.permission_notes = payload.permission_notes

    if changes:
        candidate.permission_recorded_at = now
        record_audit(
            db,
            entity_type="candidate",
            entity_id=candidate.id,
            action="candidate.consent_updated",
            change_summary=changes,
            entity_label=candidate.full_name,
        )
        db.flush()

    return candidate


def set_do_not_contact(
    db: Session, candidate_id: int, payload: DoNotContactUpdate
) -> Candidate:
    """Toggle the absolute Do Not Contact flag."""
    candidate = get_candidate(db, candidate_id)
    if candidate.do_not_contact == payload.do_not_contact:
        return candidate

    now = datetime.now(timezone.utc)
    previous = candidate.do_not_contact

    candidate.do_not_contact = payload.do_not_contact
    if payload.do_not_contact:
        candidate.do_not_contact_reason = payload.reason
        candidate.do_not_contact_set_at = now
    else:
        candidate.do_not_contact_reason = None
        candidate.do_not_contact_set_at = None

    record_audit(
        db,
        entity_type="candidate",
        entity_id=candidate.id,
        action="candidate.do_not_contact_set" if payload.do_not_contact
        else "candidate.do_not_contact_cleared",
        change_summary={
            "do_not_contact": {"from": previous, "to": payload.do_not_contact},
            "reason": {"from": None, "to": payload.reason},
        },
        entity_label=candidate.full_name,
    )
    db.flush()
    return candidate


def delete_candidate(db: Session, candidate_id: int) -> None:
    """Delete a candidate and all dependent records (cascading)."""
    candidate = get_candidate(db, candidate_id)
    label = candidate.full_name
    db.delete(candidate)
    db.flush()
    record_audit(
        db,
        entity_type="candidate",
        entity_id=candidate_id,
        action="candidate.deleted",
        change_summary={"full_name": {"from": label, "to": None}},
        entity_label=label,
    )


# --------------------------------------------------------------------- #
# Read operations
# --------------------------------------------------------------------- #
def list_candidates(
    db: Session,
    *,
    search: Optional[str] = None,
    do_not_contact: Optional[bool] = None,
    permission_contact: Optional[PermissionStatus] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[Sequence[Candidate], int]:
    """Paginated candidate list with optional filters."""
    stmt = select(Candidate)
    count_stmt = select(func.count()).select_from(Candidate)

    conditions = []
    if search:
        term = f"%{search.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Candidate.full_name).like(term),
                Candidate.normalized_phone.like(f"%{search.strip()}%"),
                func.lower(func.coalesce(Candidate.email, "")).like(term),
                func.lower(func.coalesce(Candidate.current_location, "")).like(term),
            )
        )
    if do_not_contact is not None:
        conditions.append(Candidate.do_not_contact.is_(do_not_contact))
    if permission_contact is not None:
        conditions.append(Candidate.contact_permission == permission_contact.value)

    for condition in conditions:
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)

    total = db.scalar(count_stmt) or 0
    stmt = stmt.order_by(Candidate.created_at.desc(), Candidate.id.desc())
    stmt = stmt.limit(limit).offset(offset)
    return db.scalars(stmt).all(), int(total)


def get_candidate_detail(db: Session, candidate_id: int) -> dict[str, Any]:
    """Candidate plus applications, call counts and call eligibility."""
    candidate = get_candidate(db, candidate_id)
    applications = db.scalars(
        select(Application)
        .where(Application.candidate_id == candidate_id)
        .order_by(Application.created_at.desc())
    ).all()

    call_count = db.scalar(
        select(func.count()).select_from(Call).where(Call.candidate_id == candidate_id)
    ) or 0

    # Eligibility uses the most recent application's status, if any.
    latest_status = applications[0].recruitment_status if applications else None
    eligibility = evaluate_call_eligibility(
        do_not_contact=candidate.do_not_contact,
        contact_permission=candidate.contact_permission,
        ai_processing_permission=candidate.ai_processing_permission,
        recording_permission=candidate.recording_permission,
        application_status=latest_status,
    )

    return {
        "candidate": candidate,
        "applications": applications,
        "call_count": int(call_count),
        "can_be_called": eligibility.allowed,
        "call_block_reasons": eligibility.block_reasons,
    }


def assert_can_be_called(db: Session, candidate_id: int, application: Application) -> None:
    """Raise if the candidate may not be called. Used by the call service."""
    from app.errors import ConsentError, DoNotContactError

    candidate = get_candidate(db, candidate_id)
    if candidate.do_not_contact:
        raise DoNotContactError(
            "This candidate is marked Do Not Contact. No call can be started."
        )
    if RecruitmentStatus(application.recruitment_status).blocks_calling:
        raise DoNotContactError(
            "The application status is 'Do not contact'. No call can be started."
        )

    eligibility = evaluate_call_eligibility(
        do_not_contact=candidate.do_not_contact,
        contact_permission=candidate.contact_permission,
        ai_processing_permission=candidate.ai_processing_permission,
        recording_permission=candidate.recording_permission,
        application_status=application.recruitment_status,
    )
    if not eligibility.allowed:
        raise ConsentError(
            "Consent checks failed, so the screening call was not started.",
            details={"block_reasons": eligibility.block_reasons},
        )
