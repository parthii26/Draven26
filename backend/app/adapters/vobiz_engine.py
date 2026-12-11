"""The Vobiz call engine: telephony owned by Draven, conversation owned by Dograh.

Why this adapter exists rather than using ``DograhAdapter`` directly
--------------------------------------------------------------------
``DograhAdapter`` asks Dograh to dial through its own Vobiz integration. That path is
simpler, but it puts the **consent prompt outside Draven's control**: Dograh's
``answer_url`` points at its ``<Stream>``, so the candidate's first words would reach
STT before any gate could run. That is the architectural blocker, and using Dograh's
dial path would silently reinstate it.

This adapter splits the two responsibilities:

* **Draven dials**, with ``answer_url`` pointing at the consent prompt. Vobiz therefore
  cannot stream anywhere until Draven returns a ``<Stream>`` document, which happens
  only after a grant is committed.
* **Dograh runs the conversation**, receiving the media after the handoff.

The adapter is a thin composition: :class:`VobizClient` for the two API calls,
:mod:`app.services.consent_gate_vobiz` for the prompt and the decision, and
``DograhAdapter`` for the post-consent result fetch so the reconciler, transcript
ingestion, extraction and the disclosure contract all keep working unchanged.

A failed call is a failed call
------------------------------
There is no fallback to the mock engine anywhere in this file. If Vobiz rejects the
dial, ``initiate`` raises and the worker records a failure — it does not produce a
simulated screening that looks like a real one.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Optional, Sequence

from app.adapters.base import (
    CallEngineAdapter,
    EngineRejected,
    EngineRunSnapshot,
    EngineUnavailable,
    InitiateCallRequest,
    InitiationResult,
)
from app.adapters.vobiz_client import VobizClient, VobizError

logger = logging.getLogger("draven.vobiz_engine")

PROVIDER = "vobiz"


class VobizEngineAdapter(CallEngineAdapter):
    """Real telephony with a consent gate ahead of the conversation engine."""

    name = PROVIDER
    #: Never a simulation: reaching this adapter means a real call was attempted.
    is_simulated = False
    supports_webhooks = True
    recording_suppression_verified = False

    def __init__(
        self,
        *,
        client: Optional[VobizClient] = None,
        dograh=None,
        settings=None,
    ) -> None:
        from app.config import settings as _settings

        self._settings = settings or _settings
        self._client = client
        self._dograh = dograh

    @classmethod
    def from_settings(cls, settings=None) -> "VobizEngineAdapter":
        """Build from settings, refusing when the wiring is incomplete.

        Constructing is allowed to fail: an adapter that cannot dial should not exist,
        because every caller that holds one will try.
        """
        from app.config import settings as _settings

        settings = settings or _settings
        problems = settings.vobiz_configuration_problems()
        if problems:
            raise EngineUnavailable(
                "CALL_PROVIDER=vobiz, but the real-calling path is not ready: "
                + "; ".join(problems),
                detail="provider_misconfigured",
            )
        return cls(settings=settings)

    # ------------------------------------------------------------------ #
    @property
    def client(self) -> VobizClient:
        if self._client is None:
            self._client = VobizClient.from_settings(self._settings)
        return self._client

    @property
    def dograh(self):
        """The post-consent result source, reused rather than reimplemented.

        Lazily built so an adapter that only needs to dial does not require a
        complete Dograh configuration at import time.
        """
        if self._dograh is None:
            from app.adapters.dograh_boundary import DograhAdapter

            adapter = DograhAdapter.from_settings(self._settings)
            problems = adapter.configuration_problems()
            if problems:
                raise EngineUnavailable(
                    "the post-consent engine is not configured: " + "; ".join(problems),
                    detail="provider_misconfigured",
                )
            self._dograh = adapter
        return self._dograh

    def configuration_problems(self) -> list[str]:
        return self._settings.vobiz_configuration_problems()

    # ------------------------------------------------------------------ #
    # Dialling
    # ------------------------------------------------------------------ #
    def initiate(self, request: InitiateCallRequest) -> InitiationResult:
        """Place the real call, pointed at the consent prompt.

        The gate secret and the call row are prepared by the caller
        (``services.calls``), because the secret must be stored before Vobiz can call
        back — a webhook can arrive faster than this method returns.
        """
        from app.services import consent_gate_vobiz as gate

        secret = request.consent_gate_secret or gate.new_call_secret()
        prompt_url = gate.answer_url(
            self._placeholder_uuid(request.draven_call_id), secret, settings=self._settings
        )
        # The URL cannot contain the Vobiz UUID, because Vobiz issues it in the dial
        # response. The webhook route therefore resolves the call by scanning for the
        # row whose ``provider_context`` carries this secret, which is what makes the
        # placeholder harmless. See ``services.consent_gate_vobiz.find_call_by_secret``.
        try:
            placed = self.client.place_call(
                to=_e164(request.candidate_phone),
                answer_url=prompt_url,
                caller_name=self._settings.app_name,
            )
        except VobizError as exc:
            # No fallback, no retry: the caller sees a failed call.
            raise EngineRejected(
                f"Vobiz refused the call: {exc}", detail=exc.detail or str(exc)
            ) from None

        return InitiationResult(
            accepted=True,
            external_call_id=placed.call_uuid,
            provider=PROVIDER,
            detail=placed.message or "Vobiz accepted the call and queued it.",
        )

    @staticmethod
    def _placeholder_uuid(call_id: int) -> str:
        """A stable, call-scoped placeholder for the pre-dial URL.

        The prompt URL cannot contain the Vobiz UUID because Vobiz issues it in the
        dial response — after ``answer_url`` has already been handed over. The
        placeholder is therefore genuinely fetched; it is not rewritten later. The
        route resolves the call by the gate secret instead of the uuid segment, which
        is unique per call and committed before the dial. The uuid in this path is
        cosmetic; the secret is the identity.
        """
        return f"pending-{call_id}"

    # ------------------------------------------------------------------ #
    # Results
    # ------------------------------------------------------------------ #
    def fetch_run(self, external_call_id: str) -> EngineRunSnapshot:
        """Read the post-consent result from the engine that ran the conversation."""
        snapshot = self.dograh.fetch_run(external_call_id)
        # The snapshot is derived from the Dograh run, so its provider field would say
        # "dograh". The call was Vobiz; keeping the label honest matters because the
        # disclosure record stores it.
        if hasattr(snapshot, "provider"):
            with contextlib.suppress(TypeError):  # frozen dataclass shape changed
                snapshot = snapshot.__class__(**{**snapshot.__dict__, "provider": PROVIDER})
        return snapshot

    def cancel(self, external_call_id: str, *, reason: str = "") -> bool:
        """Hang up at the provider. Best effort, and honestly reported."""
        try:
            self.client.hangup(external_call_id)
            return True
        except VobizError as exc:  # pragma: no cover - hangup() already swallows
            logger.warning("Vobiz cancel failed for %s: %s", external_call_id, exc)
            return False

    def build_transcript(self, snapshot: EngineRunSnapshot):
        return self.dograh.build_transcript(snapshot)

    def extract_answers(self, snapshot: EngineRunSnapshot, questions: Sequence):
        return self.dograh.extract_answers(snapshot, questions)

    def disclosure_message(self, job_title: str = "") -> str:
        """The pre-consent script.

        Deliberately *not* the LLM's opening. What the candidate is asked to consent to
        is fixed text, so the same words are spoken on every call and the stored
        ``script_version`` identifies them.
        """
        from app.adapters import vobiz_xml

        text = (self._settings.consent_prompt_text or "").replace(
            "{app_name}", self._settings.app_name
        )
        _ = vobiz_xml  # referenced so the version constant stays discoverable
        return text


def _e164(number: Optional[str]) -> str:
    """Normalise a destination to the form Vobiz documents.

    Vobiz wants E.164 without ``+`` in ``from``, and accepts ``+`` in ``to``. Draven
    stores candidates' numbers with the ``+``; sending it through unchanged is both
    correct and the least surprising. An empty number is refused rather than dialled.
    """
    cleaned = (number or "").strip()
    if not cleaned:
        raise EngineRejected("the candidate has no telephone number to dial.")
    return cleaned


__all__ = ["PROVIDER", "VobizEngineAdapter"]
