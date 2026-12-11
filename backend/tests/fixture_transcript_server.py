"""A local HTTPS fixture server that stands in for the provider's download API.

Why a real server, not a fake callable
--------------------------------------
It would be easy to "prove" transcript retrieval by calling
:func:`app.adapters.transcript_fetch.fetch_transcript` with a recording fake and
asserting on its arguments. That tests the validator, but it never executes the
transport, the TLS handshake, the byte cap, or the redirect revalidation against
a *real* socket. M2.5 was criticised for exactly this shape of gap.

So this module serves a real HTTPS endpoint on ``127.0.0.1`` and the production
transport dials it. The only thing replaced is the resolver: ``files.example.invalid``
is mapped to loopback by an injected resolver, because the real DNS answer for an
RFC 2606 address is (correctly) nothing at all.

Confined to local testing
-------------------------
* It binds ``127.0.0.1`` only, on an ephemeral port.
* Its TLS certificate is generated on the fly for ``files.example.invalid``.
* The private key never leaves the temporary directory and is never committed.
* It is only ever constructed from test code; no application import reaches it.

The certificate is self-signed, so the transport is given a CA bundle containing
exactly that certificate. Certificate verification is **not** disabled: the
production transport has no such switch, by design.
"""

from __future__ import annotations

import http.server
import json
import ssl
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

#: The reserved hostname every fixture URL uses. RFC 2606 guarantees it can never
#: be a real destination, so a mistake here cannot reach the internet.
FIXTURE_HOST = "files.example.invalid"


def _generate_certificate(directory: Path, host: str = FIXTURE_HOST) -> tuple[Path, Path]:
    """Create a self-signed certificate for ``host`` using the ``openssl`` CLI.

    Returns ``(cert_path, key_path)``. Kept out of the package proper: this is
    test scaffolding, and shipping cert generation as a library feature would
    invite somebody to disable verification with it.
    """
    cert = directory / "fixture-cert.pem"
    key = directory / "fixture-key.pem"
    import subprocess

    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "2",
            "-subj", f"/CN={host}",
            "-addext", f"subjectAltName=DNS:{host}",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@dataclass
class FixtureServer:
    """A running HTTPS server. Use as a context manager."""

    document: Any = None
    content_type: str = "application/json"
    status_code: int = 200
    #: Extra behaviour hooks, keyed by a name a test can trigger.
    redirect_to: Optional[str] = None
    redirect_status: int = 302
    encode_as: str = "json"
    delay_seconds: float = 0.0

    #: Port to bind. 443 by default so the URL is a genuine default-HTTPS URL and
    #: the production port rule ("only the HTTPS default") is never relaxed to
    #: accommodate the fixture. An ephemeral port is used only if 443 is taken.
    port: Optional[int] = None

    requests: list[dict] = field(default_factory=list)
    _server: Any = None
    _thread: Any = None
    _tmpdir: Any = None

    # ---------------------------------------------------------------- #
    @property
    def bound_port(self) -> int:
        return self._server.server_address[1]

    @property
    def ca_bundle(self) -> str:
        return str(self._cert)

    def base_url(self) -> str:
        """The canonical origin. Port 443 is implied, never written out.

        Emitting ``:443`` explicitly would be a different string that the port
        rule happens to accept, but the whole point is to exercise the same URL
        shape a real provider would hand us.
        """
        port = self.bound_port
        if port == 443:
            return f"https://{FIXTURE_HOST}"
        return f"https://{FIXTURE_HOST}:{port}"

    def transcript_url(self, run_id: str = "918273") -> str:
        return f"{self.base_url()}/api/v1/public/download/workflow/tok_{run_id}/transcript"

    # ---------------------------------------------------------------- #
    def start(self) -> "FixtureServer":
        import tempfile

        self._tmpdir = tempfile.TemporaryDirectory(prefix="draven-fixture-")
        directory = Path(self._tmpdir.name)
        self._cert, key = _generate_certificate(directory, FIXTURE_HOST)

        handler = _make_handler(self)
        # Prefer 443 so the URL shape matches production. Falling back keeps the
        # suite runnable on a host where 443 is unavailable; the port rule is
        # never weakened to compensate.
        preferred = 443 if self.port is None else self.port
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", preferred), handler)
        except OSError:
            if preferred != 443:
                raise
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        httpd.daemon_threads = True

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(self._cert), keyfile=str(key))
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)

        self._server = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)
            self._server = None
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None

    def __enter__(self) -> "FixtureServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ---------------------------------------------------------------- #
    def body(self) -> bytes:
        if isinstance(self.document, (bytes, bytearray)):
            return bytes(self.document)
        if isinstance(self.document, str):
            return self.document.encode("utf-8")
        if self.document is None:
            return b"{}"
        return json.dumps(self.document).encode("utf-8")


def _make_handler(server: FixtureServer):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: object) -> None:  # silence test output
            pass

        def do_GET(self) -> None:  # stdlib naming; noqa not needed (N not enabled)
            import time

            server.requests.append(
                {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}}
            )
            if server.delay_seconds:
                time.sleep(server.delay_seconds)

            if server.redirect_to is not None:
                self.send_response(server.redirect_status)
                self.send_header("Location", server.redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            payload = server.body()
            self.send_response(server.status_code)
            self.send_header("Content-Type", server.content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Handler


__all__ = ["FIXTURE_HOST", "FixtureServer"]
