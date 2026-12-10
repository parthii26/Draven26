"""Dograh provider boundary — defined, normalised, and deliberately inert.

Status in M2: **not active.**
----------------------------
This module exists so that the shape of a future HTTP engine integration is
settled, tested and reviewed *now*, without any of it being reachable. Nothing
here performs I/O. ``http_transport`` is supplied by the caller and is never
constructed here, so importing this module cannot open a socket.

Why define it at all
--------------------
Two things are expensive to retrofit later and cheap to fix now:

1. **Response normalisation.** Dograh's status vocabulary is a superset of
   Draven's, and its post-call payload nests extracted values under
   ``gathered_context``. Mapping that onto :class:`EngineRunSnapshot` is pure
   logic and can be exhaustively tested against fixtures with no network.
2. **The URL contract.** The endpoint a reconciler calls must be built from a
   *fixed configured base URL* plus a validated run id — never from a value that
   arrived in a webhook body. Encoding that rule here means a future
   implementation cannot accidentally fetch an attacker-supplied URL.

Security rules encoded below
----------------------------
* ``build_run_url`` accepts only an integer run id and a base URL taken from
  configuration. It rejects anything that could escape the path.
* ``normalise_run`` never invents a status: an unrecognised provider status maps
  to ``FAILED`` and records the raw value, never to ``COMPLETED``.
* ``normalise_run`` never invents an answer: a missing extraction key becomes
  ``answer=None``.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from app.adapters.base import (
    DialState,
    EngineRejected,
    EngineRunSnapshot,
    EngineTurn,
    EngineUnavailable,
    ExtractedAnswer,
    InitiateCallRequest,
    InitiationResult,
)
from app.domain_enums import AiDisclosureStatus, CallOutcome, CallStatus

#: Provider name stored in ``Call.call_provider`` when this boundary is used.
DOGRAH_PROVIDER = "dograh"

#: Only digits are ever accepted as a run id. Anything else is rejected before a
#: URL is built, so the path cannot be redirected.
_RUN_ID_PATTERN = re.compile(r"^[0-9]{1,19}$")

#: Provider statuses → Draven call states. Anything absent maps to FAILED.
_STATUS_MAP: Mapping[str, CallStatus] = {
    "initiated": CallStatus.INITIATING,
    "queued": CallStatus.QUEUED,
    "ringing": CallStatus.RINGING,
    "answered": CallStatus.ANSWERED,
    "in-progress": CallStatus.IN_PROGRESS,
    "in_progress": CallStatus.IN_PROGRESS,
    "completed": CallStatus.COMPLETED,
    "busy": CallStatus.BUSY,
    "no-answer": CallStatus.NO_ANSWER,
    "no_answer": CallStatus.NO_ANSWER,
    "canceled": CallStatus.CANCELLED,
    "cancelled": CallStatus.CANCELLED,
    "failed": CallStatus.FAILED,
    "error": CallStatus.FAILED,
}

#: Provider dispositions → Draven outcomes. **Allow-list only**; an unmapped
#: disposition becomes PARTIAL_SCREENING, which routes to human review rather
#: than asserting a favourable result.
_DISPOSITION_MAP: Mapping[str, CallOutcome] = {
    "screening_completed": CallOutcome.SCREENING_COMPLETED,
    "completed": CallOutcome.SCREENING_COMPLETED,
    "partial": CallOutcome.PARTIAL_SCREENING,
    "incomplete": CallOutcome.PARTIAL_SCREENING,
    "partial_screening": CallOutcome.PARTIAL_SCREENING,
    "not_interested": CallOutcome.CANDIDATE_NOT_INTERESTED,
    "callback": CallOutcome.CALL_BACK_REQUESTED,
    "callback_requested": CallOutcome.CALL_BACK_REQUESTED,
    "call_back_requested": CallOutcome.CALL_BACK_REQUESTED,
    "no_answer": CallOutcome.NO_ANSWER,
    "busy": CallOutcome.BUSY,
    "failed": CallOutcome.FAILED,
    "cancelled": CallOutcome.CANCELLED,
    "ai_processing_withdrawn": CallOutcome.AI_PROCESSING_WITHDRAWN,
}

#: Disposition used when the provider reports something Draven does not know.
UNMAPPED_DISPOSITION_OUTCOME = CallOutcome.PARTIAL_SCREENING


class HttpTransport(Protocol):
    """The minimal HTTP surface this boundary needs.

    A live adapter supplies ``httpx``-backed implementation. Tests supply a
    recording fake. Nothing in this module constructs one.
    """

    def post_json(
        self, url: str, *, headers: Mapping[str, str], body: Mapping[str, Any]
    ) -> tuple[int, Mapping[str, Any]]:
        """POST JSON, returning ``(status_code, decoded_body)``."""

    def get_json(
        self, url: str, *, headers: Mapping[str, str]
    ) -> tuple[int, Mapping[str, Any]]:
        """GET JSON, returning ``(status_code, decoded_body)``."""


def build_run_url(base_url: str, run_id: str | int) -> str:
    """Build the canonical run-details URL.

    ``run_id`` must be an integer (or a string of digits). This is the single
    place a provider URL is constructed, and it cannot be influenced by a webhook
    body: the caller passes the run id it *already stored* against a Draven call,
    never a value read from a notification.
    """
    if not base_url:
        raise EngineRejected("Provider base URL is not configured.")
    candidate = str(run_id).strip()
    if not _RUN_ID_PATTERN.match(candidate):
        raise EngineRejected(
            "Provider run id must be a plain integer.", detail=f"rejected:{run_id!r}"
        )
    return f"{base_url.rstrip('/')}/api/v1/workflow/runs/{candidate}"


def build_trigger_url(base_url: str) -> str:
    """Where a future adapter would POST to start an outbound run."""
    if not base_url:
        raise EngineRejected("Provider base URL is not configured.")
    return f"{base_url.rstrip('/')}/api/v1/public/agent/workflow"


def map_status(raw: Optional[str]) -> CallStatus:
    """Map a provider status onto a Draven state. Unknown → FAILED."""
    if not raw:
        return CallStatus.FAILED
    return _STATUS_MAP.get(str(raw).strip().lower(), CallStatus.FAILED)


def map_disposition(raw: Optional[str]) -> CallOutcome:
    """Map a provider disposition onto a Draven outcome.

    Unknown dispositions become ``PARTIAL_SCREENING`` (human review) — never
    ``SCREENING_COMPLETED``.
    """
    if not raw:
        return UNMAPPED_DISPOSITION_OUTCOME
    return _DISPOSITION_MAP.get(str(raw).strip().lower(), UNMAPPED_DISPOSITION_OUTCOME)


def _turns_from_payload(payload: Mapping[str, Any]) -> list[EngineTurn]:
    """Normalise a provider transcript into ordered turns.

    Accepts a list under ``transcript`` or ``turns``. Unknown shapes yield an
    empty list rather than a fabricated conversation.
    """
    raw_turns = payload.get("transcript") or payload.get("turns") or []
    if not isinstance(raw_turns, Sequence):
        return []

    turns: list[EngineTurn] = []
    for position, item in enumerate(raw_turns):
        if not isinstance(item, Mapping):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        turns.append(
            EngineTurn(
                index=int(item.get("index", position)),
                speaker=str(item.get("speaker") or "system"),
                text=text,
                at_seconds=float(item.get("at_seconds") or 0.0),
            )
        )
    return sorted(turns, key=lambda turn: turn.index)


def _answers_from_payload(
    payload: Mapping[str, Any], questions: Sequence[dict]
) -> list[ExtractedAnswer]:
    """Map ``gathered_context`` onto the questions actually asked.

    A key the provider did not return yields ``answer=None``. A value is never
    invented, and a blank/placeholder value is normalised to ``None``.
    """
    gathered = payload.get("gathered_context")
    if not isinstance(gathered, Mapping):
        gathered = {}

    extracted: list[ExtractedAnswer] = []
    for position, question in enumerate(questions, start=1):
        field_key = str(question.get("field_key", ""))
        if not field_key:
            continue
        raw_value = gathered.get(field_key)
        answer: Optional[str] = None
        if isinstance(raw_value, str):
            cleaned = raw_value.strip()
            if cleaned and cleaned.lower() not in {"unknown", "n/a", "na", "none", "null"}:
                answer = cleaned
        extracted.append(
            ExtractedAnswer(
                field_key=field_key,
                question_text=str(question.get("question_text", "")),
                answer=answer,
                confidence=None,
                evidence_turn_index=None,
                display_order=int(question.get("display_order", position)),
            )
        )
    return extracted


def normalise_run(payload: Mapping[str, Any], run_id: str) -> EngineRunSnapshot:
    """Turn a provider run payload into the canonical snapshot.

    Pure function. Tested against fixture payloads; no network required.
    """
    status_raw = payload.get("call_status") or payload.get("status")
    status = map_status(status_raw if isinstance(status_raw, str) else None)

    disposition_raw = payload.get("call_disposition") or payload.get(
        "mapped_call_disposition"
    )
    disposition = map_disposition(
        disposition_raw if isinstance(disposition_raw, str) else None
    )

    duration = payload.get("call_duration_seconds") or payload.get("duration_seconds") or 0
    try:
        duration_seconds = int(float(duration))
    except (TypeError, ValueError):
        duration_seconds = 0

    ai_status = AiDisclosureStatus.DISCLOSED
    raw_ai = payload.get("ai_disclosure_status")
    if isinstance(raw_ai, str):
        try:
            ai_status = AiDisclosureStatus(raw_ai)
        except ValueError:
            ai_status = AiDisclosureStatus.DISCLOSED

    withdrawn = bool(payload.get("ai_permission_withdrawn")) or (
        status is CallStatus.AI_PROCESSING_WITHDRAWN
    )

    return EngineRunSnapshot(
        external_call_id=str(payload.get("workflow_run_id") or run_id),
        status=status,
        outcome=disposition,
        provider_disposition=disposition_raw if isinstance(disposition_raw, str) else None,
        duration_seconds=duration_seconds,
        turns=_turns_from_payload(payload),
        answers=[],  # filled by normalise_with_questions
        ai_disclosure_status=ai_status,
        ai_permission_withdrawn=withdrawn,
        failure_reason=(
            str(payload.get("failure_reason"))
            if payload.get("failure_reason")
            else None
        ),
        source="dograh-canonical",
        resolved=True,
    )


def normalise_with_questions(
    payload: Mapping[str, Any], run_id: str, questions: Sequence[dict]
) -> EngineRunSnapshot:
    """``normalise_run`` plus answer extraction against the job's questions."""
    snapshot = normalise_run(payload, run_id)
    return EngineRunSnapshot(
        external_call_id=snapshot.external_call_id,
        status=snapshot.status,
        outcome=snapshot.outcome,
        provider_disposition=snapshot.provider_disposition,
        duration_seconds=snapshot.duration_seconds,
        turns=snapshot.turns,
        answers=_answers_from_payload(payload, questions),
        ai_disclosure_status=snapshot.ai_disclosure_status,
        ai_permission_withdrawn=snapshot.ai_permission_withdrawn,
        failure_reason=snapshot.failure_reason,
        source=snapshot.source,
        resolved=snapshot.resolved,
    )


