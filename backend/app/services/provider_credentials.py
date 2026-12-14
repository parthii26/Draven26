"""Encrypted provider credential storage and the local entry point for it.

Threat model this is built against
----------------------------------
The plaintext key must not be readable by the browser, by the database, or by anything
that logs. Concretely:

* **Not in the database.** Only a Fernet token is stored. There is no plaintext column
  and no "decrypt on save to check it round-trips" path, because a decrypt that happens
  to raise would put the value in a traceback.
* **Not in an API response.** No endpoint returns the value. The read path returns a
  *hint* — first four characters plus a character count — which is enough for an
  operator to recognise which key is installed and useless to anyone else. It is
  derived at write time and stored, so reading it does not require decrypting anything.
* **Not in logs.** Errors are constructed to name the provider and the failure, never
  the value. The exceptions raised here carry no `repr` of the key.
* **Not in the browser.** The web UI is never given the plaintext key and has no route
  that would accept one. Entry is local, via `cli.py`, which runs on the operator's
  machine.

Why a CLI rather than a settings form
-------------------------------------
The milestone asks for "the appropriate secure configuration entry point so the user can
enter the key locally". A browser form means the key travels over HTTP and sits in the
DOM, which is a larger surface than the problem needs. A local command keeps the secret
on the machine that will use it. If a web form is wanted later it can call the same
`set_credential` function; the storage guarantees do not change.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProviderCredential
from app.security.credentials import (
    CredentialCipher,
    CredentialStoreError,
)

logger = logging.getLogger("draven.provider_credentials")

#: Credential names Draven understands, and what each is for.
KNOWN_CREDENTIALS: dict[str, dict[str, str]] = {
    "gemini": {
        "api_key": "Google AI Studio API key for Gemini Live (google_realtime).",
    },
    "vobiz": {
        "auth_id": "Vobiz Auth ID.",
        "auth_token": "Vobiz Auth Token.",
    },
    "dograh": {
        "api_key": "Dograh API key.",
    },
    "deepgram": {"api_key": "Deepgram API key."},
    "groq": {"api_key": "Groq API key."},
    "sarvam": {"api_key": "Sarvam API key."},
}


class CredentialInputError(ValueError):
    """The supplied value cannot be stored. Never quotes the value itself."""


@dataclass(frozen=True)
class CredentialSummary:
    """What the UI is allowed to know about a stored credential."""

    provider: str
    name: str
    configured: bool
    hint: str = ""
    key_version: int = 0
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None

    def fingerprint_matches(self, candidate: str) -> bool:
        """Whether ``candidate`` is the stored value, without revealing either."""
        return self.configured and _hint(candidate) == self.hint

    def to_report(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "name": self.name,
            "configured": self.configured,
            "hint": self.hint,
            "key_version": self.key_version,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
        }


def _hint(value: str) -> str:
    """A non-reversible fingerprint: `sha256:1a2b3c4d5e6f7a8b`.

    4 characters of a *random* token is still 4 characters of a secret. An earlier
    version of this function printed the first four, which for a vendor key like
    Google's `AIza…` is a constant prefix and harmless — but for a Vobiz token it is
    real key material, and ``provider_status`` already states the rule this broke:
    never a credential fragment, and never its length either.

    A truncated SHA-256 keeps the property that made a hint useful — an operator can
    confirm the value they just generated is the one installed, by hashing it locally —
    while containing no characters of the secret and no information about its length.
    """
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


def _cipher() -> CredentialCipher:
    try:
        return CredentialCipher.from_environment()
    except CredentialStoreError as exc:
        raise CredentialStoreError(
            "No credential encryption key is available, so nothing was stored.\n"
            "Run this once, then repeat the command that failed:\n"
            "\n"
            "    python cli.py provision-key\n"
            "\n"
            f"Reason: {exc}"
        ) from None


def set_credential(
    db: Session,
    *,
    provider: str,
    name: str,
    value: str,
    actor: str = "local-operator",
) -> CredentialSummary:
    """Encrypt and store a credential, replacing any previous value for it."""
    provider = (provider or "").strip().lower()
    name = (name or "").strip().lower()
    if provider not in KNOWN_CREDENTIALS:
        raise CredentialInputError(
            f"Unknown provider {provider!r}. Known: {', '.join(sorted(KNOWN_CREDENTIALS))}."
        )
    if name not in KNOWN_CREDENTIALS[provider]:
        raise CredentialInputError(
            f"Unknown credential {name!r} for {provider}. "
            f"Known: {', '.join(sorted(KNOWN_CREDENTIALS[provider]))}."
        )
    cleaned = (value or "").strip()
    if len(cleaned) < 8:
        # Deliberately does not echo the value, not even its length in the message
        # beyond the minimum check, because a short value is often a fragment of a
        # correct one.
        raise CredentialInputError(
            "That value is too short to be a credential. Nothing was stored."
        )

    cipher = _cipher()
    ciphertext = cipher.encrypt(cleaned)

    row = db.scalar(
        select(ProviderCredential).where(
            ProviderCredential.provider == provider,
            ProviderCredential.name == name,
        )
    )
    if row is None:
        row = ProviderCredential(provider=provider, name=name)
        db.add(row)
    row.ciphertext = ciphertext
    row.hint = _hint(cleaned)
    row.key_version = 1
    row.updated_by = actor
    db.commit()
    db.refresh(row)

    logger.info("Stored encrypted credential %s/%s (hint %s)", provider, name, row.hint)
    return _summary(row)


def _summary(row: ProviderCredential) -> CredentialSummary:
    return CredentialSummary(
        provider=row.provider,
        name=row.name,
        configured=True,
        hint=row.hint,
        key_version=row.key_version,
        updated_by=row.updated_by,
        updated_at=row.updated_at.isoformat() if row.updated_at else None,
    )


def get_credential(db: Session, *, provider: str, name: str) -> Optional[str]:
    """Decrypt a credential for **server-side use only**.

    This is the single function that returns plaintext, and it is not reachable from any
    HTTP route. Anything that extends it into an API response has defeated the point of
    the module, so its docstring says so where a future caller will see it.
    """
    row = db.scalar(
        select(ProviderCredential).where(
            ProviderCredential.provider == provider,
            ProviderCredential.name == name,
        )
    )
    if row is None:
        return None
    return _cipher().decrypt(row.ciphertext)


def list_credentials(db: Session) -> list[CredentialSummary]:
    """Every known credential slot, with whether it is filled. Never a value."""
    stored = {(row.provider, row.name): row for row in db.scalars(select(ProviderCredential)).all()}
    out: list[CredentialSummary] = []
    for provider, names in sorted(KNOWN_CREDENTIALS.items()):
        for name in sorted(names):
            row = stored.get((provider, name))
            if row is None:
                out.append(CredentialSummary(provider=provider, name=name, configured=False))
            else:
                out.append(_summary(row))
    return out


def delete_credential(db: Session, *, provider: str, name: str) -> bool:
    row = db.scalar(
        select(ProviderCredential).where(
            ProviderCredential.provider == provider,
            ProviderCredential.name == name,
        )
    )
    if row is None:
        return False
    db.delete(row)
    db.commit()
    logger.info("Deleted credential %s/%s", provider, name)
    return True


__all__ = [
    "CredentialInputError",
    "CredentialSummary",
    "KNOWN_CREDENTIALS",
    "delete_credential",
    "get_credential",
    "list_credentials",
    "set_credential",
]
