"""Purity of the kernel distribution (AST over every module + runtime proof).

Rules (AGENT_BRIEF section 4 / task T04-B step 3):
* no ``subprocess``, ``sqlite3``, ``argparse``, ``click``, ``os.environ``,
  ``print()``, logging, network, file IO or relative-parent imports;
* no import of ``rph_core`` / ``rph_e`` / ``rph_features`` / ``rph_ml`` /
  ``rph_service`` nor of the sibling kernels (``acp_contracts``, ``acp_qc_io``);
* base dependencies: numpy + the standard library only;
* ``rdkit`` is imported only under ``acp_chem_core.topology`` (one import site),
  and the base modules import successfully while RDKit is unavailable.
"""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path

import pytest

import acp_chem_core
from acp_chem_core import identity as _anchor

PACKAGE_DIR = Path(_anchor.__file__).resolve().parent          # package under test (checkout or wheel)
DISTRIBUTION_DIR = Path(__file__).resolve().parents[1]          # packages/acp-chem-core (project)
REPO_ROOT = DISTRIBUTION_DIR.parents[1]                          # the RPH checkout
SOURCE_FILES = sorted(PACKAGE_DIR.rglob("*.py"))
RDKit_IMPORT_SITE = PACKAGE_DIR / "topology" / "_rdkit.py"

BASE_MODULES = [
    "acp_chem_core",
    "acp_chem_core._canonical",
    "acp_chem_core.atom_uid",
    "acp_chem_core.geometry",
    "acp_chem_core.identity",
    "acp_chem_core.mapping",
    "acp_chem_core.units",
]
TOPOLOGY_MODULES = [
    "acp_chem_core.topology",
    "acp_chem_core.topology._rdkit",
    "acp_chem_core.topology.embedding",
    "acp_chem_core.topology.species",
]

FORBIDDEN_MODULES = {
    # process / CLI / persistence
    "subprocess", "sqlite3", "argparse", "click", "pty", "multiprocessing", "ctypes",
    # logging, environment, files
    "logging", "os", "pathlib", "io", "tempfile", "shutil", "dbm", "shelve", "glob",
    # network
    "socket", "ssl", "http", "urllib", "ftplib", "smtplib", "telnetlib", "xmlrpc",
    "requests", "httpx", "aiohttp", "websockets", "asyncio",
}
RPH_OR_SIBLING_KERNELS = {
    "rph_core", "rph_e", "rph_features", "rph_ml", "rph_service", "rph_benchmark",
    "acp_contracts", "acp_qc_io",
}
FORBIDDEN_CALLS = {"print", "open", "input", "exec", "eval", "compile", "__import__"}
FORBIDDEN_ATTRIBUTES = {
    "environ", "getLogger", "basicConfig", "Popen", "check_output", "check_call",
    "system", "popen", "urlopen",
}


def _imports(tree: ast.AST):
    """Yield ``(node, level, dotted_name)`` for every import statement."""

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, 0, alias.name
        elif isinstance(node, ast.ImportFrom):
            yield node, node.level or 0, node.module or ""


def _trees():
    return {path: ast.parse(path.read_text(encoding="utf-8"), filename=str(path)) for path in SOURCE_FILES}


def test_the_whole_package_is_scanned():
    assert len(SOURCE_FILES) == len(BASE_MODULES) + len(TOPOLOGY_MODULES)
    assert RDKit_IMPORT_SITE.is_file()


def test_no_forbidden_module_imports():
    offenders = []
    for path, tree in _trees().items():
        for node, _level, name in _imports(tree):
            root = name.split(".")[0]
            if root in FORBIDDEN_MODULES:
                offenders.append(f"{path.name}:{node.lineno} imports {name}")
    assert not offenders, "\n".join(offenders)


def test_no_relative_imports():
    offenders = [
        f"{path.name}:{node.lineno} relative import (level {level})"
        for path, tree in _trees().items()
        for node, level, _name in _imports(tree)
        if level >= 1
    ]
    assert not offenders, "\n".join(offenders)


def test_no_import_of_rph_or_of_a_sibling_kernel():
    offenders = []
    for path, tree in _trees().items():
        for node, _level, name in _imports(tree):
            if name.split(".")[0] in RPH_OR_SIBLING_KERNELS:
                offenders.append(f"{path.name}:{node.lineno} imports {name}")
    assert not offenders, "\n".join(offenders)


def test_only_declared_dependencies_are_imported():
    """Every import is the standard library, numpy, this package, or rdkit (topology only)."""
    stdlib = set(sys.stdlib_module_names)
    offenders = []
    for path, tree in _trees().items():
        for node, _level, name in _imports(tree):
            root = name.split(".")[0]
            if root in stdlib or root in {"numpy", "acp_chem_core"}:
                continue
            if root == "rdkit" and path.parent == PACKAGE_DIR / "topology":
                continue
            offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{node.lineno} imports {name}")
    assert not offenders, "\n".join(offenders)


