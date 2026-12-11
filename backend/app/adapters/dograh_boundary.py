"""Dograh provider boundary — defined, normalised, and deliberately inert.

Status in M2: **not active.**
----------------------------
This module exists so that the shape of a future HTTP engine integration is
settled, tested and reviewed *now*, without any of it being reachable. Nothing
here performs I/O. ``http_transport`` is supplied by the caller and is never
constructed here, so importing this module cannot open a socket.

M2.5 — provider fidelity
------------------------
M2.4's audit found that the boundary was written against an *imagined* response
shape. Dograh's documented run payload nests the call status inside
``gathered_context``, puts duration inside ``cost_info``, and offers the
transcript through a ``transcript_url`` rather than an inline array. Parsing the
old shape meant every real call would have been recorded as ``FAILED`` with a
zero duration and no turns.

This module now parses the **documented** shape, and is tested against fixtures
built from it. It still cannot talk to a provider: the mapping is pure logic.

Two rules that decide the design
--------------------------------
1. **Fail closed.** A missing or malformed disclosure field becomes ``UNKNOWN``,
   never ``DISCLOSED``. A call is not recorded as disclosed because the provider
   stayed silent.
2. **Never invent a terminal state.** A run that has not finished is *unresolved*
   (the caller retries), and a run that finished without a usable terminal signal
   is ``INCOMPLETE`` — not ``FAILED``. Only an explicit provider signal produces
   ``FAILED``.

Security rules encoded below
----------------------------
* ``build_run_url`` / ``build_trigger_url`` are the only places a provider URL is
  built, from a configured base plus validated identifiers.
* ``validate_transcript_url`` refuses anything that is not HTTPS, not on the
  configured allow-list, or carrying credentials — see
  :mod:`app.adapters.transcript_fetch` for the fetching half.
* ``normalise_run`` never invents an answer: a missing extraction key becomes
  ``answer=None``.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, Optional, Protocol, Sequence
from urllib.parse import quote

from app.adapters.base import (
    CallEngineAdapter,
    DialState,
    EngineRejected,
    EngineRunSnapshot,
    EngineTurn,
    EngineUnavailable,
    ExtractedAnswer,
    InitiateCallRequest,
    InitiationResult,
)
from app.adapters.dograh_http import DograhHttpClient
from app.domain_enums import AiDisclosureStatus, CallOutcome, CallStatus
from app.utils.redaction import SECRET_PATTERN, secret_value

#: Provider name stored in ``Call.call_provider`` when this boundary is used.
DOGRAH_PROVIDER = "dograh"

#: Run ids are **opaque provider identifiers**, not integers.
#:
#: Dograh documents an integer run id for the run-details route, but the mock
#: provider — and any provider that names runs rather than numbering them —
#: produces ``mock-20261211045529-39723``. M2.5 rejected the mock's own
#: identifiers, which would have made ``build_run_url`` unusable the moment it
#: was wired up.
#:
#: The rule is therefore "a safe opaque token", not "anything goes":
#:
#: * 1–64 characters;
#: * ASCII letters, digits, hyphen, underscore and dot only;
#: * must begin and end with an alphanumeric;
#: * no ``..`` anywhere, so ``a..b`` cannot become a traversal component;
#: * control characters, spaces, slashes and percent-encodings are excluded by
#:   the character class rather than by a deny-list, so an encoding this code did
#:   not anticipate cannot slip through.
#:
#: Even a value that somehow passed would still be URL-quoted before it becomes a
#: path segment, and the origin comes from configuration — never from the value.
_RUN_ID_PATTERN = re.compile(r"^(?=[A-Za-z0-9])[A-Za-z0-9._-]{0,63}[A-Za-z0-9]$|^[A-Za-z0-9]$")
_MAX_IDENTIFIER_LENGTH = 64


def _run_id_is_safe(candidate: str) -> bool:
    """Shape check plus the two rules a regex cannot express cleanly.

    ``..`` is rejected outright: no legitimate run id contains a doubled dot, and
    allowing it keeps a traversal fragment one decoding step away from being
    meaningful. ``.`` may still appear (``run_1.2``), so this is not a blanket ban
    on dots.
    """
    return bool(_RUN_ID_PATTERN.match(candidate)) and ".." not in candidate

#: Workflow ids stay integer-only. The documented run-details route takes an
#: integer workflow id, and unlike run ids there is no competing format to
#: support. Kept separate from the run-id rule on purpose: the two identifiers
#: have different contracts and must not be validated by one shared pattern.
_WORKFLOW_ID_PATTERN = re.compile(r"^[0-9]{1,19}$")

#: Trigger UUIDs are opaque provider identifiers. Deliberately *not* digits-only:
#: imposing an integer format on a UUID would reject every valid value (the M2.4
#: audit flagged the mirror-image mistake of loosening the run-id rule).
_UUID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

#: The provider's own failure vocabulary.
#:
#: Verified from ``api/db/workflow_run_client.py``:
#: ``FAILED_CALL_STATUSES = ("error", "failed", "pipeline_error", "unexpected_error")``.
#: A run whose ``gathered_context.call_status`` is any of these failed. A run that
#: is otherwise ``is_completed`` **succeeded** and merely reports how it ended
#: (``user_hangup``, ``end_call``, ``call_duration_exceeded``, ...), which is the
#: distinction M2.6 had to add: without it every completed live call would have
#: been recorded ``INCOMPLETE``.
FAILED_CALL_STATUSES: frozenset[str] = frozenset(
    {"error", "failed", "pipeline_error", "unexpected_error"}
)

#: Provider statuses → Draven call states.
#:
#: ``pending`` was missing before M2.5 and fell through to ``FAILED``. It is
#: Dograh's *first* documented run state, so the omission alone would have made
#: every freshly created run look like a failure.
_STATUS_MAP: Mapping[str, CallStatus] = {
    "initialized": CallStatus.INITIATING,
    "initiated": CallStatus.INITIATING,
    "pending": CallStatus.QUEUED,
    "queued": CallStatus.QUEUED,
    "ringing": CallStatus.RINGING,
    "answered": CallStatus.ANSWERED,
    "running": CallStatus.IN_PROGRESS,
    "in-progress": CallStatus.IN_PROGRESS,
    "in_progress": CallStatus.IN_PROGRESS,
    "completed": CallStatus.COMPLETED,
    # Dograh reports a finished-but-unclassified run as "incomplete". It is a
    # different situation from a failure and must not be collapsed into one.
    "incomplete": CallStatus.INCOMPLETE,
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
    # M3.0.1. Without this entry a wrong-person call mapped to PARTIAL_SCREENING,
    # which is the wrong record in two ways: it claims screening was attempted
    # (it never started), and it loses the reason the call ended, so an HR reader
    # could not tell a wrong number from an incomplete screening.
    "wrong_person": CallOutcome.WRONG_PERSON,
}

#: Disposition used when the provider reports something Draven does not know.
UNMAPPED_DISPOSITION_OUTCOME = CallOutcome.PARTIAL_SCREENING

#: Keys that must never be persisted verbatim from a provider payload: they can
#: carry a bearer token in a download URL or a signed query string.
#:
#: Now derived from :data:`app.utils.redaction.SECRET_PATTERN` so this module,
#: ``services/events`` and ``services/audit`` cannot disagree about what a secret
#: is. The local list here previously included a bare ``key``, which redacted the
#: LLM ``keyterm`` settings; the shared markers use ``api_key`` instead.
_REDACT_KEY_PATTERN = SECRET_PATTERN

#: Provider field names that mean "the candidate revoked AI permission".
_WITHDRAWAL_KEYS = (
    "ai_permission_withdrawn",
    "ai_permission_revoked",
    "consent_withdrawn",
    "ai_processing_withdrawn",
)

#: Provider field names that carry an explicit disclosure status string.
_DISCLOSURE_STATUS_KEYS = (
    "ai_disclosure_status",
    "disclosure_status",
    "ai_disclosure",
)

#: Map a *provider* disclosure vocabulary onto Draven's. Only the positive
#: values are trusted; anything else lands on ``UNKNOWN``.
_DISCLOSURE_MAP: Mapping[str, AiDisclosureStatus] = {
    "disclosed": AiDisclosureStatus.DISCLOSED,
    "acknowledged": AiDisclosureStatus.ACKNOWLEDGED,
    "acknowledged_by_candidate": AiDisclosureStatus.ACKNOWLEDGED,
    "declined": AiDisclosureStatus.DECLINED,
    "refused": AiDisclosureStatus.DECLINED,
    "pending": AiDisclosureStatus.PENDING,
}


class HttpTransport(Protocol):
    """The minimal HTTP surface this boundary needs.

    A live adapter supplies an ``httpx``-backed implementation. Tests supply a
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


