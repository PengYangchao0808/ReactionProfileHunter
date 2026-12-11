"""Packaging manifest guard (G05/G06): declared profiles match the real imports.

pyproject.toml is the single edit source for direct runtime dependencies.

* the dependency profile split (shared core vs per-entry-point extras) is
  asserted explicitly, so a Web/ML/V4 pin cannot silently slide back into the
  CLI core and break the standalone-CLI contract;
* the real import graph of every console script and the frozen V4 entry is
  walked and every third-party import root must be provided by its declared
  profile.  Optional capabilities imported behind try/except (psutil, PyMuPDF,
  networkx) are listed explicitly instead of being hidden in the core;
* requirements.txt is generated from pyproject (base + [full] + [test]) and is
  compared entry-by-entry, so the old developer list cannot drift;
* the stale bin/rph shim (deleted rph_core.orchestrator) stays retired;
* the ComputePort command line (``rph-compute``) is declared with the ``service`` profile.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
REQUIREMENTS = REPO_ROOT / "requirements.txt"

IMPORT_DIST = {"yaml": "pyyaml", "sklearn": "scikit-learn"}
# Third-party modules imported inside try/except for optional capabilities;
# none of the five console scripts or the frozen V4 entry requires them.
OPTIONAL_IMPORT_ROOTS = {"psutil", "fitz", "networkx"}
# A direct import provided by another declared distribution.
PROVIDED_BY = {"starlette": "fastapi"}

ENTRY_PROFILES = {
    "rph_core.v5.mechanism.cli": (),
    "rph_core.v5.planning.cli": (),
    "rph_features.cli": ("cli-f",),
    "rph_ml.cli": ("cli-t",),
    "rph_service.cli": ("service",),
    # ComputePort command line (runbook T06); its closure reaches the F/ML APIs through
    # rph_service.application, so it needs the service profile, not the base install.
    "rph_service.compute_cli": ("service",),
    "rph_core.v4_orchestrator": ("v4-legacy",),
}

EXPECTED_BASE = {"numpy", "rdkit", "pyyaml", "rich"}
EXPECTED_EXTRAS = {
    "cli-f": {"pandas", "pyarrow"},
    "cli-t": {"pandas", "pyarrow", "scikit-learn", "openpyxl"},
    "service": {
        "pydantic",
        "fastapi",
        "uvicorn",
        "pypdfium2",
        "pandas",
        "pyarrow",
        "scikit-learn",
        "openpyxl",
    },
    "v4-legacy": {"pydantic", "matplotlib"},
    "full": {
        "pydantic",
        "matplotlib",
        "pandas",
        "pyarrow",
        "scikit-learn",
        "openpyxl",
        "fastapi",
        "uvicorn",
        "httpx",
        "pypdfium2",
    },
    "test": {"pytest", "httpx"},
}
HEAVY_RUNTIME = {
    "pandas",
    "pyarrow",
    "scikit-learn",
    "openpyxl",
    "fastapi",
    "uvicorn",
    "pydantic",
    "matplotlib",
    "pypdfium2",
    "httpx",
}
EXPECTED_SCRIPTS = {
    "rph-p": "rph_core.v5.mechanism.cli:main",
    "rph-c": "rph_core.v5.planning.cli:main",
    "rph-f": "rph_features.cli:main",
    "rph-t": "rph_ml.cli:main",
    "rph-serve": "rph_service.cli:main",
    "rph-compute": "rph_service.compute_cli:main",
}


def _load_pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(spec: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    assert match, f"cannot parse requirement: {spec!r}"
    return _canonical(match.group(1))


def _distribution_map(data: dict, *extras: str) -> dict[str, str]:
    optional = data["project"].get("optional-dependencies", {})
    specs = list(data["project"]["dependencies"])
    for extra in extras:
        specs.extend(optional[extra])
    return {_requirement_name(spec): spec.replace(" ", "") for spec in specs}


# -- real import graph ------------------------------------------------------


def _resolve(module: str) -> Path | None:
    target = REPO_ROOT.joinpath(*module.split("."))
    py = target.with_suffix(".py")
    if py.is_file():
        return py
    init = target / "__init__.py"
    if init.is_file():
        return init
    return None


def _imports(path: Path) -> list[tuple[str, tuple[str, ...]]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name, ()))
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.append(
                (node.module, tuple(alias.name for alias in node.names if alias.name != "*"))
            )
    return found


def _external_import_roots(entry: str) -> set[str]:
    stack = [entry]
    seen: set[str] = set()
    external: set[str] = set()
    while stack:
        module = stack.pop()
        if module in seen:
            continue
        seen.add(module)
        path = _resolve(module)
        if path is None:
            top = module.split(".")[0]
            if top in sys.stdlib_module_names or top == "__future__":
                continue
            external.add(top)
            continue
        for name, imported in _imports(path):
            internal = False
            if _resolve(name) is not None:
                stack.append(name)
                internal = True
            for item in imported:
                candidate = f"{name}.{item}"
                if _resolve(candidate) is not None:
                    stack.append(candidate)
                    internal = True
            if internal:
                continue
            top = name.split(".")[0]
            if top in sys.stdlib_module_names or top == "__future__":
                continue
            if _resolve(top) is not None:  # namespace-package root of this repo
                continue
            external.add(top)
    return external


# -- assertions -------------------------------------------------------------


def test_dependency_profiles_are_the_reviewed_split() -> None:
    data = _load_pyproject()
    base = {_requirement_name(spec) for spec in data["project"]["dependencies"]}
    assert base == EXPECTED_BASE, base
    assert not (base & HEAVY_RUNTIME), base & HEAVY_RUNTIME
    optional = data["project"]["optional-dependencies"]
    assert set(optional) == set(EXPECTED_EXTRAS), set(optional)
    for extra, expected in EXPECTED_EXTRAS.items():
        actual = {_requirement_name(spec) for spec in optional[extra]}
        assert actual == expected, (extra, actual)
    # An extra name that parses as a PEP 440 version makes pip compare it with
    # every other extra name through Specifier("==<name>") and crash
    # (InvalidVersion on the environment value).  Keep extras non-version-like.
    for extra in optional:
        assert not re.fullmatch(r"v?\d+(?:\.\d+)*", extra), extra
    # [full] is the complete runtime install: it covers every other runtime group.
    full = {_requirement_name(spec) for spec in optional["full"]}
    for group in ("cli-f", "cli-t", "service", "v4-legacy"):
        missing = {_requirement_name(spec) for spec in optional[group]} - full
        assert not missing, (group, missing)


def test_entry_point_imports_fit_their_declared_profile() -> None:
    data = _load_pyproject()
    for entry, extras in ENTRY_PROFILES.items():
        external = _external_import_roots(entry)
        allowed = set(_distribution_map(data, *extras))
        mapped = {
            _canonical(PROVIDED_BY.get(IMPORT_DIST.get(root, root), IMPORT_DIST.get(root, root)))
            for root in external
            if root not in OPTIONAL_IMPORT_ROOTS
        }
        unknown = mapped - allowed
        assert not unknown, (
            f"{entry} imports {sorted(unknown)} which are outside profile {extras!r}; "
            f"declared={sorted(allowed)} external={sorted(external)}"
        )
        assert "rph_service" not in external, entry


def test_requirements_txt_is_generated_from_pyproject() -> None:
    data = _load_pyproject()
    expected = _distribution_map(data, "full", "test")
    generated: dict[str, str] = {}
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        spec = line.split("#", 1)[0].strip()
        if not spec:
            continue
        generated[_requirement_name(spec)] = spec.replace(" ", "")
    assert generated == expected, (
        f"requirements.txt drifted from pyproject: only-in-requirements="
        f"{sorted(set(generated) - set(expected))}, only-in-pyproject="
        f"{sorted(set(expected) - set(generated))}"
    )


def test_console_scripts_are_the_declared_supported_entries() -> None:
    data = _load_pyproject()
    assert data["project"]["scripts"] == EXPECTED_SCRIPTS
    # Five domain/service entries plus the ComputePort CLI; rph-flow is a checkout
    # workflow, not an installed console script.
    assert "rph-flow" not in data["project"]["scripts"]
    # The stale bin/rph shim (deleted rph_core.orchestrator) is retired.
    assert not (REPO_ROOT / "bin" / "rph").exists()
