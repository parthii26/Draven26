"""A real, minimal Gemini Live connection check.

Why this exists
---------------
The milestone asks whether the Gemini connection actually succeeds, and forbids proving
it with mocks. This opens a genuine WebSocket to Google's Live API, sends the same setup
frame Dograh's `google_realtime` provider sends, and waits for `setupComplete`.

It does **not** stream audio and does not place a call. That is deliberate: the question
being answered is "does this key open a session with this model", which is exactly the
thing a key can be wrong about. Audio quality, resampling and barge-in are separate
questions that a bare setup handshake cannot answer, and this module does not pretend
otherwise.

The leak hazard this is built around
------------------------------------
The Live API takes the key as a **query parameter**. That makes the URL a secret, and
three ordinary things turn it into a disclosure:

* `websockets` puts the URI in the message of most `InvalidStatus` / `InvalidURI` errors.
* Python tracebacks render local variables, including the URI, in `repr` form.
* httpx-style logging logs the full request URL at DEBUG.

So: the URI is built once, used once, never logged, and every exception is re-raised as a
`ConnectionCheckResult` whose text is built from a *scrubbed* copy. `scrub()` is applied
to any string that could reach a caller, rather than trusting each exception's wording.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

#: Google AI Studio Live API. `v1beta` and `BidiGenerateContent` are what pipecat's
#: `GeminiLiveLLMService` uses, so this checks the same surface Dograh will use.
LIVE_API_HOST = "generativelanguage.googleapis.com"
LIVE_API_PATH = "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"

_KEY_IN_QUERY = re.compile(r"(key=)[^&\s\"'<>]+", re.IGNORECASE)
_ANY_AIZA = re.compile(r"AIza[0-9A-Za-z_\-#@$\-]{10,}")


def scrub(text: str) -> str:
    """Remove anything that looks like the API key from a string.

    Two passes: the value of a `key=` parameter, and any raw `AIza…` shaped token. The
    second catches the case where a library re-formats the URL and breaks the first.
    """
    if not text:
        return text
    cleaned = _KEY_IN_QUERY.sub(r"\1<redacted>", text)
    return _ANY_AIZA.sub("<redacted-key>", cleaned)


@dataclass
class ConnectionCheckResult:
    """Outcome of the check. Safe to serialise and to show an operator."""

    attempted: bool
    connected: bool
    model: str
    detail: str = ""
    setup_complete: bool = False
    error_kind: Optional[str] = None
    notes: list[str] = field(default_factory=list)

    def to_report(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "connected": self.connected,
            "setup_complete": self.setup_complete,
            "model": self.model,
            "detail": scrub(self.detail),
            "error_kind": self.error_kind,
            "notes": [scrub(n) for n in self.notes],
            # Stated every time, because "connected" is the one word most likely to be
            # read as more than it means.
            "what_this_proves": (
                "A Live API session opened and accepted this model configuration."
            ),
            "what_this_does_not_prove": (
                "That audio streams, that resampling works, that the voice reads as "
                "Indian English, or that a telephone call would succeed."
            ),
        }


def build_setup_frame(model: str, *, voice: str, language: str) -> dict[str, Any]:
    """The setup message Dograh's Google realtime provider causes to be sent.

    Mirrors pipecat's `GeminiLiveLLMService` construction as Dograh calls it
    (`service_factory.py`: model, voice, language) — audio in, audio out, transcription
    on. Fields Gemini 3.8 Live rejects (`thinking_config`, `proactive_audio`,
    `enable_affective_dialog`) are deliberately absent; each is a hard error, not a
    warning.
    """
    return {
        "setup": {
            "model": f"models/{model}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": voice},
                    },
                    "languageCode": language,
                },
            },
            # Needed for a transcript Draven can persist from an audio-only session.
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
    }


async def _check_async(
    api_key: str, *, model: str, voice: str, language: str, timeout: float
) -> ConnectionCheckResult:
    import websockets

    uri = f"wss://{LIVE_API_HOST}{LIVE_API_PATH}?key={api_key}"
    result = ConnectionCheckResult(attempted=True, connected=False, model=model)
    ws = None
    try:
        # `open_timeout` bounds a hung TCP/TLS handshake; the overall timeout bounds a
        # server that accepts and then never answers.
        ws = await asyncio.wait_for(
            websockets.connect(uri, open_timeout=timeout, close_timeout=2),
            timeout=timeout,
        )
        await ws.send(json.dumps(build_setup_frame(model, voice=voice, language=language)))
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
            frame = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
            if "setupComplete" in frame:
                result.connected = True
                result.setup_complete = True
                result.detail = "Live API accepted the session setup."
                break
            if "error" in frame:
                err = frame["error"] or {}
                status = str(err.get("status") or err.get("code") or "")
                message = str(err.get("message", ""))
                # Classify in-band errors the same way as transport-level ones, so the
                # CLI verdict does not depend on which layer Google reported through.
                if "RESOURCE_EXHAUSTED" in status or status == "429":
                    result.error_kind = "quota_exhausted"
                elif (
                    "PERMISSION_DENIED" in status
                    or "UNAUTHENTICATED" in status
                    or status
                    in (
                        "401",
                        "403",
                    )
                ):
                    result.error_kind = "auth_failed"
                elif "NOT_FOUND" in status or status == "404":
                    result.error_kind = "model_unavailable"
                else:
                    result.error_kind = "api_error"
                result.detail = scrub(f"API rejected setup: {status}: {message}".strip(": "))
                break
    except asyncio.TimeoutError:
        result.error_kind = "timeout"
        result.detail = (
            f"No response from the Live API within {timeout:.0f}s. The key may be "
            "valid but the network may be blocking the WebSocket."
        )
    except Exception as exc:  # noqa: BLE001 - classified below, never re-raised raw
        # Classify by type name rather than importing websockets' exception tree, so a
        # version bump that renames a class does not silently turn a 403 into "unknown".
        kind = type(exc).__name__
        text = scrub(str(exc))
        # A reset or a TLS teardown *before any HTTP status* is not the API rejecting the
        # key — it is the connection never reaching Google. Distinguishing these matters:
        # reporting an egress filter as "your key is wrong" sends an operator to rotate a
        # perfectly good credential.
        if not text.strip() and kind in (
            "ConnectionResetError",
            "SSLZeroReturnError",
            "SSLError",
            "ConnectionClosedError",
            "ConnectionClosedOK",
        ):
            result.error_kind = "network_blocked"
            result.detail = (
                f"Connection to {LIVE_API_HOST} was closed during the TLS/WebSocket "
                "handshake with no HTTP response, and no error text. That pattern means "
                "this network path cannot reach Google's Live API, not that the key was "
                "rejected. Re-run where Google is reachable; nothing here says the key "
                "is invalid."
            )
            return result
        # Ordered most-specific first. The categories below are the ones an operator
        # acts on differently: rotate the key, wait/raise quota, fix the model, or fix
        # the network. Collapsing them into "failed" is what makes a check useless.
        if "429" in text or "ResourceExhausted" in text:
            result.error_kind = "quota_exhausted"
            result.detail = (
                "Google accepted the key but refused for quota or rate reasons (HTTP "
                "429 / RESOURCE_EXHAUSTED). The key is probably valid. The free tier has "
                f"per-minute and per-day limits; retry later. Server said: {text}"
            )
        elif "403" in text or "PERMISSION_DENIED" in text or "InvalidStatus" in kind:
            result.error_kind = "auth_failed"
            result.detail = (
                "Google refused the key (HTTP 403 / PERMISSION_DENIED). The key is "
                "wrong, revoked, or the Gemini API is not enabled for its project — "
                f"that is an authentication problem, not a network one. Server said: {text}"
            )
        elif "401" in text or "UNAUTHENTICATED" in text:
            result.error_kind = "auth_failed"
            result.detail = (
                "Google rejected the credential as unauthenticated (HTTP 401). The key "
                f"string is not a valid API key. Server said: {text}"
            )
        elif "404" in text or "NOT_FOUND" in text:
            result.error_kind = "model_unavailable"
            result.detail = (
                "The endpoint or model was not found for this key. If the key is valid, "
                "is the model available on your tier? "
                f"Server said: {text}"
            )
        elif kind == "InvalidURI":
            result.error_kind = "request_invalid"
            result.detail = f"The Live API URI was rejected before connecting. {text}"
        else:
            result.error_kind = "unexpected_error"
            result.detail = f"{kind}: {text}"
    finally:
        if ws is not None:
            # Closing must never raise over a result that is already known.
            with contextlib.suppress(Exception):
                await ws.close()
    return result


def check_connection(
    api_key: Optional[str],
    *,
    model: str,
    voice: str,
    language: str,
    timeout: float = 20.0,
) -> ConnectionCheckResult:
    """Open one Live API session and report whether setup was accepted.

    Returns `attempted=False` rather than raising when no key is configured, because
    "not attempted" and "attempted and failed" are different answers and the milestone
    asks for both separately.
    """
    if not api_key or not api_key.strip():
        return ConnectionCheckResult(
            attempted=False,
            connected=False,
            model=model,
            detail=(
                "No Gemini credential is stored. Nothing was attempted, so this is not "
                "evidence that the key is wrong — there is no key to test."
            ),
            error_kind="not_configured",
        )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError(
            "check_connection() must not be called from inside a running event loop; "
            "use check_connection_async()."
        )
    return asyncio.run(
        _check_async(api_key.strip(), model=model, voice=voice, language=language, timeout=timeout)
    )


async def check_connection_async(
    api_key: Optional[str],
    *,
    model: str,
    voice: str,
    language: str,
    timeout: float = 20.0,
) -> ConnectionCheckResult:
    if not api_key or not api_key.strip():
        return check_connection(None, model=model, voice=voice, language=language)
    return await _check_async(
        api_key.strip(), model=model, voice=voice, language=language, timeout=timeout
    )


__all__ = [
    "ConnectionCheckResult",
    "LIVE_API_HOST",
    "LIVE_API_PATH",
    "build_setup_frame",
    "check_connection",
    "check_connection_async",
    "scrub",
]