def test_no_print_logging_environment_file_or_process_use():
    offenders = []
    for path, tree in _trees().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                function = node.func
                if isinstance(function, ast.Name) and function.id in FORBIDDEN_CALLS:
                    offenders.append(f"{path.name}:{node.lineno} calls {function.id}()")
                if isinstance(function, ast.Attribute) and function.attr in FORBIDDEN_ATTRIBUTES:
                    offenders.append(f"{path.name}:{node.lineno} calls .{function.attr}()")
            elif isinstance(node, (ast.Attribute, ast.Name)):
                name = node.attr if isinstance(node, ast.Attribute) else node.id
                if name == "environ":
                    offenders.append(f"{path.name}:{node.lineno} uses environ")
    assert not offenders, "\n".join(offenders)


def test_rdkit_is_imported_by_exactly_one_module_and_it_is_under_topology():
    importers = {
        path.relative_to(PACKAGE_DIR).as_posix()
        for path, tree in _trees().items()
        if any(name.split(".")[0] == "rdkit" for _node, _level, name in _imports(tree))
    }
    assert importers == {RDKit_IMPORT_SITE.relative_to(PACKAGE_DIR).as_posix()}


def test_package_init_never_imports_topology_or_rdkit():
    tree = ast.parse((PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8"))
    imported = [name for _node, _level, name in _imports(tree)]
    assert not any("topology" in name or name.split(".")[0] == "rdkit" for name in imported)


class _RdkitBlocker:
    """Meta-path finder that makes RDKit unavailable (raises on any rdkit import)."""

    def find_spec(self, name, path=None, target=None):
        if name == "rdkit" or name.startswith("rdkit."):
            raise ImportError("rdkit is blocked by test_purity")
        return None


def test_base_modules_import_while_rdkit_is_unavailable():
    saved = {
        name: module
        for name, module in sys.modules.items()
        if name.split(".")[0] in {"rdkit", "acp_chem_core"}
    }
    for name in saved:
        del sys.modules[name]
    blocker = _RdkitBlocker()
    sys.meta_path.insert(0, blocker)
    try:
        for name in BASE_MODULES:
            importlib.import_module(name)
        # The base really was imported without RDKit, and topology then fails cleanly.
        assert not [name for name in sys.modules if name.split(".")[0] == "rdkit"]
        # Importing the base never pulls in the RDKit subpackage either.
        assert "acp_chem_core.topology" not in sys.modules
        with pytest.raises(ImportError, match="rdkit is blocked"):
            importlib.import_module("acp_chem_core.topology.species")
    finally:
        sys.meta_path.remove(blocker)
        for name in [name for name in sys.modules if name.split(".")[0] == "acp_chem_core"]:
            del sys.modules[name]
        sys.modules.update(saved)


def test_distribution_metadata_declares_numpy_only_and_the_topology_extra():
    data = tomllib.loads((DISTRIBUTION_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["name"] == "acp-chem-core"
    assert project["version"] == "0.1.0" == acp_chem_core.__version__
    assert project["dependencies"] == ["numpy>=1.20"]
    assert set(project["optional-dependencies"]) == {"topology"}
    assert [dep.split(">")[0] for dep in project["optional-dependencies"]["topology"]] == ["rdkit"]
    # The import package lives at the repository root (plain checkouts need no install);
    # the project directory maps to it explicitly because packages.find cannot see "../..".
    setuptools_config = data["tool"]["setuptools"]
    assert setuptools_config["package-dir"] == {"": "../.."}
    assert setuptools_config["packages"] == ["acp_chem_core", "acp_chem_core.topology"]
    # The project directory maps to the one import package at the repository root.
    mapped = (DISTRIBUTION_DIR / ".." / ".." / "acp_chem_core").resolve()
    assert mapped == (REPO_ROOT / "acp_chem_core").resolve()
    assert (mapped / "__init__.py").is_file() and (mapped / "topology" / "species.py").is_file()
    assert (DISTRIBUTION_DIR / "README.md").is_file()
    # When the package under test comes from the checkout it is that very copy (never the
    # inert nested stubs); when a wheel is installed it is the wheel's copy in site-packages.
    if PACKAGE_DIR.is_relative_to(REPO_ROOT):
        assert PACKAGE_DIR == mapped
    # The import package lives only at the repository root: no second copy of it may
    # exist inside the project directory (a nested copy would drift).
    assert not (DISTRIBUTION_DIR / "acp_chem_core").exists()
