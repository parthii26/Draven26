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

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.security import keyfile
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
    #: Which platform mechanism established protection, and whether it was
    #: confirmed by reading it back. Reported so a Windows deployment cannot
    #: appear protected when only a mode bit was set.
    protection_mechanism: Optional[str] = None
    protection_verified: bool = False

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
            "protection_mechanism": self.protection_mechanism,
            "protection_verified": self.protection_verified,
        }


def default_key_path() -> Path:
    """The conventional key location, resolved from the real process environment."""
    resolved = resolve_key_path()
    return resolved if resolved is not None else Path("data") / "credentials.key"


def resolve_key_path(environ: Optional[dict[str, str]] = None) -> Optional[Path]:
    """The key path for this environment, or ``None`` if none can be determined.

    Two modes, and the distinction is deliberate:

    * ``environ is None`` — the real process environment. The env var wins; otherwise
      fall back to the conventional location beside the database. This is the mode the
      CLI uses, and the only mode in which a fallback is appropriate.
    * ``environ`` provided — *that dict is the whole world*. No config fallback. A caller
      that injects an environment is isolating itself from the process (tests need this,
      or one suite's fake key would leak into another's), and silently consulting global
      settings would defeat the isolation.

    Without that split, ``load_key({})`` would wander off to the machine's real config and
    report a key it was never given.
    """
    if environ is not None:
        raw = (environ.get(KEY_PATH_ENV) or "").strip()
        return Path(raw) if raw else None

    raw = (os.environ.get(KEY_PATH_ENV) or "").strip()
    if raw:
        return Path(raw)
    try:
        from app.config import settings

        db_path = settings.database_path
        if db_path is not None:
            return db_path.parent / "credentials.key"
    except Exception:  # noqa: BLE001
        return None


