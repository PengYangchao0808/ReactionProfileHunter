"""Static and runtime guards for the identity-null workstream (R3-3).

Rule A4 (design section 2 A4) says:

* a real dispatch must fail with ``identity_unresolved`` when charge/spin are
  unresolved, and no ``QCJobSpec`` may ever carry the spec-class defaults;
* ``rph_core/utils/qc_models.py`` keeps its 0/1 defaults for the frozen V4 path,
  so the guarantee has to be proven on the V5 side: every V5 spec construction
  passes ``charge``/``multiplicity`` explicitly and the V5 planning layer has no
  ``x or 0`` / ``x or 1`` fallback on an identity field.

These tests are static (AST) or pure-unit; they never launch QC.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from rph_core.utils import qc_jobs
from rph_core.utils.qc_models import NEBJobSpec, QCJobSpec, SurfaceScanSpec
from rph_core.v5 import contracts
from rph_core.v5.planning import executor as executor_module

REPO_ROOT = Path(__file__).resolve().parents[1]
V5_ROOT = REPO_ROOT / "rph_core" / "v5"
PLANNING_ROOT = V5_ROOT / "planning"

#: Spec classes whose ``charge``/``multiplicity`` default to 0/1 (V4 legacy).
_SELF_DEFAULTING_SPECS = ("QCJobSpec", "NEBJobSpec", "SurfaceScanSpec")


def _v5_sources() -> list[tuple[Path, ast.Module]]:
    parsed: list[tuple[Path, ast.Module]] = []
    for path in sorted(V5_ROOT.rglob("*.py")):
        parsed.append((path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))))
    return parsed


def _planning_sources() -> list[tuple[Path, ast.Module]]:
    parsed: list[tuple[Path, ast.Module]] = []
    for path in sorted(PLANNING_ROOT.rglob("*.py")):
        parsed.append((path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))))
    return parsed


def _numeric_or_default(node: ast.AST) -> bool:
    """True if ``node`` contains an ``x or 0`` / ``x or 1`` expression."""

    for child in ast.walk(node):
        if not isinstance(child, ast.BoolOp) or not isinstance(child.op, ast.Or):
            continue
        for value in child.values:
            if isinstance(value, ast.Constant) and type(value.value) is int and value.value in (0, 1):
                return True
    return False


def _explicit_identity_keywords(keywords: list[ast.keyword]) -> bool:
    """True when charge/multiplicity are explicit (directly or via a helper spread)."""

    present = {keyword.arg for keyword in keywords if keyword.arg}
    if {"charge", "multiplicity"} <= present:
        return True
    # ``**_outcome_identity(obligation)`` is explicit by construction: the helper
    # resolves both fields and raises identity_unresolved otherwise.
    return any(
        keyword.arg is None
        and isinstance(keyword.value, ast.Call)
        and isinstance(keyword.value.func, ast.Name)
        and keyword.value.func.id in {"_outcome_identity", "_resolved_identity"}
        for keyword in keywords
    )


def test_v5_spec_constructions_pass_identity_explicitly() -> None:
    violations: list[str] = []
    for path, tree in _v5_sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id not in _SELF_DEFAULTING_SPECS:
                continue
            if not _explicit_identity_keywords(node.keywords):
                violations.append(
                    f"{path.relative_to(REPO_ROOT)}:{node.lineno} {node.func.id} "
                    "relies on the spec-class identity defaults"
                )
    assert violations == [], violations


def test_v5_irc_calls_pass_charge_and_spin_explicitly() -> None:
    violations: list[str] = []
    for path, tree in _v5_sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr != "run_irc":
                continue
            keywords = {keyword.arg for keyword in node.keywords if keyword.arg}
            missing = {"charge", "spin"} - keywords
            if missing:
                violations.append(
                    f"{path.relative_to(REPO_ROOT)}:{node.lineno} qc_jobs.run_irc "
                    f"relies on defaults for {sorted(missing)}"
                )
    assert violations == [], violations


def test_planning_has_no_numeric_identity_defaults() -> None:
    violations: list[str] = []
    for path, tree in _planning_sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if (
                        keyword.arg in {"charge", "multiplicity", "spin"}
                        and keyword.value is not None
                        and _numeric_or_default(keyword.value)
                    ):
                        violations.append(
                            f"{path.relative_to(REPO_ROOT)}:{node.lineno} keyword "
                            f"{keyword.arg} uses an or-0/1 fallback"
                        )
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value in {"charge", "multiplicity", "spin"}
                        and _numeric_or_default(value)
                    ):
                        violations.append(
                            f"{path.relative_to(REPO_ROOT)}:{node.lineno} dict key "
                            f"{key.value!r} uses an or-0/1 fallback"
                        )
    assert violations == [], violations


def test_qc_models_defaults_remain_for_the_v4_path() -> None:
    # A4 explicitly keeps these defaults for V4; the V5 side must never use them.
    assert QCJobSpec(engine="orca", task="sp", method="m").charge == 0
    assert QCJobSpec(engine="orca", task="sp", method="m").multiplicity == 1
    assert NEBJobSpec().charge == 0
    assert NEBJobSpec().multiplicity == 1
    assert SurfaceScanSpec(method="m").charge == 0
    assert SurfaceScanSpec(method="m").multiplicity == 1
    run_irc_signature = inspect.signature(qc_jobs.run_irc)
    assert run_irc_signature.parameters["charge"].default == 0
    assert run_irc_signature.parameters["spin"].default == 1


def test_a4_spec_helper_never_returns_a_default() -> None:
    base = {"obligation_id": "ob-guard", "job_key": "guard", "job_options": {}}
    for charge, multiplicity in ((None, 1), (0, None), (None, None), ("0", None)):
        with pytest.raises(executor_module.IdentityUnresolved):
            executor_module._resolved_identity(
                dict(base, charge=charge, multiplicity=multiplicity)
            )
    with pytest.raises(executor_module.IdentityUnresolved):
        executor_module._resolved_identity(dict(base, charge=0, multiplicity=0))
    assert executor_module._resolved_identity(dict(base, charge=-1, multiplicity=2)) == (-1, 2)


def test_identity_errors_are_distinct_layers() -> None:
    # D-019: identity_unresolved is a planning-layer exception, identity_conflict
    # is a contracts.ContractError subclass raised by the validation layer.
    assert issubclass(executor_module.IdentityUnresolved, executor_module.ExecutionError)
    assert not issubclass(executor_module.IdentityUnresolved, contracts.ContractError)
    assert executor_module.IdentityUnresolved.code == "identity_unresolved"
    assert issubclass(contracts.IdentityConflict, contracts.ContractError)
    assert contracts.IdentityConflict.code == "identity_conflict"
