"""M3.0.1 §1 — platform-specific protection for the credential key file.

What this suite does and does not establish
-------------------------------------------
The point of the milestone is that ``os.chmod(path, 0o600)`` does **not** protect a
file on Windows. So the tests are split by what they can prove on the machine that
runs them.

**Proven for real, on POSIX (this sandbox is Linux).** Mode bits are genuinely
applied and genuinely read back: a loose file is refused, a 0600 file is accepted,
a symlink is refused, a directory is refused, and the refusal propagates out of
``load_key`` as the single credential exception type.

**Proven by policy, via an injected ACL backend.** The Windows requirements —
inheritance must be removed, only the current identity may appear, the result must
be read back rather than assumed, and a failed application must fail closed — are
implemented in ``verify_windows_acl`` and ``WindowsKeyFileProtector``, both of
which take the platform calls through a seam. A fake backend models NTFS state, so
all of that logic is exercised here.

**Not proven here, and deliberately not claimed.** The ``ctypes`` calls in
``Win32AclBackend`` are never executed: constructing it on Linux raises. No test in
this file demonstrates that a real NTFS DACL was applied to a real file, because
none can on this runner. Closing that needs a Windows CI job, and the readiness
report states it as an open item rather than a completed one.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from app.security import keyfile
from app.security.credentials import (
    KEY_PATH_ENV,
    CredentialCipher,
    CredentialStoreError,
    generate_key,
    key_status,
    load_key,
    provision_key_file,
)
from app.security.keyfile import (
    MECHANISM_POSIX_MODE,
    MECHANISM_UNSUPPORTED,
    MECHANISM_WINDOWS_DACL,
    AclState,
    KeyFileProtectionError,
    WindowsKeyFileProtector,
    verify_windows_acl,
)

CURRENT_USER = "S-1-5-21-1111111111-2222222222-3333333333-1001"
OTHER_USER = "S-1-5-21-1111111111-2222222222-3333333333-1002"
USERS_GROUP = "S-1-5-32-545"
EVERYONE = "S-1-1-0"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX mode semantics; the Windows equivalents are tested via the ACL policy",
)


def _write_key(path: Path) -> Path:
    path.write_bytes(generate_key())
    return path


# --------------------------------------------------------------------- #
# 1. POSIX: verification is real, not assumed
# --------------------------------------------------------------------- #
class TestPosixVerification:
    def test_a_0600_key_file_is_accepted(self, tmp_path):
        path = _write_key(tmp_path / "tight.key")
        path.chmod(0o600)
        result = keyfile.verify_posix_mode(str(path))
        assert result.protected is True
        assert result.mechanism == MECHANISM_POSIX_MODE

    @pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o666, 0o777])
    def test_any_group_or_world_access_is_refused(self, tmp_path, mode):
        path = _write_key(tmp_path / "loose.key")
        path.chmod(mode)
        result = keyfile.verify_posix_mode(str(path))
        assert result.protected is False
        assert "group or others" in result.detail

    def test_a_file_with_no_owner_read_bit_is_refused(self, tmp_path):
        """Unreadable-by-owner is a configuration error, not a safe state.

        Accepting it would report "protected" for a key the application cannot
        actually load, turning a fixable permission mistake into a confusing
        startup failure later.
        """
        path = _write_key(tmp_path / "weird.key")
        path.chmod(0o200)
        result = keyfile.verify_posix_mode(str(path))
        assert result.protected is False
        assert "not readable by its owner" in result.detail

    def test_a_symlink_is_refused_whatever_its_target_permissions(self, tmp_path):
        """A link can be retargeted, so its target's mode proves nothing."""
        target = _write_key(tmp_path / "real.key")
        target.chmod(0o600)
        link = tmp_path / "link.key"
        link.symlink_to(target)

        result = keyfile.verify_posix_mode(str(link))
        assert result.protected is False
        assert "symbolic link" in result.detail

    def test_a_directory_is_refused(self, tmp_path):
        directory = tmp_path / "keys"
        directory.mkdir()
        directory.chmod(0o700)
        result = keyfile.verify_posix_mode(str(directory))
        assert result.protected is False
        assert "not a regular file" in result.detail

    def test_a_missing_file_raises_rather_than_reporting_protected(self, tmp_path):
        with pytest.raises(KeyFileProtectionError):
            keyfile.verify_posix_mode(str(tmp_path / "absent.key"))

    def test_applying_protection_is_verified_by_read_back(self, tmp_path):
        path = _write_key(tmp_path / "apply.key")
        path.chmod(0o666)
        result = keyfile.protect_posix(str(path))
        assert result.protected is True
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


