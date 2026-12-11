"""Inbound provider webhook receiver.

Deliberately separate from the rest of the API
---------------------------------------------
This router is mounted **without** the standard error envelope and **without**
CORS, because the caller is a machine that understands HTTP status codes, not
Draven's JSON contract. It also returns the least information possible: a forged
request must not be able to tell whether a call exists.

The receiver does almost nothing
--------------------------------
It authenticates, stores and queues. It does **not** apply results. That work is
done by the reconciler using the provider's authenticated API, so the security of
the whole path rests on a rule that is easy to verify: nothing in this file reads
an answer, a status or an outcome out of the request body.

Authentication
--------------
Bearer of a shared secret in a configurable header, compared in constant time.
This is a *weaker* mechanism than an HMAC signature — a shared secret proves
*who sent this*, not *what they sent* — which is precisely why the body is never
trusted. When a real carrier integration is added it must use its own HMAC
verification with timestamp-based replay protection; that is a separate path, not
a modification of this one.
"""

from __future__ import annotations

import logging
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.services import events as event_service
from app.utils.redaction import secret_value

logger = logging.getLogger("draven.webhooks")

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

#: Header a future provider is expected to send the shared secret in.
WEBHOOK_SECRET_HEADER = "X-Draven-Webhook-Secret"


def _verify_secret(supplied: str | None) -> bool:
    """Constant-time comparison against the configured secret.

    When no secret is configured the receiver runs in *open* mode. That is not a
    security hole, because the receiver never trusts what it receives: an
    unauthenticated caller can at most cause a lookup of a run id that belongs to
    a genuine Draven call. The mode is logged loudly at startup so it cannot be
    mistaken for a secure configuration.
    """
    expected = secret_value(settings.dograh_webhook_secret)
    if not expected:
        return True
    if not supplied:
        return False
    return secrets.compare_digest(supplied, expected)


@router.post(
    "/dograh",
    summary="Receive a provider notification (never trusted as a result)",
    include_in_schema=True,
)
async def receive_dograh_webhook(
    request: Request,
    db: Session = Depends(get_db),
    x_draven_webhook_secret: str | None = Header(default=None),
) -> dict:
    """Accept a notification, store it, and queue reconciliation.

    Returns ``200`` for anything Draven has recorded, including duplicates and
    unknown runs, so a well-behaved provider stops retrying a delivery that will
    never succeed. Returns ``401`` only when the shared secret is wrong, and
    ``400`` only when the body cannot be read at all.
    """
    raw_body = await request.body()

    if len(raw_body) > event_service.MAX_EVENT_BYTES:
        # Reject before parsing, so an oversized body costs nothing.
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Payload too large.",
        )

    signature_valid = _verify_secret(x_draven_webhook_secret)

    if not signature_valid:
        logger.warning(
            "Rejected webhook: the shared secret did not match (source=%s)",
            request.client.host if request.client else "unknown",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook credential.",
        )

    outcome = event_service.ingest_notification(
        db,
        provider=event_service.EVENT_PROVIDER,
        raw_body=raw_body,
        signature_valid=signature_valid,
        source_ip=request.client.host if request.client else None,
        actor="webhook",
    )

    if outcome.event_id is None and not outcome.accepted and not outcome.duplicate:
        # Unparseable or unusable. 400 is correct: the sender should fix it.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=outcome.reason,
        )

    if outcome.duplicate:
        return {"status": "duplicate"}

    if outcome.call_id is None:
        # Recorded and rejected, but the sender must not retry forever.
        return {"status": "ignored"}

    return {"status": "queued"}


@router.get(
    "/dograh/health",
    summary="Confirm the webhook receiver is configured",
    include_in_schema=False,
)
def webhook_health() -> dict:
    return {
        "receiver": "dograh",
        "secret_configured": bool(secret_value(settings.dograh_webhook_secret)),
        "trusts_payload_content": False,
        "max_bytes": event_service.MAX_EVENT_BYTES,
    }


__all__ = ["WEBHOOK_SECRET_HEADER", "router"]
