"""Architecture guard: domain packages never import the service package.

The 2026-12-10 CLI/Service split moved the C-3 write guard into the runtime
layer (rph_core.utils.write_guard + rph_core.utils.service_lock), so
rph_core / rph_e / rph_features / rph_ml and the bin/ domain CLIs no longer
depend on rph_service.  The dependency direction is service -> domain/runtime,
never the reverse (gate G05).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOMAIN_PACKAGES = ("rph_core", "rph_e", "rph_features", "rph_ml")
SERVICE_PACKAGE = REPO_ROOT / "rph_service"
RUNTIME_GUARD = REPO_ROOT / "rph_core" / "utils" / "write_guard.py"
RUNTIME_LOCK = REPO_ROOT / "rph_core" / "utils" / "service_lock.py"
FLOW_SCRIPT = REPO_ROOT / "bin" / "rph-flow"


def _source_files(package: str) -> list[Path]:
    root = REPO_ROOT / package
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
    return names


def test_domain_packages_never_import_the_service_package() -> None:
    offenders: list[str] = []
    for package in DOMAIN_PACKAGES:
        for path in _source_files(package):
            for name in _imported_modules(path):
                if name == "rph_service" or name.startswith("rph_service."):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}: import {name}")
    assert not offenders, offenders


def test_domain_clis_import_the_runtime_guard_not_the_service_shim() -> None:
    for relative in (
        "rph_core/v5/mechanism/cli.py",
        "rph_core/v5/planning/cli.py",
        "rph_features/cli.py",
        "rph_ml/cli.py",
    ):
        path = REPO_ROOT / relative
        names = _imported_modules(path)
        assert "rph_core.utils.write_guard" in names, relative
        assert "rph_service.write_guard" not in names, relative


def test_runtime_guard_and_lock_are_stdlib_only() -> None:
    stdlib = set(sys.stdlib_module_names)
    for path in (RUNTIME_GUARD, RUNTIME_LOCK):
        for name in _imported_modules(path):
            top = name.split(".")[0]
            if top in stdlib or top == "__future__" or top == "rph_core":
                continue
            raise AssertionError(f"{path.name}: non-stdlib import {name}")


def test_service_write_guard_is_a_pure_forwarder() -> None:
    source = (SERVICE_PACKAGE / "write_guard.py").read_text(encoding="utf-8")
    assert "from rph_core.utils.write_guard import" in source
    for marker in (
        "class WriteForbidden",
        "def guard_write_path",
        "def guard_cli_writes",
        "def find_service_owner",
    ):
        assert marker not in source, marker


def test_bin_flow_is_a_checkout_workflow_with_the_runtime_guard() -> None:
    source = FLOW_SCRIPT.read_text(encoding="utf-8")
    assert "from rph_core.utils.write_guard import" in source
    assert "rph_service" not in source
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "rph-flow =" not in pyproject
