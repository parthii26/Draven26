"""Vobiz telephony callbacks: the pre-consent gate (M3.1).

Why these are not JSON routes
-----------------------------
Vobiz posts ``application/x-www-form-urlencoded`` and expects **VobizXML** in the
response body, not a JSON envelope. Returning Draven's error shape here would make
Vobiz fail the call with a generic "answer URL did not return valid XML", which is the
least useful outcome: the candidate hears silence and the operator sees nothing. So
this router returns XML for everything, including refusals, and uses HTTP status codes
only for the cases where the call must not proceed at all.

The gate's contract
-------------------
``GET/POST /prompt/{call_uuid}/{secret}``
    The ``answer_url``. Returns the fixed disclosure and the DTMF gather. Called when
    the candidate picks up, before anything has been streamed anywhere.

``POST /decision/{call_uuid}/{secret}``
    The gather ``action`` URL. Vobiz posts ``Digits``. This is where a grant is
    **committed**, and the only place a ``<Stream>`` document can be produced.

Security
--------
The secret is a per-call random token. It *arrives* in the path (Vobiz fetches a fixed
URL and cannot send a header), but ``app.middleware.consent_redaction`` moves it into a
header and replaces the path segment before routing, so the request line that uvicorn
writes carries ``[redacted]`` rather than the token. It is compared in constant time.
A wrong secret gets a 404 with no XML — indistinguishable from a call
that does not exist, so an attacker learns nothing about which calls are live.

Simulated calls cannot use this path. ``handle_decision`` refuses anything whose
``call_provider`` is not ``vobiz``, so a mock run cannot acquire a verified external
consent event by calling a URL.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.middleware.consent_redaction import GATE_SECRET_HEADER
from app.services import consent_gate_vobiz as gate

logger = logging.getLogger("draven.telephony")

router = APIRouter(prefix="/telephony/vobiz", tags=["telephony"])

_XML = "application/xml"


def _xml(body: str, status_code: int = 200) -> Response:
    return Response(content=body, media_type=_XML, status_code=status_code)


def _gate_secret(request: Request) -> str:
    """The per-call secret, lifted out of the path by the redaction middleware.

    Reading it from the header rather than the path parameter is what allows the
    secret to be redacted from the request line before anything logs it.
    """
    return request.headers.get(GATE_SECRET_HEADER, "")


@router.post("/consent/{call_uuid}/{secret}/prompt", include_in_schema=False)
@router.get("/consent/{call_uuid}/{secret}/prompt", include_in_schema=False)
def consent_prompt(
    call_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Serve the fixed disclosure. No model, no synthesis, no audio from Draven."""

    # The uuid segment is the pre-dial placeholder, not the real call UUID, so the
    # row is resolved by the secret — committed before the dial and unique per call.
    call = gate.resolve_call(db, call_uuid=call_uuid, secret=_gate_secret(request))
    if call is None:
        # One answer for unknown call and wrong secret, so neither can be used to
        # enumerate calls.
        return _xml("", status_code=404)
    try:
        return _xml(gate.prompt_for(call))
    except gate.ConsentGateError as exc:
        logger.error("consent prompt refused for call %s: %s", call.id, exc)
        return _xml("", status_code=500)


@router.post("/consent/{call_uuid}/{secret}/decision", include_in_schema=False)
def consent_decision(
    call_uuid: str,
    request: Request,
    Digits: str = Form(default=""),  # Vobiz's field name, capitalised as sent
    db: Session = Depends(get_db),
) -> Response:
    """Receive the keypress, commit the grant, and return the only stream document."""
    try:
        decision = gate.handle_decision(
            db, call_uuid=call_uuid, secret=_gate_secret(request), digits=Digits
        )
    except gate.ConsentGateUnavailable as exc:
        # Authenticated, but the gate cannot stream yet (provider not configured).
        # 503 so an operator can tell this apart from a forged secret; still no XML,
        # so Vobiz drops the call rather than bridging it somewhere unverified.
        logger.error("consent gate unavailable for %r: %s", call_uuid, exc)
        return _xml("", status_code=503)
    except gate.ConsentGateError as exc:
        # Unknown call, wrong secret, or not a Vobiz call. No XML: the call is
        # dropped by Vobiz, which is the safe outcome — better a dropped call than a
        # connection that reaches an engine without a recorded grant.
        logger.warning("consent decision refused for %r: %s", call_uuid, exc)
        return _xml("", status_code=404)

    logger.info(
        "consent decision for %s: %s (%s)", call_uuid, decision.outcome.value, decision.detail
    )
    return _xml(decision.xml)


@router.post("/hangup/{call_uuid}/{secret}", include_in_schema=False)
def hangup_notice(
    call_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Vobiz tells us the call ended. Recorded, never trusted for a decision.

    The hangup callback is unauthenticated by design in Vobiz (it carries no body
    signature), so its content is treated as a *hint*. The authoritative outcome still
    comes from the reconciler reading the provider run. This endpoint exists so an
    operator can see the end of a call in the logs while live debugging.
    """

    call = gate.resolve_call(db, call_uuid=call_uuid, secret=_gate_secret(request))
    if call is None:
        return _xml("", status_code=404)
    logger.info("Vobiz reported hangup for call %s", call.id)
    return _xml("", status_code=204)


__all__ = ["router"]
