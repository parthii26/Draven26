"""Vobiz telephony client (M3.1).

Only what Draven actually needs to drive the pre-consent gate and the handoff:

* ``place_call``    — ``POST /api/v1/Account/{auth_id}/Call/``
* ``transfer_call`` — ``POST /api/v1/Account/{auth_id}/Call/{call_uuid}/`` with a new
  ``answer_url``, which is Vobiz's documented "transfer a call to fetch and execute
  XML from a different URL"

Every endpoint and parameter here comes from the published Vobiz docs; nothing is
invented. The URLs are built from the configured base so a local double can stand in
for the real API without patching this module.

What this client deliberately does not do
-----------------------------------------
* It does not decide whether a call is permitted. ``app.adapters.activation_gate`` and
  ``app.config.Settings.vobiz_configuration_problems`` do, before this is reached.
* It does not retry a dial. A retried outbound call rings a real person twice; the
  caller sees the error and decides.
* It never logs the auth token or a full response body.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("draven.vobiz")


class VobizError(Exception):
    """A Vobiz request failed in a way the caller must handle."""

    def __init__(self, message: str, *, status: int = 0, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail

    @property
    def retryable(self) -> bool:
        """Whether repeating the request could succeed.

        ``429`` is the documented rate limit and is safe to retry *later*; a ``4xx``
        means the request was wrong and repeating it changes nothing; ``5xx`` is the
        provider and is worth another attempt. A dial is never retried automatically
        regardless — the caller decides, since the first attempt may have rung.
        """
        return self.status in (429, 500, 502, 503, 504)


@dataclass(frozen=True)
class VobizCall:
    """The provider's acknowledgement of a dial.

    ``call_uuid`` is Vobiz's ``request_uuid`` — the documented unique identifier for
    the call, used in every subsequent transfer and webhook.
    """

    call_uuid: str
    api_id: str
    message: str


class VobizClient:
    """A minimal, synchronous client for the two operations Draven needs."""

    def __init__(
        self,
        *,
        auth_id: str,
        auth_token: str,
        base_url: str = "https://api.vobiz.ai",
        timeout: float = 20.0,
    ) -> None:
        self._auth_id = (auth_id or "").strip()
        self._auth_token = (auth_token or "").strip()
        self._base = (base_url or "https://api.vobiz.ai").rstrip("/")
        self._timeout = timeout

    @classmethod
    def from_settings(cls, settings=None) -> "VobizClient":
        from app.config import settings as _settings
        from app.security.credentials import secret_value

        if settings is None:
            settings = _settings
        return cls(
            auth_id=settings.vobiz_auth_id,
            auth_token=secret_value(settings.vobiz_auth_token),
            base_url=settings.vobiz_api_base_url,
        )

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"VobizClient(base={self._base!r}, auth_id={'set' if self._auth_id else 'unset'})"

    # ------------------------------------------------------------------ #
    @property
    def _call_url(self) -> str:
        # The PascalCase path and trailing slash are both required: Vobiz returns
        # 401 for ``/account/.../call/`` and 404 without the trailing slash.
        return f"{self._base}/api/v1/Account/{urllib.parse.quote(self._auth_id)}/Call/"

    def _post(self, url: str, payload: dict) -> dict:
        body = json.dumps(payload).encode()
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-Auth-ID", self._auth_id)
        request.add_header("X-Auth-Token", self._auth_token)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # The body can echo the request; only the status and Vobiz's own message
            # are surfaced, and neither contains the token.
            message = _provider_message(exc)
            raise VobizError(
                f"Vobiz rejected the request ({exc.code}): {message}",
                status=exc.code,
                detail=message,
            ) from None
        except urllib.error.URLError as exc:
            raise VobizError(f"Vobiz could not be reached: {exc.reason}") from None
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise VobizError("Vobiz returned a response that was not JSON.") from None

    # ------------------------------------------------------------------ #
    def place_call(
        self,
        *,
        to: str,
        answer_url: str,
        from_number: Optional[str] = None,
        hangup_url: str = "",
        ring_url: str = "",
        time_limit: int = 1800,
        caller_name: str = "",
    ) -> VobizCall:
        """Dial ``to`` and point Vobiz at the **consent** XML.

        ``answer_url`` must be the consent-gate URL, never Dograh's: the whole point
        of the architecture is that no audio reaches STT before a grant, and the
        answer URL is what decides where the call goes first.
        """
        settings_from = None
        if from_number is None:
            from app.config import settings as _settings

            settings_from = _settings.vobiz_from_number
        payload: dict = {
            "from": (from_number if from_number is not None else settings_from or "").strip(),
            "to": to.strip(),
            "answer_url": answer_url,
            "answer_method": "POST",
            "time_limit": str(time_limit),
        }
        if hangup_url:
            payload["hangup_url"] = hangup_url
            payload["hangup_method"] = "POST"
        if ring_url:
            payload["ring_url"] = ring_url
            payload["ring_method"] = "POST"
        if caller_name:
            payload["caller_name"] = caller_name[:50]

        data = self._post(self._call_url, payload)
        call_uuid = str(data.get("request_uuid") or data.get("call_uuid") or "")
        if not call_uuid:
            raise VobizError(
                "Vobiz accepted the request but returned no call UUID, so the call "
                "cannot be tracked or transferred.",
                detail=str(data.get("message", ""))[:200],
            )
        logger.info("Vobiz call queued: %s", call_uuid)
        return VobizCall(
            call_uuid=call_uuid,
            api_id=str(data.get("api_id") or ""),
            message=str(data.get("message") or ""),
        )

    def transfer_call(self, call_uuid: str, *, answer_url: str) -> None:
        """Hand a live call to a new XML document.

        Used exactly once per call, after the grant has been committed: it is the
        mechanical implementation of "only after valid permission may the call be
        bridged to the conversation engine".
        """
        url = f"{self._base}/api/v1/Account/{urllib.parse.quote(self._auth_id)}/Call/{urllib.parse.quote(call_uuid)}/"
        self._post(url, {"answer_url": answer_url, "answer_method": "POST"})
        logger.info("Vobiz call transferred: %s", call_uuid)

    def hangup(self, call_uuid: str) -> None:
        """Hang up politely after a decline or a timeout."""
        url = f"{self._base}/api/v1/Account/{urllib.parse.quote(self._auth_id)}/Call/{urllib.parse.quote(call_uuid)}/"
        try:
            self._post(url, {"status": "hangup"})
        except VobizError as exc:
            # A failed hangup is not worth raising: the XML already ended the call
            # with <Hangup/>, so this is a belt-and-braces cancellation. Logged so an
            # operator can see it, never escalated into a failed call.
            logger.warning("Vobiz hangup failed for %s: %s", call_uuid, exc)


def _provider_message(exc: urllib.error.HTTPError) -> str:
    """Vobiz's own error text, truncated, and never a full echo of the request."""
    try:
        raw = exc.read()
        parsed = json.loads(raw or b"{}")
        if isinstance(parsed, dict):
            for key in ("message", "error", "detail"):
                if parsed.get(key):
                    return str(parsed[key])[:300]
        return str(parsed)[:300]
    except (ValueError, OSError):  # pragma: no cover - a malformed error body
        return exc.reason or "no message"


__all__ = ["VobizCall", "VobizClient", "VobizError"]
