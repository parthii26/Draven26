"""Sarvam WebSocket streaming: lifecycle, completion, failure, and silence.

Two claims are under test.

1. **Sarvam streams.** Verified from pipecat 1.18.0 source and pinned here: the
   service is a ``WebsocketTTSService``, connects to a ``wss://`` endpoint, sends
   ``config`` then ``text`` then ``flush``, and receives base64 audio followed by
   an ``event: final``.

2. **No silence is inserted.** Dograh passes ``silence_time_s=1.0``, which reads
   as a one-second pause at the end of every utterance. It is inert: the value is
   only read when ``push_silence_after_stop=True``, that parameter defaults to
   ``False`` in pipecat, and Sarvam's constructor does not set it.

The model is a state machine in :mod:`app.adapters.sarvam_stream`. It is not a
client and makes no network call; the tests assert the sequence a real client
would follow, which is what can be checked without an account.
"""

from __future__ import annotations

import pytest

from app.adapters.sarvam_stream import (
    API_KEY_HEADER,
    DOGRAH_SILENCE_TIME_S,
    KEEPALIVE_INTERVAL_S,
    PIPECAT_PUSH_SILENCE_DEFAULT,
    SARVAM_WS_URL,
    ConnectionState,
    FrameType,
    SarvamStreamModel,
    WireMessage,
    dograh_configuration,
)


# --------------------------------------------------------------------------- #
# Connection lifecycle
# --------------------------------------------------------------------------- #
class TestConnectionLifecycle:
    def test_the_endpoint_is_a_secure_websocket(self):
        assert SARVAM_WS_URL.startswith("wss://")
        assert "/text-to-speech" in SARVAM_WS_URL

    def test_the_api_key_travels_in_a_header_not_a_url(self):
        # A key in a query string is written to every access log on the path.
        assert API_KEY_HEADER == "api-subscription-key"
        assert "key" not in SARVAM_WS_URL.lower()

    def test_connecting_sends_config_before_any_text(self):
        stream = dograh_configuration()
        stream.connect()
        assert [m.kind for m in stream.log] == ["connect", "config"]
        assert stream.state is ConnectionState.CONFIGURED

    def test_the_config_declares_linear16_at_24k(self):
        stream = dograh_configuration()
        stream.connect()
        config = next(m for m in stream.log if m.kind == "config")
        assert config.payload["output_audio_codec"] == "linear16"
        assert config.payload["speech_sample_rate"] == "24000"

    def test_text_cannot_be_sent_before_connecting(self):
        # Rather than silently buffering, the model refuses: a connection that
        # never opened must fail loudly, not drop the first sentence.
        with pytest.raises(RuntimeError):
            SarvamStreamModel().send_text("hello")

    def test_connecting_twice_is_refused(self):
        stream = dograh_configuration()
        stream.connect()
        with pytest.raises(RuntimeError):
            stream.connect()

    def test_a_keepalive_interval_is_recorded(self):
        # pipecat requests a 20 s keepalive; a long silence between turns would
        # otherwise let an idle proxy drop the socket mid-call.
        assert KEEPALIVE_INTERVAL_S == 20


class TestAudioFrames:
    def test_text_produces_audio_only_when_the_server_sends_it(self):
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("Hello, this is Draven.")
        assert not stream.audio_started, "no audio until the server responds"
        stream.receive_audio(3)
        assert stream.audio_started

    def test_frame_order_is_started_then_audio_then_stopped(self):
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("Hello.")
        stream.flush()
        stream.receive_audio(2)
        stream.receive_final()
        frames = list(stream.frames())
        assert frames[0] is FrameType.STARTED
        assert frames[-1] is FrameType.STOPPED
        assert frames.count(FrameType.AUDIO) == 2

    def test_a_flush_is_sent_to_synthesise_held_text(self):
        # Without a flush the tail of an utterance can be dropped, which is how a
        # last word disappears.
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("one two three")
        stream.flush()
        assert "flush" in [m.kind for m in stream.log]

    def test_flush_before_any_text_is_refused(self):
        stream = dograh_configuration()
        stream.connect()
        with pytest.raises(RuntimeError):
            stream.flush()


class TestCompletion:
    def test_completion_is_signalled_by_a_server_event_not_a_timer(self):
        # pipecat emits TTSStoppedFrame on the "final" event rather than waiting
        # for a stop-frame timeout, so the bot-stopped boundary tracks the audio.
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("done")
        stream.flush()
        stream.receive_audio(1)
        assert not stream.completion_signalled
        stream.receive_final()
        assert stream.completion_signalled
        assert stream.state is ConnectionState.COMPLETED

    def test_a_stream_that_never_completes_does_not_report_stopped(self):
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("truncated mid-sentence")
        stream.receive_audio(1)
        assert FrameType.STOPPED not in list(stream.frames())


