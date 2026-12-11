"""Fixtures describing Dograh's **documented** run payload.

Why this module exists
----------------------
M2.4 found that the provider boundary had been written against an imagined
response shape: status at the top level, duration at the top level, a transcript
inline as a list. Dograh documents none of those. Every real call would have been
normalised to ``FAILED`` with a zero duration and no turns.

Rather than patch the mapping and hope, M2.5 defines the documented shape **once**
and drives three things through it:

1. the mock adapter, which now returns payloads in this shape so ordinary call
   tests exercise the provider mapping end to end,
2. the fixture tests that pin each documented variation,
3. the transcript-fetch tests, which need a documented ``transcript_url``.

Everything here is inert data plus a pure ``build_*`` function. Nothing opens a
socket, and no value is a real credential — the tokens and hosts are obvious
fakes (``example.invalid`` is reserved by RFC 2606 and can never resolve).

Documented sources (verified 2026-12-10)
----------------------------------------
* ``GET /api/v1/workflow/{workflow_id}/runs/{run_id}`` — run detail. Returns
  ``id``, ``workflow_id``, ``is_completed``, ``cost_info``, ``gathered_context``,
  ``initial_context``, ``transcript_url``, ``recording_url``, and has **no**
  top-level ``call_status``.
* ``gathered_context.call_status`` — ``pending`` | ``in_progress`` |
  ``completed`` | ``failed``.
* ``cost_info.call_duration_seconds`` — duration.
* ``POST /api/v1/public/agent/workflow/{workflow_uuid}`` → ``{status,
  workflow_run_id, workflow_run_name}``.

What is deliberately *absent* from the documented payload
---------------------------------------------------------
There is no AI-disclosure field and no withdrawal field. The fixtures therefore
omit them by default: the honest provider sends neither, and the boundary must
cope. ``with_disclosure`` / ``with_withdrawal`` add them explicitly so the
handling can still be tested — marked in the docstrings as hypothetical
extensions, not claims about Dograh.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

#: Workflow id used by every fixture. An integer, as documented.
FIXTURE_WORKFLOW_ID = 42

#: The Agent UUID a trigger URL is built from. Opaque, *not* an integer —
#: imposing an integer format here is the mistake this constant guards against.
FIXTURE_AGENT_UUID = "6f1e2c3a-9b7d-4e21-8c55-0a1b2c3d4e5f"

#: A second workflow, for proving an identifier cannot be swapped between calls.
FIXTURE_OTHER_WORKFLOW_ID = 99

#: Allowed transcript host used by the fetch tests.
FIXTURE_TRANSCRIPT_HOST = "files.example.invalid"


def make_transcript_url(
    *, run_id: int = 918273, host: str = FIXTURE_TRANSCRIPT_HOST
) -> str:
    """A documented-shaped transcript download URL (a never-resolvable host)."""
    return f"https://{host}/api/v1/public/download/workflow/tok_{run_id}/transcript"


def make_transcript_turns(
    *, questions: int = 3, candidate_answers: Optional[list[str]] = None
) -> list[dict[str, Any]]:
    """A transcript in the shape Dograh returns from the download endpoint.

    Deliberately uses Dograh's speaker spellings (``agent`` / ``user`` / ``system``)
    rather than Draven's (``ai_agent`` / ``candidate``), because the mapping
    between the two is one of the things under test.
    """
    answers = candidate_answers or [
        "I am currently working as a backend engineer.",
        "I have about six years of experience.",
        "I am looking for around twenty lakh rupees.",
    ]

    turns: list[dict[str, Any]] = [
        {
            "index": 0,
            "speaker": "system",
            "text": "Call connected.",
            "at_seconds": 0.0,
        },
        {
            "index": 1,
            "speaker": "agent",
            "text": (
                "Hello, this is an AI assistant calling about your application. "
                "I am not a person. You can ask me to stop at any time. "
                "Is now a good time?"
            ),
            "at_seconds": 1.2,
        },
        {
            "index": 2,
            "speaker": "user",
            "text": "Yes, that is fine.",
            "at_seconds": 6.4,
        },
    ]

    for position in range(questions):
        answer = answers[position % len(answers)]
        turns.append(
            {
                "index": len(turns),
                "speaker": "agent",
                "text": f"Question {position + 1} about your background?",
                "at_seconds": round(10.0 + position * 20, 1),
            }
        )
        turns.append(
            {
                "index": len(turns),
                "speaker": "user",
                "text": answer,
                "at_seconds": round(18.0 + position * 20, 1),
            }
        )

    turns.append(
        {
            "index": len(turns),
            "speaker": "agent",
            "text": "Thank you. Goodbye.",
            "at_seconds": 95.0,
        }
    )
    return turns


def build_run_payload(
    *,
    run_id: int = 918273,
    status: str = "completed",
    workflow_id: int = FIXTURE_WORKFLOW_ID,
    duration_seconds: float = 412,
    gathered: Optional[Mapping[str, Any]] = None,
    is_completed: bool = True,
    draven_call_id: Optional[int] = 1,
    transcript_url: Optional[str] = None,
    include_cost_info: bool = True,
    include_gathered_context: bool = True,
) -> dict[str, Any]:
    """Build a run-details payload in the documented shape.

    Defaults describe a **successful screening**. Every field named in the
    documentation that matters to Draven is present, and the fields Draven used
    to read (top-level ``call_status``, ``call_duration_seconds``, inline
    ``transcript``) are deliberately **not** — that absence is the regression
    this whole milestone is about.
    """
    payload: dict[str, Any] = {
        "id": run_id,
        "workflow_id": workflow_id,
        "name": f"Screening run {run_id}",
        "mode": "outbound",
        "created_at": "2026-12-10T09:30:00Z",
        "is_completed": is_completed,
        "definition_id": 7,
        "call_type": "outbound",
        "workflow_name": "Draven Screening",
        "version_number": 3,
        "recording_url": None,
        "transcript_url": (
            transcript_url if transcript_url is not None else make_transcript_url(run_id=run_id)
        ),
        "initial_context": {
            "draven_call_id": draven_call_id,
            "candidate_first_name": "Asha",
            "job_title": "Backend Engineer",
            "question_keys": [],
        },
        "logs": {},
        "annotations": {},
    }

    if include_gathered_context:
        payload["gathered_context"] = (
            dict(gathered) if gathered is not None else {
                "call_status": status,
                "call_disposition": "screening_completed",
                "mapped_call_disposition": "screening_completed",
                # No ``ai_disclosure_status``: Dograh documents none, and that
                # absence is precisely what the boundary must read as UNKNOWN.
                # Use ``with_disclosure(build_run_payload())`` when a test wants
                # a payload that does carry the signal.
                "current_employment_status": "Employed, actively looking.",
                "total_experience": "About six years.",
                "expected_ctc": "Around twenty lakh rupees.",
            }
        )
        if gathered is None:
            payload["gathered_context"]["call_status"] = status
    if include_cost_info:
        payload["cost_info"] = {
            "call_duration_seconds": duration_seconds,
            "total_cost": 0.0143,
            "breakdown": {},
        }

    return payload


def with_disclosure(
    payload: Mapping[str, Any], status: str = "disclosed"
) -> dict[str, Any]:
    """Return a copy with a disclosure field added.

    **Hypothetical.** Dograh's documented payload has no disclosure field. This
    helper exists so the fail-closed behaviour can be tested against a provider
    that *does* send one (a future Dograh workflow, or a different engine). Using
    it is not a claim that Dograh sends this today.
    """
    copy = dict(payload)
    gathered = dict(copy.get("gathered_context") or {})
    gathered["ai_disclosure_status"] = status
    copy["gathered_context"] = gathered
    return copy


def with_withdrawal(
    payload: Mapping[str, Any], *, flag: str = "ai_permission_withdrawn"
) -> dict[str, Any]:
    """Return a copy carrying an explicit withdrawal signal.

    **Hypothetical**, exactly as :func:`with_disclosure`. The design note in
    ``M2_5_CONSENT_WITHDRAWAL_DESIGN.md`` records that no such field is
    documented today, which is why live withdrawal detection is a blocker rather
    than a feature.
    """
    copy = dict(payload)
    copy[flag] = True
    return copy


def build_trigger_response(
    *,
    run_id: int = 918273,
    status: str = "initiated",
    name: str = "Screening run 918273",
) -> dict[str, Any]:
    """The documented ``TriggerCallResponse``: status + integer run id + name."""
    return {
        "status": status,
        "workflow_run_id": run_id,
        "workflow_run_name": name,
    }


def build_transcript_document(turns: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """The body served by the transcript download endpoint."""
    return {
        "transcript": turns if turns is not None else make_transcript_turns(),
    }


__all__ = [
    "FIXTURE_AGENT_UUID",
    "FIXTURE_OTHER_WORKFLOW_ID",
    "FIXTURE_TRANSCRIPT_HOST",
    "FIXTURE_WORKFLOW_ID",
    "build_run_payload",
    "build_transcript_document",
    "build_trigger_response",
    "make_transcript_turns",
    "make_transcript_url",
    "with_disclosure",
    "with_withdrawal",
]
