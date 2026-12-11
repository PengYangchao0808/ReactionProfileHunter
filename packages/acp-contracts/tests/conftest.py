"""Pytest configuration of the acp-contracts kernel tests.

Runnable standalone from the RPH checkout::

    python -m pytest -q packages/acp-contracts/tests

The import package ``acp_contracts`` lives at the REPOSITORY ROOT (next to
``rph_core``), so the repository root is what goes on ``sys.path`` here; the
repository ``tests/conftest.py`` is not touched (it already inserts the same
root, which is why the kernel is importable from a plain checkout without
installation).  ``RPH_ROOT`` is resolved from this file:
``packages/acp-contracts/tests/conftest.py`` -> ``parents[3]``.  Nothing here
writes into the repository.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest

RPH_ROOT = Path(__file__).resolve().parents[3]
PROJECT_DIR = Path(__file__).resolve().parents[1]  # packages/acp-contracts (distribution project)
CONTRACTS_DIR = RPH_ROOT / "contracts"
VECTORS_DIR = CONTRACTS_DIR / "vectors"
SCHEMAS_DIR = CONTRACTS_DIR / "schemas"
PACKAGE_PYTHON_DIR = RPH_ROOT / "acp_contracts"  # the import package
TOOLS_DIR = PROJECT_DIR / "tools"

if str(RPH_ROOT) not in sys.path:
    sys.path.insert(0, str(RPH_ROOT))


def _load(name: str) -> Any:
    return json.loads((VECTORS_DIR / name).read_text(encoding="utf-8"))


def canonical_entries() -> list[dict[str, Any]]:
    """Canonical vectors, read at import time so they can parametrize tests by id."""

    return _load("canonical.v1.json")["vectors"]


def crosswalk_entries() -> list[dict[str, Any]]:
    return _load("crosswalk.v1.json")["vectors"]


def compat_entries() -> list[dict[str, Any]]:
    return _load("compat.v1.json")["cases"]


def legacy_entries() -> list[dict[str, Any]]:
    return _load("legacy-hash.v1.json")["vectors"]


@pytest.fixture(scope="session")
def rph_root() -> Path:
    return RPH_ROOT


@pytest.fixture(scope="session")
def contracts_dir() -> Path:
    return CONTRACTS_DIR


@pytest.fixture(scope="session")
def canonical_vectors() -> dict[str, Any]:
    return _load("canonical.v1.json")


@pytest.fixture(scope="session")
def canonical_by_id(canonical_vectors) -> dict[str, dict[str, Any]]:
    """The canonical vectors by id: the legacy vectors share their id and ``input_json``."""

    return {entry["id"]: entry for entry in canonical_vectors["vectors"]}


@pytest.fixture(scope="session")
def crosswalk_vectors() -> dict[str, Any]:
    return _load("crosswalk.v1.json")


@pytest.fixture(scope="session")
def legacy_vectors() -> dict[str, Any]:
    return _load("legacy-hash.v1.json")


@pytest.fixture(scope="session")
def compat_vectors() -> dict[str, Any]:
    return _load("compat.v1.json")


def _node_binary() -> str | None:
    """The Node binary used for the TypeScript generator and the canonical oracle."""

    override = os.environ.get("ACP_CONTRACTS_NODE")
    if override and Path(override).is_file():
        return override
    found = shutil.which("node")
    if found:
        return found
    bundled = Path.home() / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime" / "dependencies" / "node" / "bin" / "node.exe"
    if bundled.is_file():
        return str(bundled)
    return None


@pytest.fixture(scope="session")
def node_bin() -> Iterator[str]:
    """Node executable; the test session skips with a visible reason when there is none."""

    binary = _node_binary()
    if binary is None:
        pytest.skip(
            "NOT_VERIFIED: no Node.js binary found (set ACP_CONTRACTS_NODE); the TypeScript "
            "zero-diff gate and the cross-language canonical vectors were not run"
        )
    yield binary


@pytest.fixture(scope="session")
def oracle_results(node_bin: str) -> dict[str, Any]:
    """Run the Node oracle once over the canonical vectors and return its parsed answer."""

    files = [VECTORS_DIR / "canonical.v1.json", VECTORS_DIR / "crosswalk.v1.json"]
    completed = subprocess.run(
        [node_bin, str(TOOLS_DIR / "canonical_oracle.mjs"), *map(str, files)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def load_tool_module(name: str):
    """Import a dev-time tool by path (``generate`` / ``sync_legacy_copies``) without installing it."""

    spec = importlib.util.spec_from_file_location(f"acp_contracts_tool_{name}", TOOLS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