# --------------------------------------------------------------------- #
# 2. Windows ACL policy, tested through the injected seam
# --------------------------------------------------------------------- #
class FakeAclBackend:
    """Models NTFS ACL state so the Windows policy can be tested off-Windows.

    Only what the protector actually uses: the current SID, a readable ACL, and an
    apply call. ``apply_fails`` and ``apply_is_ineffective`` model the two ways a
    real implementation can go wrong — the call errors, or it succeeds and changes
    nothing.
    """

    def __init__(
        self,
        state: AclState,
        *,
        apply_fails: bool = False,
        apply_is_ineffective: bool = False,
    ) -> None:
        self.state = state
        self.apply_fails = apply_fails
        self.apply_is_ineffective = apply_is_ineffective
        self.apply_calls = 0
        self.read_calls = 0

    def current_user_sid(self) -> str:
        return CURRENT_USER

    def read_acl(self, path: str) -> AclState:
        self.read_calls += 1
        return self.state

    def apply_owner_only_acl(self, path: str) -> None:
        self.apply_calls += 1
        if self.apply_fails:
            raise KeyFileProtectionError("the file ACL could not be applied (Win32 error 5).")
        if not self.apply_is_ineffective:
            self.state = AclState(inheritance_enabled=False, grantees=(CURRENT_USER,))


def _protected_state() -> AclState:
    return AclState(inheritance_enabled=False, grantees=(CURRENT_USER,))


class TestWindowsAclPolicy:
    def test_an_owner_only_protected_dacl_is_adequate(self):
        result = verify_windows_acl(_protected_state(), current_user_sid=CURRENT_USER)
        assert result.protected is True
        assert result.mechanism == MECHANISM_WINDOWS_DACL

    def test_inherited_permissions_are_refused(self):
        """An inherited ACE can grant Users or Everyone access behind your back."""
        state = AclState(inheritance_enabled=True, grantees=(CURRENT_USER,))
        result = verify_windows_acl(state, current_user_sid=CURRENT_USER)
        assert result.protected is False
        assert "inherit" in result.detail.lower()

    @pytest.mark.parametrize("intruder", [EVERYONE, USERS_GROUP, OTHER_USER])
    def test_any_other_grantee_is_refused(self, intruder):
        """A DACL that is restricted but not exclusive still leaks the key."""
        state = AclState(inheritance_enabled=False, grantees=(CURRENT_USER, intruder))
        result = verify_windows_acl(state, current_user_sid=CURRENT_USER)
        assert result.protected is False
        assert "other than the current user" in result.detail

    def test_a_dacl_without_the_current_user_is_refused(self):
        state = AclState(inheritance_enabled=False, grantees=(OTHER_USER,))
        result = verify_windows_acl(state, current_user_sid=CURRENT_USER)
        assert result.protected is False

    def test_an_empty_dacl_is_refused(self):
        """Nobody can read it, which is broken rather than safe."""
        state = AclState(inheritance_enabled=False, grantees=())
        result = verify_windows_acl(state, current_user_sid=CURRENT_USER)
        assert result.protected is False

    def test_a_null_dacl_is_refused(self):
        """A null DACL grants everyone full access — the worst case, not the best."""
        state = AclState(
            inheritance_enabled=False,
            grantees=("<null-dacl-grants-everyone>",),
        )
        result = verify_windows_acl(state, current_user_sid=CURRENT_USER)
        assert result.protected is False


