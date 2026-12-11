"""Test bootstrap of the acp-qc-io kernel.

The tests run from the RPH root with the RPH virtual environment::

    python -m pytest -q packages/acp-qc-io/tests

Layout: ``packages/acp-qc-io`` is the standalone distribution project
(metadata, README, tests, fixtures); the import package ``acp_qc_io`` lives at
the **repository root**, beside ``rph_core``, so that a plain checkout works
without installation.  This file puts the repository root on ``sys.path``
(never the project directory, whose ``acp_qc_io/`` stub folder must not
shadow the package); ``RPH/tests/conftest.py`` is not involved.  The legacy
characterisation tests import the existing RPH packages and skip with a
visible reason when ``rph_core`` is not importable.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
#: ``.../RPH/packages/acp-qc-io/tests/conftest.py`` -> parents[3] is ``RPH``.
REPO_ROOT = Path(__file__).resolve().parents[3]
assert (REPO_ROOT / "acp_qc_io" / "__init__.py").is_file(), REPO_ROOT
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
else:
    # the repository root must precede any directory that holds the inert
    # ``acp_qc_io`` stub folder (e.g. this project directory as ``cwd``)
    sys.path.remove(str(REPO_ROOT))
    sys.path.insert(0, str(REPO_ROOT))

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="session")
def fixture_dir() -> Path:
    """Directory of the synthetic ORCA-shaped text fixtures."""

    return FIXTURE_DIR


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """The repository root (where the import package ``acp_qc_io`` lives)."""

    return REPO_ROOT


@pytest.fixture()
def fixture_text():
    """``fixture_text(name) -> str`` (UTF-8, as stored)."""

    def read(name: str) -> str:
        return (FIXTURE_DIR / name).read_bytes().decode("utf-8")

    return read


@pytest.fixture()
def fixture_bytes():
    """``fixture_bytes(name) -> bytes`` (the exact stored bytes)."""

    def read(name: str) -> bytes:
        return (FIXTURE_DIR / name).read_bytes()

    return read


@pytest.fixture()
def codes():
    """``codes(result) -> set[str]`` of diagnostic codes."""

    def of(result) -> set[str]:
        return {item.code for item in result.diagnostics}

    return of