def map_initiate_status(code: int, body: Mapping[str, Any]) -> DialState:
    """Map an HTTP response from the trigger endpoint onto a :class:`DialState`.

    Documented provider behaviour: ``400`` telephony not configured or dial
    failed; ``401``/``403`` credentials; ``404`` trigger inactive; ``422`` bad
    model overrides. A timeout or ``5xx`` is **UNKNOWN**, not rejected: the call
    may have been placed, so Draven must reconcile rather than retry.
    """
    if 200 <= code < 300:
        return DialState.ACCEPTED
    if code in (401, 403, 404, 422):
        return DialState.REJECTED
    if code == 400:
        return DialState.REJECTED
    if code >= 500 or code == 408:
        return DialState.UNKNOWN
    _ = body
    return DialState.UNKNOWN


def build_initiate_body(request: InitiateCallRequest) -> dict[str, Any]:
    """The minimal payload a future adapter would send.

    Only the first name, job title, question texts and Draven's own call id.
    Deliberately excludes compensation expectations, HR notes, the full candidate
    record and any other candidate's data.
    """
    return {
        "phone_number": request.candidate_phone,
        "initial_context": {
            "draven_call_id": request.draven_call_id,
            "candidate_first_name": request.candidate_first_name,
            "job_title": request.job_title,
            "question_keys": [str(q.get("field_key", "")) for q in request.questions],
        },
    }


