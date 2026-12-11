"""Default screening question templates and demo data.

Two separate concerns, deliberately kept apart:

* ``DEFAULT_SCREENING_QUESTIONS`` — the twelve standard HR screening fields.
  Applied **per job** when a job is created with ``seed_default_questions=true``,
  or on demand. Questions are copied into the job's own rows; they are never
  shared, so each vacancy stays independently configurable.
* ``seed_demo_data()`` — optional, clearly-labelled synthetic demo records for
  trying the UI. Every phone number uses an unmistakably fake range and every
  name is obviously a placeholder.

No real candidate information is present anywhere in this file.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain_enums import (
    CandidateSource,
    EmploymentType,
    JobStatus,
    PermissionStatus,
    RecruitmentStatus,
)
from app.models import Application, Candidate, Job, ScreeningQuestion

logger = logging.getLogger("draven.seed")


@dataclass(frozen=True)
class QuestionTemplate:
    """One standard screening field."""

    field_key: str
    question_text: str
    is_required: bool = True
    help_text: Optional[str] = None


#: The twelve requested screening fields, in conversational order.
DEFAULT_SCREENING_QUESTIONS: List[QuestionTemplate] = [
    QuestionTemplate(
        "current_employment_status",
        "Are you currently employed, and if so, what is your current role?",
        help_text="Current employment status and present role.",
    ),
    QuestionTemplate(
        "total_experience",
        "How many years of total professional experience do you have?",
        help_text="Total experience in years.",
    ),
    QuestionTemplate(
        "relevant_experience",
        "How many years of experience do you have that is directly relevant to this role?",
        help_text="Relevant experience in years.",
    ),
    QuestionTemplate(
        "current_ctc",
        "What is your current annual compensation?",
        help_text="Current CTC, with currency and fixed/variable split if known.",
    ),
    QuestionTemplate(
        "expected_ctc",
        "What annual compensation are you expecting in your next role?",
        help_text="Expected CTC, with currency.",
    ),
    QuestionTemplate(
        "notice_period",
        "What is your notice period with your current employer?",
        help_text="Notice period in days or weeks.",
    ),
    QuestionTemplate(
        "last_working_day",
        "If you are currently serving notice, what is your last working day?",
        is_required=False,
        help_text="Only applicable when serving notice.",
    ),
    QuestionTemplate(
        "current_location",
        "Where are you currently based?",
        help_text="City and region.",
    ),
    QuestionTemplate(
        "relocation_willingness",
        "Would you be willing to relocate for this role if required?",
        help_text="Yes / No / Conditional, plus conditions.",
    ),
    QuestionTemplate(
        "relevant_skills",
        "Which of your skills and qualifications are most relevant to this role?",
        help_text="Relevant skills and qualifications.",
    ),
    QuestionTemplate(
        "job_interest",
        "What interests you about this role and our organisation?",
        help_text="Motivation and interest level.",
    ),
    QuestionTemplate(
        "interview_availability",
        "When would you be available for an interview over the next two weeks?",
        help_text="Interview availability windows.",
    ),
]

DEFAULT_QUESTION_KEYS: frozenset[str] = frozenset(
    t.field_key for t in DEFAULT_SCREENING_QUESTIONS
)


def add_default_questions(db: Session, job: Job, *, replace_existing: bool = False) -> int:
    """Attach the standard screening questions to a job.

    Existing questions with the same ``field_key`` are left untouched unless
    ``replace_existing`` is set. Returns the number of questions created.
    """
    existing_keys = {q.field_key for q in db.scalars(
        select(ScreeningQuestion).where(ScreeningQuestion.job_id == job.id)
    ).all()}

    if replace_existing:
        db.query(ScreeningQuestion).filter(
            ScreeningQuestion.job_id == job.id,
            ScreeningQuestion.field_key.in_(DEFAULT_QUESTION_KEYS),
        ).delete(synchronize_session=False)
        existing_keys -= DEFAULT_QUESTION_KEYS

    created = 0
    for order, template in enumerate(DEFAULT_SCREENING_QUESTIONS, start=1):
        if template.field_key in existing_keys:
            continue
        db.add(
            ScreeningQuestion(
                job_id=job.id,
                question_text=template.question_text,
                field_key=template.field_key,
                display_order=order,
                is_required=template.is_required,
                is_active=True,
                help_text=template.help_text,
            )
        )
        created += 1

    db.flush()
    return created


# --------------------------------------------------------------------- #
# Optional demo data
# --------------------------------------------------------------------- #
# (full_name, phone, email, location, total_exp, relevant_exp, skills,
#  contact_perm, ai_perm, record_perm)
_DEMO_CANDIDATES = [
    ("Demo Candidate One", "+919000000001", "demo.one@example.invalid", "Bengaluru, Karnataka", 6.0, 4.0, ["Python", "FastAPI", "PostgreSQL"], PermissionStatus.GRANTED, PermissionStatus.GRANTED, PermissionStatus.GRANTED),
    ("Demo Candidate Two", "+919000000002", "demo.two@example.invalid", "Pune, Maharashtra", 3.5, 2.5, ["React", "TypeScript", "Next.js"], PermissionStatus.GRANTED, PermissionStatus.GRANTED, PermissionStatus.DENIED),
    ("Demo Candidate Three", "+919000000003", None, "Hyderabad, Telangana", 8.0, 6.0, ["Java", "Spring Boot", "AWS"], PermissionStatus.UNKNOWN, PermissionStatus.UNKNOWN, PermissionStatus.UNKNOWN),
    ("Demo Candidate Four", "+919000000004", "demo.four@example.invalid", "Chennai, Tamil Nadu", 1.5, 1.0, ["SQL", "Excel", "Power BI"], PermissionStatus.GRANTED, PermissionStatus.GRANTED, PermissionStatus.UNKNOWN),
    ("Demo Candidate Five", "+919000000005", "demo.five@example.invalid", "Remote, India", 11.0, 9.0, ["System Design", "Go", "Kubernetes"], PermissionStatus.DENIED, PermissionStatus.DENIED, PermissionStatus.DENIED),
    ("Demo Candidate Six", "+919000000006", None, "Mumbai, Maharashtra", 4.0, 3.0, ["Node.js", "GraphQL", "MongoDB"], PermissionStatus.GRANTED, PermissionStatus.GRANTED, PermissionStatus.GRANTED),
]

_DEMO_JOBS = [
    ("Senior Backend Engineer (Demo)", "Engineering", "Full time", "Bengaluru, Karnataka", 5.0, ["Python", "FastAPI", "PostgreSQL", "AWS"]),
    ("Frontend Engineer (Demo)", "Engineering", "Full time", "Remote, India", 3.0, ["React", "TypeScript", "Next.js"]),
]


def seed_demo_data(db: Session) -> dict[str, int]:
    """Create synthetic demo jobs and candidates. Idempotent by phone/title.

    Every record is clearly marked demo data: placeholder names, the
    ``+9190000000xx`` reserved-style range, and ``.invalid`` email domains.
    """
    from app.utils.normalization import normalise_email, normalise_phone

    created = {"jobs": 0, "candidates": 0, "applications": 0}

    jobs: list[Job] = []
    for title, department, _emp_type, location, exp, skills in _DEMO_JOBS:
        job = db.scalar(select(Job).where(Job.title == title))
        if job is None:
            job = Job(
                title=title,
                department=department,
                description=f"Synthetic demo vacancy: {title}.",
                required_skills=skills,
                required_experience_years=exp,
                location=location,
                employment_type=EmploymentType.FULL_TIME.value,
                status=JobStatus.OPEN.value,
            )
            db.add(job)
            db.flush()
            add_default_questions(db, job)
            created["jobs"] += 1
        jobs.append(job)

    candidates: list[Candidate] = []
    for (
        name, phone, email, location, total_exp, relevant_exp, skills,
        contact_perm, ai_perm, record_perm,
    ) in _DEMO_CANDIDATES:
        norm_phone = normalise_phone(phone)
        existing = db.scalar(
            select(Candidate).where(Candidate.normalized_phone == norm_phone)
        )
        if existing is None:
            existing = Candidate(
                full_name=name,
                phone_number=phone,
                normalized_phone=norm_phone,
                email=email,
                normalized_email=normalise_email(email),
                current_location=location,
                total_experience_years=total_exp,
                relevant_experience_years=relevant_exp,
                skills=list(skills),
                candidate_source=CandidateSource.MANUAL.value,
                contact_permission=contact_perm.value,
                ai_processing_permission=ai_perm.value,
                recording_permission=record_perm.value,
            )
            db.add(existing)
            db.flush()
            created["candidates"] += 1
        candidates.append(existing)

    # A few linked applications so the dashboard is not empty.
    for index, candidate in enumerate(candidates[:4]):
        job = jobs[index % len(jobs)]
        existing_app = db.scalar(
            select(Application).where(
                Application.candidate_id == candidate.id,
                Application.job_id == job.id,
            )
        )
        if existing_app is None:
            db.add(
                Application(
                    candidate_id=candidate.id,
                    job_id=job.id,
                    recruitment_status=RecruitmentStatus.NEW.value,
                )
            )
            created["applications"] += 1

    db.flush()
    logger.info("Demo data seeded: %s", created)
    return created
