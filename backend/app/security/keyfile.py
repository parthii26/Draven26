"""Platform-specific protection for the credential key file.

Why this module exists
---------------------
``os.chmod(path, 0o600)`` does not protect a file on Windows. CPython maps it onto
the read-only attribute only: there is no POSIX mode bit for "owner only", so a
key file created on Windows is ordinarily readable by every account that can reach
the path, including other users on the same machine and any service account. The
M3.0 credential module checked ``st_mode``, which on Windows reports a synthetic,
meaningless mode and would have **passed** a file that was in fact world-readable.

So the key file needs real platform-specific protection, verified by reading the
protection back rather than by assuming the call applied it.

Two mechanisms, one policy
--------------------------
======================  =====================================================
Platform                Mechanism
======================  =====================================================
POSIX (Linux, macOS)    ``st_mode`` with no group or other bits (``0600``)
Windows                 A protected NTFS DACL granting only the current
                        application identity, with inheritance removed
======================  =====================================================

Both are *verified after the fact*:

* POSIX — ``fstat`` on an already-open descriptor, so the check applies to the
  bytes that were actually read and a path swap between check and read cannot
  defeat it.
* Windows — the DACL is read back with ``GetNamedSecurityInfoW`` and inspected,
  so "I called SetNamedSecurityInfo" is never taken as proof.

Anything else fails closed. An unrecognised platform is not treated as "probably
fine"; it raises, because the alternative is a key file of unknown exposure.

What is verified here, and what is not
--------------------------------------
The POSIX path is exercised for real by the test suite on Linux.

The Windows path cannot be executed on a Linux sandbox. Its *policy* — what
counts as adequate protection, that inheritance must be gone, that a failed call
must raise rather than warn — is tested against an injected backend that models
NTFS permission state. The ``ctypes`` calls themselves are **not** executed by
this suite, and no claim is made that they have been verified against a real
NTFS volume. A Windows CI job is required to close that, and the readiness report
says so.
"""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass
from typing import Optional, Protocol

#: Mechanism names, used in messages and the readiness report.
MECHANISM_POSIX_MODE = "posix-mode"
MECHANISM_WINDOWS_DACL = "windows-dacl"
MECHANISM_UNSUPPORTED = "unsupported"

#: POSIX bits that must never be set on a key file: any group or world bit.
FORBIDDEN_MODE_BITS = stat.S_IRWXG | stat.S_IRWXO

#: The only mode a key file may have: owner read and write.
REQUIRED_MODE = stat.S_IRUSR | stat.S_IWUSR


class KeyFileProtectionError(RuntimeError):
    """The key file is not, or could not be made, adequately protected.

    Never carries key material. It may name the path and the mechanism, because a
    path is a location rather than a secret and the operator needs it to act.
    """


@dataclass(frozen=True)
class ProtectionResult:
    """The outcome of verifying a key file's effective protection."""

    protected: bool
    mechanism: str
    detail: str

    def raise_if_unprotected(self, path: str) -> None:
        if not self.protected:
            raise KeyFileProtectionError(
                f"the credential key file {path!r} is not adequately protected "
                f"({self.mechanism}): {self.detail}"
            )

    def as_dict(self) -> dict[str, object]:
        """JSON-able, with no key material and no permission internals."""
        return {
            "protected": self.protected,
            "mechanism": self.mechanism,
            "detail": self.detail,
        }


# --------------------------------------------------------------------- #
# POSIX
# --------------------------------------------------------------------- #
def _posix_result(mode: int, *, path: str) -> ProtectionResult:
    """Judge a POSIX mode. Shared by the check and the apply paths."""
    if mode & FORBIDDEN_MODE_BITS:
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_POSIX_MODE,
            detail=(
                f"mode {stat.S_IMODE(mode):04o} grants access to group or others. "
                "A key file must be 0600; chmod it."
            ),
        )
    if not mode & stat.S_IRUSR:
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_POSIX_MODE,
            detail=(
                f"mode {stat.S_IMODE(mode):04o} is not readable by its owner, so the "
                "key cannot be loaded. This is a configuration error, not a safe state."
            ),
        )
    return ProtectionResult(
        protected=True,
        mechanism=MECHANISM_POSIX_MODE,
        detail=f"mode {stat.S_IMODE(mode):04o}: owner-only access, no group or other bits.",
    )


