"""Candidate, application and consent schemas."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.domain_enums import (
    CandidateSource,
    PermissionStatus,
    RecruitmentStatus,
)
from app.schemas.common import ORMModel
from app.utils.normalization import (
    clean_name,
    clean_text,
    normalise_email,
    normalise_phone,
    split_skills,
)


class CandidateBase(BaseModel):
    """Fields shared by create and update payloads."""

    full_name: str = Field(..., min_length=1, max_length=200)
    phone_number: str = Field(..., min_length=7, max_length=40)
    email: Optional[str] = Field(default=None, max_length=254)
    current_location: Optional[str] = Field(default=None, max_length=160)
    total_experience_years: Optional[float] = Field(default=None, ge=0, le=80)
    relevant_experience_years: Optional[float] = Field(default=None, ge=0, le=80)
    skills: List[str] = Field(default_factory=list)
    resume_file_name: Optional[str] = Field(default=None, max_length=260)
    resume_file_path: Optional[str] = Field(default=None, max_length=600)
    candidate_source: CandidateSource = CandidateSource.MANUAL

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return clean_name(value)

    @field_validator("phone_number")
    @classmethod
    def _validate_phone(cls, value: str) -> str:
        # Validates; the stored value keeps the user's formatting.
        normalise_phone(value)
        return value.strip()

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: Optional[str]) -> Optional[str]:
        normalise_email(value)
        return clean_text(value)

    @field_validator("current_location", "resume_file_name", "resume_file_path")
    @classmethod
    def _clean_optional(cls, value: Optional[str]) -> Optional[str]:
        return clean_text(value)

    @field_validator("skills")
    @classmethod
    def _validate_skills(cls, value: object) -> List[str]:
        return split_skills(value)


class CandidateCreate(CandidateBase):
    """Create a candidate.

    Permissions default to UNKNOWN — consent must be recorded explicitly and is
    never assumed on creation.
    """

    contact_permission: PermissionStatus = PermissionStatus.UNKNOWN
    ai_processing_permission: PermissionStatus = PermissionStatus.UNKNOWN
    recording_permission: PermissionStatus = PermissionStatus.UNKNOWN
    permission_notes: Optional[str] = None
    do_not_contact: bool = False
    do_not_contact_reason: Optional[str] = None


class CandidateUpdate(BaseModel):
    """Partial update. Omitted fields are left unchanged."""

    full_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    phone_number: Optional[str] = Field(default=None, min_length=7, max_length=40)
    email: Optional[str] = Field(default=None, max_length=254)
    current_location: Optional[str] = Field(default=None, max_length=160)
    total_experience_years: Optional[float] = Field(default=None, ge=0, le=80)
    relevant_experience_years: Optional[float] = Field(default=None, ge=0, le=80)
    skills: Optional[List[str]] = None
    resume_file_name: Optional[str] = Field(default=None, max_length=260)
    resume_file_path: Optional[str] = Field(default=None, max_length=600)
    candidate_source: Optional[CandidateSource] = None

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, value: Optional[str]) -> Optional[str]:
        return clean_name(value) if value is not None else None

    @field_validator("phone_number")
    @classmethod
    def _validate_phone(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalise_phone(value)
        return value.strip()

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalise_email(value)
        return clean_text(value)

    @field_validator("skills")
    @classmethod
    def _validate_skills(cls, value: Optional[object]) -> Optional[List[str]]:
        return None if value is None else split_skills(value)


class ConsentUpdate(BaseModel):
    """Update the three permission flags independently.

    Omitting a field leaves it unchanged. There is no "grant all" shortcut by
    design: contact permission is not recording permission.
    """

    contact_permission: Optional[PermissionStatus] = None
    ai_processing_permission: Optional[PermissionStatus] = None
    recording_permission: Optional[PermissionStatus] = None
    permission_notes: Optional[str] = None


class DoNotContactUpdate(BaseModel):
    do_not_contact: bool
    reason: Optional[str] = Field(default=None, max_length=1000)


class CandidateOut(ORMModel):
    id: int
    full_name: str
    phone_number: str
    email: Optional[str] = None
    current_location: Optional[str] = None
    total_experience_years: Optional[float] = None
    relevant_experience_years: Optional[float] = None
    skills: List[str] = Field(default_factory=list)
    resume_file_name: Optional[str] = None
    resume_file_path: Optional[str] = None
    candidate_source: str

    contact_permission: str
    ai_processing_permission: str
    recording_permission: str
    permission_notes: Optional[str] = None
    permission_recorded_at: Optional[datetime] = None

    do_not_contact: bool
    do_not_contact_reason: Optional[str] = None
    do_not_contact_set_at: Optional[datetime] = None

    created_at: datetime
    updated_at: datetime


class CandidateListItem(CandidateOut):
    """Candidate row for list views, with derived application counts."""

    application_count: int = 0
    active_screening_state: Optional[str] = None
    latest_call_status: Optional[str] = None


class ApplicationBase(BaseModel):
    candidate_id: int
    job_id: int
    hr_notes: Optional[str] = None


class ApplicationCreate(BaseModel):
    candidate_id: int = Field(..., gt=0)
    job_id: int = Field(..., gt=0)
    hr_notes: Optional[str] = Field(default=None, max_length=4000)


class ApplicationUpdate(BaseModel):
    hr_notes: Optional[str] = Field(default=None, max_length=4000)


class StatusChangeRequest(BaseModel):
    """Explicit status transition request."""

    status: RecruitmentStatus
    reason: Optional[str] = Field(default=None, max_length=1000)
    set_do_not_contact: bool = Field(
        default=False,
        description=(
            "Also set the candidate's do-not-contact flag. Required intent when "
            "moving to the DO_NOT_CONTACT status."
        ),
    )


class ApplicationOut(ORMModel):
    id: int
    candidate_id: int
    job_id: int
    recruitment_status: str
    hr_notes: Optional[str] = None
    screening_review_state: str
    status_changed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    # Denormalised for table rendering.
    candidate_name: Optional[str] = None
    candidate_phone: Optional[str] = None
    job_title: Optional[str] = None
    call_count: int = 0
    last_call_id: Optional[int] = None
    last_call_status: Optional[str] = None


class CandidateDetail(CandidateOut):
    """Candidate plus its applications and a consent summary."""

    applications: List[ApplicationOut] = Field(default_factory=list)
    call_count: int = 0
    can_be_called: bool = False
    call_block_reasons: List[str] = Field(default_factory=list)
