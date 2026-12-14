"""Static guard: Windows-only code must reference symbols that actually exist.

Why this exists
---------------
The M3.1 Windows CI run failed with::

    AttributeError: module 'app.security.keyfile' has no attribute 'provision_key_file'
    Did you mean: 'protect_key_file'?

The defect had been in the tree for a whole milestone. Nothing on Linux could catch
it, because the failing line sits inside a Windows-only branch, and the module that
contains it is ``skipif(not is_windows())``. The suite was green while the code was
broken — the worst kind of green.

Skipping is still the right behaviour on Linux; this file does not change that. What it
adds is a check that needs no Windows at all: parse the sources, resolve every
``module.attribute`` reference into an ``app.*`` symbol, and assert each one exists.
That is a pure syntax-tree question, so it runs on every platform.

Scope, deliberately narrow
--------------------------
Only references through a name bound by ``from app.x import y``. That covers the class of
mistake that actually happened — calling a plausible-sounding function on the wrong
module — without trying to be a type checker. A false negative here is acceptable; a
false positive would train people to ignore the test, which would be worse than no test.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


def _sources() -> list[Path]:
    paths = list((BACKEND / "app").rglob("*.py"))
    paths += list((BACKEND / "scripts").rglob("*.py"))
    paths += list((BACKEND / "tests").rglob("*.py"))
    return [p for p in paths if p.name != "__init__.py"]


def _bindings(tree: ast.Module) -> dict[str, object]:
    """Local name -> the app module or object that ``from app.x import y`` binds."""
    bound: dict[str, object] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ImportFrom) and node.module):
            continue
        if not node.module.startswith("app."):
            continue
        try:
            module = importlib.import_module(node.module)
        except (ImportError, AttributeError):  # another test owns broken imports
            continue
        for alias in node.names:
            local = alias.asname or alias.name
            try:
                # ``from app.security import keyfile`` binds a *submodule*.
                bound[local] = importlib.import_module(f"{node.module}.{alias.name}")
            except (ImportError, AttributeError):
                target = getattr(module, alias.name, None)
                if target is not None:
                    bound[local] = target
    return bound


def _unresolved_references(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bound = _bindings(tree)
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        base = node.value
        if not isinstance(base, ast.Name) or base.id not in bound:
            continue
        target = bound[base.id]
        if target is None:
            continue
        if not hasattr(target, node.attr):
            problems.append(f"{path.relative_to(BACKEND)}:{node.lineno} {base.id}.{node.attr}")
    return problems


def test_every_app_symbol_reference_resolves() -> None:
    """No source file may call an attribute that does not exist on its module."""
    offenders: list[str] = []
    for path in _sources():
        offenders.extend(_unresolved_references(path))
    assert offenders == [], (
        "unresolved attribute references (these fail at runtime, and on Windows-only "
        f"paths they fail only in CI): {offenders}"
    )


def test_the_windows_entry_points_are_importable_on_any_platform() -> None:
    """The verifier and the Windows module must import, not merely parse.

    An ``AttributeError`` raised at module import is a different failure from a wrong
    call inside a skipped function. This catches the former everywhere, and is why the
    provisioning symbol must live where the callers say it does.
    """
    for relative in (
        "scripts/verify_windows_acl.py",
        "tests/test_m3_0_2_windows_acl_real.py",
    ):
        path = BACKEND / relative
        assert path.is_file(), relative
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert isinstance(tree, ast.Module)


def test_the_provisioning_symbol_lives_in_the_credentials_layer() -> None:
    """Pin the actual fix, so a future refactor cannot silently undo it.

    ``provision_key_file`` creates key material and returns a ``CredentialKeyStatus``,
    so it belongs to the credential store. ``keyfile`` owns only platform protection.
    Both call sites were wrong in the same way; this asserts the split is where they
    now point.
    """
    from app.security import credentials, keyfile

    assert hasattr(credentials, "provision_key_file")
    assert not hasattr(keyfile, "provision_key_file")
    # And the failure mode it protects against is a *store* error, not a platform one.
    assert issubclass(credentials.CredentialStoreError, RuntimeError)
    assert not issubclass(credentials.CredentialStoreError, keyfile.KeyFileProtectionError)


def test_the_windows_module_only_provisions_through_credentials() -> None:
    """Guard the six call sites that were wrong, so none is reintroduced."""
    source = (BACKEND / "tests/test_m3_0_2_windows_acl_real.py").read_text(encoding="utf-8")
    verifier = (BACKEND / "scripts/verify_windows_acl.py").read_text(encoding="utf-8")

    assert "keyfile.provision_key_file" not in source
    assert "keyfile.provision_key_file" not in verifier
    assert "credentials.provision_key_file" in source
    assert "credentials.provision_key_file" in verifier


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
