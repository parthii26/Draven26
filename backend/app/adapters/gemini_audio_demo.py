"""Smallest real audio-streaming demonstration against Gemini Live.

What this proves, and what it deliberately cannot do
----------------------------------------------------
It opens a genuine Live API session, streams **synthetic** 16 kHz PCM audio in, and
counts the audio bytes and transcripts that come back. That exercises the parts a
handshake alone does not: chunked input, the model's audio response, and the
transcription path Draven needs for its transcript store.

It cannot carry candidate audio, and that is a structural guarantee rather than a
comment: **there is no input parameter.** The audio source is a generator in this module
that synthesises a tone and a spoken-word-shaped envelope. There is no file path, no
microphone, no bytes argument, and no way for a caller to substitute a source. If someone
later needs to stream a real recording, they have to change this file, which is the point
at which the pre-consent question must be answered rather than quietly skipped.

Why the consent precondition does not block this
------------------------------------------------
:func:`app.adapters.gemini_realtime.realtime_session_preconditions` requires the DTMF
gate to have released a call before a session connects, because connecting is the
disclosure. That applies to a **call**. This demonstration involves no call, no
candidate and no third party — the audio is a generated tone. So it is not a bypass of
the gate; it is a different subject entirely. The gate itself remains untouched and
still releases nothing.
"""

from __future__ import annotations

import asyncio
import json
import math
import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from app.adapters.audio_pipeline import GEMINI_INPUT_RATE
from app.adapters.gemini_live_check import LIVE_API_HOST, LIVE_API_PATH, scrub

#: 20 ms of audio per frame. Gemini's docs ask for 20-100 ms chunks; 20 ms is the
#: smallest that keeps latency low without flooding the socket with tiny frames.
FRAME_MS = 20

#: How much synthetic audio to send. 2 s is long enough for the model to respond
#: audibly and short enough not to waste the free tier.
TOTAL_MS = 2_000


def synthetic_pcm_16k(total_ms: int = TOTAL_MS) -> list[int]:
    """Generate 16 kHz mono PCM shaped like speech, not like a pure tone.

    A sine wave alone tends to be treated as noise and can produce no response, which
    would make a failed demo look like a working one that simply stayed quiet. This
    modulates amplitude in syllable-length bursts and sweeps pitch, so there is something
    voice-like for the model to react to — while remaining obviously synthetic.
    """
    rate = GEMINI_INPUT_RATE
    n = rate * total_ms // 1000
    samples: list[int] = []
    for i in range(n):
        t = i / rate
        # ~4 syllables/second, each with an attack/decay envelope.
        syllable = (t * 4.0) % 1.0
        env = math.sin(math.pi * syllable) ** 2
        # Pitch glides within each syllable, roughly a falling female question.
        f0 = 190.0 - 40.0 * syllable
        # Two harmonics so the spectrum is not a single spike.
        v = math.sin(2 * math.pi * f0 * t) + 0.4 * math.sin(2 * math.pi * 2 * f0 * t)
        samples.append(int(9000 * env * v))
    return samples


def frames_from(samples: list[int], frame_ms: int = FRAME_MS, rate: int = GEMINI_INPUT_RATE):
    """Split PCM into fixed-duration little-endian byte frames."""
    per = rate * frame_ms // 1000
    for start in range(0, len(samples), per):
        chunk = samples[start : start + per]
        if len(chunk) < per:
            # Pad the tail so every frame is exactly `frame_ms` at the declared rate.
            # A short final frame is rejected by some realtime endpoints as a partial
            # sample, and it is cheaper to pad with silence than to reason about it.
            chunk = chunk + [0] * (per - len(chunk))
        yield struct.pack(f"<{len(chunk)}h", *chunk)


@dataclass
class AudioDemoResult:
    attempted: bool = False
    connected: bool = False
    setup_complete: bool = False
    frames_sent: int = 0
    bytes_sent: int = 0
    audio_bytes_received: int = 0
    input_transcript: str = ""
    output_transcript: str = ""
    error_kind: Optional[str] = None
    detail: str = ""
    notes: list[str] = field(default_factory=list)

    def to_report(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "connected": self.connected,
            "setup_complete": self.setup_complete,
            "frames_sent": self.frames_sent,
            "bytes_sent": self.bytes_sent,
            "audio_bytes_received": self.audio_bytes_received,
            "input_transcript": scrub(self.input_transcript),
            "output_transcript": scrub(self.output_transcript),
            "error_kind": self.error_kind,
            "detail": scrub(self.detail),
            "notes": [scrub(n) for n in self.notes],
            "audio_source": "synthetic tone (no candidate audio, no microphone)",
            "what_this_proves": (
                "Audio was streamed to a live Gemini session at 16 kHz and the model's "
                "response audio and transcript came back."
            ),
            "what_this_does_not_prove": (
                "That a telephone call works: no Vobiz leg, no 8 kHz mu-law carrier, no "
                "consent gate in the path, and no barge-in timing on a real line."
            ),
        }


