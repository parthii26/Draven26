"""The pre-consent DTMF gate, implemented on Vobiz (M3.1).

This module is the answer to the architectural blocker that has been carried since
M3.0. The blocker was: Dograh starts STT before its input gate, so candidate audio
reaches a speech recogniser before consent. The documented pipeline order makes that
unfixable from inside Dograh without patching or forking it.

The solution is to never let the first second of audio reach Dograh at all.

    1. Vobiz dials.  ``answer_url`` points here, not at Dograh.
    2. This module returns a fixed, non-generative disclosure script and asks for one
       DTMF digit. No STT, no LLM, no TTS synthesis — Vobiz's own prompt engine reads
       a frozen string.
    3. The keypress arrives as a webhook. This module validates it server-side, then
       **commits a durable consent event** and reads it back.
    4. Only if that commit succeeded is a ``<Stream>`` document returned, which is the
       first and only thing that can connect the call to Dograh.

So the ordering is enforced by Vobiz's own request/response cycle rather than by a
check inside a pipeline Draven does not control. That is why it holds.

Threat model
------------
* **Forged webhook.** The per-call secret is in the URL path; a caller without it
  gets 404 before any work. The secret is random per call and never logged.
* **Replayed webhook.** The consent event is keyed by the call UUID, so a second
  delivery is a ``DUPLICATE`` and returns the already-granted state rather than
  creating a second grant. A replay cannot turn a decline into a grant, because the
  first decision is already stored and immutable.
* **Wrong call.** The Vobiz ``CallUUID`` is looked up to a Draven call row; an unknown
  UUID is refused. Consent therefore always attaches to the call it was captured on.
* **Simulated consent.** The event is written with
  ``ConsentEventSource.EXTERNALLY_VERIFIED`` **only** when the call row is a real
  Vobiz call. A mock call cannot reach this module, and a test that calls it directly
  is writing a simulated event by another name.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import vobiz_xml
from app.domain_enums import (
    ConsentCaptureMethod,
    ConsentEventSource,
    ConsentEventType,
    ProcessingConsentOutcome,
)
from app.models import Call

logger = logging.getLogger("draven.consent_gate")


class ConsentGateError(Exception):
    """A gate request could not be served. The caller must refuse the call.

    The route maps this to a 404 with an empty body, which is the right answer for a
    secret mismatch (it must be indistinguishable from an unknown call) but the wrong
    answer for a *configuration* fault: an operator debugging why a granted call never
    streamed would see the same empty 404 as an attacker. ``ConsentGateUnavailable``
    is the subclass for those, and the route answers it with a 503 so the two are
    distinguishable without telling the caller anything about the secret.
    """


class ConsentGateUnavailable(ConsentGateError):
    """The gate is correctly authenticated but cannot serve this request yet.

    Raised for missing provider configuration — Dograh not configured, no stream URL —
    never for an authentication failure.
    """


@dataclass(frozen=True)
class GateDecision:
    """The outcome of one DTMF webhook."""

    outcome: ProcessingConsentOutcome
    #: The XML Vobiz should execute next.
    xml: str
    detail: str = ""

    @property
    def granted(self) -> bool:
        return self.outcome is ProcessingConsentOutcome.GRANTED


# --------------------------------------------------------------------- #
# URL construction
# --------------------------------------------------------------------- #
def answer_url(call_uuid: str, secret: str, *, settings=None) -> str:
    """The ``answer_url`` for the dial, pointing at the consent prompt."""
    return f"{_base(settings)}/api/telephony/vobiz/consent/{call_uuid}/{secret}/prompt"


def action_url(call_uuid: str, secret: str, *, settings=None) -> str:
    """Where Vobiz posts the digit, which is where the grant is committed."""
    return f"{_base(settings)}/api/telephony/vobiz/consent/{call_uuid}/{secret}/decision"


def _base(settings=None) -> str:
    if settings is None:
        from app.config import settings as _settings

        settings = _settings
    return (settings.public_base_url or "").rstrip("/")


def new_call_secret() -> str:
    """A fresh per-call secret.

    Random and unguessable rather than an HMAC of the call id: the secret crosses a
    third-party system in a URL, and a derived value would let anyone who knows the
    derivation forge a decision for any call they can name.
    """
    return secrets.token_urlsafe(24)


def store_call_secret(call: Call, secret: str) -> None:
    """Persist the secret on the call row so the webhook can be authenticated."""
    context = dict(call.provider_context or {})
    context["consent_gate"] = {
        "secret": secret,
        "script_version": vobiz_xml.CONSENT_SCRIPT_VERSION,
    }
    call.provider_context = context


def resolve_call(db: Session, *, call_uuid: str, secret: str) -> Optional[Call]:
    """Find the call a webhook refers to, by secret, not by URL uuid.

    The uuid in the callback URL is the *pre-dial placeholder*, because Vobiz fetches
    ``answer_url``/``action`` as literal strings and issues the real call UUID only
    after the dial. Matching on it would therefore fail for every real call.

    The secret is the identity: it is 24 random bytes, committed before the dial, and
    unique to one call. Keeping uuid out of the lookup also means a forged uuid cannot
    steer a decision onto someone else's call.
    """
    # The secret is checked first, deliberately. Ordering it second — uuid then secret
    # — would let a *placeholder* uuid match whichever row holds it, and if that row
    # is another call the comparison then fails and a genuine callback is dropped.
    # The secret alone is unambiguous, so it decides.
    call = find_call_by_secret(db, secret)
    if call is None:
        return None
    # If the row has since learned its real Vobiz UUID, a callback naming a *different*
    # real UUID is not for this call. A placeholder never contradicts it.
    known = call.external_call_id or ""
    if known and not known.startswith("pending-") and call_uuid and call_uuid != known:
        return None
    return call


def expected_secret(call: Call) -> str:
    context = call.provider_context or {}
    gate = context.get("consent_gate") or {}
    return str(gate.get("secret") or "")


# --------------------------------------------------------------------- #
# The prompt
# --------------------------------------------------------------------- #
def prompt_for(call: Call, *, settings=None) -> str:
    """The answer XML: the fixed disclosure and the gather."""
    if settings is None:
        from app.config import settings as _settings

        settings = _settings
    secret = expected_secret(call)
    if not secret:
        raise ConsentGateError(
            f"call {call.id} has no consent-gate secret, so its DTMF decision could "
            "not be authenticated. Refusing to prompt."
        )
    call_uuid = call.external_call_id or ""
    text = (settings.consent_prompt_text or "").replace("{app_name}", settings.app_name)
    return vobiz_xml.consent_prompt(
        action_url=action_url(call_uuid, secret, settings=settings),
        prompt_text=text,
        timeout_seconds=int(settings.consent_gather_timeout_seconds),
        grant_digit=settings.consent_grant_digit,
        decline_digit=settings.consent_decline_digit,
    )


# --------------------------------------------------------------------- #
# The decision
# --------------------------------------------------------------------- #
def _find_call(db: Session, call_uuid: str) -> Optional[Call]:
    """Resolve a callback to its call row.

    Matched on the Vobiz UUID first. A call dialled by this code may not have that UUID
    yet at the moment Vobiz first fetches the prompt, so the per-call secret is also
    accepted as an identifier: it is stored before the dial and is unique per call.
    Either way the caller then compares the secret in constant time, so this lookup is
    an index, never the authentication decision.

    ``call_uuid`` here is the value from the callback URL, which for a gate-issued URL
    is the pre-dial *placeholder*. It is therefore allowed to be a placeholder even
    when the row has since learned its real UUID; the secret carries the identity.
    """
    found = db.scalars(select(Call).where(Call.external_call_id == call_uuid)).first()
    if found is not None:
        return found
    return find_call_by_secret(db, call_uuid)


def find_call_by_secret(db: Session, secret: str) -> Optional[Call]:
    """The call whose gate secret is ``secret``.

    Stored inside ``provider_context`` JSON, so this scans rows rather than using an
    index. Acceptable: it runs once per consent callback and the candidate set is small.
    If that ever stops being true the answer is a dedicated indexed column, not a
    caching layer that could serve a stale call.

    The scan is deliberately **not** restricted to in-flight statuses. Filtering by
    status looks tidy and is wrong twice: a call can move to ``completed`` between the
    dial and the callback, and — more importantly — the terminality check in
    :func:`handle_decision` depends on being able to *find* a call that has already
    recorded a decision. A status filter would turn "you already declined" into "no
    such call", silently skipping the guard that stops a replay from upgrading consent.
    """
    if not secret:
        return None
    rows = db.scalars(select(Call).where(Call.call_provider == "vobiz")).all()
    for row in rows:
        if expected_secret(row) == secret:
            return row
    return None


def handle_decision(
    db: Session,
    *,
    call_uuid: str,
    secret: str,
    digits: str,
    settings=None,
) -> GateDecision:
    """Validate a DTMF webhook, commit the consent event, return the next XML.

    Refuses — with no XML that could reach the engine — for: an unknown call, a wrong
    secret, a call that is not Vobiz-backed, or a commit failure. A refused decision
    terminates the call politely rather than continuing without a recorded grant.
    """
    if settings is None:
        from app.config import settings as _settings

        settings = _settings

    call = _find_call(db, call_uuid)
    if call is None:
        raise ConsentGateError(f"no call matches the Vobiz UUID {call_uuid!r}")

    expected = expected_secret(call)
    if not expected or not secrets.compare_digest(expected, secret or ""):
        # Same message for "missing" and "wrong": distinguishing them tells an
        # attacker whether the call exists and the secret merely differs.
        raise ConsentGateError("the consent-gate secret for this call did not match")

    if (call.call_provider or "") != "vobiz":
        raise ConsentGateError(
            f"call {call.id} is provider {call.call_provider!r}, which cannot produce a "
            "verified external consent event"
        )

    digits = (digits or "").strip()
    grant = (settings.consent_grant_digit or "1").strip()
    decline = (settings.consent_decline_digit or "2").strip()

    if digits == grant:
        return _grant(db, call, settings=settings)
    if digits == decline:
        return _refuse(
            db,
            call,
            outcome=ProcessingConsentOutcome.DECLINED,
            event_type=ConsentEventType.REFUSED,
            message=settings.consent_declined_message,
            detail="the candidate pressed the decline digit",
            settings=settings,
        )
    # An uninterpretable answer is NOT a decline: the candidate pressed something we
    # did not ask for, so we do not know what they wanted. It is recorded as UNKNOWN,
    # which is never treated as permission, and the call ends.
    return _refuse(
        db,
        call,
        outcome=ProcessingConsentOutcome.UNKNOWN,
        event_type=ConsentEventType.INVALID_INPUT,
        message=settings.consent_timeout_message,
        detail=f"received {digits!r}, which is neither the grant nor the decline digit",
        settings=settings,
    )


def preflight_decision(db: Session, *, call_uuid: str, secret: str) -> None:
    """Authenticate the webhook *before* interpreting the digit.

    Split from :func:`handle_decision` so the route can answer a forgery with a 404
    while a genuine-but-terminal decision still gets a polite XML close. Mixing the
    two would let a refused grant look like a forged request in the logs.
    """
    call = _find_call(db, call_uuid)
    if call is None:
        raise ConsentGateError(f"no call matches the Vobiz UUID {call_uuid!r}")
    expected = expected_secret(call)
    if not expected or not secrets.compare_digest(expected, secret or ""):
        raise ConsentGateError("the consent-gate secret for this call did not match")
    if (call.call_provider or "") != "vobiz":
        raise ConsentGateError(
            f"call {call.id} is provider {call.call_provider!r}, which cannot produce a "
            "verified external consent event"
        )


def _already_decided(db: Session, call: Call):
    """The stored decision for this call, if one exists.

    Consent is **terminal**. Once a decline or an invalid input has been persisted, a
    later webhook that presses the grant digit must not upgrade it: the candidate
    already ended the conversation, and treating a replay as a change of mind would
    let anyone holding the call UUID manufacture permission after the fact. The
    append-only log makes this checkable rather than a matter of convention.

    A replay of the *grant* digit is deliberately not treated as terminal. Vobiz can
    redeliver a webhook, and the honest response to a redelivery is the same document
    again — ``admit_next_stage`` is idempotent on ``event_id``, so a replay cannot
    create a second grant (verified: one event, one stream document). Only the
    refusals are terminal here, because those are the one-way doors.
    """
    from app.services import consent_events

    for event in consent_events.events_for(db, call.id):
        try:
            event_type = ConsentEventType(event.event_type)
        except ValueError:
            continue
        if event_type.is_terminal_decision:
            return event
    return None


def _grant(db: Session, call: Call, *, settings) -> GateDecision:
    """Commit the grant, **then** build the only document that can start streaming."""
    from app.services import consent_events

    earlier = _already_decided(db, call)
    if earlier is not None:
        # Refuse to upgrade a terminal decision. The call is already over; returning
        # the termination document is the only honest response.
        logger.warning(
            "refusing to upgrade consent for call %s: already %s",
            call.id,
            earlier.event_type,
        )
        return GateDecision(
            outcome=ProcessingConsentOutcome(earlier.consent_outcome),
            xml=vobiz_xml.declined(message=settings.consent_declined_message),
            detail=f"a terminal decision ({earlier.event_type}) was already recorded",
        )

    try:
        result = consent_events.admit_next_stage(
            db,
            call_id=call.id,
            event_type=ConsentEventType.GRANTED,
            consent_outcome=ProcessingConsentOutcome.GRANTED,
            candidate_id=call.candidate_id,
            # A keypress on a fixed non-LLM prompt, captured by the carrier. The only
            # combination in this codebase that is not a simulation.
            capture_method=ConsentCaptureMethod.DTMF,
            source=ConsentEventSource.EXTERNALLY_VERIFIED,
            text=_fixed_prompt(settings),
            script_version=vobiz_xml.CONSENT_SCRIPT_VERSION,
            # Idempotency is keyed on the *decision*, not a random id: a redelivered
            # webhook is the same fact and must not create a second grant.
            event_id=f"vobiz-consent:{call.external_call_id}",
            idempotency_key=f"vobiz-consent-idem:{call.external_call_id}",
            context={
                "provider": "vobiz",
                "call_uuid": call.external_call_id,
                "capture": "dtmf",
                "prompt_digits": settings.consent_grant_digit,
                "script_version": vobiz_xml.CONSENT_SCRIPT_VERSION,
            },
        )
    except consent_events.ConsentEventError as exc:
        # Fail closed: no grant stored means no stream document, so the call cannot
        # reach the engine. The caller hears the timeout message and the call ends.
        logger.error("consent grant could not be stored for call %s: %s", call.id, exc)
        return GateDecision(
            outcome=ProcessingConsentOutcome.TIMED_OUT,
            xml=vobiz_xml.no_input(message=settings.consent_timeout_message),
            detail=f"the consent event could not be stored: {exc}",
        )

    # ``admit_next_stage`` committed and re-read the row. The stream is returned only
    # past this point, which is the ordering guarantee the whole module exists for.
    stream_url = _stream_url(call, settings)
    logger.info(
        "consent granted for call %s (event %s, %s)",
        call.id,
        result.event.event_id,
        result.outcome.value,
    )
    return GateDecision(
        outcome=ProcessingConsentOutcome.GRANTED,
        xml=vobiz_xml.granted(message=settings.consent_granted_message, stream_url=stream_url),
        detail=f"consent event {result.event.event_id} ({result.outcome.value})",
    )


def _refuse(
    db: Session,
    call: Call,
    *,
    outcome: ProcessingConsentOutcome,
    event_type: ConsentEventType,
    message: str,
    detail: str,
    settings,
) -> GateDecision:
    """Record a non-grant, then terminate. Never returns a stream document."""
    from app.services import consent_events

    try:
        consent_events.record_event(
            db,
            call_id=call.id,
            event_type=event_type,
            consent_outcome=outcome,
            candidate_id=call.candidate_id,
            capture_method=ConsentCaptureMethod.DTMF,
            source=ConsentEventSource.EXTERNALLY_VERIFIED,
            script_version=vobiz_xml.CONSENT_SCRIPT_VERSION,
            event_id=f"vobiz-consent:{call.external_call_id}",
            idempotency_key=f"vobiz-consent-idem:{call.external_call_id}",
            context={"provider": "vobiz", "call_uuid": call.external_call_id},
        )
    except consent_events.ConsentEventError as exc:
        # A refusal that cannot be stored is still a refusal. The call ends either
        # way; only the audit trail degrades, and that is logged loudly.
        logger.error("consent refusal could not be stored for call %s: %s", call.id, exc)
    return GateDecision(
        outcome=outcome,
        xml=vobiz_xml.declined(message=message),
        detail=detail,
    )


def _fixed_prompt(settings) -> str:
    return (settings.consent_prompt_text or "").replace("{app_name}", settings.app_name)


def _stream_url(call: Call, settings) -> str:
    """The WebSocket the engine listens on for this run.

    Built from the Dograh base URL and the run id. If either is missing the grant is
    recorded but there is nowhere to stream to — which is a configuration failure, not
    a consent failure, so it raises rather than silently producing an XML document with
    an empty stream URL that Vobiz would accept and the call would sit in silence.
    """
    base = (settings.dograh_base_url or "").rstrip("/")
    if not base:
        raise ConsentGateUnavailable(
            "DOGRAH_BASE_URL is empty, so a granted call has nowhere to stream. "
            "Refusing to return a stream document."
        )
    scheme = "wss://" if base.lower().startswith("https://") else "ws://"
    host = base.split("://", 1)[-1]
    workflow = (settings.dograh_workflow_id or "0").strip()
    run_id = call.external_call_id or ""
    return f"{scheme}{host}/api/v1/telephony/ws/{workflow}/draven/{run_id}"


__all__ = [
    "ConsentGateError",
    "ConsentGateUnavailable",
    "preflight_decision",
    "GateDecision",
    "action_url",
    "answer_url",
    "expected_secret",
    "resolve_call",
    "handle_decision",
    "new_call_secret",
    "prompt_for",
    "store_call_secret",
]
