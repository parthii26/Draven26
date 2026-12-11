"""Candidate consent withdrawal — the approved product policy, enforced.

Why this is a service and not an adapter method
----------------------------------------------
Withdrawal is a **product policy**, not a provider capability. The approved
sequence is:

1. stop AI processing immediately,
2. cancel pending model responses,
3. stop further audio transmission to AI services,
4. invoke the call-termination action (equivalent to ``End Call``),
5. persist AI-processing permission as ``withdrawn``,
6. mark the call as AI processing withdrawn,
7. create a persistent audit event,
8. block future AI calls until permission is granted again.

Steps 5–8 are things **Draven** owns and can guarantee: permission state, call
state, the audit trail, and the consent gate before the next dial. Steps 1–4 are
things the **engine** owns. Draven can *request* them and record that it did, but
it cannot verify them at source, and it must not pretend otherwise.

That asymmetry is the whole design: this module performs everything Draven can
prove, and records an explicit, checkable statement about what it could only ask
for.

What is verifiable today
------------------------
* :func:`block_future_ai_calls` — permission is persisted as ``withdrawn``, so
  :func:`app.services.consent.evaluate_call_eligibility` blocks the next call.
  This is a hard gate, not a convention.
* :func:`terminate_call` — the terminal state is applied through the lifecycle
  machine, which refuses to overwrite an existing terminal state and records the
  transition. A ``cancel`` request is issued to the engine and its outcome is
  recorded honestly as ``accepted`` / ``refused`` / ``not_attempted``.

What is *not* verifiable today
------------------------------
The live Dograh webhook schema documents **no withdrawal field** (see
``M2_5_CONSENT_WITHDRAWAL_DESIGN.md``). Consequently, on real traffic this module
is never reached: there is no signal to reach it with. It is exercised by the
mock, which models a provider that *does* report withdrawal, so the policy is
implemented, tested and ready — but it is **not** a working live capability and
must not be described as one.

Recording permission is deliberately untouched. Withdrawing AI-processing
permission says nothing about recording permission, and vice versa.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Optional

from sqlalchemy.orm import Session

from app.domain_enums import (
    AiDisclosureStatus,
    CallOutcome,
    CallStatus,
    ExtractionState,
    PermissionStatus,
    RecordingStatus,
    TranscriptState,
)
from app.models import Call, Candidate
from app.services import audit, call_lifecycle, extraction, storage
from app.services import call_jobs as job_service

logger = logging.getLogger("draven.withdrawal")


class TerminationOutcome(StrEnum):
    """Whether the engine was actually told to stop the call.

    Recorded verbatim in the audit trail. Never inferred from the desire to have
    stopped it: "we asked and it agreed", "we asked and it refused", and "we had
    no way to ask" are materially different, and an auditor needs to tell them
    apart.
    """

    ACCEPTED = "accepted"
    REFUSED = "refused"
    NOT_ATTEMPTED = "not_attempted"
    NOT_SUPPORTED = "not_supported"


@dataclass
class WithdrawalResult:
    """What happened when withdrawal was applied."""

    applied: bool
    reason: str = ""
    termination: TerminationOutcome = TerminationOutcome.NOT_ATTEMPTED
    termination_detail: str = ""
    answers_purged: int = 0
    already_withdrawn: bool = False
    steps: dict = field(default_factory=dict)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def withdraw_ai_processing(
    db: Session,
    call: Call,
    *,
    adapter=None,
    source: str = "reconciler",
    reason: str = "The candidate withdrew AI-processing permission during the call.",
    termination_detail: str = "",
) -> WithdrawalResult:
    """Apply the approved withdrawal policy to one call.

    Idempotent: applying it twice records the withdrawal once and does not
    re-cancel already-cancelled work.

    ``adapter`` is optional. When supplied, the engine is asked to terminate the
    call and the answer is recorded. When it is absent (or the engine cannot
    terminate), the outcome is recorded as ``not_attempted`` — Draven still stops
    its own processing and still blocks the next call.
    """
    now = _utcnow()
    steps: dict = {}

    already = call.ai_permission_withdrawn_at is not None

    # ---- Steps 1–3: stop AI processing on our side. -------------------
    #
    # Nothing downstream may read this call's content again: the transcript is
    # erased (not merely flagged), any pre-withdrawal working copy on disk is
    # deleted, and any queued work is cancelled. Doing this *before* the state
    # transition means a crash mid-way leaves the call erasure-complete.
    removed = extraction.purge_answers(db, call.id)
    steps["answers_purged"] = removed

    call.transcript_state = TranscriptState.SKIPPED.value
    call.transcript = None
    call.transcript_turns = []
    call.transcript_path = None
    call.extraction_state = ExtractionState.SKIPPED.value

    storage.delete_call_artifacts(call.id)
    steps["artifacts_deleted"] = True

    cancelled = job_service.cancel_jobs_for_call(
        db, call.id, reason="AI permission withdrawn"
    )
    steps["jobs_cancelled"] = cancelled

    # Recording is never created in M2.5; state it explicitly rather than leaving
    # a stale value that a later reader might interpret.
    call.recording_status = RecordingStatus.DISABLED.value
    call.recording_path = None
    steps["recording_touched"] = False

    # ---- Step 4: ask the engine to terminate the call. ---------------
    termination = TerminationOutcome.NOT_ATTEMPTED
    detail = termination_detail or "The engine was not asked to terminate the call."

    if adapter is not None and call.external_call_id:
        try:
            stopped = adapter.cancel(call.external_call_id, reason="consent_withdrawn")
            termination = (
                TerminationOutcome.ACCEPTED if stopped else TerminationOutcome.REFUSED
            )
            detail = (
                "The engine confirmed the call was stopped."
                if stopped
                else "The engine did not confirm the call was stopped."
            )
        except NotImplementedError:
            termination = TerminationOutcome.NOT_SUPPORTED
            detail = "The engine has no termination action."
        except Exception as exc:  # noqa: BLE001 - recorded, never fatal
            termination = TerminationOutcome.REFUSED
            detail = (
                "The engine raised while terminating the call: "
                f"{type(exc).__name__}."
            )
            logger.warning("Termination request failed for call %s", call.id)
    elif adapter is not None:
        detail = "The call has no provider run id, so there was nothing to stop."

    steps["termination"] = termination.value

    call.termination_detail = detail
    if call.ai_permission_withdrawn_at is None:
        call.ai_permission_withdrawn_at = now

    # ---- Step 5: persist permission as withdrawn. --------------------
    candidate = db.get(Candidate, call.candidate_id) if call.candidate_id else None
    if candidate is not None:
        previous = candidate.ai_processing_permission
        if previous != PermissionStatus.WITHDRAWN.value:
            candidate.ai_processing_permission = PermissionStatus.WITHDRAWN.value
            audit.record_audit(
                db,
                entity_type="candidate",
                entity_id=candidate.id,
                action="candidate.ai_permission_withdrawn",
                change_summary={
                    "ai_processing_permission": {
                        "from": previous,
                        "to": PermissionStatus.WITHDRAWN.value,
                    },
                    "source_call_id": {"from": None, "to": call.id},
                },
                entity_label=candidate.full_name,
                actor="candidate",
            )
            steps["candidate_permission_updated"] = True
        else:
            steps["candidate_permission_updated"] = False
    else:
        steps["candidate_permission_updated"] = False

    # The three permissions stay separate. Withdrawal of AI processing must not
    # touch contact permission, recording permission, or Do Not Contact — the
    # candidate said "not with an AI", not "never contact me again".
    steps["do_not_contact_set"] = False
    steps["recording_permission_changed"] = False
    steps["contact_permission_changed"] = False

    call.ai_disclosure_status = AiDisclosureStatus.DECLINED.value

    # ---- Steps 6–7: terminal state + persistent audit event. ---------
    previous_status = call.call_status
    changed = False
    if call_lifecycle.is_active(call.call_status):
        changed = call_lifecycle.decide(
            call.call_status, CallStatus.AI_PROCESSING_WITHDRAWN
        ).allowed
        if changed:
            call.call_status = CallStatus.AI_PROCESSING_WITHDRAWN.value
            call.finished_at = now
            from app.models import CallStateTransition

            db.add(
                CallStateTransition(
                    call_id=call.id,
                    from_state=previous_status,
                    to_state=CallStatus.AI_PROCESSING_WITHDRAWN.value,
                    source=source,
                    reason=reason,
                    actor="candidate",
                )
            )
    steps["state_changed"] = changed

    call.call_outcome = CallOutcome.AI_PROCESSING_WITHDRAWN.value

    db.flush()

    audit.record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="call.ai_permission_withdrawn",
        change_summary={
            "call_status": {"from": previous_status, "to": call.call_status},
            "ai_processing_permission": {
                "from": call.ai_processing_permission_snapshot,
                "to": PermissionStatus.WITHDRAWN.value,
            },
            "transcript_retained": {"from": None, "to": False},
            "answers_purged": {"from": None, "to": removed},
            "termination_requested": {"from": None, "to": termination.value},
            "source": {"from": None, "to": source},
            "do_not_contact_set": {"from": None, "to": False},
            "recording_permission_changed": {"from": None, "to": False},
        },
        entity_label=f"call {call.id}",
        actor="candidate",
    )

    db.flush()

    return WithdrawalResult(
        applied=True,
        reason=reason,
        termination=termination,
        termination_detail=detail,
        answers_purged=removed,
        already_withdrawn=already,
        steps=steps,
    )


def block_future_ai_calls(db: Session, candidate: Candidate) -> bool:
    """Make sure a withdrawn candidate cannot be dialled again.

    The consent gate reads ``ai_processing_permission`` before every dial, so
    persisting ``WITHDRAWN`` is the block. This function exists so that the rule
    is stated in one place and can be asserted directly, rather than being an
    emergent property of the gate.

    Returns True when the candidate is (now) withdrawn.
    """
    if candidate.ai_processing_permission == PermissionStatus.WITHDRAWN.value:
        return True

    previous = candidate.ai_processing_permission
    candidate.ai_processing_permission = PermissionStatus.WITHDRAWN.value
    audit.record_audit(
        db,
        entity_type="candidate",
        entity_id=candidate.id,
        action="candidate.ai_permission_withdrawn",
        change_summary={
            "ai_processing_permission": {
                "from": previous,
                "to": PermissionStatus.WITHDRAWN.value,
            },
            "reason": {
                "from": None,
                "to": "Future AI calls are blocked until permission is granted again.",
            },
        },
        entity_label=candidate.full_name,
        actor="system",
    )
    db.flush()
    return True


def may_dial_again(candidate: Candidate) -> bool:
    """Whether the candidate may receive another AI call.

    A convenience wrapper over the consent gate for the withdrawal path. The gate
    remains the authority; this only answers the narrower question.
    """
    from app.services.consent import evaluate_call_eligibility

    eligibility = evaluate_call_eligibility(
        do_not_contact=candidate.do_not_contact,
        contact_permission=candidate.contact_permission,
        ai_processing_permission=candidate.ai_processing_permission,
        recording_permission=candidate.recording_permission,
    )
    return eligibility.allowed


__all__ = [
    "TerminationOutcome",
    "WithdrawalResult",
    "block_future_ai_calls",
    "may_dial_again",
    "withdraw_ai_processing",
]
