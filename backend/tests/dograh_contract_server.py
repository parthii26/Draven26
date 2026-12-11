"""A local stand-in for the Dograh API, modelling the verified contracts.

This is **not** a Dograh simulator and must never be described as one. It is an
HTTP server that speaks the shapes documented in the Dograh repository so that the
real :class:`~app.adapters.dograh_boundary.DograhAdapter` can be exercised over a
genuine socket, with a genuine TLS handshake, without a provider, an account, a key
or a telephone call.

Why a socket and not a stub transport
-------------------------------------
A mocked transport object proves that the adapter calls a Python method. It does
not prove that the URL, header, body, status-code handling, timeout and retry paths
work. Every defect this milestone is likely to have — a doubled slash in the path, a
key sent in the wrong header, a retry that fires on a 401 — lives *below* the
transport interface. So the tests run the client for real.

Design notes
------------
* **TLS is real.** The certificate is generated per-test into a temporary
  directory. The client verifies it against a temporary trust store. There is no
  "disable verification" flag anywhere, because adding one for tests is how it ends
  up enabled in production.
* **Behaviour is scripted per test.** ``MockDograhServer.scenario`` holds the
  response for each route, so a test can model a 401, a timeout, a malformed body
  or an exhausted retry budget without a new server.
* **It records what it received.** ``received`` lets a test assert the exact path,
  the auth header and the decoded body.
"""

from __future__ import annotations

import json
import ssl
import tempfile
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

# --------------------------------------------------------------------------- #
# Certificate generation
# --------------------------------------------------------------------------- #
def _generate_self_signed_cert(directory: Path) -> tuple[Path, Path]:
    """Create a certificate for ``127.0.0.1`` and return ``(cert, key)``.

    Uses ``cryptography`` when available, otherwise ``openssl``. Both are already
    present in this environment; the test skips if neither is, rather than
    weakening TLS verification to compensate.
    """
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    subject = "/CN=127.0.0.1"

    try:  # Preferred: no subprocess.
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        import datetime

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName("localhost"), x509.IPAddress(__import__("ipaddress").IPv4Address("127.0.0.1"))]
                ),
                critical=False,
            )
            .sign(key, hashes.SHA256())
        )
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return cert_path, key_path
    except ImportError:
        pass

    import subprocess

    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key_path), "-out", str(cert_path),
            "-days", "1", "-subj", subject,
            "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
        ],
        check=True,
        capture_output=True,
    )
    return cert_path, key_path


