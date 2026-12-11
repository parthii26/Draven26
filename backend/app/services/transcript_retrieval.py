"""Transcript retrieval as the reconciliation path actually uses it.

Why this module exists
----------------------
:mod:`app.adapters.transcript_fetch` knows how to retrieve a document *safely*,
but it deliberately knows nothing about Draven's settings, its database, or when
a fetch is appropriate. This module is that policy layer, and keeping it separate
is what makes the security rules testable in isolation.

The rule it enforces
--------------------
A transcript is fetched **only** from the canonical run result, and only when all
of the following hold:

1. Retrieval is enabled in configuration (``transcript_fetch_enabled``).
2. An allow-list is configured. An empty list fetches nothing, ever.
3. The canonical result carries a ``transcript_url``.
4. That URL passes :func:`transcript_fetch.fetch_transcript`, which is where every
   structural and network-level rule lives.

A URL that arrives in a notification body is never consulted. The webhook handler
only ever enqueues a job; the reconciler fetches the canonical result itself and
reads the URL from *that*.

Failure policy
--------------
A retrieval failure must not destroy a reconciliation. The call still has a
status, a duration and a disclosure result; only the conversation is missing. So:
the result is recorded on the call (``transcript_state``, ``failure_reason``) and
reported to the caller, which decides whether to retry. A **security rejection**
is never retried — the URL will not improve — while a transient transport failure
is left to the reconciler's existing retry/backoff.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional, Sequence

from app.adapters import transcript_fetch
from app.adapters.base import EngineRunSnapshot
from app.adapters.transcript_fetch import (
    TranscriptFetchError,
    TranscriptFetchFailed,
    TranscriptUrlRejected,
    fetch_transcript,
)

logger = logging.getLogger("draven.transcript_fetch_service")


@dataclass
class RetrievalOutcome:
    """What happened when the reconciler tried to retrieve a transcript."""

    #: ``skipped`` (no attempt made), ``retrieved``, or ``failed``.
    state: str = "skipped"
    turns: list = field(default_factory=list)
    #: Machine-readable reason. Never contains the URL: it carries a token.
    detail: str = ""
    #: Human-readable, safe to show. Also never contains the URL.
    message: str = ""
    #: Whether the caller should retry reconciliation.
    retryable: bool = False
    attempts: int = 0

    @property
    def retrieved(self) -> bool:
        return self.state == "retrieved"


def retrieve_transcript(
    snapshot: EngineRunSnapshot,
    *,
    enabled: bool,
    allowed_hosts: Sequence[str],
    fetch=None,
    allowed_ports: Sequence[Optional[int]] = transcript_fetch.DEFAULT_TLS_PORTS,
) -> RetrievalOutcome:
    """Retrieve a transcript for ``snapshot`` if policy permits.

    ``fetch`` is injectable so tests can drive the real code with a recording
    transport. When omitted, the standard-library HTTPS transport is used — never
    an unguarded one.
    """
    # Inline turns already satisfy the requirement. Fetching a URL as well would
    # add an SSRF surface for no benefit, so this is a legitimate "nothing to do".
    if snapshot.turns:
        return RetrievalOutcome(
            state="skipped",
            detail="inline_turns",
            message="The provider inlined the transcript; no fetch was needed.",
        )

    if not enabled:
        return RetrievalOutcome(
            state="skipped", detail="disabled", message="Transcript retrieval is disabled."
        )

    url = (snapshot.transcript_url or "").strip()
    if not url:
        return RetrievalOutcome(
            state="skipped",
            detail="no_url",
            message="The provider result carried no transcript location.",
        )

    hosts = [str(host) for host in (allowed_hosts or ()) if str(host).strip()]
    if not hosts:
        # Retrieval enabled but nothing allowed. This is a misconfiguration, and
        # the safe reading of a misconfiguration is "do not fetch".
        logger.warning(
            "Transcript retrieval is enabled but no host is allow-listed; refusing"
        )
        return RetrievalOutcome(
            state="skipped",
            detail="allow_list_empty",
            message="No transcript host is allow-listed, so nothing was retrieved.",
        )

    transport = fetch or transcript_fetch.make_http_fetch()

    try:
        result = fetch_transcript(
            url, allowed_hosts=hosts, fetch=transport, allowed_ports=allowed_ports
        )
    except TranscriptUrlRejected as exc:
        # A security rejection. Never retryable: the same URL will be rejected
        # again, and retrying would turn a blocked SSRF attempt into an alert
        # storm that hides the real signal.
        logger.warning("Transcript URL rejected (%s)", exc.detail)
        return RetrievalOutcome(
            state="failed",
            detail=f"rejected:{exc.detail}",
            message=str(exc),
            retryable=False,
        )
    except TranscriptFetchFailed as exc:
        logger.warning("Transcript fetch failed (%s, retryable=%s)", exc.detail, exc.retryable)
        return RetrievalOutcome(
            state="failed",
            detail=f"failed:{exc.detail}",
            message=str(exc),
            retryable=exc.retryable,
        )
    except TranscriptFetchError as exc:  # pragma: no cover - defensive
        return RetrievalOutcome(
            state="failed",
            detail="error",
            message="The transcript could not be retrieved.",
            retryable=False,
        )

    return RetrievalOutcome(
        state="retrieved",
        turns=list(result.turns),
        detail="ok",
        message=f"Retrieved {len(result.turns)} transcript turn(s).",
        attempts=result.attempts,
    )


def should_use_fetch(snapshot: EngineRunSnapshot) -> bool:
    """True when the canonical result offers a URL and no inline turns.

    Inline turns win. A provider that inlines its transcript has already given us
    the data; making a second network call for it would add an SSRF surface for
    nothing.
    """
    return bool((snapshot.transcript_url or "").strip()) and not snapshot.turns


__all__ = ["RetrievalOutcome", "retrieve_transcript", "should_use_fetch"]
