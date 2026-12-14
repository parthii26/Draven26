"""Provider configuration status (M3.1).

The operator-facing answer to "what do I still have to supply?". Every real-calling
integration in this milestone needs credentials, a public URL and an eligible Vobiz
account, and none of those can be checked into the repository. This endpoint reports
exactly which of them are present, without ever returning a value.

What it will not say
--------------------
It never reports a provider as "working" or "connected". Presence of a key is not
proof that the key is valid, that the account can dial India, or that a call
succeeded. The fields are named ``configured`` and ``problems`` for that reason: the
only evidence a call works is a completed call, and that is recorded on the call row.

It also never returns a credential, a credential fragment, or its length. A length is
a small piece of information about a secret and there is no reason to leak it —
``configured: true|false`` is all the UI needs.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.adapters import gemini_realtime
from app.adapters.provider_contracts import DOGRAH_FROZEN_VERSION
from app.config import (
    FROZEN_LLM_MODEL,
    FROZEN_LLM_TEMPERATURE,
    FROZEN_STT_LANGUAGE,
    FROZEN_STT_MODEL,
    FROZEN_TTS_LANGUAGE,
    FROZEN_TTS_MODEL,
    FROZEN_TTS_VOICE,
    settings,
)
from app.security.credentials import key_status
from app.utils.redaction import secret_value

router = APIRouter(prefix="/providers", tags=["providers"])


def _credential_slots() -> list[dict[str, object]]:
    """Whether each known credential slot is filled. Never returns a value."""
    from app.db import SessionLocal
    from app.services.provider_credentials import list_credentials

    db = SessionLocal()
    try:
        return [row.to_report() for row in list_credentials(db)]
    except Exception:  # noqa: BLE001 - status must never 500 because storage is absent
        return []
    finally:
        db.close()


def _present(value) -> bool:
    """Whether a secret-shaped setting has a value, without inspecting it."""
    # ``secret_value`` unwraps a SecretStr and passes anything else through, so the
    # only failure mode is an object with a broken ``__str__``. Treated as "absent",
    # which is the safe direction for a status report.
    try:
        return bool((secret_value(value) or "").strip())
    except (AttributeError, TypeError):  # pragma: no cover - defensive
        return False


@router.get("/status", summary="What real-calling configuration is present")
def provider_status() -> dict:
    """Report configuration presence for every frozen M3.1 provider.

    ``ready_to_dial`` is the conjunction the activation gate would need. It is
    **not** the activation decision: ``may_dial`` remains governed by
    ``app.adapters.activation_gate``, and that still refuses while the pre-consent
    blocker's external gates are unverified.
    """
    key = key_status()

    dograh_problems = settings.dograh_configuration_problems()
    vobiz_problems = settings.vobiz_configuration_problems()

    return {
        "call_provider": settings.call_provider,
        "real_calling_enabled": (settings.call_provider or "").lower() != "mock",
        "recording_enabled": bool(settings.recording_enabled),
        "frozen_choices": {
            "stt": {
                "provider": "deepgram",
                "model": FROZEN_STT_MODEL,
                "language": FROZEN_STT_LANGUAGE,
            },
            "llm": {
                "provider": "groq",
                "model": FROZEN_LLM_MODEL,
                "temperature": FROZEN_LLM_TEMPERATURE,
            },
            "tts": {
                "provider": "sarvam",
                "model": FROZEN_TTS_MODEL,
                "voice": FROZEN_TTS_VOICE,
                "language": FROZEN_TTS_LANGUAGE,
            },
            "orchestration": {"provider": "dograh", "version": DOGRAH_FROZEN_VERSION},
            "telephony": {"provider": "vobiz", "region": "IN"},
            # M3.2: speech-to-speech realtime is a *different* Dograh mode from the
            # pipeline above. Both are reported so the response cannot be read as
            # "the frozen pipeline is now Gemini".
            "realtime": {
                **gemini_realtime.describe(),
                "bridge": gemini_realtime.describe_bridge(),
            },
        },
        "credentials": {
            "deepgram": {"configured": _present(settings.deepgram_api_key)},
            "groq": {"configured": _present(settings.groq_api_key)},
            "sarvam": {"configured": _present(settings.sarvam_api_key)},
            "vobiz_auth_id": {"configured": bool((settings.vobiz_auth_id or "").strip())},
            "vobiz_auth_token": {"configured": _present(settings.vobiz_auth_token)},
            "consent_webhook_secret": {"configured": _present(settings.consent_webhook_secret)},
            "dograh_api_key": {"configured": _present(settings.dograh_api_key)},
            # Credential *slots*, with a sha256 fingerprint. Never a value, never a
            # fragment, never a length.
            "provider_credentials": _credential_slots(),
            "encryption_key": {
                "configured": key.configured,
                "protection_verified": key.protection_verified,
                "mechanism": key.protection_mechanism,
            },
        },
        "telephony": {
            "caller_id_configured": bool((settings.vobiz_from_number or "").strip()),
            "public_base_url_configured": bool((settings.public_base_url or "").strip()),
            "consent_gather_timeout_seconds": settings.consent_gather_timeout_seconds,
            "grant_digit": settings.consent_grant_digit,
            "decline_digit": settings.consent_decline_digit,
        },
        "dograh": {
            "enabled": settings.dograh_enabled,
            "configured": not dograh_problems,
            "problems": dograh_problems,
        },
        "vobiz": {
            "configured": not vobiz_problems,
            "problems": vobiz_problems,
        },
        "ready_to_dial": not vobiz_problems and not dograh_problems,
        "note": (
            "Configuration presence only. A configured provider is not a working "
            "provider: key validity, account eligibility for outbound Indian "
            "recruitment calling, KYC/DLT status and route approval are external and "
            "unverified. Only a completed call is evidence that calling works."
        ),
    }


__all__ = ["router"]
