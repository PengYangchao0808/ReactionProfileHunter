"""The legacy copies are VERBATIM: byte-identical to the cited line ranges of the existing implementations."""

from __future__ import annotations

import ast
import hashlib
import sys

import pytest

from conftest import PACKAGE_PYTHON_DIR, load_tool_module

PUBLISHED_RANGES = {
    "_jcs.py": [(30, 176)],  # rph_e/contracts/v2/jcs.py: ContractError .. sha256_hex
    # The copied functions are byte-identical to the pre-merge source; only
    # their line numbers moved when the merged contracts.py grew (the V5.1
    # artifact roles and the energy-free job types).
    "_v5.py": [(75, 76), (101, 102), (459, 460), (463, 464), (478, 527)],  # rph_core/v5/contracts.py
    "_service.py": [(47, 48), (51, 61), (64, 67)],  # rph_service/util.py
}


def tool():
    sync = load_tool_module("sync_legacy_copies")
    if not (sync.RPH_ROOT / "rph_e" / "contracts" / "v2" / "jcs.py").is_file():
        pytest.skip(
            "NOT_VERIFIED: the legacy RPH sources are not reachable from this tree "
            f"({sync.RPH_ROOT}); the verbatim proof against the originals was not run"
        )
    return sync


def top_level_names(tree: ast.AST) -> set[str]:
    names = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for item in target.elts if isinstance(target, ast.Tuple) else [target]:
                    if isinstance(item, ast.Name):
                        names.add(item.id)
    return names


def test_each_copy_is_identical_to_its_source_lines():
    sync = tool()
    assert {name: spec["ranges"] for name, spec in sync.COPIES.items()} == PUBLISHED_RANGES
    for name, spec in sync.COPIES.items():
        blocks, source_sha = sync.read_blocks(spec)
        module_text = (sync.LEGACY_DIR / name).read_text(encoding="utf-8")
        header, marker, body = module_text.partition("# ---- verbatim: ")
        assert "VERBATIM COPY" in header and "Legacy algorithm, frozen" in header, name
        assert marker and body.startswith(f"RPH/{spec['source']} lines "), name
        # the committed module is exactly what a fresh copy produces, byte for byte
        assert module_text == sync.render(name, spec), name
        copy_sha = hashlib.sha256("\n".join(blocks).encode("utf-8")).hexdigest()
        assert copy_sha in header, name  # the recorded digest of the copied text
        assert source_sha in header, name  # the recorded digest of the whole (LF-normalised) source file
        assert set(spec["all"]) <= top_level_names(ast.parse(module_text)), name
    assert sync.sync(check=True) == 0


def test_copies_import_the_standard_library_only_and_do_not_print():
    for name in ("_jcs.py", "_v5.py", "_service.py"):
        tree = ast.parse((PACKAGE_PYTHON_DIR / "legacy" / name).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", name
        assert imported <= set(sys.stdlib_module_names) | {"__future__"}, (name, imported)