class TestWindowsApplicationIsVerified:
    def test_applying_then_verifying_succeeds_on_a_good_backend(self):
        backend = FakeAclBackend(
            AclState(inheritance_enabled=True, grantees=(CURRENT_USER, USERS_GROUP))
        )
        result = WindowsKeyFileProtector(backend).protect("C:/keys/credential.key")
        assert result.protected is True
        # Applied once, then read back: the verification is a separate observation,
        # not a re-statement of the call's return value.
        assert backend.apply_calls == 1
        assert backend.read_calls == 1

    def test_an_apply_that_raises_fails_closed(self):
        backend = FakeAclBackend(_protected_state(), apply_fails=True)
        with pytest.raises(KeyFileProtectionError):
            WindowsKeyFileProtector(backend).protect("C:/keys/credential.key")

    def test_an_apply_that_changes_nothing_fails_closed(self):
        """The important case: the call succeeds but the DACL is still wrong.

        This is why the protector reads the ACL back instead of trusting
        ``SetNamedSecurityInfoW`` returning success. A backend that silently does
        nothing must be caught, or "protected" would mean "we called a function".
        """
        backend = FakeAclBackend(
            AclState(inheritance_enabled=True, grantees=(CURRENT_USER, EVERYONE)),
            apply_is_ineffective=True,
        )
        with pytest.raises(KeyFileProtectionError) as caught:
            WindowsKeyFileProtector(backend).protect("C:/keys/credential.key")
        assert "inherit" in str(caught.value).lower()

    def test_verify_does_not_apply_anything(self):
        backend = FakeAclBackend(_protected_state())
        WindowsKeyFileProtector(backend).verify("C:/keys/credential.key")
        assert backend.apply_calls == 0

    def test_the_win32_backend_refuses_to_construct_off_windows(self):
        """A guard, not a formality.

        If ``Win32AclBackend`` half-constructed on Linux, a Windows policy test
        could pass while exercising no platform call at all — exactly the
        confusion this milestone is about.
        """
        if sys.platform == "win32":  # pragma: no cover - Linux sandbox
            pytest.skip("this assertion is about non-Windows behaviour")
        with pytest.raises(KeyFileProtectionError) as caught:
            keyfile.Win32AclBackend()
        assert "non-Windows" in str(caught.value)


# --------------------------------------------------------------------- #
# 3. Platform selection fails closed
# --------------------------------------------------------------------- #
class TestPlatformSelection:
    def test_posix_is_selected_on_this_runner(self):
        assert keyfile.is_posix() is True
        assert keyfile.is_windows() is False
        assert keyfile.current_mechanism() == MECHANISM_POSIX_MODE

    def test_windows_is_never_mistaken_for_posix(self, monkeypatch):
        """The bug this milestone exists to prevent.

        ``os.name`` is what decides whether ``chmod`` affects access. If
        ``is_posix()`` returned True on Windows, the synthetic ``st_mode`` would be
        trusted and a world-readable key file would be reported as protected.
        """
        monkeypatch.setattr(keyfile.sys, "platform", "win32")
        assert keyfile.is_windows() is True
        assert keyfile.is_posix() is False
        assert keyfile.current_mechanism() == MECHANISM_WINDOWS_DACL

    def test_an_unrecognised_platform_fails_closed(self, monkeypatch):
        monkeypatch.setattr(keyfile, "is_windows", lambda: False)
        monkeypatch.setattr(keyfile, "is_posix", lambda: False)
        result = keyfile.verify_key_file("/some/key")
        assert result.protected is False
        assert result.mechanism == MECHANISM_UNSUPPORTED

    def test_protect_fails_closed_on_an_unrecognised_platform(self, monkeypatch):
        monkeypatch.setattr(keyfile, "is_windows", lambda: False)
        monkeypatch.setattr(keyfile, "is_posix", lambda: False)
        with pytest.raises(KeyFileProtectionError):
            keyfile.protect_key_file("/some/key")

    def test_windows_selection_routes_to_the_acl_check(self, monkeypatch, tmp_path):
        """Selection, not just policy: on Windows the ACL path must be taken."""
        backend = FakeAclBackend(AclState(inheritance_enabled=True, grantees=(CURRENT_USER,)))
        monkeypatch.setattr(keyfile, "is_windows", lambda: True)
        monkeypatch.setattr(
            keyfile, "WindowsKeyFileProtector", lambda b=None: WindowsKeyFileProtector(backend)
        )

        result = keyfile.verify_key_file(str(tmp_path / "k"), backend=backend)
        assert result.mechanism == MECHANISM_WINDOWS_DACL
        assert result.protected is False


