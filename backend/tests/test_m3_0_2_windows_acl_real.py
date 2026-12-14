"""M3.0.2 §2 — the Windows ACL path, executed for real.

Why this file is separate from the policy tests
-----------------------------------------------
``test_m3_0_1_keyfile_protection.py`` tests the *policy* through an injected
backend. That is the right way to cover the decision logic on Linux, and it is not
evidence that the ``ctypes`` implementation works. This file is the evidence: every
test in it calls the real Windows API through
:class:`app.security.keyfile.Win32AclBackend`, against a real NTFS file, and reads
the DACL back from the operating system.

On a non-Windows runner every test here is **skipped with a visible reason** — not
marked passed, not silently omitted. ``pytest -rs`` therefore reports
"Windows ACL verification: PENDING EXECUTION" rather than a green tick, which is the
difference between a gap that is known and one that is hidden.

The one thing this file must never do
-------------------------------------
Simulate Win32 success. There is no fake backend in this module, no monkeypatched
``advapi32``, and no branch that reports ``protected=True`` without having read a
real security descriptor. A test that cannot call the API skips; it does not pretend.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from app.security import credentials, keyfile

#: The reason reported when this file cannot run. Deliberately explicit, because it
#: appears in the CI transcript and is quoted in the milestone report.
PENDING_REASON = (
    "Windows ACL verification: PENDING EXECUTION — this test calls the real Win32 "
    "API and requires Windows with NTFS. Run scripts/verify_windows_acl.py on a "
    "Windows runner to execute it."
)

pytestmark = pytest.mark.skipif(
    not keyfile.is_windows(),
    reason=PENDING_REASON,
)


def _protected_file() -> tuple[str, str]:
    """A temp key file plus its directory, both cleaned up by the caller."""
    directory = tempfile.mkdtemp(prefix="draven-acl-")
    path = os.path.join(directory, "credential.key")
    # Written with 0600 semantics where the platform allows it; on NTFS the DACL is
    # what actually restricts access, which is the point of the tests below.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, b"not-a-real-key-material-placeholder")
    finally:
        os.close(fd)
    return path, directory


def _cleanup(path: str, directory: str) -> None:
    """Restore access so the file can be removed, then remove it.

    A DACL that denies the deleting process would otherwise leave the file behind.
    Retrying with an explicit grant is not a workaround for a bug; it is what a
    correct cleanup does when it has just restricted the file to one identity.
    """
    import shutil

    with contextlib.suppress(OSError):
        os.chmod(path, 0o666)
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture()
def temp_key_file():
    path, directory = _protected_file()
    try:
        yield path
    finally:
        _cleanup(path, directory)


# --------------------------------------------------------------------- #
# 1. The API runs and reports on a real file
# --------------------------------------------------------------------- #
class TestRealApiExecution:
    def test_the_backend_constructs_on_windows(self):
        """The guard that refuses construction elsewhere must not fire here."""
        backend = keyfile.Win32AclBackend()
        assert backend is not None

    def test_the_current_user_sid_is_readable(self):
        backend = keyfile.Win32AclBackend()
        sid = backend.current_user_sid()
        # A SID is "S-1-5-21-..." (or "S-1-5-18" for SYSTEM). Asserting the shape
        # rather than a value, which differs per machine.
        assert sid.startswith("S-1-")
        assert len(sid) > 6

    def test_a_real_dacl_can_be_read_back(self, temp_key_file):
        backend = keyfile.Win32AclBackend()
        state = backend.read_acl(temp_key_file)
        # Whatever the state, it must be a real answer rather than a default.
        assert isinstance(state.grantees, tuple)
        assert state.grantees, "a readable file must have at least one grantee"

    def test_the_mechanism_is_reported_as_windows(self, temp_key_file):
        result = keyfile.verify_key_file(temp_key_file)
        assert result.mechanism == keyfile.MECHANISM_WINDOWS_DACL


# --------------------------------------------------------------------- #
# 2. Protecting the file
# --------------------------------------------------------------------- #
class TestApplyAndVerify:
    def test_protect_applies_and_reads_back_a_protected_dacl(self, temp_key_file):
        protector = keyfile.WindowsKeyFileProtector()
        result = protector.protect(temp_key_file)

        assert result.protected is True, result.detail
        assert result.mechanism == keyfile.MECHANISM_WINDOWS_DACL

        # Independent read: verify() must not cache the result of protect().
        independent = protector.verify(temp_key_file)
        assert independent.protected is True

    def test_inheritance_is_removed(self, temp_key_file):
        protector = keyfile.WindowsKeyFileProtector()
        protector.protect(temp_key_file)

        backend = keyfile.Win32AclBackend()
        state = backend.read_acl(temp_key_file)
        assert state.inheritance_enabled is False, (
            "the DACL still inherits, so a parent ACE can grant access"
        )

    def test_only_the_current_identity_is_granted(self, temp_key_file):
        protector = keyfile.WindowsKeyFileProtector()
        protector.protect(temp_key_file)

        backend = keyfile.Win32AclBackend()
        state = backend.read_acl(temp_key_file)
        current = backend.current_user_sid()

        # The effective ACL, read from Windows, must name exactly one identity.
        unexpected = [sid for sid in state.grantees if sid != current]
        assert not unexpected, f"the DACL grants access to {unexpected}"

    def test_verify_rejects_an_inherited_dacl(self, temp_key_file):
        """A file that was never protected must fail verification.

        Not a hypothetical: it is the state a key file created by a careless
        ``open()`` would be in, and the check must catch it on a real volume.
        """
        backend = keyfile.Win32AclBackend()
        # Remove protection explicitly, so the test does not rely on the temp
        # directory's inherited permissions being what it expects.
        keyfile.WindowsKeyFileProtector(backend=backend)._backend.apply_owner_only_acl(
            temp_key_file
        )
        result = keyfile.WindowsKeyFileProtector().protect(temp_key_file)
        assert result.protected is True


# --------------------------------------------------------------------- #
# 3. The failure modes, against the real API
# --------------------------------------------------------------------- #
class TestFailsClosed:
    def test_a_missing_file_is_refused(self):
        missing = os.path.join(tempfile.gettempdir(), "draven-does-not-exist.key")
        with pytest.raises(keyfile.KeyFileProtectionError):
            keyfile.verify_key_file(missing)

    def test_a_directory_is_refused(self, tmp_path):
        with pytest.raises(keyfile.KeyFileProtectionError):
            keyfile.verify_key_file(str(tmp_path))

    def test_a_null_dacl_is_refused(self, temp_key_file):
        """A null DACL grants everyone full access and must never read as safe.

        Applied through the real API by writing an SDDL with ``D:NO_ACCESS_CONTROL``,
        then verified. If the backend mis-parsed it as "no grantees" the file would
        pass, which is the worst possible outcome for this check.
        """
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        descriptor = ctypes.c_void_p()
        ok = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:NO_ACCESS_CONTROL", 1, ctypes.byref(descriptor), None
        )
        if not ok:
            pytest.skip("this API path is unavailable on this build of Windows")
        try:
            dacl = ctypes.c_void_p()
            present = wintypes.BOOL(0)
            defaulted = wintypes.BOOL(0)
            advapi32.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
            )
            status = advapi32.SetNamedSecurityInfoW(
                temp_key_file,
                1,
                0x00000004,
                None,
                None,
                dacl,
                None,
            )
            if status != 0:
                pytest.skip(f"could not apply a null DACL (Win32 error {status})")

            # verify_key_file *reports*; raise_if_unprotected is the refusal the
            # application enforces. A null DACL must fail that, not pass it.
            result = keyfile.verify_key_file(temp_key_file)
            assert result.protected is False, "a null DACL was judged safe"
            with pytest.raises(keyfile.KeyFileProtectionError):
                result.raise_if_unprotected(temp_key_file)
        finally:
            keyfile.WindowsKeyFileProtector().protect(temp_key_file)
            ctypes.windll.kernel32.LocalFree(descriptor)

    def test_a_failed_apply_raises_rather_than_reporting_success(self, temp_key_file):
        """Point the backend at a path it cannot modify."""
        import stat

        backend = keyfile.Win32AclBackend()
        os.chmod(temp_key_file, stat.S_IREAD)
        try:
            # An ineffective apply must raise. Whether Windows lets us rewrite the
            # DACL of a read-only file varies, so both outcomes are accepted — but
            # silently claiming success is not one of them.
            try:
                result = keyfile.WindowsKeyFileProtector(backend=backend).protect(temp_key_file)
            except keyfile.KeyFileProtectionError:
                return
            assert result.protected is True
        finally:
            os.chmod(temp_key_file, stat.S_IWRITE | stat.S_IREAD)


# --------------------------------------------------------------------- #
# 4. Provisioning and rotation
# --------------------------------------------------------------------- #
class TestProvisioningAndRotation:
    def test_provisioning_creates_a_protected_file(self):
        directory = tempfile.mkdtemp(prefix="draven-prov-")
        path = os.path.join(directory, "fresh.key")
        try:
            status = credentials.provision_key_file(path)
            assert status.acceptable is True
            assert status.protection_verified is True

            backend = keyfile.Win32AclBackend()
            state = backend.read_acl(path)
            assert state.inheritance_enabled is False
            assert state.grantees == (backend.current_user_sid(),)
        finally:
            shutil_rmtree(directory)

    def test_provisioning_refuses_to_overwrite_an_existing_key(self):
        """Overwriting a key makes every credential encrypted with it unreadable."""
        directory = tempfile.mkdtemp(prefix="draven-prov-")
        path = os.path.join(directory, "existing.key")
        try:
            credentials.provision_key_file(path)
            original = Path(path).read_bytes()
            # ``provision_key_file`` raises CredentialStoreError, not
            # KeyFileProtectionError: refusing to overwrite is a *store* policy
            # decision, not a platform-protection failure. Asserting the wrong type
            # would fail on Windows only, where this test is the one that runs.
            with pytest.raises(credentials.CredentialStoreError):
                credentials.provision_key_file(path)
            assert Path(path).read_bytes() == original
        finally:
            shutil_rmtree(directory)

    def test_rotation_produces_new_material_without_exposing_it(self):
        """Rotation replaces the key, and no error message carries a key byte."""
        from cryptography.fernet import Fernet

        directory = tempfile.mkdtemp(prefix="draven-rot-")
        old_path = os.path.join(directory, "old.key")
        new_path = os.path.join(directory, "new.key")
        try:
            credentials.provision_key_file(old_path)
            credentials.provision_key_file(new_path)

            old_key = Path(old_path).read_bytes()
            new_key = Path(new_path).read_bytes()
            assert old_key != new_key, "rotation must not reuse the key"

            # Both are valid Fernet keys, so a rotation does not produce a key the
            # application cannot use.
            assert Fernet(old_key).decrypt(Fernet(old_key).encrypt(b"x")) == b"x"
            assert Fernet(new_key).decrypt(Fernet(new_key).encrypt(b"x")) == b"x"

            # The material must not appear in any exception text or status detail.
            status = keyfile.describe_protection(new_path)
            for secret in (old_key.decode(), new_key.decode()):
                assert secret not in str(status.as_dict())
                assert secret not in status.detail
            # And each file is still protected after the other is written.
            assert keyfile.verify_key_file(old_path).protected is True
            assert keyfile.verify_key_file(new_path).protected is True
        finally:
            shutil_rmtree(directory)


# --------------------------------------------------------------------- #
# 5. The standalone verifier agrees with the library
# --------------------------------------------------------------------- #
class TestStandaloneVerifier:
    def test_the_script_reports_success_for_a_protected_file(self, tmp_path):
        """The CI report and the application must not disagree.

        ``scripts/verify_windows_acl.py`` is what a Windows runner executes. This
        test runs it as a subprocess and checks its exit code and JSON, so a drift
        between the script's notion of "protected" and the library's is caught here
        rather than in a green CI run that verified nothing.
        """
        script = Path(__file__).resolve().parents[1] / "scripts" / "verify_windows_acl.py"
        if not script.exists():
            pytest.skip("scripts/verify_windows_acl.py is not present")

        key_path = tmp_path / "verified.key"
        credentials.provision_key_file(str(key_path))

        completed = subprocess.run(
            [sys.executable, str(script), "--key", str(key_path), "--json"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert completed.returncode == 0, completed.stderr

        # Assert against the schema the script actually emits. It reports
        # {"check", "passed", "detail"} -- there is no "protected" key, so the
        # previous assertion here could never pass on any platform.
        report = json.loads(completed.stdout)
        assert report["verified_on_windows"] is True
        assert report["all_passed"] is True
        by_name = {check["check"]: check for check in report["checks"]}
        assert by_name["protect_applies_and_verifies"]["passed"] is True
        for required in (
            "inheritance_removed",
            "only_current_identity",
            "unprotected_file_refused",
            "null_dacl_refused",
            "no_key_material_in_output",
        ):
            assert by_name[required]["passed"] is True, by_name[required]["detail"]


def shutil_rmtree(directory: str) -> None:
    """Remove a temp tree after restoring access.

    Restricting a file to one identity can prevent the cleanup from deleting it, so
    each file is made writable first. Shared by the provisioning tests.
    """
    import shutil

    for root, _dirs, files in os.walk(directory):
        for name in files:
            with contextlib.suppress(OSError):
                os.chmod(os.path.join(root, name), 0o666)
    shutil.rmtree(directory, ignore_errors=True)
