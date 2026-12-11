"""Sarvam TTS streaming lifecycle, modelled from pipecat's source.

This is a **state-machine model**, not a client. It never opens a socket, holds no
API key, and is not used by the application. It exists because the TTS streaming
contract has several behaviours that are easy to state wrongly in a document and
cheap to pin in code:

* When the connection opens, what is sent, and in what order.
* What a text chunk produces, and when audio actually starts flowing.
* How completion is signalled — Sarvam sends ``{"type": "event", "data":
  {"event_type": "final"}}``, per ``services/sarvam/tts.py``.
* What happens on an error mid-stream, and on disconnect.
* Whether silence is inserted at the end of an utterance.

That last one is the subject of a correction. Dograh constructs
``SarvamTTSService(..., silence_time_s=1.0)``, which reads as "insert one second
of silence". It does nothing of the kind: in pipecat, ``silence_time_s`` is only
consulted when ``push_silence_after_stop=True``, that parameter defaults to
``False``, and Sarvam's own constructor does not override it (verified at
``services/tts_service.py:204-206,347`` and ``services/sarvam/tts.py``'
``super().__init__`` call, which passes ``push_text_frames``, ``pause_frame_processing``,
``push_stop_frames`` and ``push_start_frame`` — but not
``push_silence_after_stop``).

So the honest statement is: **no trailing silence is inserted by this
configuration.** Any silence a candidate hears comes from the transport or from
the pause before the next turn, not from Sarvam.

Verified message shapes (``services/sarvam/tts.py``)::

    connect  -> wss://api.sarvam.ai/text-to-speech/ws?model=<m>&send_completion_event=true
                header  api-subscription-key: <key>
    send     -> {"type": "config",  ...speech_sample_rate, output_audio_codec...}
    send     -> {"type": "text",    "data": {"text": "<chunk>"}}
    send     -> {"type": "flush"}
    recv     -> {"type": "audio",   "data": {"audio": "<base64>"}}
    recv     -> {"type": "event",   "data": {"event_type": "final"}}
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Iterator

#: The endpoint Sarvam's pipecat service connects to. Recorded, never dialled.
SARVAM_WS_URL = "wss://api.sarvam.ai/text-to-speech/ws"
#: Query parameter Sarvam's service appends so completion events are delivered.
SEND_COMPLETION_EVENT_PARAM = "send_completion_event=true"
#: Header carrying the API key. Not a query parameter — a key in a URL is logged
#: by every proxy on the path.
API_KEY_HEADER = "api-subscription-key"
#: Keepalive interval pipecat's service requests, in seconds.
KEEPALIVE_INTERVAL_S = 20


class FrameType(str, Enum):
    """Frames the service emits, in the order a healthy call produces them."""

    STARTED = "tts_started"
    AUDIO = "tts_audio"
    STOPPED = "tts_stopped"
    ERROR = "tts_error"


class ConnectionState(str, Enum):
    """States the WebSocket moves through."""

    IDLE = "idle"
    CONNECTING = "connecting"
    CONFIGURED = "configured"
    STREAMING = "streaming"
    COMPLETED = "completed"
    FAILED = "failed"
    CLOSED = "closed"


@dataclass(frozen=True)
class WireMessage:
    """One message in either direction, with the key never rendered."""

    direction: str  # "send" | "recv"
    kind: str  # "config" | "text" | "flush" | "audio" | "event"
    payload: dict = field(default_factory=dict)

    def __repr__(self) -> str:  # pragma: no cover - trivial
        # The config message can carry the API key header in some versions. A
        # repr that prints payloads would leak it into a test failure message.
        keys = sorted(self.payload)
        return f"WireMessage({self.direction}, {self.kind}, keys={keys})"


class SarvamStreamModel:
    """A deterministic model of one synthesis request.

    The model is driven by explicit calls (``connect``, ``send_text``,
    ``flush``, ``receive``) so a test can assert the exact sequence, including
    the failure sequences, without a network or a sleeping thread.
    """

    def __init__(
        self,
        *,
        model: str = "bulbul:v4-flash",
        sample_rate: int = 24000,
        push_silence_after_stop: bool = False,
        silence_time_s: float = 1.0,
    ):
        self.model = model
        self.sample_rate = sample_rate
        self.push_silence_after_stop = push_silence_after_stop
        self.silence_time_s = silence_time_s
        self.state = ConnectionState.IDLE
        self.log: list[WireMessage] = []
        self._audio_messages = 0
        self._final_seen = False
        self._text_buffer: list[str] = []

    # -- lifecycle ------------------------------------------------------- #
    def connect(self) -> None:
        """Open the socket and send the config frame.

        Two sends, in this order: the connection, then ``config``. pipecat calls
        ``_send_config()`` before any text, and a service that sent text first
        would get its settings ignored.
        """
        if self.state is not ConnectionState.IDLE:
            raise RuntimeError(f"cannot connect from {self.state}")
        self.state = ConnectionState.CONNECTING
        self.log.append(WireMessage("send", "connect", {"url": SARVAM_WS_URL}))
        self.state = ConnectionState.CONFIGURED
        self.log.append(
            WireMessage(
                "send",
                "config",
                {
                    "speech_sample_rate": str(self.sample_rate),
                    "output_audio_codec": "linear16",
                    "model": self.model,
                },
            )
        )

    def send_text(self, text: str) -> None:
        """Queue a text chunk. No audio is produced until ``receive``."""
        if self.state is not ConnectionState.CONFIGURED:
            raise RuntimeError(f"cannot send text in {self.state}")
        self._text_buffer.append(text)
        self.log.append(WireMessage("send", "text", {"text": text}))
        self.state = ConnectionState.STREAMING

    def flush(self) -> None:
        """Signal end of input for this context.

        pipecat sends ``{"type": "flush"}`` so the server synthesises any text it
        is still holding. Without a flush, the tail of an utterance can be lost —
        which is the failure mode that makes a final word disappear.
        """
        if self.state is not ConnectionState.STREAMING:
            raise RuntimeError(f"cannot flush in {self.state}")
        self.log.append(WireMessage("send", "flush"))

    def receive_audio(self, chunks: int = 1) -> None:
        self.log.extend(WireMessage("recv", "audio") for _ in range(chunks))
        self._audio_messages += chunks

    def receive_final(self) -> None:
        """The server's completion event. Emits ``tts_stopped``."""
        self.log.append(WireMessage("recv", "event", {"event_type": "final"}))
        self._final_seen = True
        self.state = ConnectionState.COMPLETED
        self.log.append(WireMessage("send", FrameType.STOPPED.value))

    def receive_error(self) -> None:
        """A server-side error mid-stream.

        pipecat raises and the pipeline emits an ``ErrorFrame``; the connection is
        torn down. It does **not** retry within the same turn, so a mid-sentence
        failure truncates the sentence.
        """
        self.log.append(WireMessage("recv", "event", {"event_type": "error"}))
        self.state = ConnectionState.FAILED
        self.log.append(WireMessage("send", FrameType.ERROR.value))

    def disconnect(self) -> None:
        self.state = ConnectionState.CLOSED
        self.log.append(WireMessage("send", "close"))

    # -- derived facts ---------------------------------------------------- #
    @property
    def audio_started(self) -> bool:
        return self._audio_messages > 0

    @property
    def completion_signalled(self) -> bool:
        return self._final_seen

    @property
    def text_sent(self) -> str:
        return "".join(self._text_buffer)

    def frames(self) -> Iterator[FrameType]:
        """The TTS frames the pipeline would see, in order."""
        if self._audio_messages:
            yield FrameType.STARTED
            for _ in range(self._audio_messages):
                yield FrameType.AUDIO
        if self._final_seen:
            yield FrameType.STOPPED

    def emitted_silence_samples(self) -> int:
        """Samples of trailing silence this configuration inserts.

        Zero unless ``push_silence_after_stop`` is True — which it is not in
        Dograh's construction. Returned as a number rather than a comment so a
        test can assert the zero.
        """
        if not self.push_silence_after_stop:
            return 0
        return int(self.silence_time_s * self.sample_rate)


#: What Dograh actually passes. Named so the report and the tests cite one value.
DOGRAH_SILENCE_TIME_S = 1.0
#: pipecat's default, and what Sarvam's constructor leaves it at.
PIPECAT_PUSH_SILENCE_DEFAULT = False


def dograh_configuration() -> SarvamStreamModel:
    """A model configured exactly as Dograh constructs ``SarvamTTSService``."""
    return SarvamStreamModel(
        silence_time_s=DOGRAH_SILENCE_TIME_S,
        push_silence_after_stop=PIPECAT_PUSH_SILENCE_DEFAULT,
    )


__all__ = [
    "API_KEY_HEADER",
    "ConnectionState",
    "DOGRAH_SILENCE_TIME_S",
    "FrameType",
    "KEEPALIVE_INTERVAL_S",
    "PIPECAT_PUSH_SILENCE_DEFAULT",
    "SARVAM_WS_URL",
    "SEND_COMPLETION_EVENT_PARAM",
    "SarvamStreamModel",
    "WireMessage",
    "dograh_configuration",
]