class TestFailureHandling:
    def test_a_server_error_moves_to_failed_and_emits_an_error_frame(self):
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("hello")
        stream.receive_error()
        assert stream.state is ConnectionState.FAILED
        assert FrameType.ERROR in [m.kind for m in stream.log]

    def test_a_failed_stream_does_not_retry_within_the_turn(self):
        # pipecat raises; the sentence is truncated. A retry would duplicate audio
        # the candidate already heard.
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("hello")
        stream.receive_error()
        assert stream.state is ConnectionState.FAILED
        with pytest.raises(RuntimeError):
            stream.send_text("retry")

    def test_disconnect_is_explicit(self):
        stream = dograh_configuration()
        stream.connect()
        stream.disconnect()
        assert stream.state is ConnectionState.CLOSED

    def test_a_failed_stream_can_be_replaced_by_a_fresh_one(self):
        # The pipeline reconnects on the next turn with a new service instance;
        # the failed object is not reused.
        broken = dograh_configuration()
        broken.connect()
        broken.receive_error()
        fresh = dograh_configuration()
        fresh.connect()
        assert fresh.state is ConnectionState.CONFIGURED


# --------------------------------------------------------------------------- #
# The silence correction
# --------------------------------------------------------------------------- #
class TestSilenceHandling:
    def test_dograhs_silence_time_does_not_insert_silence(self):
        # The headline correction. Dograh passes 1.0 s; nothing is inserted.
        stream = dograh_configuration()
        assert stream.silence_time_s == DOGRAH_SILENCE_TIME_S == 1.0
        assert stream.emitted_silence_samples() == 0

    def test_pipecats_default_is_what_makes_it_inert(self):
        assert PIPECAT_PUSH_SILENCE_DEFAULT is False

    def test_silence_would_only_appear_if_the_flag_were_set(self):
        # Give the claim a falsifiable counterpart: with the flag on, the number
        # is non-zero. Otherwise "zero" could be a bug rather than a fact.
        stream = SarvamStreamModel(push_silence_after_stop=True, silence_time_s=1.0)
        assert stream.emitted_silence_samples() == 24000

    def test_the_inert_flag_is_recorded_in_the_provider_stack_constant(self):
        from app.adapters.provider_stack import DOGRAH_SILENCE_TIME_IS_INERT

        assert DOGRAH_SILENCE_TIME_IS_INERT is True

    def test_no_silence_frame_is_emitted_in_a_full_healthy_cycle(self):
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("A full turn.")
        stream.flush()
        stream.receive_audio(2)
        stream.receive_final()
        kinds = [m.kind for m in stream.log]
        assert "silence" not in kinds

    def test_silence_between_turns_is_not_sarvams(self):
        # Recorded so a report never attributes an inter-turn pause to the TTS
        # vendor: the pause is end-of-turn detection plus synthesis latency.
        stream = dograh_configuration()
        stream.connect()
        stream.send_text("first")
        stream.flush()
        stream.receive_audio(1)
        stream.receive_final()
        assert stream.emitted_silence_samples() == 0


# --------------------------------------------------------------------------- #
# Secrets
# --------------------------------------------------------------------------- #
class TestWireMessagesDoNotLeakKeys:
    def test_a_wire_message_repr_shows_keys_not_values(self):
        # A config payload can carry credential-bearing fields; a repr that
        # printed values would put the key in a test failure message.
        message = WireMessage("send", "config", {"api_key": "sk-live-SECRETVALUE"})
        assert "sk-live-SECRETVALUE" not in repr(message)
        assert "api_key" in repr(message)


# --------------------------------------------------------------------------- #
# The model is documentation, not a client
# --------------------------------------------------------------------------- #
class TestNoNetworkOrDependency:
    def test_the_module_imports_no_network_client(self):
        import ast
        import inspect

        from app.adapters import sarvam_stream

        tree = ast.parse(inspect.getsource(sarvam_stream))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert imported & {"websockets", "httpx", "requests", "aiohttp", "socket", "ssl"} == set()

    def test_the_module_opens_no_socket_even_when_driven_fully(self, monkeypatch):
        import socket

        def explode(*args, **kwargs):
            raise AssertionError("sarvam_stream opened a socket")

        monkeypatch.setattr(socket, "socket", explode)
        monkeypatch.setattr(socket, "create_connection", explode)
        monkeypatch.setattr(socket, "getaddrinfo", explode)

        stream = dograh_configuration()
        stream.connect()
        stream.send_text("hello")
        stream.flush()
        stream.receive_audio(1)
        stream.receive_final()
        assert stream.completion_signalled

    def test_it_is_not_imported_by_the_application(self):
        import pathlib

        app_dir = pathlib.Path(__file__).resolve().parents[1] / "app"
        for path in app_dir.rglob("*.py"):
            if path.name == "sarvam_stream.py":
                continue
            assert "sarvam_stream" not in path.read_text(), path
