"""D-6: RPH must have no CCCP dependency.

CCCP is a future kernel reference only; the current rule is **not run, not
install, not import** (plan section 0).  This test scans the RPH source tree

* ``rph_core/``, ``rph_features/``, ``rph_ml/``, ``bin/``, ``scripts/``

and fails on

* ``import cccp`` / ``from cccp... import ...`` (including dynamic
  ``importlib.import_module("cccp...")`` / ``__import__("cccp")``), and
* a subprocess / ``os.system`` launch whose command strings reference ``cccp``.

Negative controls at the bottom prove the scanner actually detects each banned
pattern, so a green test means "nothing found", not "nothing looked for".
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("rph_core", "rph_features", "rph_ml", "bin", "scripts")
REQUIREMENTS = REPO_ROOT / "requirements.txt"
SUBPROCESS_METHODS = {
    "run",
    "Popen",
    "call",
    "check_call",
    "check_output",
    "getoutput",
    "getstatusoutput",
}
#: ``cccp`` as a path/identifier token (matches "cccp", ".../cccp/...", "cccp.py")
CCCP_TOKEN = re.compile(r"(?:^|[^A-Za-z0-9_])cccp(?:[^A-Za-z0-9_]|$)", re.IGNORECASE)


def _python_root(module_name: str) -> str:
    return module_name.split(".")[0] if module_name else ""


def _string_constants(node: ast.AST) -> Iterator[str]:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            yield child.value


def _is_python_entrypoint(path: Path) -> bool:
    if path.suffix == ".py":
        return True
    if path.suffix:
        return False
    try:
        first_line = path.read_bytes().splitlines()[0]
    except (IndexError, OSError):
        return False
    return first_line.startswith(b"#!") and b"python" in first_line


def _read_source(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")


def _iter_repo_sources() -> Iterator[tuple[str, str]]:
    for dir_name in SOURCE_DIRS:
        root = REPO_ROOT / dir_name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if "__pycache__" in path.parts:
                continue
            if path.is_file() and _is_python_entrypoint(path):
                yield path.relative_to(REPO_ROOT).as_posix(), _read_source(path)


def _scan_source_text(origin: str, text: str) -> list[str]:
    """Return the D-6 violations found in one source file."""

    try:
        tree = ast.parse(text, filename=origin)
    except SyntaxError as exc:  # pragma: no cover - defensive
        return [f"{origin}: could not parse source: {exc}"]

    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _python_root(alias.name) == "cccp":
                    violations.append(f"{origin}:{node.lineno}: banned import of cccp ({alias.name})")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and _python_root(node.module or "") == "cccp":
                violations.append(
                    f"{origin}:{node.lineno}: banned 'from cccp' import ({node.module})"
                )
        elif isinstance(node, ast.Call):
            func = node.func
            name = None
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name in {"import_module", "__import__"}:
                for arg in node.args:
                    if (
                        isinstance(arg, ast.Constant)
                        and isinstance(arg.value, str)
                        and _python_root(arg.value) == "cccp"
                    ):
                        violations.append(
                            f"{origin}:{node.lineno}: banned dynamic import of cccp ({arg.value!r})"
                        )
                continue
            if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
                continue
            owner, attr = func.value.id, func.attr
            is_launch = (owner == "subprocess" and attr in SUBPROCESS_METHODS) or (
                owner == "os" and attr in {"system", "popen"}
            )
            if not is_launch:
                continue
            for value in _string_constants(node):
                if CCCP_TOKEN.search(value):
                    violations.append(
                        f"{origin}:{node.lineno}: banned {owner}.{attr} launch referencing "
                        f"cccp ({value!r})"
                    )
                    break
    return violations


def _scan_repository() -> list[str]:
    violations: list[str] = []
    for origin, text in _iter_repo_sources():
        violations.extend(_scan_source_text(origin, text))
    return violations


def test_rph_source_has_no_cccp_dependency() -> None:
    violations = _scan_repository()
    assert violations == [], "D-6 CCCP isolation violated:\n" + "\n".join(violations)


def test_requirements_do_not_list_cccp() -> None:
    if not REQUIREMENTS.is_file():  # pragma: no cover - defensive
        pytest.skip("requirements.txt not present")
    text = REQUIREMENTS.read_text(encoding="utf-8")
    offenders = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#") and CCCP_TOKEN.search(line)
    ]
    assert offenders == [], f"requirements.txt must not depend on cccp: {offenders}"


# ---------------------------------------------------------------------------
# Negative controls: prove each banned pattern is actually detected.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("import cccp\n", "banned import of cccp"),
        ("import cccp.qc.interfaces\n", "banned import of cccp"),
        ("from cccp.qc.interfaces import orca_ts\n", "banned 'from cccp' import"),
        (
            "import importlib\n"
            "mod = importlib.import_module('cccp.qc.interfaces')\n",
            "banned dynamic import of cccp",
        ),
        ('mod = __import__("cccp")\n', "banned dynamic import of cccp"),
        (
            "import subprocess\n"
            "subprocess.run(['cccp', '--version'])\n",
            "banned subprocess.run launch referencing cccp",
        ),
        (
            "import subprocess\n"
            "subprocess.run(['/opt/external/cccp/bin/qc'])\n",
            "banned subprocess.run launch referencing cccp",
        ),
        (
            "import os\n"
            "os.system('cccp -run job')\n",
            "banned os.system launch referencing cccp",
        ),
    ],
)
def test_scanner_detects_banned_pattern(body: str, needle: str) -> None:
    violations = _scan_source_text("rph_core/utils/synthetic_cccp.py", body)
    assert any(needle in item for item in violations), violations


def test_scanner_accepts_clean_source() -> None:
    clean = (
        "import subprocess\n"
        "from rph_core.utils.launch_guard import require_launch_permit\n"
        "def run():\n"
        "    require_launch_permit('utils.xtb_runner.XTBRunner._run_command', 'qc')\n"
        "    return subprocess.run(['xtb', '--version'])\n"
    )
    assert _scan_source_text("rph_core/utils/synthetic_clean.py", clean) == []


def test_scanner_ignores_cccp_inside_longer_words() -> None:
    clean = "TOKEN = 'succcp'  # not the cccp package\n"
    assert _scan_source_text("rph_core/utils/synthetic_word.py", clean) == []