# --------------------------------------------------------------------------- #
# Scenario model
# --------------------------------------------------------------------------- #
@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: Mapping[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None

    @property
    def api_key(self) -> Optional[str]:
        return self.headers.get("X-API-Key")


@dataclass
class RouteResponse:
    """What one route should do.

    ``delay_seconds`` models a timeout without a second server; ``raw_body``
    models a malformed payload that cannot be expressed as JSON.
    """

    status: int = 200
    body: Any = field(default_factory=dict)
    raw_body: Optional[bytes] = None
    delay_seconds: float = 0.0
    #: When set, the connection is closed without a response (network failure).
    drop_connection: bool = False


def _ok_trigger(run_id: int = 4242, name: str = "outbound run") -> RouteResponse:
    return RouteResponse(status=200, body={
        "status": "success",
        "workflow_run_id": run_id,
        "workflow_run_name": name,
    })


def run_payload(
    *,
    run_id: int = 4242,
    workflow_id: int = 77,
    call_status: str = "user_hangup",
    disposition: str = "screening_completed",
    is_completed: bool = True,
    duration_seconds: Optional[int] = 312,
    transcript_url: Optional[str] = None,
    recording_url: Optional[str] = None,
    gathered_extra: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """A run-details body in the shape the provider actually returns.

    M2.6 verified the field set from ``api/routes/workflow.py``; this mirrors it,
    including the fields Draven ignores, so a test would notice if the adapter
    started depending on something undocumented.
    """
    gathered: dict[str, Any] = {
        "call_status": call_status,
        "call_disposition": disposition,
        "mapped_call_disposition": disposition,
    }
    if gathered_extra:
        gathered.update(dict(gathered_extra))

    return {
        "id": run_id,
        "workflow_id": workflow_id,
        "name": "outbound run",
        "mode": "outbound",
        "is_completed": is_completed,
        "transcript_url": transcript_url,
        "recording_url": recording_url,
        "user_recording_url": None,
        "bot_recording_url": None,
        "transcript_public_url": None,
        "recording_public_url": None,
        "user_recording_public_url": None,
        "bot_recording_public_url": None,
        "public_access_token": "tok_example",
        "cost_info": {
            "call_duration_seconds": duration_seconds,
            "dograh_token_usage": 100,
        },
        "usage_info": {"call_duration_seconds": duration_seconds},
        "created_at": "2026-12-10T09:00:00Z",
        "definition_id": 1,
        "initial_context": {},
        "gathered_context": gathered,
        "call_type": "outbound",
        "logs": [],
        "annotations": {},
    }


# --------------------------------------------------------------------------- #
# Server
# --------------------------------------------------------------------------- #
class MockDograhServer:
    """A threaded HTTPS server speaking the documented Dograh routes.

    Usage in a test::

        with MockDograhServer() as server:
            adapter = DograhAdapter(base_url=server.base_url, api_key="k", ...)
            adapter.initiate(request)

    The server only answers the two verified routes. Anything else 404s, which is
    itself useful: a typo in a path shows up as a failed assertion rather than as
    an unexpectedly passing test.
    """

    def __init__(self) -> None:
        self._tmpdir: Optional[tempfile.TemporaryDirectory] = None
        self.cert_path: Optional[Path] = None
        self.received: list[RecordedRequest] = []
        self.scenario: dict[str, RouteResponse] = {}
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        #: Default behaviour when a test does not script the route.
        self.default_trigger = _ok_trigger()
        self.default_run = RouteResponse(status=200, body=run_payload())

    # -- lifecycle ---------------------------------------------------- #
    def __enter__(self) -> "MockDograhServer":
        self._tmpdir = tempfile.TemporaryDirectory(prefix="dograh-mock-")
        cert, key = _generate_self_signed_cert(Path(self._tmpdir.name))
        self.cert_path = cert

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(cert), keyfile=str(key))

        server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        server.daemon_threads = True
        server.socket = context.wrap_socket(server.socket, server_side=True)
        self._server = server

        # A short poll interval: the default 0.5 s is paid on every teardown,
        # which for ~70 tests is half a minute of pure waiting.
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._tmpdir is not None:
            self._tmpdir.cleanup()

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    # -- routing ------------------------------------------------------- #
    TRIGGER_PREFIX = "/api/v1/public/agent/workflow/"
    RUN_PREFIX = "/api/v1/workflow/"

    def _route_for(self, method: str, path: str) -> Optional[RouteResponse]:
        """Return the scripted response for a route, or ``None`` to 404."""
        for prefix, key, default in (
            (self.TRIGGER_PREFIX, "trigger", self.default_trigger),
            (self.RUN_PREFIX, "run", self.default_run),
        ):
            matched = (
                path.startswith(prefix)
                and "/" not in path[len(prefix):].rstrip("/")
                and (
                    (key == "trigger" and method == "POST")
                    or (key == "run" and method == "GET")
                )
            )
            if key == "run" and path.startswith(self.RUN_PREFIX):
                # Run path is /api/v1/workflow/<id>/runs/<run_id>.
                parts = path.strip("/").split("/")
                matched = method == "GET" and len(parts) == 6 and parts[4] == "runs"
            if matched:
                return self.scenario.get(key, default)
        return None

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # silence stderr noise
                return

            def _record(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.received.append(
                    RecordedRequest(
                        method=self.command,
                        path=self.path,
                        headers={k: v for k, v in self.headers.items()},
                        body=body,
                    )
                )

            def _respond(self, response: Optional[RouteResponse]) -> None:
                if response is None:
                    payload = json.dumps({"detail": "Not Found"}).encode()
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if response.delay_seconds:
                    import time as _time

                    _time.sleep(response.delay_seconds)

                if response.drop_connection:
                    # Closing without a response models a network failure, which
                    # the client must classify as retryable — not as a rejection.
                    self.close_connection = True
                    try:
                        self.connection.close()
                    except OSError:
                        pass
                    return

                if response.raw_body is not None:
                    payload = response.raw_body
                else:
                    payload = json.dumps(response.body).encode()

                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _handle(self) -> None:
                self._record()
                path = urlsplit(self.path).path
                self._respond(outer._route_for(self.command, path))

            def do_GET(self) -> None:
                self._handle()

            def do_POST(self) -> None:
                self._handle()

            def do_PUT(self) -> None:
                self._handle()

            def do_DELETE(self) -> None:
                self._handle()

        return Handler


__all__ = ["MockDograhServer", "RecordedRequest", "RouteResponse", "run_payload"]