def load_key(environ: Optional[dict[str, str]] = None) -> bytes:
    """Read and validate the Fernet key from the configured file.

    ``environ`` is injectable so the tests do not have to mutate the process
    environment — which would make them order-dependent and could leak a fake
    key into another test's ``Settings``.
    """
    resolved = resolve_key_path(environ)
    if resolved is None:
        raise CredentialStoreError(
            f"No key path is available: {KEY_PATH_ENV} is unset and this environment "
            "supplies no default location. Set the variable to the key file, then run "
            "`python cli.py provision-key`. Refusing to continue rather than storing a "
            "credential in plaintext."
        )

    path = resolved

    # Platform-specific protection, verified rather than assumed.
    #
    # This replaced a plain ``st_mode`` check. On Windows that check was worse
    # than useless: CPython reports a synthetic mode there, so a key file that
    # was in fact readable by every local account would have passed. The
    # platform dispatch lives in ``app.security.keyfile`` and fails closed on an
    # unrecognised platform.
    try:
        protection = keyfile.verify_key_file(str(path))
        protection.raise_if_unprotected(str(path))
    except keyfile.KeyFileProtectionError as exc:
        # Re-raised as CredentialStoreError so that every failure in this module
        # is one exception type a caller can handle, and so a `ValueError`-based
        # configuration handler cannot swallow a protection failure.
        raise CredentialStoreError(str(exc)) from None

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

    Returned to the caller; this module does not write it to disk, so it cannot
    accidentally create a key file with the wrong permissions or inside the
    repository. Use :func:`provision_key_file` to persist one, which applies and
    verifies platform protection rather than relying on the caller.
    """
    return Fernet.generate_key()


def _remove_empty_file(path: str) -> None:
    """Delete a key file this process created, but only if it is still empty.

    A partially written file could hold key bytes, and deleting it is the correct
    outcome. The size check is a guard against deleting a *different* file that has
    appeared at the same path -- for example a key another process provisioned while
    this one was failing.
    """
    with contextlib.suppress(OSError):
        if os.path.getsize(path) == 0:
            os.unlink(path)


def _discard(path: str, descriptor: int) -> None:
    """Close a descriptor and remove the empty file it referred to."""
    with contextlib.suppress(OSError):
        os.close(descriptor)
    _remove_empty_file(path)


def provision_key_file(
    path: str,
    *,
    environ: Optional[dict[str, str]] = None,
    key: Optional[bytes] = None,
) -> CredentialKeyStatus:
    """Write a key to ``path`` and apply verified platform protection.

    The order matters and is the whole point of this helper: create the file with
    restrictive permissions *first*, write the key, then verify the resulting
    protection by reading it back. Creating then chmod leaves a window in which
    the file exists with default permissions, and on a shared machine that window
    is when it gets read.

    An existing key file is left alone rather than overwritten: replacing a key
    would silently render every stored credential undecryptable. Revocation and
    replacement go through ``CredentialCipher.rotate`` instead.

    Returns the verified status, which is also what ``key_status`` will report
    afterwards.
    """
    target = Path(path)
    if target.exists():
        raise CredentialStoreError(
            "a credential key file already exists at that path. Refusing to "
            "overwrite it: every credential encrypted with the current key would "
            "become undecryptable. Rotate the cipher instead."
        )
    material = generate_key() if key is None else key

    # Order, and why it changed
    # -------------------------
    # This used to write the key first and apply the ACL afterwards. On Windows the
    # ACL step is the one that can fail (it was failing with Win32 error 6), so a
    # failed run left a real 44-byte Fernet key on disk, readable by whatever the
    # inheriting directory granted. Reproduced on Linux with an injected failure.
    #
    # Now: create the file, apply and verify protection, and only then write key
    # material. If protection cannot be established the file is removed. Between
    # creation and the write the file is empty, so there is nothing to leak.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise CredentialStoreError(
            f"the credential key file could not be created ({type(exc).__name__})."
        ) from None

    try:
        # ``os.fdopen`` binds the mode to the inode actually opened rather than to a
        # path that could be re-pointed between calls.
        handle = os.fdopen(descriptor, "wb")
    except OSError as exc:
        _discard(path, descriptor)
        raise CredentialStoreError(
            f"the credential key file could not be opened for writing ({type(exc).__name__})."
        ) from None

    with handle:
        try:
            # Empty file, protected ACL. On Windows this is the step that failed.
            protection = keyfile.protect_key_file(path)
            protection.raise_if_unprotected(path)
        except Exception:
            # Nothing has been written yet, so removing the file cannot destroy a key
            # that is in use elsewhere: O_EXCL means this process created it.
            handle.close()
            _remove_empty_file(path)
            raise
        try:
            handle.write(material)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError as exc:
            handle.close()
            _remove_empty_file(path)
            raise CredentialStoreError(
                f"the credential key file could not be written ({type(exc).__name__})."
            ) from None

    env = os.environ if environ is None else environ
    env[KEY_PATH_ENV] = path
    return key_status(env)


def key_status(environ: Optional[dict[str, str]] = None) -> CredentialKeyStatus:
    """Report whether encryption is available, without raising.

    Used by the readiness report. A readiness check that raised would be useless
    in the one situation it is most needed: when the key is absent.
    """
    resolved = resolve_key_path(environ)
    path = str(resolved) if resolved is not None else None
    if path is None:
        return CredentialKeyStatus(
            configured=False,
            acceptable=False,
            detail=(
                f"{KEY_PATH_ENV} is unset and no default location is available. "
                "No provider credential may be stored until a key file exists; "
                "storage fails closed."
            ),
        )
    mechanism = keyfile.current_mechanism()
    try:
        load_key(environ)
    except CredentialStoreError as exc:
        return CredentialKeyStatus(
            configured=True,
            acceptable=False,
            detail=str(exc),
            path=path,
            protection_mechanism=mechanism,
            protection_verified=False,
        )
    # ``load_key`` succeeded, which means it verified protection. Report which
    # mechanism did so, because "acceptable: true" alone would not distinguish a
    # real NTFS DACL from a mode bit that means nothing on Windows.
    return CredentialKeyStatus(
        configured=True,
        acceptable=True,
        detail="A valid credential-encryption key is configured.",
        path=path,
        protection_mechanism=mechanism,
        protection_verified=True,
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
    "provision_key_file",
    "redacted_view",
]
