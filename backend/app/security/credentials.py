"""Credentials encrypted at rest, with fail-closed key handling.

Scope
-----
This module exists so that a stored provider credential — Deepgram, Groq,
Sarvam, Dograh or Vobiz — is never readable from the database, a database dump,
a backup, or a stray ``SELECT``. It is **not** a provider adapter: it never
contacts a provider and knows nothing about them.

Three properties, each of which is tested rather than asserted in a docstring
------------------------------------------------------------------------
1. **Encryption is authenticated.** ``Fernet`` is AES-128-CBC with an HMAC-
   SHA256 tag, so a modified ciphertext fails to decrypt rather than decrypting
   to attacker-chosen plaintext. A plain unauthenticated cipher would be a
   downgrade dressed up as encryption.
2. **Keys live outside the database.** ``load_key`` reads the key from a file
   path set in the environment. No key material is ever a column, and the file
   is refused when its permissions are group- or world-readable, because a
   world-readable key beside a world-readable database is one breach, not two.
3. **Missing or invalid key fails closed.** Every method raises
   :class:`CredentialStoreError` rather than returning ``None``, an empty
   string, or the ciphertext. A caller that ignores the exception still cannot
   make a call, because it has no credential to make it with. The alternative —
   "fall back to plaintext when no key is configured" — is how projects end up
   silently storing API keys in the clear after a deployment mistake.

Why a bare ``except Exception`` is not used in ``decrypt``
---------------------------------------------------------
Verified against the installed ``cryptography`` 51.0.1:
``cryptography.fernet.InvalidToken`` derives from ``Exception`` directly, *not*
from ``ValueError``. A ``except ValueError`` handler — the intuitive choice —
would miss a wrong key or a tampered token entirely and let a raw
``InvalidToken`` escape into a traceback that may include the ciphertext. Both
are therefore named explicitly.

Honesty note
------------
Encryption at rest protects the *at-rest* copy. It does not protect a process
that is already running with the key loaded, and it does not replace keeping
credentials out of logs, API responses and exception messages — which is what
``app/utils/redaction.py`` and its tests already cover.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.utils.redaction import redact_value

#: Environment variable naming the key file. Deliberately *not* the key itself:
#: an environment variable is visible in ``ps e``, ``/proc/<pid>/environ``, crash
#: dumps and container inspection, so the variable carries a path and the key
#: stays in a 0600 file.
KEY_PATH_ENV = "DRAVEN_CREDENTIAL_KEY_FILE"

#: Prefix on every ciphertext. Makes an unencrypted value — a developer who pasted
#: an API key straight into the column — detectable, rather than being fed to
#: ``decrypt`` and producing a confusing failure.
TOKEN_PREFIX = "draven-fernet-v1:"

#: ``Fernet`` keys are 32 url-safe-base64-encoded bytes.
_FERNET_KEY_BYTES = 44

#: Permission bits that must not be set on a key file: any group or world bit.
_FORBIDDEN_MODE_BITS = stat.S_IRWXG | stat.S_IRWXO


class CredentialStoreError(RuntimeError):
    """A credential could not be protected or recovered.

    Raised for a missing key, an unreadable key, an unsafe key permission, a
    malformed key, a tampered token, or a token encrypted with a different key.
    Never carries the key or the plaintext in its message: an exception is
    printed, logged and reported, and any of those would leak the value.

    ``RuntimeError`` rather than ``ValueError`` so that a caller catching
    ``ValueError`` around configuration parsing does not accidentally swallow a
    key-store failure and continue with no credential handling.
    """


@dataclass(frozen=True)
class CredentialKeyStatus:
    """Whether a usable key is configured — for readiness reporting, not for use.

    ``configured`` is False when the environment variable is unset or the file
    cannot be read. ``acceptable`` is False when a key exists but is rejected
    (wrong permissions, malformed). The distinction matters for a readiness
    report: "not configured yet" and "configured wrongly" need different fixes.
    """

    configured: bool
    acceptable: bool
    detail: str
    path: Optional[str] = None

    def to_report(self) -> dict[str, object]:
        """A JSON-able summary with no key material.

        Only the path, booleans and a plain-language detail. The path is safe to
        report: it names a location, not a value.
        """
        return {
            "configured": self.configured,
            "acceptable": self.acceptable,
            "detail": self.detail,
            "key_path": self.path,
            "key_path_env": KEY_PATH_ENV,
        }


def load_key(environ: Optional[dict[str, str]] = None) -> bytes:
    """Read and validate the Fernet key from the configured file.

    ``environ`` is injectable so the tests do not have to mutate the process
    environment — which would make them order-dependent and could leak a fake
    key into another test's ``Settings``.
    """
    env = os.environ if environ is None else environ
    raw_path = (env.get(KEY_PATH_ENV) or "").strip()
    if not raw_path:
        raise CredentialStoreError(
            f"{KEY_PATH_ENV} is not set, so no provider credential can be "
            "encrypted or decrypted. Refusing to continue rather than storing "
            "a credential in plaintext."
        )

    path = Path(raw_path)
    try:
        mode = path.stat().st_mode
    except OSError as exc:
        # Deliberately not ``str(exc)`` verbatim: an OSError from stat is safe,
        # but formatting it through the same message keeps this branch uniform
        # with the others and avoids a future edit interpolating the file body.
        raise CredentialStoreError(
            f"the credential key file named by {KEY_PATH_ENV} could not be read "
            f"({type(exc).__name__})."
        ) from None

    if mode & _FORBIDDEN_MODE_BITS:
        raise CredentialStoreError(
            "the credential key file is readable by group or others "
            f"(mode {stat.S_IMODE(mode):04o}). Refusing a key that any local "
            "account could use; chmod 600 it."
        )

    try:
        key = path.read_bytes().strip()
    except OSError as exc:
        raise CredentialStoreError(
            f"the credential key file could not be read ({type(exc).__name__})."
        ) from None

    if len(key) != _FERNET_KEY_BYTES:
        # Length only — never echo the bytes themselves.
        raise CredentialStoreError(
            f"the credential key is {len(key)} bytes; a Fernet key is "
            f"{_FERNET_KEY_BYTES} url-safe-base64 characters. "
            "Generate one with Fernet.generate_key(); do not hand-write it."
        )

    # Constructing Fernet validates the base64 and decoded length. Doing it here
    # means a malformed key fails at load, once, instead of at first use.
    try:
        Fernet(key)
    except (ValueError, TypeError):
        raise CredentialStoreError(
            "the credential key is not valid url-safe base64. Generate it with "
            "Fernet.generate_key() rather than typing one."
        ) from None
    return key


def generate_key() -> bytes:
    """A fresh key. The only way a key should ever be created.

    Returned to the caller to write to a 0600 file; this module never writes it to
    disk itself, so it cannot accidentally create a key file with the wrong
    permissions or inside the repository.
    """
    return Fernet.generate_key()


def key_status(environ: Optional[dict[str, str]] = None) -> CredentialKeyStatus:
    """Report whether encryption is available, without raising.

    Used by the readiness report. A readiness check that raised would be useless
    in the one situation it is most needed: when the key is absent.
    """
    env = os.environ if environ is None else environ
    path = (env.get(KEY_PATH_ENV) or "").strip() or None
    if path is None:
        return CredentialKeyStatus(
            configured=False,
            acceptable=False,
            detail=(
                f"{KEY_PATH_ENV} is unset. No provider credential may be stored "
                "until a key file exists; storage fails closed."
            ),
        )
    try:
        load_key(env)
    except CredentialStoreError as exc:
        return CredentialKeyStatus(
            configured=True,
            acceptable=False,
            detail=str(exc),
            path=path,
        )
    return CredentialKeyStatus(
        configured=True,
        acceptable=True,
        detail="A valid credential-encryption key is configured.",
        path=path,
    )


class CredentialCipher:
    """Encrypt and decrypt provider credentials under one key.

    Construct through :meth:`from_environment` in application code so the key is
    validated once, at startup, rather than on the first credential. Taking a key
    in the constructor is for tests.
    """

    __slots__ = ("_fernet",)

    def __init__(self, key: bytes) -> None:
        try:
            self._fernet = Fernet(key)
        except (ValueError, TypeError):
            # Same rule as load_key: never echo the bytes.
            raise CredentialStoreError(
                "the supplied credential key is not a valid Fernet key."
            ) from None

    @classmethod
    def from_environment(cls, environ: Optional[dict[str, str]] = None) -> "CredentialCipher":
        return cls(load_key(environ))

    def encrypt(self, plaintext: str) -> str:
        """Return ``TOKEN_PREFIX`` + ciphertext.

        An empty value is refused rather than encoded: "successfully encrypted
        the empty string" is never what a caller meant, and silently storing an
        empty credential produces a provider auth failure that looks like a
        network problem.
        """
        value = (plaintext or "").strip()
        if not value:
            raise CredentialStoreError(
                "refusing to encrypt an empty credential; unset and empty are "
                "different ideas and only one of them is safe."
            )
        token = self._fernet.encrypt(value.encode("utf-8")).decode("ascii")
        return f"{TOKEN_PREFIX}{token}"

    def decrypt(self, stored: str) -> str:
        """Recover a credential, or raise. Never returns a partial value."""
        token = (stored or "").strip()
        if not token:
            raise CredentialStoreError("refusing to decrypt an empty value.")
        if not token.startswith(TOKEN_PREFIX):
            raise CredentialStoreError(
                "the stored value is not a Draven-encrypted credential (missing "
                f"the {TOKEN_PREFIX!r} prefix). It may have been written in "
                "plaintext; refusing to use it."
            )
        payload = token[len(TOKEN_PREFIX) :]
        try:
            return self._fernet.decrypt(payload.encode("ascii")).decode("utf-8")
        except InvalidToken:
            # Named explicitly: this is *not* a ValueError (verified against
            # cryptography 51.0.1), and it covers a wrong key, a truncated token
            # and a tampered token alike. The message must not include the token.
            raise CredentialStoreError(
                "the credential could not be decrypted: the key is wrong, or the "
                "stored value was modified or truncated. Fail closed."
            ) from None
        except (ValueError, UnicodeError):
            raise CredentialStoreError(
                "the stored credential is malformed and cannot be decrypted."
            ) from None

    def rotate(self, stored: str, *, new_key: bytes) -> str:
        """Re-encrypt under ``new_key`` — the safe-replacement path.

        Rotation is decrypt-then-encrypt under a *new* cipher, so a caller can
        swap a leaked key for a fresh one without a window in which a credential
        exists in plaintext on disk. ``new_key`` is validated by constructing the
        new cipher first: a bad replacement leaves the old ciphertext untouched.
        """
        replacement = type(self)(new_key)
        return replacement.encrypt(self.decrypt(stored))


def redacted_view(stored: str) -> str:
    """What may appear in a log or a readiness report for a stored credential.

    Reuses the project's single redaction helper instead of a local mask, so a
    change to the masking rule cannot make this module disagree with the rest of
    the codebase about what "redacted" looks like.
    """
    if not stored:
        return "<unset>"
    if stored.startswith(TOKEN_PREFIX):
        return "<encrypted>"
    # ``redact_value`` is the project's masking helper; ``secret_value`` unwraps
    # a SecretStr and would have returned the credential verbatim — which is the
    # exact leak this function exists to prevent.
    return str(redact_value(stored)) if stored else "<unset>"


__all__ = [
    "CredentialCipher",
    "CredentialKeyStatus",
    "CredentialStoreError",
    "KEY_PATH_ENV",
    "TOKEN_PREFIX",
    "generate_key",
    "key_status",
    "load_key",
    "redacted_view",
]