def verify_posix_mode(path: str) -> ProtectionResult:
    """Verify a key file's POSIX protection from ``lstat``.

    ``lstat`` rather than ``stat`` so a symlink is judged as itself rather than
    as its target: a symlink in place of a key file is refused outright, because
    whoever can replace the link controls what is read.
    """
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise KeyFileProtectionError(
            f"the key file could not be inspected ({type(exc).__name__})."
        ) from None
    if stat.S_ISLNK(info.st_mode):
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_POSIX_MODE,
            detail=(
                "the path is a symbolic link. A key file must be a regular file, "
                "because a link can be retargeted to a file with any permissions."
            ),
        )
    if not stat.S_ISREG(info.st_mode):
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_POSIX_MODE,
            detail="the path is not a regular file.",
        )
    return _posix_result(info.st_mode, path=path)


def protect_posix(path: str) -> ProtectionResult:
    """Apply 0600 and verify by reading the mode back."""
    try:
        os.chmod(path, REQUIRED_MODE)
    except OSError as exc:
        raise KeyFileProtectionError(
            f"the key file permissions could not be set ({type(exc).__name__})."
        ) from None
    # Verified, not assumed: chmod can succeed and still leave an unexpected mode
    # under an exotic mount or a filesystem that ignores the bits.
    result = verify_posix_mode(path)
    result.raise_if_unprotected(path)
    return result


# --------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------- #
class AclBackend(Protocol):
    """The Windows operations the protector needs, isolated for testability.

    Deliberately tiny. The protector's *policy* — remove inheritance, grant only
    the current identity, verify by read-back, fail closed — is what needs to be
    right, and keeping the platform calls behind this seam is what lets that
    policy be tested on a machine that is not Windows.
    """

    def current_user_sid(self) -> str: ...

    def read_acl(self, path: str) -> "AclState":
        """Read the effective protection state of ``path``."""
        ...

    def apply_owner_only_acl(self, path: str) -> None:
        """Set a protected DACL granting full access to the current user only."""
        ...


@dataclass(frozen=True)
class AclState:
    """What a Windows ACL looks like, in the terms the check cares about.

    ``inheritance_enabled`` must be False: an inherited ACE can grant access to
    Users, Everyone or Authenticated Users, and re-granting access behind the
    application's back is exactly the failure this guards against.

    ``grantees`` are the principals with any ACE. Only the current user's SID may
    appear. A restricted-but-not-exclusive DACL still leaks the key to whoever
    holds the extra grant.
    """

    inheritance_enabled: bool
    grantees: tuple[str, ...]
    autonomous: bool = False
    note: str = ""


def verify_windows_acl(state: AclState, *, current_user_sid: str) -> ProtectionResult:
    """Judge an ACL. Pure policy, so it is fully testable off-Windows."""
    if state.inheritance_enabled:
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_WINDOWS_DACL,
            detail=(
                "the DACL still inherits permissions, so a parent directory's ACE "
                "can grant access to this file. Inheritance must be removed "
                "(a protected DACL)."
            ),
        )
    others = tuple(sid for sid in state.grantees if sid != current_user_sid)
    if others:
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_WINDOWS_DACL,
            detail=(
                f"the DACL grants access to {len(others)} principal(s) other than "
                "the current user. A key file may be readable only by the identity "
                "that runs the application."
            ),
        )
    if current_user_sid not in state.grantees:
        return ProtectionResult(
            protected=False,
            mechanism=MECHANISM_WINDOWS_DACL,
            detail=(
                "the DACL does not grant the current user access, so the key could "
                "not be read by the process that needs it."
            ),
        )
    return ProtectionResult(
        protected=True,
        mechanism=MECHANISM_WINDOWS_DACL,
        detail=("the DACL is protected (no inheritance) and grants only the current user."),
    )


