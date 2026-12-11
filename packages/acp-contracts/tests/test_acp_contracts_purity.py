"""Purity gate (runbook T04 8.4 / G10) of the ``acp_contracts`` kernel, enforced with ``ast`` and a clean import."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import PACKAGE_PYTHON_DIR, PROJECT_DIR

PARAM = pytest.mark.parametrize
FORBIDDEN_MODULES = {
    "subprocess", "sqlite3", "argparse", "click", "logging", "socket", "select", "selectors", "signal", "asyncio",
    "http", "urllib", "ftplib", "smtplib", "imaplib", "poplib", "telnetlib", "xmlrpc", "webbrowser", "httpx",
    "requests", "aiohttp", "websocket", "ssl", "ctypes", "multiprocessing", "threading", "concurrent", "importlib",
    "shutil", "tempfile", "pathlib", "dbm", "csv", "configparser", "secrets", "getpass", "platform", "sysconfig",
}
FORBIDDEN_CALLS = {"print", "open", "exec", "eval", "compile", "__import__", "input", "breakpoint", "help"}
FORBIDDEN_OWNERS = {"os", "sys", "io", "builtins"}
PUBLIC_MODULES = [
    "acp_contracts",
    "acp_contracts.canonical",
    "acp_contracts._schema_runtime",
    "acp_contracts.legacy",
    "acp_contracts.legacy._jcs",
    "acp_contracts.legacy._v5",
    "acp_contracts.legacy._service",
    "acp_contracts.crosswalk",
    "acp_contracts.models",
]


def package_modules() -> list[Path]:
    files = sorted(PACKAGE_PYTHON_DIR.rglob("*.py"))
    assert len(files) == len(PUBLIC_MODULES), [path.name for path in files]
    return files


def roots(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    return found


@PARAM("path", package_modules(), ids=lambda path: path.name)
def test_no_forbidden_import_or_call_in_any_module(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported = roots(tree)
    assert not imported & FORBIDDEN_MODULES, (path.name, imported & FORBIDDEN_MODULES)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level <= 1, (path.name, "relative-parent import", node.level)  # no ``from ..x import``
            assert node.level == 0 or (node.module or "").startswith(("legacy", "acp_contracts")), (path.name, node.module)
        if isinstance(node, ast.Call):
            function = node.func
            if isinstance(function, ast.Name):  # a bare builtin call
                assert function.id not in FORBIDDEN_CALLS, (path.name, function.id, node.lineno)
            if isinstance(function, ast.Attribute):
                owner = function.value.id if isinstance(function.value, ast.Name) else ""
                assert function.attr != "environ", (path.name, node.lineno)
                assert not (owner == "os" and function.attr in {"getenv", "putenv", "uname", "getcwd", "chdir", "listdir", "walk", "stat", "remove", "mkdir", "system", "popen", "spawn", "startfile"}), (path.name, function.attr, node.lineno)
                assert function.attr != "parents", (path.name, "relative-parent path trick", node.lineno)  # no Path(...).parents[N]
                assert not (owner in {"sys", "io"} and function.attr in {"exit", "stdout", "stderr", "open"}), (path.name, function.attr, node.lineno)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "../../" not in node.value and "..\\..\\" not in node.value, (path.name, node.lineno)


def test_no_rph_or_sibling_kernel_import_and_only_pydantic_outside_the_stdlib():
    allowed = set(sys.stdlib_module_names) | {"__future__", "pydantic", "acp_contracts"}
    for path in package_modules():
        imported = roots(ast.parse(path.read_text(encoding="utf-8")))
        assert not {name for name in imported if name.startswith("rph_")}, path.name
        assert not imported & {"acp_chem_core", "acp_qc_io"}, path.name
        assert imported <= allowed, (path.name, imported - allowed)


def _loaded_roots(program: str) -> dict[str, object]:
    """Run ``program`` in a fresh interpreter and return the module roots it loaded."""

    completed = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(PACKAGE_PYTHON_DIR),  # not a directory that could shadow the package with a copy of it
        env={"PYTHONPATH": str(PACKAGE_PYTHON_DIR.parent), "PYTHONIOENCODING": "utf-8", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_import_graph_of_the_package_is_clean_in_a_fresh_interpreter():
    """Import every public module in a clean process and diff what got loaded against bare pydantic.

    What pydantic itself pulls in internally (it happens to load ``socket`` / ``urllib`` on
    this interpreter) is not the kernel's import graph; the set the KERNEL adds on top of a
    bare ``import pydantic`` must be exactly ``acp_contracts``.
    """

    baseline = set(_loaded_roots("import json, sys, pydantic\nprint(json.dumps(sorted({name.split('.')[0] for name in sys.modules})))"))
    program = (
        "import json, sys\n"
        "import acp_contracts, acp_contracts.canonical, acp_contracts._schema_runtime, acp_contracts.legacy, "
        "acp_contracts.legacy._jcs, acp_contracts.legacy._v5, acp_contracts.legacy._service, acp_contracts.crosswalk, "
        "acp_contracts.models\n"
        "roots = sorted({name.split('.')[0] for name in sys.modules})\n"
        "print(json.dumps({'roots': roots, 'file': acp_contracts.__file__, 'version': acp_contracts.__version__}))\n"
    )
    loaded = _loaded_roots(program)
    assert Path(str(loaded["file"])).resolve() == (PACKAGE_PYTHON_DIR / "__init__.py").resolve()
    stdlib = set(sys.stdlib_module_names) | {"__main__"}
    pydantic_own = {"pydantic", "pydantic_core", "annotated_types", "typing_extensions", "typing_inspection"}  # pydantic's lazily loaded own modules
    introduced = {name for name in set(loaded["roots"]) - baseline if name not in stdlib}
    assert introduced - pydantic_own == {"acp_contracts"}, introduced  # the kernel adds only itself on top of pydantic
    assert not set(loaded["roots"]) & {"rph_core", "rph_e", "rph_service", "acp_chem_core", "acp_qc_io", "numpy"}
    assert "pydantic" in baseline
    assert loaded["version"] == "0.1.0"


def test_layout_import_package_at_root_tools_and_tests_outside_it():
    assert (PACKAGE_PYTHON_DIR / "py.typed").is_file()
    assert (PACKAGE_PYTHON_DIR / "__init__.py").is_file()
    assert (PACKAGE_PYTHON_DIR / "legacy" / "__init__.py").is_file()
    assert not (PROJECT_DIR / "tools" / "__init__.py").exists()  # tools are dev-time scripts, not a package
    assert not (PROJECT_DIR / "tests" / "__init__.py").exists()  # flat test layout, like RPH/tests
    assert not (PACKAGE_PYTHON_DIR / "tools").exists()
    assert not list(PACKAGE_PYTHON_DIR.rglob("*.json")) + list(PACKAGE_PYTHON_DIR.rglob("*.d.ts"))  # no data files
