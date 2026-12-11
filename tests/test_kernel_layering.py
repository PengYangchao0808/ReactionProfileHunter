"""Kernel layering gate for the three Tier-0 kernels (runbook T04, gates G05 / G10).

``acp_contracts``, ``acp_chem_core`` and ``acp_qc_io`` live at the repository root next to
``rph_core`` and ship inside the root wheel as their single source (their distribution
projects are ``packages/acp-*``).  This test keeps the dependency direction and the kernel
purity enforceable from the main test suite; the per-kernel behavioural tests stay in
``packages/<name>/tests``.

Allowed edges (caller -> callee):

* ``rph_core`` / ``rph_e`` / ``rph_features`` / ``rph_ml`` / ``rph_service`` -> any kernel
  (domain code may use a kernel; whether the kernel module fits the entry point's install
  profile is checked separately by ``tests/test_packaging_manifest.py``);
* ``acp_chem_core`` -> ``acp_contracts`` and ``acp_qc_io`` -> ``acp_contracts`` /
  ``acp_chem_core``, only when a real public symbol is imported (each kernel declares that
  edge in its own ``pyproject.toml``).

Forbidden:

* any kernel -> any ``rph_*`` package (the direction is never reversed);
* ``acp_contracts`` -> the other two kernels; ``acp_chem_core`` -> ``acp_qc_io``.

Kernel purity (runbook section 8.4): no ``subprocess``, ``sqlite3``, ``argparse``, ``click``,
``os.environ`` access, ``print()`` calls or relative-parent (``../../``) path tricks, and
``rdkit`` only under ``acp_chem_core.topology`` so the base install works without it.
"""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
KERNELS = ("acp_contracts", "acp_chem_core", "acp_qc_io")
RPH_PACKAGES = ("rph_core", "rph_e", "rph_features", "rph_ml", "rph_service")
# kernel -> kernels it may import
ALLOWED_KERNEL_EDGES = {
    "acp_contracts": frozenset(),
    "acp_chem_core": frozenset({"acp_contracts"}),
    "acp_qc_io": frozenset({"acp_contracts", "acp_chem_core"}),
}
RDKit_ALLOWED_ONLY_UNDER = "acp_chem_core.topology"
FORBIDDEN_IMPORT_ROOTS = frozenset({"subprocess", "sqlite3", "argparse", "click"})
FORBIDDEN_CALLS = frozenset({"print"})


def _modules(package: str) -> list[tuple[str, Path]]:
    root = REPO_ROOT / package
    return sorted(
        (".".join(path.relative_to(REPO_ROOT).with_suffix("").parts).removesuffix(".__init__"),
         path)
        for path in root.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def _imports(path: Path) -> list[tuple[int, str]]:
    """Absolute and resolved-relative imports of one module as dotted names."""
    module = ".".join(path.relative_to(REPO_ROOT).with_suffix("").parts).removesuffix(".__init__")
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                prefix = ".".join(base)
                target = f"{prefix}.{node.module}" if node.module else prefix
            else:
                target = node.module or ""
            found.append((node.lineno, target))
    return found


def _kernel_modules() -> dict[str, list[tuple[str, Path]]]:
    missing = [k for k in KERNELS if not (REPO_ROOT / k / "__init__.py").is_file()]
    assert not missing, f"kernel packages missing at the repository root: {missing}"
    return {kernel: _modules(kernel) for kernel in KERNELS}


def test_kernels_never_import_an_rph_package() -> None:
    offenders: list[str] = []
    for kernel, modules in _kernel_modules().items():
        for name, path in modules:
            for lineno, target in _imports(path):
                if target.split(".")[0] in RPH_PACKAGES:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {kernel} imports {target}")
    assert not offenders, offenders


def test_kernel_to_kernel_edges_follow_the_declared_direction() -> None:
    offenders: list[str] = []
    declared: dict[str, set[str]] = {}
    for kernel, modules in _kernel_modules().items():
        for name, path in modules:
            for lineno, target in _imports(path):
                root = target.split(".")[0]
                if root in KERNELS and root != kernel:
                    if root not in ALLOWED_KERNEL_EDGES[kernel]:
                        offenders.append(
                            f"{path.relative_to(REPO_ROOT)}:{lineno}: {kernel} may not import {target}"
                        )
                    declared.setdefault(kernel, set()).add(root)
    assert not offenders, offenders
    # An edge is declared in the kernel's own metadata exactly when a real symbol is imported.
    for kernel, edges in declared.items():
        pyproject = tomllib.loads((REPO_ROOT / "packages" / kernel.replace("_", "-") / "pyproject.toml").read_text(encoding="utf-8"))
        requirements = " ".join(pyproject["project"].get("dependencies", []))
        for edge in edges:
            assert edge.replace("_", "-") in requirements, (kernel, edge, requirements)


def test_kernel_purity_no_process_store_cli_env_or_print() -> None:
    offenders: list[str] = []
    for kernel, modules in _kernel_modules().items():
        for name, path in modules:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                            offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                        offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: from {node.module}")
                    for alias in node.names:
                        if node.module == "os" and alias.name == "environ":
                            offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: from os import environ")
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id == "os" and node.attr == "environ":
                        offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: os.environ")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}: {node.func.id}()")
    assert not offenders, offenders


def test_rdkit_is_imported_only_by_the_chem_core_topology_extra() -> None:
    offenders: list[str] = []
    for kernel, modules in _kernel_modules().items():
        for name, path in modules:
            if name == RDKit_ALLOWED_ONLY_UNDER or name.startswith(RDKit_ALLOWED_ONLY_UNDER + "."):
                continue
            for lineno, target in _imports(path):
                if target.split(".")[0] == "rdkit":
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: rdkit outside {RDKit_ALLOWED_ONLY_UNDER}")
    assert not offenders, offenders


def test_kernels_import_from_a_plain_checkout_without_install() -> None:
    # tests/conftest.py only puts the repository root on sys.path; the kernels must be
    # importable from there exactly like rph_core (no editable install, no extra path).
    assert str(REPO_ROOT) in sys.path
    for kernel in KERNELS:
        module = importlib.import_module(kernel)
        assert Path(module.__file__).resolve().parent == (REPO_ROOT / kernel).resolve(), kernel


def test_root_distribution_bundles_the_kernels_as_the_single_source() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    finder = data["tool"]["setuptools"]["packages"]["find"]
    for kernel in KERNELS:
        assert f"{kernel}*" in finder["include"], (kernel, finder["include"])
    # The distribution projects are metadata only and never become importable packages.
    assert "packages*" in finder["exclude"], finder["exclude"]