class DograhAdapter:
    """Inert boundary object.

    It implements nothing callable in M2: every method raises
    :class:`EngineUnavailable` stating that the provider is not activated. It is
    registered so the *registry* has a shape to grow into, and so tests can prove
    that selecting it does not quietly succeed.

    A live implementation in M2.4 supplies ``transport`` and fills in these
    methods against the documented endpoints.
    """

    name = DOGRAH_PROVIDER
    is_simulated = False
    supports_webhooks = True
    #: No verified evidence that a carrier suppresses recording at source.
    recording_suppression_verified = False

    def __init__(
        self,
        *,
        base_url: str = "",
        api_key: str = "",
        transport: Optional[HttpTransport] = None,
        transport_factory: Optional[Callable[[], HttpTransport]] = None,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self._transport = transport
        self._transport_factory = transport_factory

    def _not_activated(self) -> EngineUnavailable:
        return EngineUnavailable(
            "The Dograh engine is not activated in M2. "
            "Live provider integration requires a later approved milestone.",
            detail="provider_not_activated",
        )

    def initiate(self, request: InitiateCallRequest) -> InitiationResult:
        raise self._not_activated()

    def fetch_run(self, external_call_id: str) -> EngineRunSnapshot:
        raise self._not_activated()

    def cancel(self, external_call_id: str, *, reason: str = "") -> bool:
        raise self._not_activated()

    def build_transcript(self, snapshot: EngineRunSnapshot) -> list[EngineTurn]:
        return sorted(snapshot.turns, key=lambda turn: turn.index)

    def extract_answers(
        self, snapshot: EngineRunSnapshot, questions: Sequence[dict]
    ) -> list[ExtractedAnswer]:
        return list(snapshot.answers)

    def disclosure_message(self, job_title: str = "") -> str:
        from app.adapters.conversation import disclosure_text

        return disclosure_text(job_title, recording_permitted=False)


__all__ = [
    "DOGRAH_PROVIDER",
    "DograhAdapter",
    "HttpTransport",
    "UNMAPPED_DISPOSITION_OUTCOME",
    "build_initiate_body",
    "build_run_url",
    "build_trigger_url",
    "map_disposition",
    "map_initiate_status",
    "map_status",
    "normalise_run",
    "normalise_with_questions",
]