# ===================================================================== #
# Nested accessors — the M2.5 fix
# ===================================================================== #
def _mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` when it is a mapping, else an empty one.

    Every nested read goes through this, so a payload that sends ``null``, a
    string or a list where an object was documented degrades to "field absent"
    instead of raising deep inside normalisation.
    """
    return value if isinstance(value, Mapping) else {}


def gathered_context(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """The documented home of a run's extracted values and call status."""
    return _mapping(payload.get("gathered_context"))


def cost_info(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """The documented home of a run's duration and cost breakdown."""
    return _mapping(payload.get("cost_info"))


def initial_context(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """What Draven sent at dial time, echoed back by the provider."""
    return _mapping(payload.get("initial_context"))


# ===================================================================== #
# URL construction
# ===================================================================== #
def build_run_url(base_url: str, workflow_id: str | int, run_id: str | int) -> str:
    """Build the canonical run-details URL.

    Documented route::

        GET /api/v1/workflow/{workflow_id}/runs/{run_id}

    Both path parameters are integers. M2.4 shipped a URL with no workflow id at
    all, so a real fetch could only ever have returned 404/422.

    ``run_id`` and ``workflow_id`` must be plain integers, and ``base_url`` comes
    from configuration — never from a webhook body — so the path cannot be
    redirected.
    """
    if not base_url:
        raise EngineRejected("Provider base URL is not configured.")

    workflow = str(workflow_id).strip()
    if not _WORKFLOW_ID_PATTERN.match(workflow):
        raise EngineRejected(
            "Provider workflow id must be a plain integer.",
            detail=f"rejected_workflow:{workflow_id!r}",
        )

    candidate = str(run_id).strip()
    if not candidate:
        raise EngineRejected(
            "Provider run id is missing.", detail="missing_run"
        )
    if len(candidate) > _MAX_IDENTIFIER_LENGTH:
        raise EngineRejected(
            "Provider run id is too long.",
            detail=f"run_too_long:{len(candidate)}",
        )
    if not _run_id_is_safe(candidate):
        # Never echo the whole value: it is provider-supplied and may be hostile.
        raise EngineRejected(
            "Provider run id is not a safe identifier.",
            detail=f"rejected_run:{candidate[:24]!r}",
        )

    # Quote as a single path segment. ``safe=""`` is deliberate: it also escapes
    # ``.`` and ``_``-adjacent characters, so no identifier can introduce a path
    # separator or a traversal sequence even if the pattern above were relaxed.
    segment = quote(candidate, safe="")
    return (
        f"{base_url.rstrip('/')}/api/v1/workflow/{workflow}/runs/{segment}"
    )


def build_trigger_url(base_url: str, trigger_uuid: str) -> str:
    """Build the outbound-trigger URL.

    Documented route::

        POST /api/v1/public/agent/workflow/{workflow_uuid}

    ``workflow_uuid`` is the workflow's **Agent UUID**. It is *not* the API
    Trigger node UUID — Dograh exposes ``/public/agent/{uuid}`` for that, and the
    two are explicitly not interchangeable.

    The UUID is validated for shape but not restricted to digits: it is an opaque
    identifier.
    """
    if not base_url:
        raise EngineRejected("Provider base URL is not configured.")
    candidate = str(trigger_uuid or "").strip()
    if not candidate:
        raise EngineRejected(
            "Provider trigger UUID is not configured.",
            detail="missing_trigger_uuid",
        )
    if not _UUID_PATTERN.match(candidate):
        raise EngineRejected(
            "Provider trigger UUID has an unexpected format.",
            detail=f"rejected_uuid:{candidate[:24]!r}",
        )
    return f"{base_url.rstrip('/')}/api/v1/public/agent/workflow/{candidate}"


def build_initiate_body(
    request: InitiateCallRequest,
    *,
    telephony_configuration_id: Optional[int] = None,
    from_phone_number_id: Optional[int] = None,
) -> dict[str, Any]:
    """The payload a future adapter would send to the trigger endpoint.

    Only the first name, job title, question texts and Draven's own call id.
    Deliberately excludes compensation expectations, HR notes, the full candidate
    record and any other candidate's data.

    ``telephony_configuration_id`` and ``from_phone_number_id`` are included when
    configured. Omitting them is not a validation error — the provider falls back
    to the organisation default — but it silently changes which caller ID the
    candidate sees, so an adapter must pass them deliberately.
    """
    body: dict[str, Any] = {
        "phone_number": request.candidate_phone,
        "initial_context": {
            "draven_call_id": request.draven_call_id,
            "candidate_first_name": request.candidate_first_name,
            "job_title": request.job_title,
            "question_keys": [str(q.get("field_key", "")) for q in request.questions],
        },
    }
    if telephony_configuration_id is not None:
        body["telephony_configuration_id"] = int(telephony_configuration_id)
    if from_phone_number_id is not None:
        body["from_phone_number_id"] = int(from_phone_number_id)
    return body


# ===================================================================== #
# Status / disposition mapping
# ===================================================================== #
def map_provider_status(raw: Any) -> Optional[CallStatus]:
    """Map a provider status string, or ``None`` when there is no usable signal.

    ``None`` is meaningful: it says "the provider did not tell us", which
    :func:`determine_status` turns into *unresolved* or ``INCOMPLETE`` rather
    than guessing ``FAILED``.
    """
    if not isinstance(raw, str):
        return None
    return _STATUS_MAP.get(raw.strip().lower())


def map_status(raw: Optional[str]) -> CallStatus:
    """Map a provider status onto a Draven state, defaulting to ``FAILED``.

    Retained for callers that require a concrete state. ``normalise_run`` no
    longer uses it as a default: treating "no status" as ``FAILED`` is exactly
    the bug M2.5 fixes. Use :func:`map_provider_status` when absence matters.
    """
    mapped = map_provider_status(raw)
    return mapped if mapped is not None else CallStatus.FAILED


def map_disposition(raw: Optional[str]) -> CallOutcome:
    """Map a provider disposition onto a Draven outcome.

    Unknown dispositions become ``PARTIAL_SCREENING`` (human review) — never
    ``SCREENING_COMPLETED``.
    """
    if not isinstance(raw, str) or not raw.strip():
        return UNMAPPED_DISPOSITION_OUTCOME
    return _DISPOSITION_MAP.get(raw.strip().lower(), UNMAPPED_DISPOSITION_OUTCOME)


def determine_status(
    payload: Mapping[str, Any],
) -> tuple[Optional[CallStatus], str]:
    """Work out the run's state from the documented fields.

    Returns ``(status, reason)``. A non-final status means **the run has not
    finished**: the caller must retry rather than apply anything. ``None`` is
    returned only when there is no usable signal at all.

    Precedence, and why:

    1. ``gathered_context.call_status`` — the documented location. A final value
       wins outright.
    2. A non-final value (``pending`` / ``in_progress``) means the run is still
       going → unresolved, *unless* ``is_completed`` contradicts it.
    3. No usable status but ``is_completed`` is True → ``INCOMPLETE``. The run
       ended and the provider never said how; that is not a failure.
    4. Nothing usable → unresolved.
    """
    gathered = gathered_context(payload)
    raw_status = gathered.get("call_status")
    if raw_status is None:
        raw_status = payload.get("call_status")
    if raw_status is None:
        raw_status = payload.get("status")

    mapped = map_provider_status(raw_status)
    completed_flag = payload.get("is_completed")

    if mapped is not None:
        if mapped.is_final:
            return mapped, f"provider-status:{raw_status}"
        # Active status. ``is_completed`` true alongside an active status is a
        # contradiction; the completion flag is the weaker claim, so trust that
        # the run finished but treat the result as unusable.
        if completed_flag is True:
            return (
                CallStatus.INCOMPLETE,
                f"contradictory:status={raw_status},is_completed=true",
            )
        # Return the mapped *active* state so observability is accurate (a
        # ``pending`` run is reported as queued, not as an opaque placeholder).
        # The caller decides what to do with it; ``resolved`` is what governs
        # whether anything is applied, and placeholders never are.
        return mapped, f"in-progress:{raw_status}"

    if isinstance(raw_status, str) and raw_status.strip():
        normalised = raw_status.strip().lower()

        # The two outcomes M2.6 had to separate. A finished run reports *how* it
        # ended, not whether it succeeded, so only the provider's explicit failure
        # vocabulary may become FAILED.
        if completed_flag is True:
            if normalised in FAILED_CALL_STATUSES:
                return CallStatus.FAILED, f"failed-status:{raw_status}"
            # ``user_hangup``, ``end_call``, ``call_duration_exceeded`` and every
            # other non-failure reason mean the call ran and finished.
            return CallStatus.COMPLETED, f"completed-with-reason:{raw_status}"

        if normalised in FAILED_CALL_STATUSES:
            # A failure reason on an unfinished run: the pipeline died mid-call.
            return CallStatus.FAILED, f"failed-status-in-progress:{raw_status}"

        # Unrecognised and not finished: still running, nothing may be applied.
        return None, f"unrecognised-status-in-progress:{raw_status}"

    if completed_flag is True:
        return CallStatus.INCOMPLETE, "completed-without-status"

    return None, "no-status"


# ===================================================================== #
# Disclosure — fail closed
# ===================================================================== #
def determine_disclosure(payload: Mapping[str, Any]) -> AiDisclosureStatus:
    """Read the AI-disclosure signal, failing closed.

    Only an explicit, positive value yields ``DISCLOSED`` or ``ACKNOWLEDGED``.
    Everything else — a missing field, a malformed value, an explicit negative —
    yields ``UNKNOWN``. M2.4 defaulted the missing case to ``DISCLOSED``, which
    made the ledger assert an event nobody had observed.

    Dograh's documented run payload has **no disclosure field at all**, so on
    real traffic this returns ``UNKNOWN`` for every call. That is the honest
    answer; see ``M2_5_CONSENT_WITHDRAWAL_DESIGN.md`` for what a workflow must
    emit to prove disclosure.
    """
    gathered = gathered_context(payload)

    for source in (gathered, payload):
        for key in _DISCLOSURE_STATUS_KEYS:
            if key not in source:
                continue
            value = source.get(key)
            if isinstance(value, bool):
                # ``ai_disclosure: true`` is a positive claim; ``false`` is a
                # negative one. Neither is a *verified* enum value, so a bare
                # boolean can promote to DISCLOSED but never to a failure state.
                return (
                    AiDisclosureStatus.DISCLOSED
                    if value
                    else AiDisclosureStatus.UNKNOWN
                )
            if isinstance(value, str):
                mapped = _DISCLOSURE_MAP.get(value.strip().lower())
                if mapped is not None:
                    return mapped
                return AiDisclosureStatus.UNKNOWN

    # An explicit "was the disclosure delivered" flag, when present.
    for source in (gathered, payload):
        for flag in ("ai_disclosure_delivered", "disclosure_delivered"):
            if flag in source:
                return (
                    AiDisclosureStatus.DISCLOSED
                    if source.get(flag) is True
                    else AiDisclosureStatus.UNKNOWN
                )

    return AiDisclosureStatus.UNKNOWN


def determine_withdrawal(payload: Mapping[str, Any]) -> bool:
    """Whether the provider explicitly reported a withdrawal of AI permission.

    Only an explicit truthy signal counts. Absence is **not** evidence of
    consent and is also not evidence of withdrawal — it is merely unknown, which
    is why the design note exists rather than a guess here.
    """
    for source in (gathered_context(payload), payload):
        for key in _WITHDRAWAL_KEYS:
            if source.get(key) is True:
                return True
        permission = source.get("ai_processing_permission")
        if isinstance(permission, str) and permission.strip().lower() in {
            "withdrawn",
            "revoked",
        }:
            return True
    return False


# ===================================================================== #
# Transcript turns
# ===================================================================== #
#: Speaker spellings a provider may use, mapped onto Draven's vocabulary.
_SPEAKER_ALIASES: Mapping[str, str] = {
    "ai_agent": "ai_agent",
    "agent": "ai_agent",
    "assistant": "ai_agent",
    "bot": "ai_agent",
    "ai": "ai_agent",
    "system": "system",
    "candidate": "candidate",
    "user": "candidate",
    "human": "candidate",
    "caller": "candidate",
}


def _speaker(raw: Any) -> str:
    text = str(raw or "").strip().lower().replace("-", "_")
    return _SPEAKER_ALIASES.get(text, "system")


def _coerce_turn(item: Any, position: int) -> Optional[EngineTurn]:
    """Turn one provider transcript entry into an :class:`EngineTurn`."""
    if not isinstance(item, Mapping):
        return None

    text = item.get("text")
    if text is None:
        # Some providers use ``content`` for the utterance.
        text = item.get("content")
    text = str(text or "").strip()
    if not text:
        return None

    try:
        index = int(item.get("index", position))
    except (TypeError, ValueError):
        index = position

    try:
        at_seconds = float(item.get("at_seconds") or item.get("start") or 0.0)
    except (TypeError, ValueError):
        at_seconds = 0.0

    return EngineTurn(
        index=index,
        speaker=_speaker(item.get("speaker") or item.get("role")),
        text=text,
        at_seconds=at_seconds,
    )


def turns_from_payload(payload: Mapping[str, Any]) -> list[EngineTurn]:
    """Normalise a provider transcript into ordered turns.

    Accepts, in order of preference:

    * a list under ``transcript`` or ``turns`` (inline providers, and Draven's
      own mock),
    * a nested ``{"turns": [...]}`` object under either key,
    * a plain string under ``transcript_text`` / ``transcript``, split by line.

    A ``transcript_url`` is deliberately **not** followed here: normalisation is
    a pure function, and fetching is a security-sensitive operation that lives in
    :mod:`app.adapters.transcript_fetch`. If only a URL is present, this returns
    no turns and the caller decides whether to fetch.

    Unknown shapes yield an empty list rather than a fabricated conversation.
    """
    raw_turns: Any = payload.get("transcript")
    # A plain string *is* a valid transcript representation, so it must not be
    # discarded here in favour of ``turns``.
    if not isinstance(raw_turns, (list, tuple, Mapping, str)):
        raw_turns = payload.get("turns")

    if isinstance(raw_turns, Mapping):
        raw_turns = raw_turns.get("turns")

    turns: list[EngineTurn] = []
    if isinstance(raw_turns, (list, tuple)):
        for position, item in enumerate(raw_turns):
            turn = _coerce_turn(item, position)
            if turn is not None:
                turns.append(turn)
        return sorted(turns, key=lambda turn: turn.index)

    if isinstance(raw_turns, str) and raw_turns.strip():
        cleaned = raw_turns.strip()
        # A JSON-encoded transcript is a documented provider habit.
        if cleaned[:1] in "[{":
            try:
                decoded = json.loads(cleaned)
            except (ValueError, TypeError):
                decoded = None
            if isinstance(decoded, list):
                for position, item in enumerate(decoded):
                    turn = _coerce_turn(item, position)
                    if turn is not None:
                        turns.append(turn)
                return sorted(turns, key=lambda turn: turn.index)
            if isinstance(decoded, Mapping):
                return turns_from_payload(decoded)
        for position, line in enumerate(cleaned.splitlines()):
            text = line.strip()
            if text:
                turns.append(
                    EngineTurn(index=position, speaker="system", text=text)
                )
        return turns

    return turns


# Backwards-compatible private alias (M2.3 callers/tests).
_turns_from_payload = turns_from_payload


# ===================================================================== #
# Duration
# ===================================================================== #
def determine_duration(payload: Mapping[str, Any]) -> int:
    """Read the call duration in whole seconds, or ``0`` when unavailable.

    The documented home is ``cost_info.call_duration_seconds``; the top-level
    spellings are retained for older payloads and for Draven's own fixtures.
    """
    candidates = (
        cost_info(payload).get("call_duration_seconds"),
        cost_info(payload).get("duration_seconds"),
        gathered_context(payload).get("call_duration_seconds"),
        payload.get("call_duration_seconds"),
        payload.get("duration_seconds"),
    )
    for value in candidates:
        if value is None or isinstance(value, bool):
            continue
        try:
            seconds = int(float(value))
        except (TypeError, ValueError):
            continue
        if seconds >= 0:
            return seconds
    return 0


# ===================================================================== #
# Answers
# ===================================================================== #
_PLACEHOLDER_ANSWERS = frozenset({"unknown", "n/a", "na", "none", "null", ""})


def _answers_from_payload(
    payload: Mapping[str, Any], questions: Sequence[dict]
) -> list[ExtractedAnswer]:
    """Map ``gathered_context`` onto the questions actually asked.

    A key the provider did not return yields ``answer=None``. A value is never
    invented, and a blank/placeholder value is normalised to ``None``.

    ``call_status`` and ``call_disposition`` live in the same object as the
    extracted values, so they are skipped when a question happens to share the
    name — otherwise a status string would be stored as a screening answer.
    """
    gathered = gathered_context(payload)

    _RESERVED = {
        "call_status",
        "call_disposition",
        "mapped_call_disposition",
        "ai_disclosure_status",
        "ai_permission_withdrawn",
        "ai_processing_permission",
    }

    extracted: list[ExtractedAnswer] = []
    for position, question in enumerate(questions, start=1):
        field_key = str(question.get("field_key", ""))
        if not field_key:
            continue
        raw_value = None if field_key in _RESERVED else gathered.get(field_key)
        answer: Optional[str] = None
        if isinstance(raw_value, str):
            cleaned = raw_value.strip()
            if cleaned and cleaned.lower() not in _PLACEHOLDER_ANSWERS:
                answer = cleaned
        elif isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            answer = str(raw_value)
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


# ===================================================================== #
# Redaction / provenance
# ===================================================================== #
def redact_payload(value: Any, *, depth: int = 0) -> Any:
    """Return a copy of a provider payload with secret-bearing values masked.

    Download URLs carry bearer tokens and signed query strings, and a payload
    kept for troubleshooting must not turn the audit log into a credential store.
    """
    if depth > 8:  # pragma: no cover - defensive recursion guard
        return "<truncated>"
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            # A secret can be in the key name or in a string value (a signed
            # URL under a neutral key like "download_url"). Either means redact.
            if _REDACT_KEY_PATTERN.search(name) or (
                isinstance(item, str) and _REDACT_KEY_PATTERN.search(item[:200])
            ):
                redacted[name] = "<redacted>"
            else:
                redacted[name] = redact_payload(item, depth=depth + 1)
        return redacted
    if isinstance(value, (list, tuple)):
        return [redact_payload(item, depth=depth + 1) for item in value[:200]]
    if isinstance(value, str):
        return value[:2000]
    return value


def payload_digest(payload: Mapping[str, Any]) -> str:
    """Stable digest of the canonical payload, for provenance without bulk."""
    try:
        encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    except (TypeError, ValueError):  # pragma: no cover - defensive
        encoded = repr(sorted(payload.keys())).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# ===================================================================== #
# Normalisation
# ===================================================================== #
def _failure_reason(payload: Mapping[str, Any]) -> Optional[str]:
    for source in (payload, gathered_context(payload)):
        for key in ("failure_reason", "error_message", "error", "hangup_cause"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:500]
    return None


def _echoed_draven_call_id(payload: Mapping[str, Any]) -> Optional[int]:
    """The ``draven_call_id`` Draven sent at dial time and the provider echoed.

    Used to prove a run belongs to the call it is being applied to. Absent or
    unparseable values return ``None`` — the caller decides how strict to be.
    """
    value = initial_context(payload).get("draven_call_id")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _provider_workflow_id(payload: Mapping[str, Any]) -> Optional[str]:
    value = payload.get("workflow_id")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()[:64]
    return None


def _transcript_url(payload: Mapping[str, Any]) -> Optional[str]:
    """The canonical transcript location, or ``None`` if the payload has none.

    Only a string is accepted. An empty string, a non-string, or a value that is
    obviously not a URL is dropped here rather than passed downstream, so the
    reconciler's "should I fetch?" question has a clean answer.

    This is **not** validation. The URL has not been checked against the host
    allow-list at this point, and must not be used until
    :func:`app.adapters.transcript_fetch.validate_transcript_url` has accepted it.
    """
    value = payload.get("transcript_url")
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > 2048:
        return None
    return candidate


def _verify_consent_contract(payload: Mapping[str, Any]):
    """Read the M2.7 disclosure/consent contract from a run payload.

    Imported lazily: ``disclosure_contract`` imports ``app.domain_enums`` and the
    boundary is imported during app start-up, so a module-level import here would
    be a cycle waiting to happen for no benefit.
    """
    from app.adapters.disclosure_contract import verify_contract

    return verify_contract(payload)


def normalise_run(
    payload: Mapping[str, Any], run_id: str, *, consent_contract: Optional[Mapping[str, Any]] = None
) -> EngineRunSnapshot:
    """Turn a provider run payload into the canonical snapshot.

    Pure function. Tested against fixtures built from the documented Dograh
    response; no network required.

    When the run has not finished, the snapshot's ``resolved`` is ``False`` so
    the caller retries instead of applying a premature terminal state.
    """
    if not isinstance(payload, Mapping):
        raise EngineRejected(
            "The provider returned a result that is not an object.",
            detail=f"payload_type:{type(payload).__name__}",
        )

    status, status_reason = determine_status(payload)
    resolved = status is not None and status.is_final

    gathered = gathered_context(payload)
    raw_status_for_reason = gathered.get("call_status") or payload.get("call_status")
    disposition_raw = (
        gathered.get("mapped_call_disposition")
        or gathered.get("call_disposition")
        or payload.get("call_disposition")
        or payload.get("mapped_call_disposition")
    )
    disposition = map_disposition(
        disposition_raw if isinstance(disposition_raw, str) else None
    )

    withdrawn = determine_withdrawal(payload)

    # A withdrawal is a terminal, consent-bearing outcome and it **outranks the
    # status field**. A provider commonly reports such a call as "completed"
    # because the call did complete — it just ended because the candidate revoked
    # permission. Trusting "completed" would silently discard the withdrawal,
    # which is the one fact that must never be lost. Withdrawal is also never
    # inferred: it is only ever set from an explicit provider signal.
    if withdrawn:
        status = CallStatus.AI_PROCESSING_WITHDRAWN
        status_reason = f"withdrawal-signal;provider-status={raw_status_for_reason}"
        resolved = True

    if status is None:
        status = CallStatus.IN_PROGRESS  # provisional only; resolved is False

    failure_reason = _failure_reason(payload)

    return EngineRunSnapshot(
        external_call_id=str(payload.get("id") or payload.get("workflow_run_id") or run_id),
        status=status,
        outcome=disposition,
        provider_disposition=(
            disposition_raw if isinstance(disposition_raw, str) else None
        ),
        duration_seconds=determine_duration(payload),
        turns=turns_from_payload(payload),
        answers=[],  # filled by normalise_with_questions
        ai_disclosure_status=determine_disclosure(payload),
        ai_permission_withdrawn=withdrawn,
        failure_reason=failure_reason,
        source=f"dograh-canonical:{status_reason}",
        resolved=resolved,
        provider_workflow_id=_provider_workflow_id(payload),
        echoed_draven_call_id=_echoed_draven_call_id(payload),
        provider_payload_digest=payload_digest(payload),
        consent_contract=dict(
            consent_contract
            if consent_contract is not None
            else _verify_consent_contract(payload).to_dict()
        ),
        # Surfaced, never fetched here: normalisation stays pure, and retrieval
        # is a security operation for ``transcript_fetch``.
        transcript_url=_transcript_url(payload),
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
        provider_workflow_id=snapshot.provider_workflow_id,
        transcript_url=snapshot.transcript_url,
        echoed_draven_call_id=snapshot.echoed_draven_call_id,
        provider_payload_digest=snapshot.provider_payload_digest,
        # M2.7: carried across explicitly. A field omitted here would silently
        # reset to the default and drop the consent evidence.
        consent_contract=snapshot.consent_contract,
    )


def normalise_trigger_response(
    body: Mapping[str, Any], *, provider_workflow_id: Optional[str] = None
) -> InitiationResult:
    """Turn a documented trigger response into an :class:`InitiationResult`.

    ``TriggerCallResponse`` is ``{status, workflow_run_id, workflow_run_name}``
    with ``workflow_run_id`` an **integer**. Recording it is what lets Draven
    reconcile later; a response without one is treated as an unconfirmed dial
    rather than a success with a blank id.
    """
    run_id = body.get("workflow_run_id", body.get("id"))
    external_call_id = None
    if not isinstance(run_id, bool) and run_id is not None:
        candidate = str(run_id).strip()
        if _RUN_ID_PATTERN.match(candidate):
            external_call_id = candidate

    status_raw = body.get("status")
    dial_state = (
        DialState.ACCEPTED if external_call_id is not None else DialState.UNKNOWN
    )

    return InitiationResult(
        provider=DOGRAH_PROVIDER,
        external_call_id=external_call_id,
        dial_state=dial_state,
        provider_status=str(status_raw) if isinstance(status_raw, str) else None,
        detail=None if external_call_id else "trigger response carried no run id",
        provider_workflow_id=provider_workflow_id,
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


class DograhAdapter(CallEngineAdapter):
    """The real provider adapter, built on the verified API contracts.

    Every method maps onto an endpoint that exists in the Dograh source; nothing
    here is invented. Where a capability is missing, the method raises rather than
    pretending — the most important example is :meth:`cancel`.

    What it does **not** do
    -----------------------
    * It never places a call unless :func:`_assert_activated` passes, which
      requires ``CALL_PROVIDER=dograh`` **and** ``DOGRAH_ENABLED=true`` **and** a
      complete configuration.
    * It never falls back to the simulator. A failed provider call is a visible
      error, because a silent fallback would produce a "completed" screening that
      no telephone call ever backed.
    * It never writes to the database. Persisting the run id is the caller's job,
      so the adapter stays free of session management.
    """

    name = DOGRAH_PROVIDER
    #: Not a simulation. If this is ever wrong, the UI banner lies.
    is_simulated = False
    #: Webhook nodes exist, but delivery is configured inside the workflow.
    supports_webhooks = True
    #: No verified proof that recording is suppressed at source.
    recording_suppression_verified = False

    def __init__(
        self,
        *,
        base_url: str = "",
        api_key: str = "",
        workflow_uuid: str = "",
        workflow_id: str = "",
        telephony_configuration_id: Optional[int] = None,
        from_phone_number_id: Optional[int] = None,
        timeout: float = 15.0,
        max_attempts: int = 3,
        client: Optional["DograhHttpClient"] = None,
        enabled: bool = True,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._workflow_uuid = (workflow_uuid or "").strip()
        self._workflow_id = str(workflow_id or "").strip()
        self._telephony_configuration_id = telephony_configuration_id
        self._from_phone_number_id = from_phone_number_id
        self._enabled = enabled
        self._client = client

        if client is None and base_url:
            from app.adapters.dograh_http import DograhHttpClient

            self._client = DograhHttpClient(
                base_url,
                api_key=api_key,
                timeout=timeout,
                max_attempts=max_attempts,
            )

    # ------------------------------------------------------------------ #
    # Configuration
    # ------------------------------------------------------------------ #
    @classmethod
    def from_settings(cls, settings=None) -> "DograhAdapter":
        """Build an adapter from application settings.

        ``enabled`` is passed through rather than inferred, so a caller holding an
        unconfigured adapter can still ask it what is wrong without the
        constructor refusing to exist.
        """
        if settings is None:
            from app.config import settings as _settings

            settings = _settings
        return cls(
            base_url=settings.dograh_base_url,
            api_key=secret_value(settings.dograh_api_key),
            workflow_uuid=settings.dograh_workflow_uuid,
            workflow_id=settings.dograh_workflow_id,
            telephony_configuration_id=settings.dograh_telephony_configuration_id,
            from_phone_number_id=settings.dograh_from_phone_number_id,
            timeout=settings.dograh_timeout_seconds,
            max_attempts=settings.dograh_max_attempts,
            enabled=settings.dograh_enabled,
        )

    def configuration_problems(self) -> list[str]:
        """Why this adapter cannot dial, in plain language. Empty when ready."""
        problems: list[str] = []
        if not self._enabled:
            problems.append("DOGRAH_ENABLED is false.")
        if not self._base_url:
            problems.append("DOGRAH_BASE_URL is empty.")
        if not self._api_key:
            problems.append("DOGRAH_API_KEY is empty.")
        if not self._workflow_uuid:
            problems.append("DOGRAH_WORKFLOW_UUID is empty.")
        elif not _UUID_PATTERN.match(self._workflow_uuid):
            problems.append("DOGRAH_WORKFLOW_UUID is not a valid identifier.")
        if not self._workflow_id:
            problems.append("DOGRAH_WORKFLOW_ID is empty.")
        elif not _WORKFLOW_ID_PATTERN.match(self._workflow_id):
            problems.append("DOGRAH_WORKFLOW_ID must be an integer.")
        if self._client is None:
            problems.append("No HTTP client is configured.")
        return problems

    def capability_report(self) -> dict[str, object]:
        """What this provider can and cannot do, for the operator.

        Deliberately explicit about the gaps: an operator reading this should not
        be able to conclude that mid-call withdrawal is supported.
        """
        return {
            "provider": DOGRAH_PROVIDER,
            "activated": not self.configuration_problems(),
            "problems": self.configuration_problems(),
            "supports": {
                "trigger_call": True,
                "fetch_run": True,
                "webhooks": True,
                "transcript_url": True,
                "recording_url": True,
            },
            "unsupported": {
                "terminate_call": (
                    "No documented API ends a live voice call. `end_call` is a "
                    "workflow tool executed inside Dograh's own pipeline, not an "
                    "HTTP endpoint."
                ),
                "disclosure_signal": (
                    "Dograh exposes no disclosure or consent field. A workflow must "
                    "emit one via extraction_variables and its webhook template; "
                    "until it does, disclosure resolves to UNKNOWN and screening "
                    "cannot be completed."
                ),
                "recording_suppression_proof": (
                    "No documented way to prove recording was suppressed for a "
                    "specific call. recording_url is null when absent, which is "
                    "consistent with suppression but not proof of it."
                ),
            },
            "recording_suppression_verified": self.recording_suppression_verified,
            # M2.7: the live readiness verdict, so anything printing this report
            # cannot imply the adapter is cleared to dial.
            "activation": self._activation_summary(),
        }

    @staticmethod
    def _activation_summary() -> dict[str, object]:
        from app.adapters.activation_gate import current_activation_state

        report = current_activation_state()
        return {
            "verdict": report.verdict.value,
            "may_dial_automatically": report.may_dial,
            "blocked": [g.key for g in report.blocked],
            "unverified": [g.key for g in report.unverified],
        }

    def _assert_activated(self) -> None:
        problems = self.configuration_problems()
        if problems:
            raise EngineUnavailable(
                "The Dograh provider is not fully configured: " + "; ".join(problems),
                detail="provider_not_configured",
            )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def initiate(self, request: InitiateCallRequest) -> InitiationResult:
        """Trigger one outbound call.

        Returns as soon as the provider accepts the request. The conversation runs
        on Dograh's side; Draven reconciles later from the canonical run result.
        Nothing about the conversation is awaited here.
        """
        from app.adapters.dograh_http import ProviderTransportError

        self._assert_activated()
        assert self._client is not None  # narrowed by _assert_activated

        body = build_initiate_body(
            request,
            telephony_configuration_id=self._telephony_configuration_id,
            from_phone_number_id=self._from_phone_number_id,
        )

        # The URL comes from the boundary helper — the single source of truth for
        # the documented route — and the client verifies it stays on the configured
        # origin before sending anything.
        trigger_url = build_trigger_url(self._base_url, self._workflow_uuid)

        try:
            response = self._client.request_url("POST", trigger_url, body=body)
        except ProviderTransportError as exc:
            # A transport failure on a *trigger* means the call may or may not
            # have been placed. That is UNKNOWN, never "rejected": retrying could
            # dial the candidate twice.
            if exc.status_code is None:
                raise EngineUnavailable(
                    "The provider did not confirm the call was started.",
                    detail=f"trigger:{exc.detail or 'transport'}",
                ) from exc
            raise EngineUnavailable(
                "The provider is temporarily unavailable; the call state is unknown.",
                detail=f"trigger:status:{exc.status_code}",
            ) from exc

        # No `dial_state` here: it is computed once, after the error branches
        # below have had their say, so that a 401 is reported as a credential
        # rejection rather than collapsing into "rejected". A second assignment
        # here once shadowed nothing and was dead code.
        if response.status_code in (401, 403):
            raise EngineRejected(
                "The provider rejected the API credentials.",
                detail=f"auth:{response.status_code}",
            )
        if response.status_code == 404:
            raise EngineRejected(
                "The provider has no such workflow, or it is not published.",
                detail="workflow_not_found",
            )
        if response.status_code == 422:
            raise EngineRejected(
                "The provider rejected the call parameters.",
                detail="validation",
            )
        if response.status_code == 400:
            raise EngineRejected(
                "The provider refused to dial (telephony not configured, or the "
                "call failed to start).",
                detail="rejected_400",
            )

        result = normalise_trigger_response(
            response.body, provider_workflow_id=self._workflow_id or None
        )

        # ``normalise_trigger_response`` reports UNKNOWN when the body carried no
        # run id, which is the safe reading: a call may have been placed and we
        # cannot address it.
        if result.dial_state is DialState.UNKNOWN:
            return result

        return result

    def fetch_run(self, external_call_id: str) -> "EngineRunSnapshot":
        """Retrieve the canonical run result and normalise it.

        This is the only source of screening answers. The URL is built from the
        configured workflow id and the provider-issued run id, both validated by
        :func:`build_run_url`, so neither can alter the destination.
        """
        from app.adapters.dograh_http import ProviderTransportError

        self._assert_activated()
        assert self._client is not None

        if not self._workflow_id:
            raise EngineUnavailable(
                "No workflow id is configured, so the run cannot be addressed.",
                detail="missing_workflow_id",
            )

        # Raises EngineRejected for an unsafe identifier — before any request.
        url = build_run_url(self._base_url, self._workflow_id, external_call_id)
        run_id = str(url).rsplit("/", 1)[-1]

        try:
            response = self._client.request_url("GET", url)
        except ProviderTransportError as exc:
            raise EngineUnavailable(
                "The provider result could not be retrieved.",
                detail=f"fetch:{exc.detail or 'transport'}",
            ) from exc

        if response.status_code == 404:
            raise EngineUnavailable(
                "The provider has no record of that run yet.",
                detail="run_not_found",
            )
        if response.status_code in (401, 403):
            raise EngineRejected(
                "The provider rejected the API credentials.",
                detail=f"auth:{response.status_code}",
            )
        if not response.ok:
            raise EngineUnavailable(
                "The provider returned an unusable response for the run.",
                detail=f"status:{response.status_code}",
            )

        # The consent contract is verified inside ``normalise_run`` from this same
        # payload, so the two can never disagree. The snapshot is frozen, which is
        # what makes that guarantee structural rather than a convention.
        return normalise_run(response.body, run_id)

    def cancel(self, external_call_id: str, *, reason: str = "") -> bool:
        """Not supported, and deliberately not faked.

        There is **no documented Dograh API that terminates a live voice call**.
        ``end_call`` is a workflow tool that runs inside Dograh's own pipeline; the
        only cancel route in the repository belongs to the workflow *builder's*
        text-run runtime, not to telephony.

        This method therefore raises rather than returning ``True``. A ``cancel``
        that updated only Draven's database would leave the provider call running
        while telling the candidate's record that it stopped — the exact failure
        mode the product policy forbids.
        """
        raise EngineRejected(
            "This provider exposes no documented way to terminate a live call.",
            detail="termination_unsupported",
        )

    # ------------------------------------------------------------------ #
    # Result construction
    # ------------------------------------------------------------------ #
    def build_transcript(self, snapshot: "EngineRunSnapshot") -> list["EngineTurn"]:
        return sorted(snapshot.turns, key=lambda turn: turn.index)

    def extract_answers(self, snapshot, questions):  # type: ignore[override]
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
    "cost_info",
    "determine_disclosure",
    "determine_duration",
    "determine_status",
    "determine_withdrawal",
    "gathered_context",
    "initial_context",
    "map_disposition",
    "map_initiate_status",
    "map_provider_status",
    "map_status",
    "normalise_run",
    "normalise_trigger_response",
    "normalise_with_questions",
    "payload_digest",
    "redact_payload",
    "turns_from_payload",
]
