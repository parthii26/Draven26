"""Structured screening extraction.

Converts canonical engine output into :class:`ScreeningAnswer` rows.

The rules here are the ones that make the output trustworthy
------------------------------------------------------------
* **One row per question, always.** A question the conversation never reached
  produces a row with ``original_answer = None``. A missing answer is
  information HR needs; dropping the row would make an incomplete screening look
  complete.
* **Never invent an answer.** No defaults, no "likely", no inference from a
  different field. In particular relocation willingness is never inferred from
  the candidate's current location.
* **``original_answer`` is write-once.** Only this module writes it, only on
  insert, and nothing in the codebase ever updates it.
* **No hiring decision.** Extraction never sets a shortlist or rejection, never
  scores, and never ranks. It fills fields. HR decides.
* **Withdrawal produces nothing.** A call terminated by consent withdrawal gets
  no extraction at all, and any pre-existing rows are removed — a partial
  conversation about a candidate who asked to stop must not be presented as
  screening results.
"""

from __future__ import annotations

import logging
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import ExtractedAnswer
from app.domain_enums import ExtractionState, ReviewStatus
from app.models import Call, ScreeningAnswer, ScreeningQuestion
from app.services import transcripts

logger = logging.getLogger("draven.extraction")


def _existing_answers(db: Session, call_id: int) -> list[ScreeningAnswer]:
    return list(
        db.scalars(
            select(ScreeningAnswer).where(ScreeningAnswer.call_id == call_id)
        ).all()
    )


def purge_answers(db: Session, call_id: int) -> int:
    """Delete every extracted answer for a call. Returns how many were removed.

    Used when a call ends in consent withdrawal, so a partial screening cannot
    be mistaken for a completed one.
    """
    rows = _existing_answers(db, call_id)
    for row in rows:
        db.delete(row)
    if rows:
        db.flush()
        logger.info("Call %s: purged %s answer row(s)", call_id, len(rows))
    return len(rows)


def current_questions(db: Session, job_id: int) -> list[ScreeningQuestion]:
    """The job's active questions, in display order."""
    return list(
        db.scalars(
            select(ScreeningQuestion)
            .where(
                ScreeningQuestion.job_id == job_id,
                ScreeningQuestion.is_active.is_(True),
            )
            .order_by(ScreeningQuestion.display_order, ScreeningQuestion.id)
        ).all()
    )


def question_payloads(db: Session, job_id: int) -> list[dict]:
    """Questions in the shape the adapter and the worker expect."""
    return [
        {
            "field_key": question.field_key,
            "question_text": question.question_text,
            "display_order": question.display_order,
        }
        for question in current_questions(db, job_id)
    ]


def store_answers(
    db: Session,
    call: Call,
    answers: Sequence[ExtractedAnswer],
    *,
    questions: Optional[Sequence[ScreeningQuestion]] = None,
) -> dict:
    """Persist extracted answers for a call.

    Existing rows are replaced, so re-running extraction after a reconciliation
    retry is idempotent. ``review_status`` starts at ``PENDING``: nothing is
    auto-accepted.
    """
    if call.ai_permission_withdrawn_at is not None:
        # Defence in depth: an answer must never be stored for a withdrawn call.
        removed = purge_answers(db, call.id)
        call.extraction_state = ExtractionState.SKIPPED.value
        db.flush()
        return {"state": ExtractionState.SKIPPED.value, "stored": 0, "removed": removed}

    # Callers pass the job's questions explicitly. ``store_answers`` deliberately
    # does not look them up itself: the call knows its application, not its job,
    # and guessing here would risk attaching answers to the wrong vacancy.
    question_rows = list(questions) if questions is not None else []
    by_field = {question.field_key: question for question in question_rows}

    removed = purge_answers(db, call.id)

    stored = 0
    for extracted in answers:
        question = by_field.get(extracted.field_key)

        evidence_index = extracted.evidence_turn_index
        reference = transcripts.evidence_reference(db, call.id, evidence_index)

        answer_text = extracted.answer
        if isinstance(answer_text, str):
            answer_text = answer_text.strip() or None

        db.add(
            ScreeningAnswer(
                call_id=call.id,
                question_id=question.id if question is not None else None,
                field_key=extracted.field_key,
                question_text=extracted.question_text
                or (question.question_text if question is not None else ""),
                display_order=extracted.display_order,
                # Write-once. Never updated anywhere else.
                original_answer=answer_text,
                hr_answer=None,
                confidence=extracted.confidence,
                evidence_reference=reference,
                evidence_turn_index=evidence_index if reference else None,
                review_status=ReviewStatus.PENDING.value,
            )
        )
        stored += 1

    call.extraction_state = ExtractionState.EXTRACTED.value
    db.flush()
    logger.info("Call %s: stored %s answer(s) (replaced %s)", call.id, stored, removed)
    return {
        "state": ExtractionState.EXTRACTED.value,
        "stored": stored,
        "replaced": removed,
    }


def apply_extraction_for_call(
    db: Session,
    call: Call,
    adapter,
    snapshot,
    *,
    questions: Optional[Sequence[ScreeningQuestion]] = None,
) -> dict:
    """Extract and store answers from a canonical snapshot in one step.

    ``adapter`` supplies the engine-specific mapping; ``snapshot`` is the
    canonical result. Neither can be a webhook body.
    """
    question_rows = list(questions) if questions is not None else []
    payloads = [
        {
            "field_key": question.field_key,
            "question_text": question.question_text,
            "display_order": question.display_order,
        }
        for question in question_rows
    ]

    if snapshot.ai_permission_withdrawn:
        removed = purge_answers(db, call.id)
        call.extraction_state = ExtractionState.SKIPPED.value
        db.flush()
        return {"state": ExtractionState.SKIPPED.value, "stored": 0, "removed": removed}

    extracted = adapter.extract_answers(snapshot, payloads)
    return store_answers(db, call, extracted, questions=question_rows)


__all__ = [
    "apply_extraction_for_call",
    "current_questions",
    "purge_answers",
    "question_payloads",
    "store_answers",
]
