"""Job and screening-question schemas."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.domain_enums import EmploymentType, JobStatus
from app.schemas.common import ORMModel
from app.utils.normalization import clean_text, slugify_field_key, split_skills


class JobBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    department: Optional[str] = Field(default=None, max_length=120)
    description: Optional[str] = None
    required_skills: List[str] = Field(default_factory=list)
    required_experience_years: Optional[float] = Field(default=None, ge=0, le=80)
    location: Optional[str] = Field(default=None, max_length=160)
    employment_type: EmploymentType = EmploymentType.FULL_TIME
    status: JobStatus = JobStatus.OPEN

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = clean_text(value)
        if not cleaned:
            raise ValueError("Job title is required.")
        return cleaned

    @field_validator("department", "location")
    @classmethod
    def _clean_optional(cls, value: Optional[str]) -> Optional[str]:
        return clean_text(value)

    @field_validator("required_skills")
    @classmethod
    def _validate_skills(cls, value: object) -> List[str]:
        return split_skills(value)


class JobCreate(JobBase):
    """Create a job.

    ``seed_default_questions`` copies the twelve standard screening fields into
    this job as its own editable rows.
    """

    seed_default_questions: bool = Field(
        default=True,
        description="Create this job's screening questions from the standard template.",
    )


class JobUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    department: Optional[str] = Field(default=None, max_length=120)
    description: Optional[str] = None
    required_skills: Optional[List[str]] = None
    required_experience_years: Optional[float] = Field(default=None, ge=0, le=80)
    location: Optional[str] = Field(default=None, max_length=160)
    employment_type: Optional[EmploymentType] = None
    status: Optional[JobStatus] = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = clean_text(value)
        if not cleaned:
            raise ValueError("Job title cannot be blank.")
        return cleaned

    @field_validator("required_skills")
    @classmethod
    def _validate_skills(cls, value: Optional[object]) -> Optional[List[str]]:
        return None if value is None else split_skills(value)


class JobOut(ORMModel):
    id: int
    title: str
    department: Optional[str] = None
    description: Optional[str] = None
    required_skills: List[str] = Field(default_factory=list)
    required_experience_years: Optional[float] = None
    location: Optional[str] = None
    employment_type: str
    status: str
    created_at: datetime
    updated_at: datetime

    question_count: int = 0
    active_question_count: int = 0
    application_count: int = 0


class JobDetail(JobOut):
    screening_questions: List["ScreeningQuestionOut"] = Field(default_factory=list)


# --------------------------------------------------------------------- #
# Screening questions
# --------------------------------------------------------------------- #
class ScreeningQuestionBase(BaseModel):
    question_text: str = Field(..., min_length=3)
    field_key: Optional[str] = Field(
        default=None,
        max_length=80,
        description="Stable identifier. Derived from the question text when omitted.",
    )
    display_order: int = Field(default=0, ge=0)
    is_required: bool = True
    is_active: bool = True
    help_text: Optional[str] = None

    @field_validator("question_text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        cleaned = clean_text(value)
        if not cleaned:
            raise ValueError("Question text is required.")
        return cleaned

    @field_validator("field_key")
    @classmethod
    def _validate_key(cls, value: Optional[str]) -> Optional[str]:
        return slugify_field_key(value) if value else None


class ScreeningQuestionCreate(ScreeningQuestionBase):
    pass


class ScreeningQuestionUpdate(BaseModel):
    question_text: Optional[str] = Field(default=None, min_length=3)
    field_key: Optional[str] = Field(default=None, max_length=80)
    display_order: Optional[int] = Field(default=None, ge=0)
    is_required: Optional[bool] = None
    is_active: Optional[bool] = None
    help_text: Optional[str] = None

    @field_validator("question_text")
    @classmethod
    def _validate_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = clean_text(value)
        if not cleaned:
            raise ValueError("Question text cannot be blank.")
        return cleaned


class ReorderRequest(BaseModel):
    """Reorder a job's questions by supplying their ids in the desired order."""

    question_ids: List[int] = Field(..., min_length=1)


class ScreeningQuestionOut(ORMModel):
    id: int
    job_id: int
    question_text: str
    field_key: str
    display_order: int
    is_required: bool
    is_active: bool
    help_text: Optional[str] = None
    created_at: datetime
    updated_at: datetime


JobDetail.model_rebuild()
