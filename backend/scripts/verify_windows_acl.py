#!/usr/bin/env python
"""Verify Windows key-file protection on a real NTFS volume.

What this script is for
-----------------------
The backend test suite runs on Linux, where the ``ctypes`` ACL calls cannot execute.
This script exists so a Windows runner can perform the verification for real, and
report the result in a form a human and a CI job can both read.

It is deliberately standalone — no pytest, no fixtures — so that it can be run on a
Windows machine by someone who has checked out the repository and wants to know
whether the protection works there, without installing the test toolchain.

What it checks, in order
------------------------
1. The platform really is Windows and the ACL backend constructs.
2. A temporary file can be created and its DACL read back.
3. ``WindowsKeyFileProtector.protect()`` applies a DACL and verification passes.
4. Re-reading independently reports inheritance removed.
5. The effective ACL names only the current identity — read from Windows, not
   inferred from what was written.
6. An unprotected file is refused.
7. A null DACL is refused.
8. Key material never appears in the reported output.

Exit codes
----------
``0``  every check passed.
``1``  at least one check failed — the output says which.
``2``  this is not Windows, so nothing was verified. It is *not* a pass.

Usage
-----
    python scripts/verify_windows_acl.py
    python scripts/verify_windows_acl.py --json          # machine-readable
    python scripts/verify_windows_acl.py --key C:/path/to/key

Run it from the ``backend`` directory so ``app`` is importable, or set
``PYTHONPATH`` to the backend root.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):  # executed as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.security import credentials, keyfile


def _result(name: str, passed: bool, detail: str = "") -> dict:
    return {"check": name, "passed": bool(passed), "detail": detail}


def run_checks(key_path: str | None = None) -> list[dict]:
    """Every check, as a list of results. Never raises for a *failed* check."""
    results: list[dict] = []

    results.append(
        _result(
            "platform_is_windows",
            keyfile.is_windows(),
            f"sys.platform={sys.platform}",
        )
    )
    if not keyfile.is_windows():
        # Nothing below can work. Report the remaining checks as not-run rather
        # than omitting them, so a reader is not left wondering whether they passed.
        for name in (
            "backend_constructs",
            "acl_readable",
            "protect_applies_and_verifies",
            "inheritance_removed",
            "only_current_identity",
            "unprotected_file_refused",
            "null_dacl_refused",
            "no_key_material_in_output",
        ):
            results.append(_result(name, False, "not run: this is not Windows"))
        return results

    try:
        backend = keyfile.Win32AclBackend()
    except keyfile.KeyFileProtectionError as exc:
        results.append(_result("backend_constructs", False, str(exc)))
        return results
    results.append(_result("backend_constructs", True))

    owns_directory = key_path is None
    if owns_directory:
        directory = tempfile.mkdtemp(prefix="draven-acl-verify-")
        key_path = os.path.join(directory, "verification.key")
    else:
        directory = None
        key_path = str(key_path)

    try:
        if owns_directory:
            # Use the same helper the application uses to create its real key file,
            # so this verifies the production path rather than a lookalike. It lives
            # in ``credentials`` (it owns the key material and the status type), not
            # in ``keyfile`` (which owns only the platform protection), and getting
            # that wrong is what made the first Windows CI run fail.
            credentials.provision_key_file(key_path)
        else:
            keyfile.protect_key_file(key_path)

        try:
            state = backend.read_acl(key_path)
            results.append(
                _result(
                    "acl_readable",
                    True,
                    f"{len(state.grantees)} grantee(s)",
                )
            )
        except keyfile.KeyFileProtectionError as exc:
            results.append(_result("acl_readable", False, str(exc)))
            return results

        try:
            verified = keyfile.verify_key_file(key_path)
            # verify_key_file reports; it does not raise for a merely-unprotected
            # file. The refusal the application enforces is raise_if_unprotected,
            # and this script must exercise that same path.
            verified.raise_if_unprotected(key_path)
        except keyfile.KeyFileProtectionError as exc:
            results.append(_result("protect_applies_and_verifies", False, str(exc)))
        else:
            results.append(
                _result("protect_applies_and_verifies", verified.protected, verified.detail)
            )

        state = backend.read_acl(key_path)
        results.append(
            _result(
                "inheritance_removed",
                not state.inheritance_enabled,
                "the DACL is protected" if not state.inheritance_enabled else "still inherits",
            )
        )

        current = backend.current_user_sid()
        unexpected = [sid for sid in state.grantees if sid != current]
        results.append(
            _result(
                "only_current_identity",
                not unexpected,
                f"current={current}, unexpected={unexpected}" if unexpected else f"only {current}",
            )
        )

        # An unprotected file must be refused. Created adjacent so the check does
        # not disturb the verified file.
        loose_path = os.path.join(os.path.dirname(key_path), "unprotected.key")
        try:
            with open(loose_path, "wb") as handle:
                handle.write(b"placeholder")
            try:
                keyfile.verify_key_file(loose_path).raise_if_unprotected(loose_path)
            except keyfile.KeyFileProtectionError as exc:
                refused, why = True, str(exc)
            else:
                refused, why = False, "an unprotected file was accepted as safe"
            results.append(_result("unprotected_file_refused", refused, why))
        finally:
            with contextlib.suppress(OSError):
                os.chmod(loose_path, 0o666)
                os.unlink(loose_path)

        null_dacl_refused = _try_null_dacl(key_path, backend)
        results.append(null_dacl_refused)

        # The key bytes must not appear in any report line.
        material = Path(key_path).read_bytes()
        text = json.dumps(list(results), default=str)
        results.append(
            _result(
                "no_key_material_in_output",
                material.decode("utf-8", "ignore") not in text,
                "key bytes absent from the report",
            )
        )
    finally:
        if directory is not None:
            for root, _dirs, files in os.walk(directory):
                for name in files:
                    with contextlib.suppress(OSError):
                        os.chmod(os.path.join(root, name), 0o666)
            shutil.rmtree(directory, ignore_errors=True)

    return results


def _try_null_dacl(key_path: str, backend) -> dict:
    """A null DACL grants everyone full access and must be refused."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    descriptor = ctypes.c_void_p()
    ok = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:NO_ACCESS_CONTROL", 1, ctypes.byref(descriptor), None
    )
    if not ok:
        return _result("null_dacl_refused", False, "could not build a null DACL descriptor")
    try:
        dacl = ctypes.c_void_p()
        present = wintypes.BOOL(0)
        defaulted = wintypes.BOOL(0)
        advapi32.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        )
        status = advapi32.SetNamedSecurityInfoW(key_path, 1, 0x00000004, None, None, dacl, None)
        if status != 0:
            return _result(
                "null_dacl_refused", False, f"could not apply a null DACL (Win32 error {status})"
            )
        try:
            keyfile.verify_key_file(key_path).raise_if_unprotected(key_path)
        except keyfile.KeyFileProtectionError as exc:
            return _result("null_dacl_refused", True, str(exc))
        return _result("null_dacl_refused", False, "a null DACL was accepted as safe")
    finally:
        # Restore protection so the file can be cleaned up.
        with contextlib.suppress(keyfile.KeyFileProtectionError):
            keyfile.WindowsKeyFileProtector().protect(key_path)
        with contextlib.suppress(OSError, AttributeError):
            ctypes.windll.kernel32.LocalFree(descriptor)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key", help="an existing key file to verify instead of a temp one")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = parser.parse_args(argv)

    results = run_checks(args.key)
    passed = all(r["passed"] for r in results)
    failed = [r for r in results if not r["passed"]]

    if args.json:
        print(
            json.dumps(
                {
                    "platform": sys.platform,
                    "mechanism": keyfile.current_mechanism(),
                    "verified_on_windows": keyfile.is_windows(),
                    "all_passed": passed,
                    "checks": results,
                },
                indent=2,
            )
        )
    else:
        print(f"Windows ACL verification — {keyfile.current_mechanism()}")
        print("=" * 62)
        for result in results:
            mark = "PASS" if result["passed"] else "FAIL"
            print(f"[{mark}] {result['check']}")
            if result["detail"]:
                print(f"       {result['detail']}")
        print("=" * 62)
        if not keyfile.is_windows():
            print("RESULT: NOT VERIFIED — this is not Windows. Run on a Windows runner.")
        elif passed:
            print("RESULT: Windows ACL protection VERIFIED by real API execution.")
        else:
            print(f"RESULT: FAILED — {len(failed)} check(s) did not pass.")

    if not keyfile.is_windows():
        # A distinct exit code for "could not run", so CI can never mistake it for
        # a pass.
        return 2
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
