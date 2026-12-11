"""Inbound provider notification ingestion.

The rule this module exists to enforce
-------------------------------------
**A notification is evidence that something happened, never an authoritative
result.** Nothing here reads a screening answer out of a request body. The body
is stored verbatim for forensics, a reconciliation job is queued, and the actual
result is fetched through the authenticated provider API by
``services.reconciliation``.

Consequences of that rule, made concrete below
----------------------------------------------
* A **forged** payload cannot fabricate a screening answer, a call status or an
  outcome: the worst it can do is cause a lookup whose real content Draven then
  uses.
* A **replayed** payload cannot apply anything twice: ``UNIQUE(provider,
  event_key)`` makes the second delivery a no-op recorded as ``DUPLICATE``.
* An **unauthenticated** payload is stored and rejected, not trusted, and never
  triggers a lookup — so an attacker cannot even use Draven as an oracle.
* A payload naming an **unknown run** is retained, rejected and auditable;
  nothing is written against a call.
* A payload naming **someone else's run** is detected here and by the
  reconciler's own run-id check.

Why the body still matters at all
---------------------------------
The run id in the body is what correlates a notification with a Draven call, and
Duplication and replay detection need a stable identity before a lookup happens.
So the body is *read* — for its run id and event type only — and never for its
content.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain_enums import CallJobKind, EventProcessingState
from app.models import Call, CallEvent
from app.services import call_jobs as job_service
from app.services.audit import record_audit
from app.utils.redaction import redact_mapping

logger = logging.getLogger("draven.events")

#: Provider name used for every notification in M2.
EVENT_PROVIDER = "mock"

#: Request bodies above this size are rejected before parsing.
MAX_EVENT_BYTES = 256 * 1024

#: Keys a notification may use for the provider run id. Only these are read from
#: the body; every other field is opaque.
_RUN_ID_KEYS = ("workflow_run_id", "run_id", "external_call_id")


@dataclass(frozen=True)
class IngestOutcome:
    """Result of ingesting one notification."""

    event_id: Optional[int]
    accepted: bool
    duplicate: bool
    reason: str
    call_id: Optional[int] = None


def payload_hash(raw_body: bytes) -> str:
    return hashlib.sha256(raw_body).hexdigest()


def parse_body(raw_body: bytes) -> tuple[Optional[dict[str, Any]], str]:
    """Decode a JSON object body. Returns ``(body, error)``."""
    if not raw_body:
        return None, "The request body was empty."
    if len(raw_body) > MAX_EVENT_BYTES:
        return None, "The request body was too large."
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "The request body was not valid JSON."
    if not isinstance(decoded, dict):
        return None, "The request body must be a JSON object."
    return decoded, ""


#: Run ids are matched against a conservative allow-list rather than being
#: "anything non-empty". The value ends up in a URL built from a *configured* base,
#: so a path-traversal or query-injection attempt here would be the one way to
#: steer a fetch somewhere else. Letters, digits, hyphen and underscore only.
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def extract_run_id(body: Mapping[str, Any]) -> Optional[str]:
    """Read the provider's run identifier from a notification body.

    Only this one field is read. It is validated against a strict character set
    because it is later interpolated into a provider URL; accepting arbitrary text
    would reopen the "never fetch a URL from the body" rule through the side door.
    """
    for key in _RUN_ID_KEYS:
        value = body.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and _RUN_ID_RE.match(text):
            return text
    return None


def extract_event_type(body: Mapping[str, Any]) -> str:
    """Classify the notification. Defaults to a generic type, never inferred."""
    raw = str(body.get("event_type") or body.get("type") or "").strip().lower()
    if raw in {"completed", "call.completed", "run.completed"}:
        return "completed"
    if raw in {"failed", "call.failed", "run.failed", "error"}:
        return "failed"
    if raw in {"ringing", "call.ringing"}:
        return "ringing"
    if raw in {"answered", "call.answered"}:
        return "answered"
    return raw or "unknown"


def _dedupe_key(provider: str, run_id: str, event_type: str) -> str:
    """Stable identity of a notification.

    One event per ``(provider, run, type)``. A provider that emits the same
    completion twice therefore collides, which is exactly what makes replay
    harmless.
    """
    return f"{provider}:{run_id}:{event_type}"


def ingest_notification(
    db: Session,
    *,
    provider: str,
    raw_body: bytes,
    signature_valid: bool,
    source_ip: Optional[str] = None,
    actor: str = "webhook",
) -> IngestOutcome:
    """Store, deduplicate and queue reconciliation for one notification.

    Never raises for a malformed payload: the caller maps the returned reason
    onto an HTTP status. Database uniqueness is the dedupe authority, so two
    concurrent deliveries of the same event cannot both be applied.
    """
    body, error = parse_body(raw_body)
    if body is None:
        return IngestOutcome(event_id=None, accepted=False, duplicate=False, reason=error)

    if not signature_valid:
        # Retained for forensics, but never acted upon.
        event = CallEvent(
            call_id=None,
            provider=provider,
            event_key=f"{provider}:unsigned:{payload_hash(raw_body)[:32]}",
            event_type="unauthenticated",
            payload_hash=payload_hash(raw_body),
            signature_valid=False,
            source_ip=source_ip,
            processing_state=EventProcessingState.REJECTED.value,
            processing_note="The shared-secret header was missing or incorrect.",
            raw_body=_safe_body(body),
        )
        try:
            db.add(event)
            db.flush()
        except IntegrityError:
            db.rollback()
            return IngestOutcome(
                event_id=None, accepted=False, duplicate=True, reason="Duplicate unauthenticated delivery."
            )
        record_audit(
            db,
            entity_type="call_event",
            entity_id=event.id,
            action="webhook.rejected",
            change_summary={
                "reason": {"from": None, "to": "signature_invalid"},
                "event_type": {"from": None, "to": event.event_type},
            },
            entity_label="webhook",
            actor=actor,
        )
        db.flush()
        return IngestOutcome(
            event_id=event.id,
            accepted=False,
            duplicate=False,
            reason="The shared-secret header was missing or incorrect.",
        )

    run_id = extract_run_id(body)
    if run_id is None:
        return IngestOutcome(
            event_id=None,
            accepted=False,
            duplicate=False,
            reason="The payload contained no usable provider run id.",
        )

    event_type = extract_event_type(body)
    key = _dedupe_key(provider, run_id, event_type)
    digest = payload_hash(raw_body)

    # Does this run belong to a Draven call?
    call = db.scalars(
        select(Call).where(Call.external_call_id == run_id)
    ).first()

    if call is None:
        event = CallEvent(
            call_id=None,
            provider=provider,
            event_key=key,
            event_type=event_type,
            payload_hash=digest,
            signature_valid=True,
            source_ip=source_ip,
            processing_state=EventProcessingState.REJECTED.value,
            processing_note="No Draven call matches that provider run id.",
            raw_body=_safe_body(body),
        )
        try:
            db.add(event)
            db.flush()
        except IntegrityError:
            db.rollback()
            return IngestOutcome(
                event_id=None, accepted=False, duplicate=True, reason="Duplicate delivery."
            )
        record_audit(
            db,
            entity_type="call_event",
            entity_id=event.id,
            action="webhook.rejected",
            change_summary={
                "reason": {"from": None, "to": "unknown_run"},
                "run_id_hash": {"from": None, "to": digest[:16]},
            },
            entity_label="webhook",
            actor=actor,
        )
        db.flush()
        return IngestOutcome(
            event_id=event.id,
            accepted=False,
            duplicate=False,
            reason="No Draven call matches that provider run id.",
        )

    # ---- Store the notification -------------------------------------
    event = CallEvent(
        call_id=call.id,
        provider=provider,
        event_key=key,
        event_type=event_type,
        payload_hash=digest,
        signature_valid=True,
        source_ip=source_ip,
        processing_state=EventProcessingState.RECEIVED.value,
        raw_body=_safe_body(body),
    )
    db.add(event)

    try:
        db.flush()
    except IntegrityError:
        # A duplicate delivery. Record it, but never queue work for it.
        #
        # The bookkeeping row must use a key that is unique *per delivery*, not
        # per payload. A deterministic key (``#dup-<hash>``) collides with itself
        # on the **second** repeat: the first duplicate is stored, the next one
        # hits the same key and raises an uncaught IntegrityError, which surfaces
        # as HTTP 500 to the provider. Real providers retry on 5xx, so that turned
        # a harmless repeat notification into a retry storm. Including the
        # timestamp makes each duplicate its own row.
        db.rollback()

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
        event_key = f"{key}#dup-{digest[:12]}-{stamp}"

        duplicate = CallEvent(
            call_id=call.id,
            provider=provider,
            event_key=event_key,
            event_type=event_type,
            payload_hash=digest,
            signature_valid=True,
            source_ip=source_ip,
            processing_state=EventProcessingState.DUPLICATE.value,
            processing_note="A notification with this key was already processed.",
            raw_body=_safe_body(body),
        )
        db.add(duplicate)
        try:
            db.flush()
        except IntegrityError:  # pragma: no cover - same-microsecond collision
            # Two simultaneous deliveries in the same microsecond. The payload is
            # already recorded; swallowing this keeps the receiver returning 2xx,
            # which is the correct answer either way: the event was seen.
            db.rollback()
            logger.info(
                "Concurrent duplicate webhook for call %s (%s); ignored",
                call.id,
                event_type,
            )
            return IngestOutcome(
                event_id=None,
                accepted=True,
                duplicate=True,
                reason="Duplicate delivery ignored.",
                call_id=call.id,
            )
        record_audit(
            db,
            entity_type="call",
            entity_id=call.id,
            action="webhook.duplicate",
            change_summary={
                "event_type": {"from": None, "to": event_type},
                "payload_hash": {"from": None, "to": digest[:16]},
            },
            entity_label=f"call {call.id}",
            actor=actor,
        )
        db.flush()
        logger.info("Duplicate webhook for call %s (%s); ignored", call.id, event_type)
        return IngestOutcome(
            event_id=duplicate.id,
            accepted=True,
            duplicate=True,
            reason="Duplicate delivery ignored.",
            call_id=call.id,
        )

    # ---- Queue reconciliation. The body is not applied here. --------
    job_service.enqueue_call_job(db, call.id, kind=CallJobKind.RECONCILE)

    record_audit(
        db,
        entity_type="call",
        entity_id=call.id,
        action="webhook.received",
        change_summary={
            "event_type": {"from": None, "to": event_type},
            "payload_hash": {"from": None, "to": digest[:16]},
            "signature_valid": {"from": None, "to": True},
            "queued": {"from": None, "to": "reconcile"},
        },
        entity_label=f"call {call.id}",
        actor=actor,
    )
    db.flush()
    logger.info("Webhook %s for call %s queued for reconciliation", event_type, call.id)

    return IngestOutcome(
        event_id=event.id,
        accepted=True,
        duplicate=False,
        reason="Queued for reconciliation.",
        call_id=call.id,
    )


def _safe_body(body: Mapping[str, Any]) -> dict[str, Any]:
    """Copy a body for storage, dropping any obviously sensitive value.

    Notification bodies should contain only ids and statuses, but a provider (or
    an attacker) could include a token. Storing one would put a secret in the
    database and in any dump taken from it.

    Delegates to :func:`app.utils.redaction.redact_mapping`. This module used to
    match ``token|secret|key|password|authorization`` on the key name, which
    missed ``signature`` and ``credential`` — the two markers most likely to
    appear in a signed provider URL. It also now recurses, so a nested
    ``{"tts": {"api_key": ...}}`` is caught rather than stored whole.
    """
    return redact_mapping(body)


def events_for_call(db: Session, call_id: int) -> list[CallEvent]:
    """Notifications recorded against a call, newest last."""
    return list(
        db.scalars(
            select(CallEvent)
            .where(CallEvent.call_id == call_id)
            .order_by(CallEvent.received_at, CallEvent.id)
        ).all()
    )


def mark_processed(db: Session, event_id: int, *, note: str = "") -> None:
    event = db.get(CallEvent, event_id)
    if event is None:
        return
    event.processing_state = EventProcessingState.PROCESSED.value
    event.processed_at = datetime.now(timezone.utc)
    event.processing_note = note or event.processing_note
    db.flush()


__all__ = [
    "EVENT_PROVIDER",
    "MAX_EVENT_BYTES",
    "IngestOutcome",
    "events_for_call",
    "extract_event_type",
    "extract_run_id",
    "ingest_notification",
    "mark_processed",
    "parse_body",
    "payload_hash",
]
