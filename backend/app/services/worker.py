"""Durable call worker.

Consumes :class:`CallJob` rows and drives calls forward. Runs as a thread inside
the API process (``main.py``), so a local development setup needs no second
command — but because the *work* lives in the database rather than in the thread,
the guarantee that matters holds: **a job queued before a restart is executed
after it.**

The worker does only four things:

1. Claim a due job (atomically, via ``services.call_jobs.claim_next``).
2. Check the call is still actionable (it may have been cancelled while queued).
3. Do the work: dial through the adapter and reconcile the canonical result.
4. Record success or a retryable failure.

It never runs a conversation inside an HTTP request, and it never reads screening
answers out of anything but ``adapter.fetch_run``.

Crash safety
------------
Every step commits. If the process dies between claiming and finishing, the job
is left ``claimed`` with an old ``locked_at``; ``claim_next`` reclaims it after
``CALL_JOB_STALE_CLAIM_SECONDS``. That is why a restart resumes work rather than
losing it.
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import (
    DialState,
    EngineRejected,
    EngineUnavailable,
    InitiateCallRequest,
)
from app.adapters.transcript_fetch import DEFAULT_TLS_PORTS
from app.config import settings
from app.db import session_scope
from app.domain_enums import (
    AiDisclosureStatus,
    CallJobKind,
    CallStatus,
    ReconciliationState,
)
from app.models import Application, Call
from app.services import call_jobs as job_service, call_lifecycle, extraction, reconciliation
from app.services.audit import record_audit

logger = logging.getLogger("draven.worker")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CallWorker:
    """Polls the durable queue and executes jobs."""

    def __init__(
        self,
        *,
        adapter=None,
        worker_id: Optional[str] = None,
        transcript_fetch_enabled: Optional[bool] = None,
        transcript_allowed_hosts: Optional[Sequence[str]] = None,
        transcript_fetch=None,
        transcript_allowed_ports: Optional[Sequence[Optional[int]]] = None,
    ) -> None:
        self._adapter = adapter
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"

        # Transcript retrieval is configured from settings by default. The
        # overrides exist so a test can exercise the real transport against a
        # local fixture server without changing global settings for the whole
        # process. None means "use settings".
        self._transcript_fetch_enabled = transcript_fetch_enabled
        self._transcript_allowed_hosts = transcript_allowed_hosts
        self._transcript_fetch = transcript_fetch
        self._transcript_allowed_ports = transcript_allowed_ports
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ #
    # Adapter
    # ------------------------------------------------------------------ #
    @property
    def adapter(self):
        if self._adapter is None:
            from app.adapters.mock_dograh import get_call_adapter

            self._adapter = get_call_adapter()
        return self._adapter

    # ------------------------------------------------------------------ #
    # Single job
    # ------------------------------------------------------------------ #
    def execute_one(self, db: Session, job) -> bool:
        """Execute one claimed job. Returns True when it succeeded.

        Caller owns the transaction. Use :meth:`run_once` for the common
        claim-and-commit loop.
        """
        call = db.get(Call, job.call_id)
        if call is None:
            job_service.mark_cancelled(db, job, reason="The call no longer exists.")
            return False

        # The call may have moved on while the job sat in the queue.
        if not call_lifecycle.is_active(call.call_status):
            job_service.mark_cancelled(
                db, job, reason=f"Call is no longer active ({call.call_status})."
            )
            return True

        job_service.mark_running(db, job)

        try:
            if job.kind == CallJobKind.DIAL.value:
                return self._execute_dial(db, job, call)
            if job.kind == CallJobKind.RECONCILE.value:
                return self._execute_reconcile(db, job, call)
            job_service.mark_failed(
                db, job, error=f"Unknown job kind {job.kind!r}", retryable=False
            )
            return False
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Unhandled worker error for job %s", job.id)
            job_service.mark_failed(db, job, error=f"unexpected: {exc}", retryable=True)
            return False

    # ------------------------------------------------------------------ #
    # Dial
    # ------------------------------------------------------------------ #
    def _execute_dial(self, db: Session, job, call: Call) -> bool:
        """Place the call, then reconcile its canonical result."""
        # A dial job can be re-claimed for two very different reasons, and they
        # must be handled differently:
        #
        #   (a) the provider refused, or the transport failed before the request
        #       arrived — nobody was rung, so dialling again is correct;
        #   (b) a previous attempt already dialled — the candidate may be on the
        #       phone right now, so dialling again would ring them twice. That is a
        #       real harm and it leaves no trace except a confused candidate.
        #
        # ``external_call_id`` is written only after the provider confirms a dial,
        # so it identifies case (b) precisely. ``dial_may_have_happened`` covers the
        # residual case where the request may have arrived but no run id came back.
        already_dialled = bool(call.external_call_id) or bool(call.dial_may_have_happened)

        if already_dialled:
            record_audit(
                db,
                entity_type="call",
                entity_id=call.id,
                action="call.dial_suppressed",
                change_summary={
                    "reason": {
                        "from": None,
                        "to": (
                            "This call was already dialled. Refusing to dial again; "
                            "resuming reconciliation instead."
                        ),
                    },
                    "attempts": {"from": None, "to": call.attempts},
                    "run_id_present": {
                        "from": None,
                        "to": bool(call.external_call_id),
                    },
                },
                entity_label=f"call {call.id}",
                actor=self.worker_id,
            )
            job_service.mark_cancelled(
                db, job, reason="A prior attempt already dialled; not re-dialling."
            )
            if call.external_call_id:
                job_service.enqueue_call_job(db, call.id, kind=CallJobKind.RECONCILE)
            return True

        application = db.get(Application, call.application_id)
        if application is None:
            job_service.mark_failed(
                db, job, error="The application no longer exists.", retryable=False
            )
            return False

        questions = extraction.question_payloads(db, application.job_id)

        # The call is already past CONNECT in this simulation, so move straight
        # through the pre-connect states to leave an honest lifecycle trail.
        for state, reason in (
            (CallStatus.INITIATING, "The worker is placing the call."),
            (CallStatus.RINGING, "The provider is dialling the candidate."),
        ):
            call_lifecycle.decide(call.call_status, state)
            if call_lifecycle.is_active(call.call_status):
                reconciliation.transition_call(
                    db, call, state, source="worker", reason=reason
                )

        call.attempts = (call.attempts or 0) + 1

        # Load the candidate and vacancy explicitly. ``Call`` has a ``candidate``
        # relationship but no vacancy shortcut, and a lazy load inside the worker
        # thread would be easy to get wrong.
        #
        # NB: the vacancy is deliberately NOT named ``job``. ``job`` already means
        # the CallJob being executed in this method, and shadowing it silently
        # passed a vacancy to ``mark_failed``.
        from app.models import Candidate, Job as Vacancy

        candidate = db.get(Candidate, call.candidate_id)
        vacancy = db.get(Vacancy, application.job_id)

        full_name = candidate.full_name if candidate is not None else ""
        first_name = full_name.split()[0] if full_name.strip() else "there"

        # ---- Pre-consent gate preparation (M3.1) -------------------- #
        #
        # The gate secret must exist *before* the dial, because Vobiz fetches the
        # consent prompt the instant the candidate answers and can post the DTMF
        # decision before ``initiate`` has even returned. Persisting it here, and
        # committing before dialling, closes that window: an unmatched callback is
        # refused rather than accepted against a missing secret.
        gate_secret = ""
        if getattr(self.adapter, "name", "") == "vobiz":
            from app.services import consent_gate_vobiz as gate

            gate_secret = gate.new_call_secret()
            gate.store_call_secret(call, gate_secret)
            db.commit()

        request = InitiateCallRequest(
            draven_call_id=call.id,
            candidate_first_name=first_name,
            candidate_phone=candidate.phone_number if candidate is not None else "",
            job_title=vacancy.title if vacancy is not None else "",
            questions=questions,
            # Recording is disabled for all of M2 and M3.
            recording_permitted=False,
            consent_gate_secret=gate_secret,
        )

        try:
            result = self.adapter.initiate(request)
        except EngineRejected as exc:
            job_service.mark_failed(db, job, error=str(exc), retryable=False)
            self._fail_call(
                db,
                call,
                status=CallStatus.FAILED,
                reason=f"The provider refused the call: {exc}",
                source="worker",
            )
            return False
        except EngineUnavailable as exc:
            # The request may have been received. Do NOT retry a dial blindly;
            # leave the call active for reconciliation to settle.
            call.dial_may_have_happened = True
            call.reconciliation_state = ReconciliationState.PENDING.value
            job_service.mark_failed(db, job, error=str(exc), retryable=True)
            record_audit(
                db,
                entity_type="call",
                entity_id=call.id,
                action="call.dial_unknown",
                change_summary={
                    "reason": {
                        "from": None,
                        "to": "The provider did not confirm the dial; awaiting reconciliation.",
                    }
                },
                entity_label=f"call {call.id}",
                actor=self.worker_id,
            )
            return False
        except Exception as exc:  # noqa: BLE001 - mark the job failed, never crash the worker
            job_service.mark_failed(db, job, error=str(exc), retryable=True)
            return False

        # ---- Provider accepted. Persist the run id immediately. --------
        #
        # Note what is *not* written here: ``ai_disclosure_status``. A dial being
        # accepted says nothing about whether the candidate was told they are
        # speaking to an AI. M2.4 set ``DISCLOSED`` at this point, which meant the
        # ledger asserted an event nobody had observed and no provider had
        # reported. Disclosure is now recorded only from the canonical result,
        # and an absent signal stays ``UNKNOWN`` (fail closed).
        call.external_call_id = result.external_call_id
        call.call_status = CallStatus.IN_PROGRESS.value
        call.ai_disclosure_status = AiDisclosureStatus.PENDING.value
        call.reconciliation_state = ReconciliationState.PENDING.value
        if result.provider_workflow_id:
            # Needed to address the documented run-details route later.
            call.provider_workflow_id = result.provider_workflow_id
        db.flush()

        record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.dialled",
            change_summary={
                "call_status": {"from": None, "to": call.call_status},
                "provider_status": {"from": None, "to": result.provider_status},
                "dial_state": {"from": None, "to": result.dial_state.value},
                "attempt": {"from": None, "to": call.attempts},
                "provider_workflow_id": {
                    "from": None,
                    "to": result.provider_workflow_id,
                },
            },
            entity_label=f"call {call.id}",
            actor=self.worker_id,
        )

        if result.dial_state is DialState.UNKNOWN or not result.external_call_id:
            call.dial_may_have_happened = True
            call.reconciliation_state = ReconciliationState.PENDING.value
            job_service.mark_failed(
                db, job, error="The dial was not confirmed.", retryable=True
            )
            return False

        # ---- Reconcile the canonical result. --------------------------
        outcome = reconciliation.reconcile_call(
            db,
            self.adapter,
            call,
            expected_run_id=result.external_call_id,
            source="worker",
            actor=self.worker_id,
            **self._transcript_options(),
        )

        if outcome.applied:
            job_service.mark_succeeded(db, job)
            return True

        if outcome.retryable:
            job_service.mark_failed(db, job, error=outcome.reason, retryable=True)
            return False

        # Nothing to apply and not retryable: the call is already settled.
        job_service.mark_succeeded(db, job)
        return True

    # ------------------------------------------------------------------ #
    # Reconcile
    # ------------------------------------------------------------------ #
    def _transcript_options(self) -> dict:
        """Retrieval settings for a reconcile call.

        Both reconcile paths — the one right after a dial and the one driven by a
        webhook job — must pass the same options. They were wired separately at
        first and drifted, which meant a webhook-triggered reconciliation silently
        ignored transcript retrieval. One resolver removes that class of bug.
        """
        return {
            "transcript_fetch_enabled": (
                settings.transcript_fetch_enabled
                if self._transcript_fetch_enabled is None
                else self._transcript_fetch_enabled
            ),
            "transcript_allowed_hosts": (
                settings.transcript_allowed_hosts
                if self._transcript_allowed_hosts is None
                else self._transcript_allowed_hosts
            ),
            "transcript_fetch": self._transcript_fetch,
            "transcript_allowed_ports": (
                DEFAULT_TLS_PORTS
                if self._transcript_allowed_ports is None
                else self._transcript_allowed_ports
            ),
        }

    def _execute_reconcile(self, db: Session, job, call: Call) -> bool:
        outcome = reconciliation.reconcile_call(
            db,
            self.adapter,
            call,
            source="reconciler",
            actor=self.worker_id,
            **self._transcript_options(),
        )
        if outcome.applied:
            job_service.mark_succeeded(db, job)
            return True
        if outcome.retryable:
            job_service.mark_failed(db, job, error=outcome.reason, retryable=True)
            return False
        job_service.mark_succeeded(db, job)
        return True

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _fail_call(
        self, db: Session, call: Call, *, status: CallStatus, reason: str, source: str
    ) -> None:
        if not call_lifecycle.is_active(call.call_status):
            return
        reconciliation.transition_call(
            db, call, status, source=source, reason=reason
        )
        call.failure_reason = reason
        call.termination_detail = reason
        call.finished_at = _utcnow()
        db.flush()
        record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="call.failed",
            change_summary={
                "call_status": {"from": None, "to": call.call_status},
                "reason": {"from": None, "to": reason},
            },
            entity_label=f"call {call.id}",
            actor=self.worker_id,
        )

    # ------------------------------------------------------------------ #
    # Loop
    # ------------------------------------------------------------------ #
    def run_once(self) -> bool:
        """Claim and execute at most one job. Returns True if work was done."""
        with session_scope() as db:
            job = job_service.claim_next(db, worker_id=self.worker_id)
            if job is None:
                return False
            self.execute_one(db, job)
            return True

    def drain(self, *, max_jobs: int = 100) -> int:
        """Execute jobs until the queue is empty or a cap is reached.

        Used by tests and by the restart-recovery path, where the point is to
        prove that queued work is executed rather than to run forever.
        """
        processed = 0
        while processed < max_jobs:
            if not self.run_once():
                break
            processed += 1
        return processed

    # ------------------------------------------------------------------ #
    # Thread lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        """Start the background polling thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="draven-call-worker", daemon=True
        )
        self._thread.start()
        logger.info("Call worker %s started", self.worker_id)

    def stop(self, *, timeout: float = 5.0) -> None:
        """Signal the thread to stop and wait briefly for it."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        logger.info("Call worker %s stopped", self.worker_id)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                did_work = self.run_once()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Worker loop error; continuing")
                did_work = False

            # Poll quickly when busy, idle more slowly when empty.
            self._stop.wait(0.01 if did_work else settings.call_worker_poll_seconds)


# --------------------------------------------------------------------- #
# Recovery and sweeps
# --------------------------------------------------------------------- #
def recover_after_restart(db: Session) -> dict:
    """Re-queue calls that were left mid-flight by a process that stopped.

    A call in a non-terminal state with no outstanding job is stranded: nothing
    will ever move it. This re-queues the reconcile work so the canonical result
    is fetched again. It is the concrete mechanism behind "a call survives an
    application restart".
    """
    outstanding = set(job_service.active_call_ids(db))
    active = call_lifecycle.active_states()

    stranded = db.scalars(
        select(Call).where(
            Call.call_status.in_(active),
            Call.reconciled_at.is_(None),
        )
    ).all()

    recovered: list[int] = []
    for call in stranded:
        if call.id in outstanding:
            continue
        if not call.external_call_id:
            # Never dialled. Re-queue the dial itself.
            job_service.enqueue_call_job(db, call.id, kind=CallJobKind.DIAL)
            recovered.append(call.id)
            continue
        job_service.enqueue_call_job(db, call.id, kind=CallJobKind.RECONCILE)
        recovered.append(call.id)

    if recovered:
        db.flush()
        logger.warning("Re-queued %s stranded call(s) after restart", len(recovered))

    record_audit(
        db,
        entity_type="system",
        entity_id=0,
        action="worker.recovery",
        change_summary={
            "stranded": {"from": None, "to": len(stranded)},
            "requeued": {"from": None, "to": len(recovered)},
        },
        entity_label="startup",
        actor="worker",
    )
    db.flush()
    return {"stranded": len(stranded), "requeued": len(recovered), "call_ids": recovered}


def sweep_stalled_calls(db: Session, *, limit: int = 50) -> list[int]:
    """Fail active calls that have shown no progress for too long."""
    failed: list[int] = []
    for call in reconciliation.calls_awaiting_reconciliation(db, limit=limit):
        result = reconciliation.apply_stall_timeout(
            db, call, timeout_seconds=settings.call_stall_timeout_seconds
        )
        if result is not None and result.applied:
            failed.append(call.id)
    return failed


#: Process-wide worker used by ``main.py`` and the tests.
_default_worker: Optional[CallWorker] = None


def get_worker() -> CallWorker:
    global _default_worker
    if _default_worker is None:
        _default_worker = CallWorker()
    return _default_worker


def reset_worker() -> None:
    """Stop and drop the process-wide worker. Test helper."""
    global _default_worker
    if _default_worker is not None:
        _default_worker.stop()
    _default_worker = None


__all__ = [
    "CallWorker",
    "get_worker",
    "recover_after_restart",
    "reset_worker",
    "sweep_stalled_calls",
]
