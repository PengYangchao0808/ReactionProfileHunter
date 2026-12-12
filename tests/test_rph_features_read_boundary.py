"""Static read-boundary (rule A5 / negative case J-1) and launch-guard checks.

RPH-F is a *read-only* consumer of declared assets:

* it never scans a run directory (no ``work/jobs`` fallback, no conventional
  CREST filename guess),
* only the evidence modules (``sources``/``charge``/``conformal``) perform raw
  file IO; orchestration modules (``extract``/``paths``/``pairs``/``profile``)
  must not open files themselves,
* it never launches a program and never signs a QC permit; the only permit
  interaction is the read-only ``require_launch_permit`` check on the field
  *generation* path (design section 8.2).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import rph_features

PACKAGE_DIR = Path(rph_features.__file__).resolve().parent
SOURCE_FILES = sorted(PACKAGE_DIR.glob("*.py"))

#: Modules allowed to perform raw file IO (single read entry points).
IO_WHITELIST = {"sources.py", "charge.py", "conformal.py", "io.py"}
#: Modules that may hash a *declared* file for the field manifest metadata.
HASH_WHITELIST = {"fields.py"}


def _source(name: str) -> str:
    return (PACKAGE_DIR / name).read_text(encoding="utf-8")


def _tree(name: str) -> ast.Module:
    return ast.parse(_source(name), filename=name)


def test_no_work_jobs_fallback_in_the_feature_package() -> None:
    for path in SOURCE_FILES:
        tree = _tree(path.name)
        for node in ast.walk(tree):
            # A literal ``work/jobs`` path part (the deleted conventional layout).
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
                assert "work/jobs" not in text.replace("\\\\", "/"), path.name
                assert text not in {"crest_conformers.xyz", "crest.energies"}, path.name
            # The historical helper names must be gone from the module namespace.
            if isinstance(node, ast.Name) and node.id in {
                "_JOB_DIR_PARTS",
                "_CONVENTIONAL_GEOMETRY_NAME",
                "_CONVENTIONAL_ENERGY_NAME",
            }:
                pytest.fail(f"{path.name} still references {node.id}")
    for name in ("conformal.py", "sources.py"):
        text = _source(name)
        assert "_conventional_ensemble_paths" not in text
        assert "_ensemble_hint_path" not in text


def test_orchestration_modules_do_not_open_files() -> None:
    forbidden_calls = {
        "read_text",
        "read_bytes",
        "open",
        "iterdir",
        "glob",
        "rglob",
    }
    for name in ("extract.py", "paths.py", "pairs.py", "profile.py", "registry.py", "descriptor.py"):
        tree = _tree(name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in forbidden_calls:
                    pytest.fail(f"{name} performs raw file IO via {func.id}()")
                if isinstance(func, ast.Attribute) and func.attr in forbidden_calls:
                    pytest.fail(f"{name} performs raw file IO via .{func.attr}()")


def test_only_the_field_index_hashes_declared_files() -> None:
    for path in SOURCE_FILES:
        if path.name in IO_WHITELIST or path.name in HASH_WHITELIST:
            continue
        tree = _tree(path.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr != "sha256_file", path.name


def test_feature_package_never_launches_and_mints_only_postprocess() -> None:
    forbidden_imports = {"subprocess"}
    forbidden_calls = {"system", "popen", "run", "call", "check_output"}
    for path in SOURCE_FILES:
        tree = _tree(path.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_imports, path.name
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_imports, path.name
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                assert name not in forbidden_calls, f"{path.name} calls {name}()"
                # R3-5b: the field generator is the only postprocess signing
                # site; nothing in the feature package may sign a qc permit.
                if name == "mint_qc_permit":
                    pytest.fail(f"{path.name} mints a qc launch permit")
                if name == "mint_postprocess_permit":
                    assert path.name == "fields.py", (
                        f"{path.name} mints a postprocess permit; only fields.py may"
                    )


def test_field_generation_is_the_single_postprocess_signing_site() -> None:
    text = _source("fields.py")
    assert "require_launch_permit" in text
    # Plan section 11.1 / R3-5b: the field generator signs the postprocess
    # permit around its only future-launch entry point.
    assert "mint_postprocess_permit" in text
    tree = _tree("fields.py")
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    attribute_calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "require_launch_permit" in attribute_calls
    assert "mint_postprocess_permit" in attribute_calls
    # The field layer never imports a QC executor or launches anything itself.
    assert "mint_qc_permit" not in called | attribute_calls
