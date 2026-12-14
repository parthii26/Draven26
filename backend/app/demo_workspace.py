"""Isolated demonstration dataset: one fictional vacancy, one fictional candidate.

Design rules this file obeys, and why
-------------------------------------
**Fictional only.** The organisation ("Demo Manufacturing Ltd."), the vacancy and the
candidate are invented. No company document, candidate record, employee detail or
telephone number from any real organisation appears here, and none was consulted while
writing it.

**Isolated.** ``cli.py demo-seed`` writes to a *separate* database file
(``data/draven-demo.db``) selected by ``DATABASE_URL``. It refuses to run against the
default application database, because "sample records mixed into production" is the
failure this milestone explicitly forbids. Isolation is a separate file, not a column
that every future query has to remember to filter on.

**No telephone number.** The candidate is seeded with no phone number at all. A demo
number in a fixture is a number that eventually gets dialled by mistake. The
demonstrator enters their own authorised number through the candidate screen when they
are ready, and that value lives only in the demo database.

**Screening questions are vacancy-specific.** The twelve generic defaults do not ask
what a Quality Inspector needs to be asked (measuring instruments, engineering
drawings, non-conformance reports). The set below is written for this vacancy and is
carried into the conversation because the call engine reads the job's questions.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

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
from app.utils.normalization import normalise_email

logger = logging.getLogger("draven.demo_seed")

#: Marker carried on every seeded record. Used to keep demo data identifiable in the
#: demo database and to make the seed idempotent.
DEMO_TAG = "DEMO"

DEMO_ORGANISATION = "Demo Manufacturing Ltd."
DEMO_JOB_TITLE = "Quality Inspector (DEMO)"
DEMO_CANDIDATE_NAME = "Demo Candidate 001"

#: A clearly fake mailbox. ``.invalid`` is reserved by RFC 2606 and can never resolve.
DEMO_CANDIDATE_EMAIL = "demo.candidate.001@example.invalid"

#: Stands in for "this candidate has no number yet". Not a telephone number: it holds
#: 4 digits, below the 7-digit minimum ``normalise_phone`` treats as dialable, so it
#: fails validation rather than reaching a carrier. See ``_upsert_candidate``.
NO_PHONE_NUMBER_PLACEHOLDER = "NO-NUMBER-ENTER-YOUR-OWN"


@dataclass(frozen=True)
class DemoQuestion:
    field_key: str
    question_text: str
    help_text: str
    is_required: bool = True


#: The ten questions the demonstration asks, in order. These are written for a
#: Quality Inspector vacancy, so the answers are comparable across candidates in a way
#: the generic defaults are not.
DEMO_QUESTIONS: list[DemoQuestion] = [
    DemoQuestion(
        "employment_status",
        "Are you currently working?",
        "Whether the candidate is employed right now.",
    ),
    DemoQuestion(
        "total_experience",
        "How many years of total experience do you have?",
        "Total professional experience in years.",
    ),
    DemoQuestion(
        "inspection_experience",
        "How much experience do you have in quality inspection?",
        "Years or extent of inspection experience.",
    ),
    DemoQuestion(
        "engineering_drawings",
        "Have you worked with engineering drawings?",
        "Familiarity with reading engineering drawings.",
    ),
    DemoQuestion(
        "measuring_instruments",
        "Which measuring instruments have you used?",
        "Named instruments, for example vernier, micrometer, CMM.",
    ),
    DemoQuestion(
        "non_conformance",
        "Have you handled non-conformance reports?",
        "Experience raising or handling NCRs.",
    ),
    DemoQuestion(
        "current_ctc",
        "What is your current CTC?",
        "Current annual compensation, with currency.",
    ),
    DemoQuestion(
        "expected_ctc",
        "What is your expected CTC?",
        "Expected annual compensation, with currency.",
    ),
    DemoQuestion(
        "notice_period",
        "What is your notice period?",
        "Notice period in days or weeks.",
    ),
    DemoQuestion(
        "current_location",
        "Where are you currently located?",
        "City and region.",
    ),
]


def _is_usable_number(value: Optional[str]) -> bool:
    """Whether ``value`` is an entered telephone number rather than the placeholder."""
    if not value or value == NO_PHONE_NUMBER_PLACEHOLDER:
        return False
    return sum(ch.isdigit() for ch in value) >= 7


def _upsert_job(db: Session) -> Job:
    job = db.scalar(select(Job).where(Job.title == DEMO_JOB_TITLE))
    if job is not None:
        return job
    job = Job(
        title=DEMO_JOB_TITLE,
        department="Quality Assurance (DEMO)",
        description=(
            f"{DEMO_TAG} RECORD — synthetic vacancy used for demonstration only. "
            f"Fictional employer: {DEMO_ORGANISATION}. This is not a real job "
            "opening and describes no real organisation."
        ),
        required_skills=[
            "Quality inspection experience",
            "Familiarity with engineering drawings",
            "Knowledge of measuring instruments",
            "Understanding of inspection documentation",
            "Familiarity with non-conformance reporting",
        ],
        required_experience_years=3.0,  # midpoint of the 2-4 year band
        location="Pune, Maharashtra (DEMO)",
        employment_type=EmploymentType.FULL_TIME.value,
        status=JobStatus.OPEN.value,
    )
    db.add(job)
    db.flush()
    logger.info("Demo vacancy created: %s", job.title)
    return job


def _upsert_questions(db: Session, job: Job) -> int:
    created = 0
    existing = {
        q.field_key
        for q in db.scalars(select(ScreeningQuestion).where(ScreeningQuestion.job_id == job.id))
    }
    for order, item in enumerate(DEMO_QUESTIONS, start=1):
        if item.field_key in existing:
            continue
        db.add(
            ScreeningQuestion(
                job_id=job.id,
                field_key=item.field_key,
                question_text=item.question_text,
                display_order=order,
                is_required=item.is_required,
                is_active=True,
                help_text=item.help_text,
            )
        )
        created += 1
    db.flush()
    return created


def _upsert_candidate(db: Session) -> Candidate:
    candidate = db.scalar(select(Candidate).where(Candidate.full_name == DEMO_CANDIDATE_NAME))
    if candidate is not None:
        return candidate
    candidate = Candidate(
        full_name=DEMO_CANDIDATE_NAME,
        # The column is NOT NULL, so a value has to exist — which makes *what* value
        # matters. It is a placeholder that is structurally impossible to dial:
        # "NO-NUMBER-ENTER-YOUR-OWN". It has 4 digits, well under the 7-digit floor
        # ``normalise_phone`` accepts as a real number, so any code path that would
        # try to dial it fails loudly at validation instead of reaching a carrier.
        # Never a plausible-looking number: those are the ones that get dialled by
        # accident and belong to someone real.
        phone_number=NO_PHONE_NUMBER_PLACEHOLDER,
        normalized_phone="0000",
        email=DEMO_CANDIDATE_EMAIL,
        normalized_email=normalise_email(DEMO_CANDIDATE_EMAIL),
        current_location="Pune, Maharashtra (DEMO)",
        total_experience_years=3.0,
        relevant_experience_years=2.5,
        skills=["Quality inspection", "Engineering drawings", "Vernier", "Micrometer"],
        candidate_source=CandidateSource.MANUAL.value,
        # Contact permission is *unknown*, not granted. The demonstrator is the
        # person who will answer; they have not consented in this database yet, and
        # the call gate must have something real to record.
        contact_permission=PermissionStatus.UNKNOWN.value,
        ai_processing_permission=PermissionStatus.UNKNOWN.value,
        recording_permission=PermissionStatus.UNKNOWN.value,
    )
    db.add(candidate)
    db.flush()
    logger.info("Demo candidate created: %s", candidate.full_name)
    return candidate


def _upsert_application(db: Session, candidate: Candidate, job: Job) -> Application:
    application = db.scalar(
        select(Application).where(
            Application.candidate_id == candidate.id, Application.job_id == job.id
        )
    )
    if application is not None:
        return application
    application = Application(
        candidate_id=candidate.id,
        job_id=job.id,
        recruitment_status=RecruitmentStatus.NEW.value,
    )
    db.add(application)
    db.flush()
    return application


def seed_demo_workspace(db: Session) -> dict[str, object]:
    """Create the demonstration dataset. Idempotent, so a re-run changes nothing."""
    job = _upsert_job(db)
    questions_created = _upsert_questions(db, job)
    candidate = _upsert_candidate(db)
    application = _upsert_application(db, candidate, job)
    db.commit()
    return {
        "job_id": job.id,
        "job_title": job.title,
        "application_id": application.id,
        "candidate_id": candidate.id,
        "candidate_name": candidate.full_name,
        "questions_created": questions_created,
        "questions_total": len(DEMO_QUESTIONS),
        # Deliberately not ``bool(phone_number)``: the placeholder is "truthy" and
        # would report a dialable number where none exists. A demonstration that
        # claims a number is on file, and then cannot dial, is worse than one that
        # says plainly that none has been entered yet.
        "candidate_has_usable_phone": _is_usable_number(candidate.phone_number),
    }


def describe_missing_prerequisites() -> list[str]:
    """What still has to be true before a real call may be placed.

    Returned rather than raised, so the demonstration report can state the blockers
    without pretending any of them is met.
    """
    from app.config import settings

    outstanding: list[str] = []
    problems = settings.vobiz_configuration_problems()
    if problems:
        outstanding.append("Vobiz/telephony configuration incomplete: " + "; ".join(problems))
    dograh = settings.dograh_configuration_problems()
    if dograh:
        outstanding.append("Dograh orchestration not configured: " + "; ".join(dograh))
    outstanding.append(
        "A public HTTPS callback endpoint must be reachable by Vobiz for the "
        "consent webhooks (PUBLIC_BASE_URL)."
    )
    outstanding.append(
        "Vobiz must confirm in writing that the account may place outbound "
        "recruitment calls in India and that DTMF + transfer is enabled."
    )
    outstanding.append(
        "The test participant must agree to take part and give an authorised number."
    )
    outstanding.append("Explicit human authorisation must be given for that specific call.")
    return outstanding


def demo_phone_number(entry: Optional[str]) -> str:
    """Validate a number entered by the demonstrator for their own phone.

    Kept deliberately small. The point is to reject an empty or obviously unusable
    value with a clear message, not to reimplement E.164.
    """
    raw = (entry or "").strip()
    if not raw:
        raise ValueError(
            "No telephone number supplied. Enter the number you are authorised to "
            "receive a call on; it is stored only in the demo database."
        )
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) < 10:
        raise ValueError(
            f"That does not look like a usable number ({len(digits)} digits). "
            "Enter the full number including country code."
        )
    if digits.startswith("91") and len(digits) == 12:
        return "+" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return "+91" + digits[1:]
    if digits.startswith("+"):
        return digits
    return "+" + digits if raw.strip().startswith("+") else "+" + digits


__all__ = [
    "DEMO_CANDIDATE_NAME",
    "DEMO_JOB_TITLE",
    "DEMO_ORGANISATION",
    "DEMO_QUESTIONS",
    "NO_PHONE_NUMBER_PLACEHOLDER",
    "DEMO_TAG",
    "demo_phone_number",
    "describe_missing_prerequisites",
    "seed_demo_workspace",
]
