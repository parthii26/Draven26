"""Durable, database-backed call work queue.

Why not ``BackgroundTasks``
---------------------------
FastAPI's ``BackgroundTasks`` runs after the response, inside the web process.
If the process stops — a crash, a restart, a redeploy, a laptop lid — the task
is gone and the call is stuck forever with no record that anything was owed.

This module keeps the work in a table instead. The consequence is that:

* a job queued before a restart is picked up after it,
* two workers cannot claim the same job,
* a job abandoned by a crashed worker is reclaimable after a stale-claim window,
* attempts, backoff and dead-lettering are inspectable columns, not log lines.

Claiming without a broker
-------------------------
``claim_next`` issues a single conditional ``UPDATE ... WHERE state='pending'``.
The database decides the winner: exactly one concurrent claimer sees
``rowcount == 1``. This is an atomic test-and-set, so no mutual-exclusion
primitive of our own is needed, and the same code works on SQLite and
PostgreSQL.

Retry policy
------------
Transient failures back off exponentially (``base * 2**attempts``, capped).
When attempts exceed ``max_attempts`` the job moves to ``DEAD_LETTER`` and the
call is failed with a stated reason — never silently retried forever.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Sequence

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.domain_enums import CallJobKind, CallJobState
from app.models import Call, CallJob

logger = logging.getLogger("draven.jobs")

#: Ceiling on exponential backoff, so a dead provider does not push a retry out
#: to an absurd horizon.
MAX_BACKOFF_SECONDS = 300


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite returns naive datetimes; compare them as UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def backoff_seconds(attempts: int) -> int:
    """Delay before the next attempt. Attempt 1 → 2s, 2 → 4s, 3 → 8s …"""
    return min(MAX_BACKOFF_SECONDS, 2 * (2 ** max(0, attempts - 1)))


# --------------------------------------------------------------------- #
# Enqueueing
# --------------------------------------------------------------------- #
def enqueue_call_job(
    db: Session,
    call_id: int,
    *,
    kind: CallJobKind = CallJobKind.DIAL,
    max_attempts: Optional[int] = None,
    available_at: Optional[datetime] = None,
) -> CallJob:
    """Queue work for a call. Idempotent per ``(call_id, kind)``.

    A second request for the same work returns the existing job rather than
    creating a competing dialler. That uniqueness is enforced by a database
    index, so it holds even under concurrent requests.
    """
    existing = db.scalars(
        select(CallJob).where(CallJob.call_id == call_id, CallJob.kind == kind.value)
    ).first()
    if existing is not None:
        return existing

    job = CallJob(
        call_id=call_id,
        kind=kind.value,
        state=CallJobState.PENDING.value,
        available_at=available_at or _utcnow(),
        attempts=0,
        max_attempts=max_attempts or settings.call_job_max_attempts,
    )
    db.add(job)
    db.flush()
    logger.info("Queued %s job %s for call %s", kind.value, job.id, call_id)
    return job


# --------------------------------------------------------------------- #
# Claiming
# --------------------------------------------------------------------- #
def _reclaim_stale(db: Session) -> int:
    """Return abandoned claims to the queue.

    A worker that crashed mid-claim leaves ``state='claimed'`` with an old
    ``locked_at``. Without this, that call would never be retried.
    """
    cutoff = _utcnow() - timedelta(seconds=settings.call_job_stale_claim_seconds)
    stale = db.scalars(
        select(CallJob).where(
            CallJob.state.in_(
                [CallJobState.CLAIMED.value, CallJobState.RUNNING.value]
            )
        )
    ).all()

    reclaimed = 0
    for job in stale:
        locked_at = _as_aware(job.locked_at)
        if locked_at is None or locked_at < cutoff:
            job.state = CallJobState.PENDING.value
            job.locked_by = None
            job.locked_at = None
            job.last_error = "Reclaimed after a stale claim (worker did not finish)."
            reclaimed += 1

    if reclaimed:
        db.flush()
        logger.warning("Reclaimed %s stale call job(s)", reclaimed)
    return reclaimed


def claim_next(
    db: Session,
    *,
    worker_id: Optional[str] = None,
    kinds: Sequence[CallJobKind] = (CallJobKind.DIAL, CallJobKind.RECONCILE),
) -> Optional[CallJob]:
    """Atomically claim one due job, or return ``None``.

    Safe to call concurrently: the conditional UPDATE guarantees a single
    winner.
    """
    _reclaim_stale(db)
    worker = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    now = _utcnow()

    while True:
        candidate = db.scalars(
            select(CallJob)
            .where(
                CallJob.state == CallJobState.PENDING.value,
                CallJob.available_at <= now,
                CallJob.kind.in_([k.value for k in kinds]),
            )
            .order_by(CallJob.available_at, CallJob.id)
            .limit(1)
        ).first()

        if candidate is None:
            return None

        result = db.execute(
            update(CallJob)
            .where(
                CallJob.id == candidate.id,
                CallJob.state == CallJobState.PENDING.value,
            )
            .values(
                state=CallJobState.CLAIMED.value,
                locked_by=worker,
                locked_at=now,
            )
        )

        if result.rowcount == 1:
            db.flush()
            db.refresh(candidate)
            logger.debug("Worker %s claimed job %s", worker, candidate.id)
            return candidate

        # Another worker won the race. Try the next due job.
        db.expire_all()


def mark_running(db: Session, job: CallJob) -> None:
    job.state = CallJobState.RUNNING.value
    db.flush()


def mark_succeeded(db: Session, job: CallJob) -> None:
    job.state = CallJobState.SUCCEEDED.value
    job.finished_at = _utcnow()
    job.locked_by = None
    job.last_error = None
    db.flush()


def mark_failed(
    db: Session,
    job: CallJob,
    *,
    error: str,
    retryable: bool = True,
) -> bool:
    """Record a failure. Returns True when the job will be retried.

    A non-retryable failure, or one that exhausts ``max_attempts``, is
    dead-lettered so it stops consuming worker time and becomes visible to an
    operator.
    """
    job.attempts = (job.attempts or 0) + 1
    job.last_error = error[:2000]

    if not retryable or job.attempts >= job.max_attempts:
        job.state = CallJobState.DEAD_LETTER.value
        job.finished_at = _utcnow()
        job.locked_by = None
        db.flush()
        logger.error(
            "Job %s dead-lettered after %s attempt(s): %s", job.id, job.attempts, error
        )
        return False

    job.state = CallJobState.PENDING.value
    job.locked_by = None
    job.locked_at = None
    job.available_at = _utcnow() + timedelta(seconds=backoff_seconds(job.attempts))
    db.flush()
    logger.warning(
        "Job %s failed (attempt %s/%s), retrying in %ss: %s",
        job.id,
        job.attempts,
        job.max_attempts,
        backoff_seconds(job.attempts),
        error,
    )
    return True


def mark_cancelled(db: Session, job: CallJob, *, reason: str = "") -> None:
    job.state = CallJobState.CANCELLED.value
    job.finished_at = _utcnow()
    job.locked_by = None
    job.last_error = reason[:2000] or None
    db.flush()


def release(db: Session, job: CallJob) -> None:
    """Return a claimed job to the queue without counting an attempt.

    Used when a worker claims a job and then finds the call is no longer
    actionable (for example it was cancelled between queueing and claiming).
    """
    job.state = CallJobState.PENDING.value
    job.locked_by = None
    job.locked_at = None
    db.flush()


def cancel_jobs_for_call(db: Session, call_id: int, *, reason: str = "") -> int:
    """Cancel every outstanding job for a call. Returns how many were cancelled."""
    jobs = db.scalars(
        select(CallJob).where(
            CallJob.call_id == call_id,
            CallJob.state.in_(
                [
                    CallJobState.PENDING.value,
                    CallJobState.CLAIMED.value,
                    CallJobState.RUNNING.value,
                ]
            ),
        )
    ).all()
    for job in jobs:
        mark_cancelled(db, job, reason=reason)
    return len(jobs)


# --------------------------------------------------------------------- #
# Inspection
# --------------------------------------------------------------------- #
def jobs_for_call(db: Session, call_id: int) -> list[CallJob]:
    return list(
        db.scalars(
            select(CallJob).where(CallJob.call_id == call_id).order_by(CallJob.id)
        ).all()
    )


def queue_depth(db: Session) -> dict[str, int]:
    """Counts by state, for the health endpoint and the operator view."""
    counts: dict[str, int] = {}
    for state in CallJobState:
        counts[state.value] = 0
    for job in db.scalars(select(CallJob)).all():
        counts[job.state] = counts.get(job.state, 0) + 1
    return counts


def due_job_count(db: Session) -> int:
    now = _utcnow()
    return len(
        db.scalars(
            select(CallJob).where(
                CallJob.state == CallJobState.PENDING.value,
                CallJob.available_at <= now,
            )
        ).all()
    )


def jobs_for_calls(db: Session, call_ids: Iterable[int]) -> dict[int, list[CallJob]]:
    """Batch lookup, so a list view does not issue N queries."""
    ids = list(call_ids)
    if not ids:
        return {}
    rows = db.scalars(select(CallJob).where(CallJob.call_id.in_(ids))).all()
    grouped: dict[int, list[CallJob]] = {call_id: [] for call_id in ids}
    for job in rows:
        grouped.setdefault(job.call_id, []).append(job)
    return grouped


def active_call_ids(db: Session) -> list[int]:
    """Calls whose most recent dial job has not reached a terminal job state."""
    rows = db.scalars(
        select(CallJob).where(
            CallJob.kind == CallJobKind.DIAL.value,
            CallJob.state.in_(
                [
                    CallJobState.PENDING.value,
                    CallJobState.CLAIMED.value,
                    CallJobState.RUNNING.value,
                ]
            ),
        )
    ).all()
    return sorted({job.call_id for job in rows})


__all__ = [
    "backoff_seconds",
    "cancel_jobs_for_call",
    "claim_next",
    "due_job_count",
    "enqueue_call_job",
    "jobs_for_call",
    "jobs_for_calls",
    "mark_cancelled",
    "mark_failed",
    "mark_running",
    "mark_succeeded",
    "queue_depth",
    "release",
]