# --------------------------------------------------------------------- #
# 4. Integration: the credential module inherits the protection
# --------------------------------------------------------------------- #
class TestCredentialIntegration:
    def test_load_key_refuses_a_loose_key_file(self, tmp_path):
        path = _write_key(tmp_path / "loose.key")
        path.chmod(0o644)
        with pytest.raises(CredentialStoreError) as caught:
            load_key({KEY_PATH_ENV: str(path)})
        assert "not adequately protected" in str(caught.value)

    def test_load_key_refuses_a_symlinked_key_file(self, tmp_path):
        target = _write_key(tmp_path / "real.key")
        target.chmod(0o600)
        link = tmp_path / "link.key"
        link.symlink_to(target)
        with pytest.raises(CredentialStoreError):
            load_key({KEY_PATH_ENV: str(link)})

    def test_a_protected_key_file_still_encrypts_and_decrypts(self, tmp_path):
        """The protection must not break the encryption it exists to protect."""
        path = _write_key(tmp_path / "good.key")
        path.chmod(0o600)
        env = {KEY_PATH_ENV: str(path)}
        cipher = CredentialCipher.from_environment(env)
        assert cipher.decrypt(cipher.encrypt("provider-secret")) == "provider-secret"

    def test_key_status_reports_the_mechanism_and_that_it_was_verified(self, tmp_path):
        path = _write_key(tmp_path / "good.key")
        path.chmod(0o600)
        status = key_status({KEY_PATH_ENV: str(path)})
        assert status.acceptable is True
        assert status.protection_verified is True
        assert status.protection_mechanism == MECHANISM_POSIX_MODE
        report = status.to_report()
        assert report["protection_verified"] is True

    def test_key_status_reports_unverified_when_protection_is_loose(self, tmp_path):
        path = _write_key(tmp_path / "loose.key")
        path.chmod(0o644)
        status = key_status({KEY_PATH_ENV: str(path)})
        assert status.acceptable is False
        assert status.protection_verified is False

    def test_the_report_contains_no_key_material(self, tmp_path):
        path = _write_key(tmp_path / "good.key")
        path.chmod(0o600)
        material = path.read_bytes().decode()
        report = str(key_status({KEY_PATH_ENV: str(path)}).to_report())
        assert material not in report


# --------------------------------------------------------------------- #
# 5. Provisioning applies protection before the key exists on disk
# --------------------------------------------------------------------- #
class TestProvisioning:
    def test_provisioning_creates_a_protected_file(self, tmp_path):
        path = tmp_path / "provisioned.key"
        status = provision_key_file(str(path), environ={})
        assert path.exists()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert status.acceptable is True
        assert status.protection_verified is True

    def test_the_provisioned_key_is_usable(self, tmp_path):
        path = tmp_path / "provisioned.key"
        provision_key_file(str(path), environ={})
        cipher = CredentialCipher.from_environment({KEY_PATH_ENV: str(path)})
        assert cipher.decrypt(cipher.encrypt("x")) == "x"

    def test_provisioning_never_replaces_an_existing_key(self, tmp_path):
        """Overwriting would render every stored credential undecryptable."""
        path = tmp_path / "existing.key"
        provisional = generate_key()
        path.write_bytes(provisional)
        path.chmod(0o600)

        with pytest.raises(CredentialStoreError) as caught:
            provision_key_file(str(path), environ={})
        assert "already exists" in str(caught.value)
        assert path.read_bytes() == provisional

    def test_provisioning_records_the_path_in_the_environment(self, tmp_path):
        path = tmp_path / "provisioned.key"
        env: dict[str, str] = {}
        provision_key_file(str(path), environ=env)
        assert env[KEY_PATH_ENV] == str(path)

    def test_provisioning_writes_nothing_world_readable_even_briefly(self, tmp_path):
        """``os.open`` with 0600, not create-then-chmod.

        The distinction is a real race on a shared machine, so the test asserts the
        mode immediately after creation rather than after provisioning returns.
        """
        path = tmp_path / "provisioned.key"
        original_open = os.open
        observed: list[int] = []

        def spy_open(name, flags, mode=0o777, *args, **kwargs):
            descriptor = original_open(name, flags, mode, *args, **kwargs)
            if str(name) == str(path):
                observed.append(stat.S_IMODE(os.fstat(descriptor).st_mode))
            return descriptor

        os.open = spy_open  # type: ignore[assignment]
        try:
            provision_key_file(str(path), environ={})
        finally:
            os.open = original_open  # type: ignore[assignment]

        assert observed == [0o600], observed
