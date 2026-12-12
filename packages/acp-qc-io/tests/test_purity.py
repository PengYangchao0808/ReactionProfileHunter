"""Purity of the kernel, enforced over the source of every module with ``ast``.

Rules (runbook T04-C, step 5): numpy is the only third-party import; no
``rph_*`` package, no sibling kernel (``acp_contracts`` / ``acp_chem_core``),
no ``rdkit``; no ``subprocess`` / ``sqlite3`` / ``argparse`` / ``click`` /
``os.environ`` / ``print`` / logging / network; no relative imports; and no
function that names a scientific verdict.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import acp_qc_io as k

PACKAGE_DIR = Path(k.__file__).resolve().parent
MODULES = sorted(PACKAGE_DIR.glob("*.py"))

#: stdlib modules the kernel may import (pure text/number handling only)
STDLIB_ALLOWED = {
    "__future__", "abc", "collections", "collections.abc", "dataclasses", "enum",
    "functools", "hashlib", "math", "pathlib", "re", "typing",
}
THIRD_PARTY_ALLOWED = {"numpy"}
FORBIDDEN_IMPORT_PREFIXES = (
    "rph_", "acp_contracts", "acp_chem_core", "rdkit", "subprocess", "sqlite3", "argparse",
    "click", "logging", "os", "sys", "socket", "http", "urllib", "requests", "json",
    "shutil", "tempfile", "ctypes", "multiprocessing", "threading", "asyncio", "importlib",
)
FORBIDDEN_CALLS = {
    "print", "open", "input", "exec", "eval", "compile", "__import__", "breakpoint",
}
FORBIDDEN_ATTRIBUTE_CALLS = {
    "system", "popen", "Popen", "run", "call", "check_call", "check_output",
    "getLogger", "basicConfig", "setLevel", "addHandler", "StreamHandler", "FileHandler",
    "dumps", "loads", "load", "dump", "connect", "cursor", "execute",
}
FORBIDDEN_ATTRIBUTES = {"environ", "argv", "stdout", "stderr", "stdin"}
FILE_ATTRIBUTES = {
    "read_text", "read_bytes", "write_text", "write_bytes", "mkdir", "glob", "iterdir", "open",
}
VERDICT_PATTERN = re.compile(r"validate|passed|usable|is_valid|is_good", re.IGNORECASE)


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def imported_roots(tree: ast.Module) -> list[tuple[str, str, int]]:
    """(root package, full module, line) of every import statement."""

    found: list[tuple[str, str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name.split(".")[0], alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            found.append((module.split(".")[0] if module else "", module, node.lineno))
    return found


IDS = [path.name for path in MODULES]


@pytest.mark.parametrize("path", MODULES, ids=IDS)
def test_only_stdlib_allow_list_and_numpy_are_imported(path):
    for root, module, line in imported_roots(parse(path)):
        allowed = (
            root in STDLIB_ALLOWED | THIRD_PARTY_ALLOWED
            or module in STDLIB_ALLOWED
            or root == "acp_qc_io"  # the package's own absolute imports
        )
        assert allowed, f"{path.name}:{line} imports {module!r}"


@pytest.mark.parametrize("path", MODULES, ids=IDS)
def test_no_forbidden_package_is_imported(path):
    for _root, module, line in imported_roots(parse(path)):
        for prefix in FORBIDDEN_IMPORT_PREFIXES:
            assert not module.startswith(prefix), f"{path.name}:{line} imports {module!r}"


@pytest.mark.parametrize("path", MODULES, ids=IDS)
def test_no_relative_imports(path):
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name}:{node.lineno} relative import"


@pytest.mark.parametrize("path", MODULES, ids=IDS)
def test_no_process_console_or_logging_calls(path):
    """Builtin names are checked as bare calls, the rest as ``obj.name()`` calls."""

    for node in ast.walk(parse(path)):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in FORBIDDEN_CALLS, f"{path.name}:{node.lineno} calls {node.func.id}()"
            elif isinstance(node.func, ast.Attribute):
                assert node.func.attr not in FORBIDDEN_ATTRIBUTE_CALLS, (
                    f"{path.name}:{node.lineno} calls .{node.func.attr}()"
                )


@pytest.mark.parametrize("path", MODULES, ids=IDS)
def test_no_environment_or_standard_stream_access(path):
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_ATTRIBUTES, f"{path.name}:{node.lineno} .{node.attr}"


@pytest.mark.parametrize("path", MODULES, ids=IDS)
def test_no_definition_names_a_scientific_verdict(path):
    for node in ast.walk(parse(path)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert not VERDICT_PATTERN.search(node.name), f"{path.name}:{node.lineno} {node.name}"


def test_the_package_touches_files_only_in_parse_file_and_only_reads():
    users = [
        path.name
        for path in MODULES
        if any(
            isinstance(node, ast.Attribute) and node.attr in FILE_ATTRIBUTES
            for node in ast.walk(parse(path))
        )
    ]
    assert users == ["files.py"]
    writes = [
        node.attr
        for node in ast.walk(parse(PACKAGE_DIR / "files.py"))
        if isinstance(node, ast.Attribute)
        and node.attr.startswith(("write", "mkdir", "unlink", "touch", "rename", "remove"))
    ]
    assert writes == []


def test_kernel_import_graph_holds_no_forbidden_package():
    roots: set[str] = set()
    for path in MODULES:
        roots.update(root for root, _module, _line in imported_roots(parse(path)))
    assert roots <= STDLIB_ALLOWED | THIRD_PARTY_ALLOWED | {"acp_qc_io"}, roots


def test_purity_rules_themselves_are_not_empty():
    assert "subprocess" in FORBIDDEN_IMPORT_PREFIXES and "print" in FORBIDDEN_CALLS
    assert len(MODULES) >= 10


def test_every_module_of_the_import_package_is_scanned():
    """The import package sits at the repository root; every ``*.py`` in it is checked."""

    scanned = {path.name for path in MODULES}
    on_disk = {path.name for path in PACKAGE_DIR.glob("*.py")}
    assert scanned == on_disk and "__init__.py" in scanned
    assert not list(PACKAGE_DIR.glob("*/*.py")), "sub-packages would need their own scan"
