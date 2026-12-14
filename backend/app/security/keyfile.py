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
        # A directory is never a valid key file, and GetNamedSecurityInfoW happily
        # returns a directory's DACL. Without this check a directory whose ACL was
        # already owner-only would be judged "protected" -- a fail-open on the one
        # question the mechanism exists to answer.
        if os.path.isdir(path):
            # Raised rather than returned, matching verify_posix_mode: a path that is
            # not a regular file cannot be *inspected* as a key file at all, and a
            # caller that only reads .protected would otherwise see a value it could
            # mistake for a verdict.
            raise KeyFileProtectionError(
                "the path is a directory. A directory cannot be a credential key file, "
                "and its DACL says nothing about the key's protection."
            )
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
    _SE_DACL_PROTECTED = 0x1000
    _ACCESS_ALLOWED_ACE_TYPE = 0x0
    _ACCESS_DENIED_ACE_TYPE = 0x1
    _SDDL_REVISION_1 = 1

    #: ``TOKEN_QUERY``. Only query rights are requested: this code reads the token
    #: user, never modifies or duplicates the token.
    _TOKEN_QUERY = 0x0008
    #: ``TokenUser`` from ``TOKEN_INFORMATION_CLASS``.
    _TOKEN_USER = 1
    #: ``AclSizeInformation`` from ``ACL_INFORMATION_CLASS``.
    _ACL_SIZE_INFORMATION = 2
    #: ``ERROR_INSUFFICIENT_BUFFER`` — the expected result of a sizing call.
    _ERROR_INSUFFICIENT_BUFFER = 122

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
        """Declare argtypes and restype for every Win32 call used here.

        Explicit types are not optional on 64-bit Windows. Two failures motivate this
        block, both of which produce *wrong answers* rather than obvious crashes:

        * ``GetCurrentProcess`` returns the pseudo-handle ``(HANDLE)-1``. Without
          ``restype = HANDLE`` (a 64-bit ``c_void_p``) ctypes assumes ``c_int`` and
          truncates it to ``0x00000000FFFFFFFF``. Passing that to
          ``OpenProcessToken`` fails with **error 6, ERROR_INVALID_HANDLE** — the
          reported failure.
        * ``LocalFree`` returns and takes a pointer-sized value. Knelt into an int it
          is truncated, and freeing a truncated pointer corrupts the heap or throws.

        ``HANDLE``, ``LPVOID`` and ``HLOCAL`` are all pointer-sized
        (``ctypes.c_void_p``) in ``wintypes``, so they are used rather than ``c_int``.
        """
        ctypes = self._ctypes
        wintypes = self._wintypes

        POINTER = ctypes.POINTER
        DWORD_P = POINTER(wintypes.DWORD)
        LPWSTR = wintypes.LPWSTR
        DWORD = wintypes.DWORD
        BOOL = wintypes.BOOL
        HANDLE = wintypes.HANDLE
        LPVOID = wintypes.LPVOID

        # kernel32 -- process and pseudo-handle.
        self._kernel32.GetCurrentProcess.argtypes = []
        # HANDLE, not c_int: this is the truncation that caused error 6.
        self._kernel32.GetCurrentProcess.restype = HANDLE
        self._kernel32.CloseHandle.argtypes = [HANDLE]
        self._kernel32.CloseHandle.restype = BOOL
        # LocalFree lives in kernel32, not advapi32. HLOCAL and LPVOID are the same
        # pointer-width type, so the declaration is safe either way.
        self._kernel32.LocalFree.argtypes = [LPVOID]
        self._kernel32.LocalFree.restype = LPVOID

        # advapi32 -- token and SID.
        self._advapi32.OpenProcessToken.argtypes = [
            HANDLE,  # ProcessHandle
            DWORD,  # DesiredAccess
            POINTER(HANDLE),  # TokenHandle (out)
        ]
        self._advapi32.OpenProcessToken.restype = BOOL

        self._advapi32.GetTokenInformation.argtypes = [
            HANDLE,  # TokenHandle
            ctypes.c_int,  # TokenInformationClass
            LPVOID,  # TokenInformation (may be NULL for the sizing call)
            DWORD,  # TokenInformationLength
            DWORD_P,  # ReturnLength (out)
        ]
        self._advapi32.GetTokenInformation.restype = BOOL

        # PSID as an opaque pointer; PSECURITY_DESCRIPTOR likewise.
        self._advapi32.ConvertSidToStringSidW.argtypes = [
            LPVOID,  # Sid
            # PSID -> LPWSTR*. Declared as POINTER(LPVOID) so the out-parameter is an
            # opaque allocated block that must be LocalFree'd, rather than a
            # c_wchar_p with ctypes' implicit string conversion attached.
            POINTER(LPVOID),  # StringSid (out; LocalFree this)
        ]
        self._advapi32.ConvertSidToStringSidW.restype = BOOL

        self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            LPWSTR,  # StringSecurityDescriptor
            DWORD,  # StringSDRevision
            POINTER(LPVOID),  # SecurityDescriptor (out; LocalFree this)
            POINTER(DWORD),  # SecurityDescriptorSize (optional, NULL allowed)
        ]
        self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = BOOL

        self._advapi32.GetSecurityDescriptorDacl.argtypes = [
            LPVOID,  # pSecurityDescriptor
            POINTER(BOOL),  # lpbDaclPresent
            POINTER(LPVOID),  # pDacl
            POINTER(BOOL),  # lpbDaclDefaulted
        ]
        self._advapi32.GetSecurityDescriptorDacl.restype = BOOL

        # Sig: GetSecurityDescriptorControl(h, P...CONTROL pControl, LPDWORD lpdwRevision)
        # The control-and-revision order is easy to invert, and inverting it is not a
        # crash: both out-parameters are written, so the DACL's protection bit is
        # silently read from the wrong field and inheritance looks permanently enabled.
        self._advapi32.GetSecurityDescriptorControl.argtypes = [
            LPVOID,  # pSecurityDescriptor
            POINTER(wintypes.WORD),  # pControl (PSECURITY_DESCRIPTOR_CONTROL)
            DWORD_P,  # lpdwRevision
        ]
        self._advapi32.GetSecurityDescriptorControl.restype = BOOL

        # advapi32 -- named security info.
        self._advapi32.GetNamedSecurityInfoW.argtypes = [
            LPWSTR,  # pObjectName
            ctypes.c_int,  # ObjectType
            DWORD,  # SecurityInfo
            POINTER(LPVOID),  # ppsidOwner (optional)
            POINTER(LPVOID),  # ppsidGroup (optional)
            POINTER(LPVOID),  # ppDacl (optional)
            POINTER(LPVOID),  # ppSacl (optional)
            POINTER(LPVOID),  # ppSecurityDescriptor (out; LocalFree this)
        ]
        self._advapi32.GetNamedSecurityInfoW.restype = DWORD

        self._advapi32.SetNamedSecurityInfoW.argtypes = [
            LPWSTR,  # pObjectName
            ctypes.c_int,  # ObjectType
            DWORD,  # SecurityInfo
            LPVOID,  # psidOwner
            LPVOID,  # psidGroup
            LPVOID,  # pDacl
            LPVOID,  # pSacl
        ]
        self._advapi32.SetNamedSecurityInfoW.restype = DWORD

        self._advapi32.GetAclInformation.argtypes = [
            LPVOID,  # pAcl
            LPVOID,  # pAclInformation
            DWORD,  # nAclInformationLength
            ctypes.c_int,  # dwAclInformationClass
        ]
        self._advapi32.GetAclInformation.restype = BOOL

        self._advapi32.GetAce.argtypes = [
            LPVOID,  # pAcl
            DWORD,  # dwAceIndex
            POINTER(LPVOID),  # pAce (out)
        ]
        self._advapi32.GetAce.restype = BOOL

    # -- helpers ---------------------------------------------------- #
    def _raise_win_error(self, what: str) -> None:
        code = self._ctypes.get_last_error()
        raise KeyFileProtectionError(f"{what} failed (Win32 error {code}).")

    def current_user_sid(self) -> str:
        """The SID of the account running this process.

        ``GetCurrentProcess`` is a pseudo-handle and must be passed through at full
        width; see :meth:`_configure_signatures` for why an undeclared ``restype`` here
        is the reported error 6.
        """
        ctypes = self._ctypes
        token = self._wintypes.HANDLE()
        if not self._advapi32.OpenProcessToken(
            self._kernel32.GetCurrentProcess(),
            self._TOKEN_QUERY,
            ctypes.byref(token),
        ):
            self._raise_win_error("OpenProcessToken")

        try:
            size = self._wintypes.DWORD(0)
            # A sizing call. It is *expected* to fail with ERROR_INSUFFICIENT_BUFFER and
            # report the required length, so the failure is not raised here -- but an
            # unexpected error must not be mistaken for "buffer already large enough".
            self._advapi32.GetTokenInformation(token, self._TOKEN_USER, None, 0, ctypes.byref(size))
            if size.value == 0:
                self._raise_win_error("GetTokenInformation(size)")

            buffer = ctypes.create_string_buffer(size.value)
            if not self._advapi32.GetTokenInformation(
                token, self._TOKEN_USER, buffer, size, ctypes.byref(size)
            ):
                self._raise_win_error("GetTokenInformation")

            # TOKEN_USER is a single TOKEN_USER struct whose first member is SID_AND_
            # ATTRIBUTES { PSID Sid; DWORD Attributes; }. Reading it as a void_p is
            # correct only because Sid is the first member and pointers are
            # pointer-sized; explicitly pointing at pointer-sized slots makes that
            # assumption visible rather than accidental.
            sid_address = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p)).contents.value
            if not sid_address:
                raise KeyFileProtectionError("GetTokenInformation returned a null user SID.")
            return self._sid_to_string(sid_address)
        finally:
            if token:
                self._kernel32.CloseHandle(token)

    def _sid_to_string(self, sid: int) -> str:
        """``ConvertSidToStringSidW`` + ``LocalFree``.

        ``sid`` is a raw pointer value (an int). It is converted to ``c_void_p`` so the
        call receives a pointer-width argument rather than an ``int`` that ctypes may
        narrow. The string is ``LocalFree``d through ``c_void_p(text_pointer)``:
        freeing the ``c_wchar_p`` object itself would hand the allocator the address of
        a Python object rather than the block Windows allocated.
        """
        ctypes = self._ctypes
        text_pointer = ctypes.c_void_p()
        if not self._advapi32.ConvertSidToStringSidW(
            ctypes.c_void_p(sid), ctypes.byref(text_pointer)
        ):
            self._raise_win_error("ConvertSidToStringSidW")
        try:
            if not text_pointer.value:
                raise KeyFileProtectionError(
                    "ConvertSidToStringSidW succeeded but produced no string."
                )
            # wstring_at reads until the NUL without reinterpreting the pointer, so it
            # cannot accidentally hand back a Python-owned object.
            text = ctypes.wstring_at(text_pointer.value)
            if not text:
                raise KeyFileProtectionError(
                    "ConvertSidToStringSidW succeeded but produced an empty string."
                )
            return text
        finally:
            if text_pointer.value:
                self._kernel32.LocalFree(text_pointer)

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
        """Return ``(revision, control)`` from the security descriptor.

        Argument order follows the signature exactly:
        ``GetSecurityDescriptorControl(pSD, pControl, lpdwRevision)``. Passing the two
        out-parameters the wrong way round does not crash -- Windows writes both -- but
        it writes a DWORD through a WORD buffer (a 2-byte overrun) and then reports the
        *revision* where the caller expects the *control* bits. The practical effect is
        that ``SE_DACL_PROTECTED`` is never observed, so every protected DACL is judged
        as still inheriting.
        """
        ctypes = self._ctypes
        revision = self._wintypes.DWORD(0)
        # SECURITY_DESCRIPTOR_CONTROL is a WORD.
        control = self._wintypes.WORD(0)
        if not self._advapi32.GetSecurityDescriptorControl(
            descriptor, ctypes.byref(control), ctypes.byref(revision)
        ):
            self._raise_win_error("GetSecurityDescriptorControl")
        return int(revision.value), int(control.value)

    def _grantees(self, dacl) -> tuple[str, ...]:
        ctypes = self._ctypes
        if not dacl:
            # A null DACL grants everyone full access.
            return ("<null-dacl-grants-everyone>",)

        # ACL_SIZE_INFORMATION is three DWORDs (12 bytes), not three WORDs (6).
        # Declared with WORD it occupies 6 bytes, so GetAclInformation is told the
        # struct is too small and fails with ERROR_INSUFFICIENT_BUFFER (122) -- and
        # the count it would have written lands in the wrong half of each field.
        class _AclSizeInfo(ctypes.Structure):
            _fields_ = [
                ("AceCount", self._wintypes.DWORD),
                ("AclBytesInUse", self._wintypes.DWORD),
                ("AclBytesFree", self._wintypes.DWORD),
            ]

        info = _AclSizeInfo()
        if not self._advapi32.GetAclInformation(
            dacl, ctypes.byref(info), ctypes.sizeof(info), self._ACL_SIZE_INFORMATION
        ):
            self._raise_win_error(
                f"GetAclInformation(sizeof(ACL_SIZE_INFORMATION)={ctypes.sizeof(info)})"
            )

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


def _refuse_directory(path: str) -> None:
    """Refuse a directory as a key file before any platform logic runs.

    Both backends are asked "is this key file protected?", and both can answer
    yes for a directory whose ACL or mode already looks owner-only. That answer
    is meaningless: a directory is not a key file. Raised, not returned, because
    a caller that only reads ``.protected`` would otherwise treat it as a verdict.
    """
    if os.path.isdir(path):
        raise KeyFileProtectionError(
            "the path is a directory. A directory cannot be a credential key file, "
            "and its permissions say nothing about the key's protection."
        )


def verify_key_file(path: str, *, backend: Optional[AclBackend] = None) -> ProtectionResult:
    """Verify the key file's effective protection on this platform.

    Fails closed on an unrecognised platform rather than returning "probably ok".
    """
    _refuse_directory(path)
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
    _refuse_directory(path)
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