def _pcm_out(frame: dict[str, Any]) -> Optional[bytes]:
    """Extract inline audio bytes from a server-content frame, if present."""
    import base64

    sc = frame.get("serverContent") or {}
    for part in (sc.get("modelTurn") or {}).get("parts") or []:
        inline = part.get("inlineData") or {}
        data = inline.get("data")
        if data:
            try:
                return base64.b64decode(data)
            except Exception:  # noqa: BLE001 - a malformed frame is not a hard failure
                return None
    return None


async def _run_async(api_key: str, *, model: str, voice: str, language: str, timeout: float):
    import websockets

    from app.adapters.gemini_live_check import build_setup_frame

    result = AudioDemoResult(attempted=True)
    uri = f"wss://{LIVE_API_HOST}{LIVE_API_PATH}?key={api_key}"
    ws = None
    try:
        ws = await asyncio.wait_for(
            websockets.connect(uri, open_timeout=timeout, close_timeout=2), timeout=timeout
        )
        await ws.send(json.dumps(build_setup_frame(model, voice=voice, language=language)))

        # Wait for setup before sending audio: a session that is not ready drops frames,
        # and silently dropped frames would look like a working stream that got no reply.
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        frame = json.loads(raw if isinstance(raw, str) else raw.decode())
        if "setupComplete" not in frame:
            result.error_kind = "setup_rejected"
            result.detail = scrub(f"Setup was not accepted: {json.dumps(frame)[:300]}")
            return result
        result.connected = result.setup_complete = True

        audio = synthetic_pcm_16k()
        for payload in frames_from(audio):
            await ws.send(
                json.dumps(
                    {
                        "realtimeInput": {
                            "audio": {
                                "mimeType": f"audio/pcm;rate={GEMINI_INPUT_RATE}",
                                "data": __import__("base64").b64encode(payload).decode(),
                            }
                        }
                    }
                )
            )
            result.frames_sent += 1
            result.bytes_sent += len(payload)
            # Pace frames in real time. Blasting 2 s of audio instantly gives the model
            # no chance to emit a response and looks like a broken stream.
            await asyncio.sleep(FRAME_MS / 1000)

        # Collect the response for a bounded window.
        deadline = asyncio.get_running_loop().time() + max(timeout, 15.0)
        while asyncio.get_running_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
            except asyncio.TimeoutError:
                break
            f = json.loads(raw if isinstance(raw, str) else raw.decode())
            if "serverContent" in f:
                audio_out = _pcm_out(f)
                if audio_out:
                    result.audio_bytes_received += len(audio_out)
                sc = f["serverContent"]
                it = sc.get("inputTranscription") or {}
                if it.get("text"):
                    result.input_transcript += it["text"]
                ot = sc.get("outputTranscription") or {}
                if ot.get("text"):
                    result.output_transcript += ot["text"]
                if sc.get("turnComplete") and result.audio_bytes_received:
                    break
            elif "error" in f:
                result.error_kind = "api_error"
                result.detail = scrub(json.dumps(f["error"])[:300])
                break
    except asyncio.TimeoutError:
        result.error_kind = "timeout"
        result.detail = f"No response within {timeout:.0f}s."
    except Exception as exc:  # noqa: BLE001
        kind = type(exc).__name__
        text = scrub(str(exc))
        if not text.strip() and kind in ("ConnectionResetError", "SSLZeroReturnError", "SSLError"):
            result.error_kind = "network_blocked"
            result.detail = (
                f"TLS/WebSocket handshake to {LIVE_API_HOST} closed with no HTTP response. "
                "That is a network path problem, not a key problem."
            )
        elif "429" in text or "RESOURCE_EXHAUSTED" in text:
            result.error_kind = "quota_exhausted"
            result.detail = text
        elif "403" in text or "PERMISSION_DENIED" in text:
            result.error_kind = "auth_failed"
            result.detail = text
        else:
            result.error_kind = "unexpected_error"
            result.detail = f"{kind}: {text}"
    finally:
        if ws is not None:
            import contextlib

            with contextlib.suppress(Exception):
                await ws.close()
    return result


def run_demo(
    api_key: Optional[str], *, model: str, voice: str, language: str, timeout: float = 20.0
) -> AudioDemoResult:
    """Stream synthetic audio through a real Gemini Live session."""
    if not api_key or not api_key.strip():
        return AudioDemoResult(
            attempted=False,
            error_kind="not_configured",
            detail="No Gemini credential stored; nothing was attempted.",
        )
    return asyncio.run(
        _run_async(api_key.strip(), model=model, voice=voice, language=language, timeout=timeout)
    )


__all__ = [
    "AudioDemoResult",
    "FRAME_MS",
    "TOTAL_MS",
    "frames_from",
    "run_demo",
    "synthetic_pcm_16k",
]