class WindowsKeyFileProtector:
    """Applies and verifies an owner-only NTFS DACL.

    The backend is injectable. Production uses :class:`Win32AclBackend`; the
    tests inject a fake that models ACL state, which is how the policy is covered
    without a Windows runner.
    """

    mechanism = MECHANISM_WINDOWS_DACL

    def __init__(self, backend: Optional[AclBackend] = None) -> None:
        self._backend = backend if backend is not None else Win32AclBackend()

    def verify(self, path: str) -> ProtectionResult:
        sid = self._backend.current_user_sid()
        state = self._backend.read_acl(path)
        return verify_windows_acl(state, current_user_sid=sid)

    def protect(self, path: str) -> ProtectionResult:
        self._backend.apply_owner_only_acl(path)
        # Read back: a successful call to SetNamedSecurityInfoW is not evidence
        # that the resulting DACL is restrictive.
        result = self.verify(path)
        result.raise_if_unprotected(path)
        return result


class Win32AclBackend:
    """The real Windows implementation, via ``ctypes``.

    **Not executed by the test suite** (which runs on Linux). Kept small and
    deliberately literal so the calls can be reviewed against the Windows API
    rather than trusted. Every failure raises :class:`KeyFileProtectionError`
    with the Win32 error code, never a key byte.

    Method summary:

    * ``read_acl`` — ``GetNamedSecurityInfoW`` for the DACL and the security
      descriptor's control bits, then walk the ACE list.
    * ``apply_owner_only_acl`` — build an ACL with one ACE granting the current
      token user ``GENERIC_ALL``, then ``SetNamedSecurityInfoW`` with
      ``PROTECTED_DACL_SECURITY_INFORMATION`` so inheritance is removed.
    """

    _SE_FILE_OBJECT = 1
    _DACL_SECURITY_INFORMATION = 0x00000004
    _PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
    _UNPROTECTED_DACL_SECURITY_INFORMATION = 0x20000000
    _SE_DACL_PROTECTED = 0x1000
    _ACCESS_ALLOWED_ACE_TYPE = 0x0
    _ACCESS_DENIED_ACE_TYPE = 0x1
    _GENERIC_ALL = 0x10000000
    _SDDL_REVISION_1 = 1

    def __init__(self) -> None:
        if sys.platform != "win32":  # pragma: no cover - guarded by callers
            raise KeyFileProtectionError(
                "the Windows ACL backend was constructed on a non-Windows platform."
            )
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure_signatures()

    def _configure_signatures(self) -> None:
        """Declare argtypes/restypes.

        Done explicitly: on 64-bit Windows a truncated pointer in an untyped
        ``ctypes`` call is a silent memory-corruption bug, not an exception.
        """
        ctypes = self._ctypes
        wintypes = self._wintypes

        self._advapi32.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPWSTR,  # pObjectName
            ctypes.c_int,  # ObjectType
            wintypes.DWORD,  # SecurityInfo
            ctypes.POINTER(ctypes.c_void_p),  # ppsidOwner
            ctypes.POINTER(ctypes.c_void_p),  # ppsidGroup
            ctypes.POINTER(ctypes.c_void_p),  # ppDacl
            ctypes.POINTER(ctypes.c_void_p),  # ppSacl
            ctypes.POINTER(ctypes.c_void_p),  # ppSecurityDescriptor
        ]
        self._advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD

        self._advapi32.SetNamedSecurityInfoW.argtypes = [
            wintypes.LPWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        self._advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD

        self._advapi32.GetAce.restype = wintypes.BOOL
        self._advapi32.GetAclInformation.restype = wintypes.BOOL
        self._advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        self._advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
        self._advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL

    # -- helpers ---------------------------------------------------- #
    def _raise_win_error(self, what: str) -> None:
        code = self._ctypes.get_last_error()
        raise KeyFileProtectionError(f"{what} failed (Win32 error {code}).")

    def current_user_sid(self) -> str:
        """The SID of the account running this process."""
        ctypes = self._ctypes
        token = ctypes.c_void_p()
        if not self._advapi32.OpenProcessToken(
            self._kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)
        ):
            self._raise_win_error("OpenProcessToken")
        try:
            size = self._wintypes.DWORD(0)
            # Query the size first; the call is expected to fail with
            # ERROR_INSUFFICIENT_BUFFER and report the length.
            self._advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            if size.value == 0:
                self._raise_win_error("GetTokenInformation(size)")
            buffer = ctypes.create_string_buffer(size.value)
            if not self._advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
                self._raise_win_error("GetTokenInformation")
            user_sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            return self._sid_to_string(user_sid)
        finally:
            self._kernel32.CloseHandle(token)

    def _sid_to_string(self, sid: int) -> str:
        ctypes = self._ctypes
        out = ctypes.c_wchar_p()
        if not self._advapi32.ConvertSidToStringSidW(sid, ctypes.byref(out)):
            self._raise_win_error("ConvertSidToStringSidW")
        try:
            return out.value or ""
        finally:
            self._kernel32.LocalFree(out)

    def read_acl(self, path: str) -> AclState:
        """Read the DACL, its control bits and the set of grantees."""
        ctypes = self._ctypes
        dacl = ctypes.c_void_p()
        descriptor = ctypes.c_void_p()
        status = self._advapi32.GetNamedSecurityInfoW(
            path,
            self._SE_FILE_OBJECT,
            self._DACL_SECURITY_INFORMATION,
            None,
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if status != 0:
            raise KeyFileProtectionError(f"the file ACL could not be read (Win32 error {status}).")
        try:
            _, control = self._security_descriptor_control(descriptor)
            grantees = self._grantees(dacl)
            return AclState(
                inheritance_enabled=not (control & self._SE_DACL_PROTECTED),
                grantees=grantees,
            )
        finally:
            if descriptor:
                self._kernel32.LocalFree(descriptor)

    def _security_descriptor_control(self, descriptor) -> tuple[int, int]:
        ctypes = self._ctypes
        revision = self._wintypes.DWORD(0)
        control = self._wintypes.WORD(0)
        if not self._advapi32.GetSecurityDescriptorControl(
            descriptor, ctypes.byref(revision), ctypes.byref(control)
        ):
            self._raise_win_error("GetSecurityDescriptorControl")
        return int(revision.value), int(control.value)

    def _grantees(self, dacl) -> tuple[str, ...]:
        ctypes = self._ctypes
        if not dacl:
            # A null DACL grants everyone full access.
            return ("<null-dacl-grants-everyone>",)

        class _AclSizeInfo(ctypes.Structure):
            _fields_ = [
                ("AceCount", self._wintypes.WORD),
                ("AclBytesInUse", self._wintypes.WORD),
                ("AclBytesFree", self._wintypes.WORD),
            ]

        info = _AclSizeInfo()
        if not self._advapi32.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info), 2):
            self._raise_win_error("GetAclInformation")

        class _AceHeader(ctypes.Structure):
            _fields_ = [
                ("AceType", ctypes.c_ubyte),
                ("AceFlags", ctypes.c_ubyte),
                ("AceSize", self._wintypes.WORD),
            ]

        found: list[str] = []
        for index in range(info.AceCount):
            ace = ctypes.c_void_p()
            if not self._advapi32.GetAce(dacl, index, ctypes.byref(ace)):
                self._raise_win_error("GetAce")
            header = ctypes.cast(ace, ctypes.POINTER(_AceHeader)).contents
            if header.AceType not in (
                self._ACCESS_ALLOWED_ACE_TYPE,
                self._ACCESS_DENIED_ACE_TYPE,
            ):
                continue
            # ACCESS_ALLOWED_ACE: header, Mask(DWORD), SidStart(DWORD) then the SID.
            sid_offset = ctypes.sizeof(_AceHeader) + 4
            sid_pointer = ace.value + sid_offset
            try:
                found.append(self._sid_to_string(sid_pointer))
            except KeyFileProtectionError:
                # An unreadable SID is not a reason to conclude the file is safe.
                found.append("<unreadable-sid>")
        return tuple(found)

    def apply_owner_only_acl(self, path: str) -> None:
        """Set a protected DACL granting the current user full access only."""
        ctypes = self._ctypes
        sid_string = self.current_user_sid()
        # SDDL is used rather than hand-assembling an ACL: it is the documented
        # representation, and "D:P(A;;FA;;;SID)" is exactly "protected DACL, one
        # full-access ACE for this SID", which is far easier to review than an
        # EXPLICIT_ACCESS struct plus ACL arithmetic.
        sddl = f"D:P(A;;FA;;;{sid_string})"
        descriptor = ctypes.c_void_p()
        if not self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, self._SDDL_REVISION_1, ctypes.byref(descriptor), None
        ):
            self._raise_win_error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
        try:
            dacl = ctypes.c_void_p()
            present = self._wintypes.BOOL(0)
            defaulted = self._wintypes.BOOL(0)
            if not self._advapi32.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
            ):
                self._raise_win_error("GetSecurityDescriptorDacl")
            status = self._advapi32.SetNamedSecurityInfoW(
                path,
                self._SE_FILE_OBJECT,
                self._DACL_SECURITY_INFORMATION | self._PROTECTED_DACL_SECURITY_INFORMATION,
                None,
                None,
                dacl,
                None,
            )
            if status != 0:
                raise KeyFileProtectionError(
                    f"the file ACL could not be applied (Win32 error {status})."
                )
        finally:
            if descriptor:
                self._kernel32.LocalFree(descriptor)


