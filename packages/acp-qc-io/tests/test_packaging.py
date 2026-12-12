"""Packaging metadata of the independently buildable distribution project.

Layout (runbook T04-C): ``packages/acp-qc-io`` holds metadata, README, tests
and fixtures; the import package ``acp_qc_io`` lives at the repository root
and is reached through ``package-dir = {"" = "../.."}``.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import acp_qc_io as k

PACKAGE_DIR = Path(k.__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
PROJECT_DIR = REPO_ROOT / "packages" / "acp-qc-io"
EXPECTED_MODULES = {
    "__init__", "_core", "types", "termination", "energy", "frequencies", "modes",
    "geometry", "hessian", "irc", "scan", "optimization", "thermo", "files",
}


def read_pyproject() -> dict:
    return tomllib.loads((PROJECT_DIR / "pyproject.toml").read_text(encoding="utf-8"))


def test_distribution_metadata():
    project = read_pyproject()["project"]
    assert project["name"] == "acp-qc-io"
    assert project["version"] == k.__version__ == "0.1.0"
    assert project["dependencies"] == ["numpy"]  # numpy only
    assert project["requires-python"] == ">=3.11"
    assert "rdkit" not in str(project) and "rph" not in str(project)


def test_import_package_lives_at_the_repository_root():
    """A plain checkout works without installation: the package sits beside rph_core."""

    assert PACKAGE_DIR.name == "acp_qc_io"
    assert (REPO_ROOT / "rph_core" / "__init__.py").is_file()
    assert (REPO_ROOT / "acp_qc_io" / "__init__.py").is_file()
    assert Path(k.__file__).resolve() == (REPO_ROOT / "acp_qc_io" / "__init__.py").resolve()
    assert {path.stem for path in PACKAGE_DIR.glob("*.py")} == EXPECTED_MODULES
    assert (PACKAGE_DIR / "py.typed").is_file()
    # no sub-packages: the explicit one-entry ``packages`` list is complete
    assert [
        path.name for path in PACKAGE_DIR.iterdir() if path.is_dir() and (path / "__init__.py").exists()
    ] == []


def test_package_dir_mapping_points_at_the_repository_root():
    setuptools = read_pyproject()["tool"]["setuptools"]
    assert setuptools["packages"] == ["acp_qc_io"]
    assert setuptools["package-dir"] == {"": "../.."}
    assert (PROJECT_DIR / ".." / "..").resolve() == REPO_ROOT
    assert setuptools["package-data"] == {"acp_qc_io": ["py.typed"]}


def test_project_directory_holds_no_import_package():
    """Only ``RPH/acp_qc_io`` is the import package.

    The one-line stubs left by the relocation were deleted; the project
    directory must never hold a second ``acp_qc_io`` that could shadow it.
    """

    assert not (PROJECT_DIR / "acp_qc_io").exists()
    assert not (PROJECT_DIR / "__init__.py").exists()


def test_test_bootstrap_puts_the_repository_root_first_on_sys_path():
    """Found by starting pytest INSIDE the project directory: the stub folder
    there must never shadow the import package (parents[2] is ``packages``)."""

    conftest = (PROJECT_DIR / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "parents[3]" in conftest and "parents[2]" not in conftest
    assert str(REPO_ROOT) in sys.path
    assert Path(k.__file__).resolve().is_relative_to(REPO_ROOT)
    ahead = [entry for entry in sys.path if entry and Path(entry or ".").resolve() == PROJECT_DIR]
    for entry in ahead:  # the project directory may be on sys.path (cwd), but never first
        assert sys.path.index(str(REPO_ROOT)) < sys.path.index(entry)


def test_distribution_project_files():
    assert (PROJECT_DIR / "README.md").is_file()
    assert (PROJECT_DIR / "tests" / "conftest.py").is_file()
    assert (PROJECT_DIR / "tests" / "fixtures").is_dir()
    assert not (PROJECT_DIR / "tests" / "__init__.py").exists()


def test_build_backend_is_setuptools_without_optional_rph_dependencies():
    pyproject = read_pyproject()
    assert any(item.startswith("setuptools") for item in pyproject["build-system"]["requires"])
    assert pyproject["build-system"]["build-backend"] == "setuptools.build_meta"
    assert "optional-dependencies" not in pyproject["project"]
    assert "scripts" not in pyproject["project"]


def test_public_api_is_defined_once_and_documented():
    names = list(k.__all__)
    assert len(names) == len(set(names))
    assert all(hasattr(k, name) for name in names)
    callables = [name for name in names if callable(getattr(k, name))]
    assert len(callables) >= 20
    assert all(getattr(k, name).__doc__ for name in callables)  # every function/class is documented
