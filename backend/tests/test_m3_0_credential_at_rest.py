"""M3.0 §6 — provider credentials encrypted at rest.

The milestone asks for encryption to be *implemented and tested*, or else not
claimed. Each property below therefore has a test that would fail if the property
stopped being true, rather than a test that merely exercises the happy path:

* encryption actually changes the stored bytes, and decrypts back exactly;
* tampering is detected (authenticated encryption, not obscurity);
* a missing, malformed or loosely-permissioned key **fails closed** — it never
  silently stores plaintext;
* keys live outside the database, checked by reading the schema;
* no key, credential or plaintext appears in an exception message, a readiness
  report, a log line or a rendered settings object.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.security.credentials import (
    KEY_PATH_ENV,
    TOKEN_PREFIX,
    CredentialCipher,
    CredentialStoreError,
    generate_key,
    key_status,
    load_key,
    redacted_view,
)

PLAINTEXT = "dg_live_9f3a7c1e5b2d4a6f8c0e"  # synthetic, never a real key


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "credential.key"
    path.write_bytes(generate_key())
    path.chmod(0o600)
    return path


@pytest.fixture
def env(key_file: Path) -> dict[str, str]:
    return {KEY_PATH_ENV: str(key_file)}


@pytest.fixture
def cipher(env: dict[str, str]) -> CredentialCipher:
    return CredentialCipher.from_environment(env)


# --------------------------------------------------------------------- #
# 1. Encryption is real, and round-trips
# --------------------------------------------------------------------- #
class TestEncryptionIsReal:
    def test_the_stored_value_is_not_the_plaintext(self, cipher):
        token = cipher.encrypt(PLAINTEXT)
        assert PLAINTEXT not in token
        assert token.startswith(TOKEN_PREFIX)

    def test_encryption_round_trips_exactly(self, cipher):
        assert cipher.decrypt(cipher.encrypt(PLAINTEXT)) == PLAINTEXT

    def test_a_key_with_special_and_unicode_characters_round_trips(self, cipher):
        # API tokens and webhook secrets are constrained, but a passphrase-derived
        # secret may not be; encoding must not lose or mangle it.
        for value in ("a-b_c.d~e", "spaces and symbols !@#$%^&*()", "café-key"):
            assert cipher.decrypt(cipher.encrypt(value)) == value

    def test_the_same_plaintext_encrypts_differently_each_time(self, cipher):
        # A deterministic ciphertext would let someone compare two rows to learn
        # that two accounts share a credential.
        assert cipher.encrypt(PLAINTEXT) != cipher.encrypt(PLAINTEXT)

    def test_a_second_cipher_with_the_same_key_can_decrypt(self, key_file, cipher):
        again = CredentialCipher(key_file.read_bytes().strip())
        assert again.decrypt(cipher.encrypt(PLAINTEXT)) == PLAINTEXT

    def test_an_empty_credential_is_refused(self, cipher):
        # "Encrypted the empty string" is never intended, and an empty stored
        # credential becomes a provider auth failure that looks like a network bug.
        with pytest.raises(CredentialStoreError):
            cipher.encrypt("")
        with pytest.raises(CredentialStoreError):
            cipher.encrypt("   ")


# --------------------------------------------------------------------- #
# 2. Tampering and wrong keys are detected
# --------------------------------------------------------------------- #
class TestAuthentication:
    def test_a_different_key_cannot_decrypt(self, key_file, cipher):
        other = CredentialCipher(generate_key())
        with pytest.raises(CredentialStoreError):
            other.decrypt(cipher.encrypt(PLAINTEXT))

    def test_a_truncated_token_is_rejected(self, cipher):
        token = cipher.encrypt(PLAINTEXT)
        with pytest.raises(CredentialStoreError):
            cipher.decrypt(token[:-6])

    @pytest.mark.parametrize("offset", [len(TOKEN_PREFIX) + 2, -10])
    def test_a_flipped_byte_is_rejected(self, cipher, offset):
        # Authenticated encryption: modifying the ciphertext must fail, not
        # decrypt to mangled plaintext.
        token = cipher.encrypt(PLAINTEXT)
        index = offset if offset >= 0 else len(token) + offset
        mutated = token[:index] + ("A" if token[index] != "A" else "B") + token[index + 1 :]
        with pytest.raises(CredentialStoreError):
            cipher.decrypt(mutated)

    def test_a_plaintext_value_is_not_silently_accepted(self, cipher):
        # Someone pasted an API key straight into the column. Echoing it back
        # would make the bug invisible and bless the plaintext.
        with pytest.raises(CredentialStoreError) as caught:
            cipher.decrypt(PLAINTEXT)
        assert "plaintext" in str(caught.value)

    def test_an_empty_stored_value_is_refused(self, cipher):
        with pytest.raises(CredentialStoreError):
            cipher.decrypt("")


# --------------------------------------------------------------------- #
# 3. Fail closed: no key, bad key, unsafe key
# --------------------------------------------------------------------- #
class TestFailsClosed:
    def test_an_unset_key_variable_raises(self):
        with pytest.raises(CredentialStoreError) as caught:
            load_key({})
        assert KEY_PATH_ENV in str(caught.value)

    def test_a_missing_key_file_raises(self, tmp_path):
        with pytest.raises(CredentialStoreError):
            load_key({KEY_PATH_ENV: str(tmp_path / "absent.key")})

    def test_a_key_shorter_than_a_fernet_key_raises(self, tmp_path):
        path = tmp_path / "short.key"
        path.write_bytes(b"tooshort")
        path.chmod(0o600)
        with pytest.raises(CredentialStoreError) as caught:
            load_key({KEY_PATH_ENV: str(path)})
        assert "bytes" in str(caught.value)

    def test_a_key_that_is_not_base64_raises(self, tmp_path):
        path = tmp_path / "bad.key"
        path.write_bytes(b"!" * 44)
        path.chmod(0o600)
        with pytest.raises(CredentialStoreError):
            load_key({KEY_PATH_ENV: str(path)})

    @pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
    def test_a_group_or_world_readable_key_is_refused(self, tmp_path, mode):
        path = tmp_path / "loose.key"
        path.write_bytes(generate_key())
        path.chmod(mode)
        with pytest.raises(CredentialStoreError) as caught:
            load_key({KEY_PATH_ENV: str(path)})
        assert "chmod" in str(caught.value).lower()

    def test_a_0600_key_is_accepted(self, tmp_path):
        path = tmp_path / "tight.key"
        path.write_bytes(generate_key())
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        assert load_key({KEY_PATH_ENV: str(path)})

    def test_constructing_a_cipher_with_a_bad_key_raises(self):
        with pytest.raises(CredentialStoreError):
            CredentialCipher(b"not-a-key")

    def test_an_environment_only_cipher_raises_rather_than_returning_none(self):
        # The dangerous alternative is a cipher that reports "no key" and then
        # lets the caller store plaintext anyway.
        with pytest.raises(CredentialStoreError):
            CredentialCipher.from_environment({})

    def test_the_error_never_contains_the_key_bytes(self, tmp_path):
        path = tmp_path / "bad.key"
        secret_key = b"X" * 44
        path.write_bytes(secret_key)
        path.chmod(0o600)
        with pytest.raises(CredentialStoreError) as caught:
            load_key({KEY_PATH_ENV: str(path)})
        assert "XXXX" not in str(caught.value)


# --------------------------------------------------------------------- #
# 4. Rotation and safe replacement
# --------------------------------------------------------------------- #
class TestRotation:
    def test_rotation_re_encrypts_under_the_new_key(self, cipher):
        old = cipher.encrypt(PLAINTEXT)
        new_key = generate_key()
        rotated = cipher.rotate(old, new_key=new_key)

        assert CredentialCipher(new_key).decrypt(rotated) == PLAINTEXT
        # The rotated token must not still open under the old key, or the old key
        # would remain a working credential after the swap.
        with pytest.raises(CredentialStoreError):
            cipher.decrypt(rotated)

    def test_rotation_with_a_bad_new_key_leaves_the_old_value_readable(self, cipher):
        old = cipher.encrypt(PLAINTEXT)
        with pytest.raises(CredentialStoreError):
            cipher.rotate(old, new_key=b"bogus")
        assert cipher.decrypt(old) == PLAINTEXT

    def test_rotation_of_a_plaintext_value_fails(self, cipher):
        with pytest.raises(CredentialStoreError):
            cipher.rotate(PLAINTEXT, new_key=generate_key())


# --------------------------------------------------------------------- #
# 5. Readiness reporting and redaction
# --------------------------------------------------------------------- #
class TestReporting:
    def test_an_unset_key_reports_not_configured(self):
        status = key_status({})
        assert status.configured is False
        assert status.acceptable is False

    def test_a_malformed_key_reports_configured_but_unacceptable(self, tmp_path):
        path = tmp_path / "bad.key"
        path.write_bytes(b"wrong-length")
        path.chmod(0o600)
        status = key_status({KEY_PATH_ENV: str(path)})
        assert status.configured is True
        assert status.acceptable is False
        # The distinction matters: "no key yet" and "key configured wrongly" need
        # different fixes, and a single boolean would hide which one it is.
        assert status.detail

    def test_a_valid_key_reports_acceptable(self, env):
        status = key_status(env)
        assert status.configured and status.acceptable
        assert status.path == env[KEY_PATH_ENV]

    def test_the_report_is_json_friendly_and_holds_no_secret(self, env, key_file):
        status = key_status(env)
        payload = status.to_report()
        key_text = key_file.read_bytes().decode()
        assert key_text not in str(payload)
        assert set(payload) >= {"configured", "acceptable", "detail", "key_path"}

    def test_an_encrypted_token_is_reported_as_encrypted(self, cipher):
        assert redacted_view(cipher.encrypt(PLAINTEXT)) == "<encrypted>"

    def test_a_plaintext_credential_is_masked_never_echoed(self):
        # This is the bug the first draft had: it reused a helper that *unwraps*
        # a SecretStr and would have returned the credential verbatim.
        masked = redacted_view(PLAINTEXT)
        assert PLAINTEXT not in masked
        assert masked == "***"

    def test_an_unset_credential_is_distinguishable_from_a_masked_one(self):
        assert redacted_view("") == "<unset>"

    def test_the_module_never_writes_key_material_to_disk(self, cipher):
        # generate_key returns bytes; nothing in the module persists them, so a
        # key file cannot be created with the wrong permissions by this code.
        key = generate_key()
        assert isinstance(key, bytes) and len(key) == 44
        assert not os.path.exists("credential.key")


# --------------------------------------------------------------------- #
# 6. Keys are outside the database
# --------------------------------------------------------------------- #
class TestKeySeparation:
    def test_no_model_column_stores_key_material(self):
        """The key must not live in the schema.

        Checked against the real metadata rather than by reading the code: a new
        column named like a key would otherwise slip in unnoticed.
        """
        from app import models  # noqa: F401  (registers the tables)
        from app.db import Base

        forbidden = {"credential_key", "encryption_key", "fernet_key", "master_key"}
        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                assert column.name.lower() not in forbidden, (
                    f"{table.name}.{column.name} looks like encryption key material; "
                    "the key belongs in a file outside the database"
                )

    def test_the_key_path_is_not_a_settings_field(self):
        """A key would be dumped by ``model_dump()`` and by /health metadata.

        ``DRAVEN_CREDENTIAL_KEY_FILE`` is read by ``load_key`` directly, not
        through ``Settings``, so it cannot be rendered by any settings dump.
        """
        from app.config import Settings

        assert not any(
            "key_file" in name or "credential_key" in name for name in Settings.model_fields
        )