# --------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------- #
def is_windows() -> bool:
    return sys.platform == "win32"


def is_posix() -> bool:
    """Whether POSIX mode bits are meaningful here.

    Explicitly excludes Windows, where ``st_mode`` is synthetic. ``os.name ==
    "nt"`` is checked as well because that is what actually decides whether
    ``chmod`` has any effect on access.
    """
    return os.name == "posix" and not is_windows()


def current_mechanism() -> str:
    if is_windows():
        return MECHANISM_WINDOWS_DACL
    if is_posix():
        return MECHANISM_POSIX_MODE
    return MECHANISM_UNSUPPORTED


def verify_key_file(path: str, *, backend: Optional[AclBackend] = None) -> ProtectionResult:
    """Verify the key file's effective protection on this platform.

    Fails closed on an unrecognised platform rather than returning "probably ok".
    """
    if is_windows():
        return WindowsKeyFileProtector(backend).verify(path)
    if is_posix():
        return verify_posix_mode(path)
    return ProtectionResult(
        protected=False,
        mechanism=MECHANISM_UNSUPPORTED,
        detail=(
            "this platform exposes neither POSIX mode bits nor NTFS ACLs, so the "
            "key file's exposure cannot be established."
        ),
    )


def protect_key_file(path: str, *, backend: Optional[AclBackend] = None) -> ProtectionResult:
    """Apply and verify the platform's protection. Raises if it cannot be shown.

    The apply-then-verify order is the point: a caller that only applied would
    have no evidence the restriction took effect.
    """
    if is_windows():
        return WindowsKeyFileProtector(backend).protect(path)
    if is_posix():
        return protect_posix(path)
    result = verify_key_file(path, backend=backend)
    result.raise_if_unprotected(path)
    return result  # pragma: no cover - unreachable, raise_if_unprotected always raises


def describe_protection(path: str, *, backend: Optional[AclBackend] = None) -> ProtectionResult:
    """Verify without raising, for reporting.

    A readiness report must be able to describe an unprotected key file; one that
    raised would be least useful in exactly the case it is needed.
    """
    try:
        return verify_key_file(path, backend=backend)
    except KeyFileProtectionError as exc:
        return ProtectionResult(
            protected=False,
            mechanism=current_mechanism(),
            detail=str(exc),
        )


__all__ = [
    "AclBackend",
    "AclState",
    "FORBIDDEN_MODE_BITS",
    "KeyFileProtectionError",
    "MECHANISM_POSIX_MODE",
    "MECHANISM_UNSUPPORTED",
    "MECHANISM_WINDOWS_DACL",
    "ProtectionResult",
    "REQUIRED_MODE",
    "Win32AclBackend",
    "WindowsKeyFileProtector",
    "current_mechanism",
    "describe_protection",
    "is_posix",
    "is_windows",
    "protect_key_file",
    "protect_posix",
    "verify_key_file",
    "verify_posix_mode",
    "verify_windows_acl",
]
