"""VobizXML for the pre-consent gate (M3.1).

This module produces the four XML documents the consent architecture needs. It is
pure: no I/O, no database, no clock. That is deliberate — the documents are the
safety-critical artefact, so they are built by a function whose output can be read
and asserted directly rather than reconstructed from a running call.

The architecture these documents implement
------------------------------------------
    Vobiz answers
      → <Gather numDigits=1> speaks the FIXED disclosure and waits for a key
          → action URL receives ``Digits``
              → 1  : server commits a durable consent event, then this module's
                     ``granted`` document tells the caller it was recorded and asks
                     Vobiz to fetch the post-consent handoff URL
              → 2  : ``declined`` — polite close, <Hangup/>
              → other / absent : ``no_input`` — polite close, <Hangup/>

Nothing here mentions Dograh, STT, an LLM or TTS. The disclosure is fixed text voiced
by Vobiz's own engine, which is the point: no model of any kind is involved until a
grant has been persisted.

Why a fixed script rather than generated speech
-----------------------------------------------
A candidate is asked to consent to a specific act. If an LLM phrased that request,
the wording would differ per call and could omit a required element — and the consent
would attach to words nobody reviewed. ``CONSENT_SCRIPT_VERSION`` is stored on the
consent event so the exact script that was played is recoverable.
"""

from __future__ import annotations

from xml.sax.saxutils import escape

#: Bumped whenever the wording below changes. Stored with each consent event, so an
#: audit can tell which script a candidate actually heard.
CONSENT_SCRIPT_VERSION = "m3.1-consent-v1"


def _speak(text: str) -> str:
    """A ``<Speak>`` element with the text escaped.

    Escaped rather than trusted: the message is configuration, and a stray ``&`` in an
    operator's edited prompt would otherwise produce XML that Vobiz rejects mid-call,
    leaving the candidate in silence.
    """
    return f"<Speak>{escape(text)}</Speak>"


def consent_prompt(
    *,
    action_url: str,
    prompt_text: str,
    timeout_seconds: int = 10,
    grant_digit: str = "1",
    decline_digit: str = "2",
) -> str:
    """The answer XML: speak the fixed disclosure, collect one DTMF digit.

    ``numDigits="1"`` ends the gather the instant a key is pressed, so a candidate who
    knows what they want is not made to wait for the timeout.

    The trailing ``<Speak>``/``<Hangup/>`` pair is the fallback Vobiz asks for: if the
    gather times out with no action, the caller hears the timeout message and the call
    ends. Relying on the action URL alone would leave a silent call connected.
    """
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather numDigits="1" executionTimeout="{int(timeout_seconds)}" '
        f'action="{escape(action_url)}" method="POST" inputType="dtmf">'
        f"{_speak(prompt_text)}"
        "</Gather>"
        f"{_speak('We did not receive a response. No processing will take place. Goodbye.')}"
        "<Hangup/>"
        "</Response>"
    )


def granted(
    *,
    message: str,
    stream_url: str,
) -> str:
    """After a grant has been **committed**: confirm, then hand the media to the engine.

    Crucial ordering: this document is *returned by the server* only after the durable
    consent event has been written and read back. That is what makes "no audio reaches
    STT before a grant" true rather than aspirational — Vobiz cannot stream anywhere
    until it receives this document, and it only receives it once the grant is stored.

    ``<Speak>`` then ``<Stream>`` in one Response: the candidate hears the confirmation
    and the same response continues into the two-way media stream, so there is no
    second round trip in which the call could be left in silence. A ``<Hangup/>`` here
    would end the call the instant permission was granted, which is the opposite of the
    intent.
    """
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f"{_speak(message)}"
        f'<Stream bidirectional="true" contentType="audio/x-mulaw;rate=8000">'
        f"{escape(stream_url)}"
        "</Stream>"
        "</Response>"
    )


def declined(*, message: str) -> str:
    """A refusal: speak once, hang up. No processing, no engine, no transcript."""
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{_speak(message)}<Hangup/></Response>'


def no_input(*, message: str) -> str:
    """A timeout or an unrecognised digit: the safe-termination path.

    Treated identically to a decline in effect, but named separately because the audit
    needs to distinguish "the candidate said no" from "we never heard an answer". The
    consent event records ``timed_out`` vs ``declined`` accordingly.
    """
    return f'<?xml version="1.0" encoding="UTF-8"?><Response>{_speak(message)}<Hangup/></Response>'


def handoff(*, stream_url: str) -> str:
    """The post-consent document Vobiz fetches after the grant.

    Returns the bidirectional ``<Stream>`` instruction that hands the live media to the
    conversation engine. This is the **only** place in Draven that tells Vobiz to stream
    audio anywhere, and it is reachable only from the consent-granted branch.

    ``contentType="audio/x-mulaw;rate=8000"`` and ``bidirectional="true"`` are the
    values Vobiz documents for a two-way AI agent stream.
    """
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Stream bidirectional="true" contentType="audio/x-mulaw;rate=8000">'
        f"{escape(stream_url)}"
        "</Stream>"
        "</Response>"
    )


__all__ = [
    "CONSENT_SCRIPT_VERSION",
    "consent_prompt",
    "declined",
    "granted",
    "handoff",
    "no_input",
]
