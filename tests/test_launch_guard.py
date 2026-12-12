"""D-5 launch-permit tests: RPH compute brake (plan sections 1.7 / 11.1 / 13).

The tests have three layers:

* **Guard semantics** -- no permit / kind mismatch / site mismatch /
  context exit are all hard failures, and there is no environment-variable or
  test-mode bypass.
* **D-5 per launch site** -- every site registered in
  :data:`rph_core.utils.launch_guard.EXPECTED_LAUNCH_SITES` raises
  ``LaunchForbidden`` without a permit and passes the guard with a permit.
* **Static registry scan** -- every real ``subprocess`` call site in the RPH
  source tree must be registered and must call ``require_launch_permit`` with
  the registered site/kind *before* the subprocess call.  Any unregistered
  ``subprocess`` call makes the suite fail.  Negative controls pin the scanner
  itself.
* **Signing-site enforcement** -- ``mint_qc_permit`` may only be called by
  ``rph_core/v5/planning/executor.py`` (real dispatch) and
  ``mint_postprocess_permit`` only by ``rph_features/fields.py`` (field
  generator); definitions live only in ``launch_guard.py``.  Off-site mints are
  violations even with a registered site, and there is no environment-variable,
  test-mode or empty-site bypass (plan section 11.1, D-5).

The scanner ignores ``tests/`` (test code is not shipped compute code) and
exempts ``rph_core/utils/notify.py``, which is notification rather than compute
(design section 11.1).
"""

from __future__ import annotations

import ast
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Iterator

import pytest

from rph_core.steps.conformer_search import xtb_thermo
from rph_core.utils import (
    avgflow_interface,
    gsm_interface,
    isostat_runner,
    multiwfn_runner,
    orca_interface,
    qc_interface,
    qc_jobs,
    xtb_runner,
)
from rph_core.utils.launch_guard import (
    EXPECTED_LAUNCH_SITES,
    POSTPROCESS,
    POSTPROCESS_LAUNCH_SITES,
    QC,
    QC_LAUNCH_SITES,
    LaunchForbidden,
    active_launch_permits,
    mint_postprocess_permit,
    mint_qc_permit,
    require_launch_permit,
)
from rph_core.utils.thermo import shermo as shermo_module
from rph_core.utils.thermo.options import ShermoOptions

REPO_ROOT = Path(__file__).resolve().parents[1]
# ``rph_service`` is scanned since 2026-12-10: ComputePort must never gain a launch site of
# its own (review finding F3 -- the service package used to sit outside the scan).
SOURCE_DIRS = ("rph_core", "rph_features", "rph_ml", "rph_service", "bin", "scripts")
#: Notification code, not compute: design section 11.1 says notify has no permit.
EXEMPT_SUBPROCESS_FILES = {"rph_core/utils/notify.py"}
SUBPROCESS_METHODS = {
    "run",
    "Popen",
    "call",
    "check_call",
    "check_output",
    "getoutput",
    "getstatusoutput",
}
GUARD_NAME = "require_launch_permit"
MINT_NAMES = {"mint_qc_permit", "mint_postprocess_permit"}
LAUNCH_GUARD_REL = "rph_core/utils/launch_guard.py"
EXECUTOR_REL = "rph_core/v5/planning/executor.py"

#: The design-document section 1.7 inventory, pinned so a registry edit cannot
#: silently drop a launch site.
EXPECTED_SITE_REGISTRY = {
    # Direct external-program launchers (QC compute).
    "utils.orca_interface.ORCAInterface._execute_orca_process": QC,
    "utils.orca_interface.ORCAInterface._run_orca_no_timeout": QC,
    "utils.qc_interface.GaussianRunner.run": QC,
    "utils.qc_interface.CRESTInterface.run_conformer_search": QC,
    "utils.qc_interface.CRESTInterface.run_batch_optimization": QC,
    "utils.qc_interface.try_formchk": QC,
    "utils.qc_interface.GaussianInterface.optimize": QC,
    "utils.qc_interface.GaussianInterface.constrained_optimize": QC,
    "utils.xtb_runner.XTBRunner.optimize": QC,
    "utils.xtb_runner.XTBRunner._run_command": QC,
    "utils.xtb_runner.XTBRunner.single_point": QC,
    "steps.conformer_search.xtb_thermo.run_xtb_enso": QC,
    # V5.1 compute chain merged from main (L4 generation / refinement).
    "utils.qc_interface.CRESTInterface.run_conformer_ensemble": QC,
    "utils.qc_jobs.run_crest_ensemble": QC,
    "utils.avgflow_interface.generate_raw_ensemble": QC,
    "utils.gsm_interface._run_process": QC,
    # Post-processing tools.
    "utils.multiwfn_runner.MultiwfnRunner._get_multiwfn_version": POSTPROCESS,
    "utils.multiwfn_runner.MultiwfnRunner._run_multiwfn_script": POSTPROCESS,
    "utils.isostat_runner.run_isostat": POSTPROCESS,
    "utils.thermo.shermo.run_shermo_record": POSTPROCESS,
}


# ---------------------------------------------------------------------------
# Source scanning helpers (shared by the registry scan and its negative tests)
# ---------------------------------------------------------------------------
def _parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _module_dotted(rel_path: str) -> str:
    """Dotted module id: relative to ``rph_core`` for core files, else repo root."""

    parts = list(Path(rel_path).parts)
    if parts and parts[0] == "rph_core":
        parts = parts[1:]
    if not parts:
        return "rph_core"
    name = parts[-1]
    if name.endswith(".py"):
        name = name[: -len(".py")]
    parts = parts[:-1] + [name]
    return ".".join(part for part in parts if part and part != "__init__")


def _qualified_chain(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> list[ast.AST]:
    """Enclosing class/function definitions, outermost first."""

    chain: list[ast.AST] = []
    current = parents.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            chain.append(current)
        current = parents.get(current)
    chain.reverse()
    return chain


def _innermost_function(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST | None:
    current = parents.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return current
        current = parents.get(current)
    return None


def _scope_nodes(function_node: ast.AST) -> Iterator[ast.AST]:
    """Nodes in this function's own scope (nested functions/classes excluded)."""

    stack = [function_node]
    while stack:
        node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                continue
            yield child
            stack.append(child)


def _literal_arg(call: ast.Call, index: int, keyword: str) -> Any:
    if len(call.args) > index and isinstance(call.args[index], ast.Constant):
        return call.args[index].value
    for item in call.keywords:
        if item.arg == keyword and isinstance(item.value, ast.Constant):
            return item.value.value
    return None


def _match_registered_site(
    module: str, call: ast.Call, parents: dict[ast.AST, ast.AST], registry: dict[str, str]
) -> str | None:
    names: list[str] = []
    for node in _qualified_chain(call, parents):
        names.append(node.name)
        candidate = module + "." + ".".join(names)
        if candidate in registry:
            return candidate
    return None


def _scan_source_text(
    origin: str, text: str, registry: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Return ``(violations, matched_sites)`` for one source file."""

    violations: list[str] = []
    matched: list[str] = []
    rel = Path(origin).as_posix()
    exempt = rel in EXEMPT_SUBPROCESS_FILES
    try:
        tree = ast.parse(text, filename=origin)
    except SyntaxError as exc:  # pragma: no cover - defensive
        return [f"{origin}: could not parse source: {exc}"], matched

    if any(
        isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "subprocess"
        for node in ast.walk(tree)
    ):
        violations.append(
            f"{origin}: 'from subprocess import ...' is banned; import subprocess and "
            "route the call through require_launch_permit"
        )

    parents = _parent_map(tree)
    module = _module_dotted(origin)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or not isinstance(func.value, ast.Name):
            continue
        owner, attr = func.value.id, func.attr
        is_subprocess = owner == "subprocess" and attr in SUBPROCESS_METHODS
        is_os_launch = owner == "os" and attr in {"system", "popen"}
        if not (is_subprocess or is_os_launch):
            continue
        site = _match_registered_site(module, node, parents, registry)
        if site is None:
            if not exempt:
                violations.append(
                    f"{origin}:{node.lineno}: unregistered {owner}.{attr} call site "
                    "(add it to launch_guard.EXPECTED_LAUNCH_SITES with a permit guard)"
                )
            continue
        matched.append(site)
        function = _innermost_function(node, parents)
        if function is None:
            violations.append(f"{origin}:{node.lineno}: {site} subprocess call is not inside a function")
            continue
        guards = [
            call
            for call in _scope_nodes(function)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == GUARD_NAME
        ]
        before = [guard for guard in guards if guard.lineno < node.lineno]
        if not before:
            violations.append(
                f"{origin}:{node.lineno}: launch site {site} has no {GUARD_NAME}() call "
                f"before its subprocess call inside {function.name}()"
            )
            continue
        guard = max(before, key=lambda item: item.lineno)
        guard_site = _literal_arg(guard, 0, "site")
        guard_kind = _literal_arg(guard, 1, "kind")
        if guard_site != site:
            violations.append(
                f"{origin}:{guard.lineno}: guard site {guard_site!r} does not match "
                f"registered site {site!r}"
            )
        elif guard_kind != registry[site]:
            violations.append(
                f"{origin}:{guard.lineno}: guard kind {guard_kind!r} does not match "
                f"registered kind {registry[site]!r} for site {site!r}"
            )
    return violations, matched


def _scan_entries(
    entries: Iterable[tuple[str, str]], registry: dict[str, str] | None = None
) -> tuple[list[str], list[str]]:
    violations: list[str] = []
    matched: list[str] = []
    target = EXPECTED_LAUNCH_SITES if registry is None else registry
    for origin, text in entries:
        file_violations, file_matched = _scan_source_text(origin, text, target)
        violations.extend(file_violations)
        matched.extend(file_matched)
    return violations, matched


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
    # ``utf-8-sig`` mirrors the Python tokenizer: a UTF-8 BOM is legal source
    # encoding, so it must not make the static scan report a parse violation.
    return path.read_bytes().decode("utf-8-sig", errors="replace")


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


def _scan_repository() -> tuple[list[str], list[str]]:
    return _scan_entries(_iter_repo_sources())


# ---------------------------------------------------------------------------
# Guard semantics
# ---------------------------------------------------------------------------
def _permit_fields(site: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "site": site,
        "run_id": "run-1",
        "obligation_id": "ob-1",
        "job_key": "job-1",
        "attempt": 1,
        "execution_mode": "real",
    }
    fields.update(overrides)
    return fields


def test_registry_is_pinned_to_design_section_1_7() -> None:
    assert EXPECTED_LAUNCH_SITES == EXPECTED_SITE_REGISTRY
    assert len(QC_LAUNCH_SITES) == 16
    assert len(POSTPROCESS_LAUNCH_SITES) == 4
    assert set(QC_LAUNCH_SITES) | set(POSTPROCESS_LAUNCH_SITES) == set(EXPECTED_LAUNCH_SITES)
    assert "rph_core.utils.notify" not in EXPECTED_LAUNCH_SITES


def test_require_launch_permit_without_permit_raises() -> None:
    with pytest.raises(LaunchForbidden):
        require_launch_permit("utils.qc_interface.try_formchk", QC)


def test_mint_qc_permit_allows_registered_site() -> None:
    site = "utils.qc_interface.try_formchk"
    with mint_qc_permit(**_permit_fields(site)) as permit:
        assert permit["kind"] == QC
        assert permit["site"] == site
        resolved = require_launch_permit(site, QC)
        assert resolved["site"] == site
        # A copy is returned: mutating it must not corrupt the active permit.
        resolved["run_id"] = "tampered"
        assert require_launch_permit(site, QC)["run_id"] == "run-1"


def test_leaving_context_revokes_permit() -> None:
    site = "utils.qc_interface.try_formchk"
    with mint_qc_permit(**_permit_fields(site)):
        require_launch_permit(site, QC)
    with pytest.raises(LaunchForbidden):
        require_launch_permit(site, QC)


def test_kind_mismatch_is_rejected() -> None:
    site = "utils.qc_interface.try_formchk"
    with mint_qc_permit(**_permit_fields(site)):
        with pytest.raises(LaunchForbidden):
            require_launch_permit(site, POSTPROCESS)


def test_site_mismatch_is_rejected() -> None:
    with mint_qc_permit(**_permit_fields("utils.qc_interface.try_formchk")):
        with pytest.raises(LaunchForbidden):
            require_launch_permit("utils.qc_interface.GaussianRunner.run", QC)


def test_minting_unknown_or_mismatched_site_is_rejected() -> None:
    with pytest.raises(ValueError):
        with mint_qc_permit(**_permit_fields("utils.qc_interface.not_a_real_site")):
            pass
    # A postprocess site cannot hold a qc permit.
    with pytest.raises(ValueError):
        with mint_qc_permit(**_permit_fields("utils.isostat_runner.run_isostat")):
            pass
    # ... and a qc site cannot hold a postprocess permit.
    with pytest.raises(ValueError):
        with mint_postprocess_permit(**_permit_fields("utils.qc_interface.try_formchk")):
            pass


def test_mint_rejects_bad_fields() -> None:
    site = "utils.qc_interface.try_formchk"
    with pytest.raises(TypeError):
        with mint_qc_permit(**_permit_fields(site, unexpected="x")):
            pass
    with pytest.raises(TypeError):
        fields = _permit_fields(site)
        del fields["run_id"]
        with mint_qc_permit(**fields):
            pass
    with pytest.raises(ValueError):
        with mint_qc_permit(**_permit_fields(site, attempt=0)):
            pass
    with pytest.raises(ValueError):
        empty_site = _permit_fields(site)
        empty_site["site"] = "   "
        with mint_qc_permit(**empty_site):
            pass


def test_empty_site_cannot_bypass_the_guard() -> None:
    with pytest.raises(ValueError):
        require_launch_permit("", QC)
    with pytest.raises(ValueError):
        require_launch_permit("   ", QC)


def test_environment_variables_cannot_bypass(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "RPH_LAUNCH_PERMIT",
        "RPH_ALLOW_LAUNCH",
        "RPH_SKIP_LAUNCH_GUARD",
        "PYTEST_CURRENT_TEST",
    ):
        monkeypatch.setenv(name, "1")
    with pytest.raises(LaunchForbidden):
        require_launch_permit("utils.qc_interface.try_formchk", QC)
    with pytest.raises(LaunchForbidden):
        qc_interface.try_formchk(Path("does-not-matter.chk"))


def test_launch_guard_source_has_no_bypass_hooks() -> None:
    source = (REPO_ROOT / LAUNCH_GUARD_REL).read_text(encoding="utf-8")
    forbidden_tokens = (
        "os.environ",
        "os.getenv",
        "getenv(",
        "PYTEST_CURRENT_TEST",
        "sys.argv",
        "RPH_ALLOW",
        "RPH_LAUNCH",
        "allow_launch",
        "test_mode_bypass",
    )
    hits = [token for token in forbidden_tokens if token in source]
    assert hits == [], f"launch_guard.py must not implement bypass hooks: {hits}"


# ---------------------------------------------------------------------------
# D-5: per launch-site behaviour
# ---------------------------------------------------------------------------
class _SubprocessReached(RuntimeError):
    """Sentinel: the test reached a real subprocess call."""


@pytest.fixture()
def block_real_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args: Any, **kwargs: Any) -> None:
        raise _SubprocessReached("test reached a real subprocess launch")

    monkeypatch.setattr(subprocess, "run", _blocked)
    monkeypatch.setattr(subprocess, "Popen", _blocked)


def _call_execute_orca_process(work: Path) -> Any:
    interface = object.__new__(orca_interface.ORCAInterface)
    return interface._execute_orca_process(
        cmd=["/bin/true"],
        cwd=work,
        out_file=work / "orca.out",
        env={},
        timeout=None,
    )


def _call_run_orca_no_timeout(work: Path) -> Any:
    interface = object.__new__(orca_interface.ORCAInterface)
    interface.orca_binary = None
    return interface._run_orca_no_timeout(work / "job.inp", work)


def _call_gaussian_runner_run(work: Path) -> Any:
    sandbox = work / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    return qc_interface.GaussianRunner.run(sandbox, "! B3LYP/def2-SVP\n", timeout=1)


def _call_crest_conformer_search(work: Path) -> Any:
    crest = object.__new__(qc_interface.CRESTInterface)
    crest.crest_cmd = None
    return crest.run_conformer_search(work / "input.xyz", work / "out")


def _call_crest_batch_optimization(work: Path) -> Any:
    crest = object.__new__(qc_interface.CRESTInterface)
    crest.crest_cmd = None
    return crest.run_batch_optimization(work / "ensemble.xyz", work / "out")


def _call_try_formchk(work: Path) -> Any:
    return qc_interface.try_formchk(work / "missing.chk")


def _call_gaussian_optimize(work: Path) -> Any:
    interface = qc_interface.GaussianInterface(config={})
    return interface.optimize(
        work / "geometry.xyz", work / "gout", route="B3LYP/def2-SVP", timeout=1
    )


def _call_gaussian_constrained_optimize(work: Path) -> Any:
    interface = qc_interface.GaussianInterface(config={})
    return interface.constrained_optimize(
        work / "geometry.xyz", work / "gout_constrained", frozen_indices=[0]
    )


def _call_xtb_optimize(work: Path) -> Any:
    runner = object.__new__(xtb_runner.XTBRunner)
    return runner.optimize(work / "missing.xyz")


def _call_xtb_run_command(work: Path) -> Any:
    runner = object.__new__(xtb_runner.XTBRunner)
    runner.work_dir = work
    return runner._run_command(["/bin/true"])


def _call_run_xtb_enso(work: Path) -> Any:
    return xtb_thermo.run_xtb_enso(work / "xtb", work / "coord", work / "enso")


def _call_crest_conformer_ensemble(work: Path) -> Any:
    crest = object.__new__(qc_interface.CRESTInterface)
    crest.crest_cmd = None
    return crest.run_conformer_ensemble(work / "input.xyz", work / "out")


def _call_run_crest_ensemble(work: Path) -> Any:
    conformers = [
        {"conf_id": "conf_0000", "symbols": ("C",), "coords": ((0.0, 0.0, 0.0),)}
    ]
    return qc_jobs.run_crest_ensemble(
        conformers,
        directory=work / "crest_ensemble",
        config={
            "executables": {
                "crest": {"path": sys.executable},
                "xtb": {"path": sys.executable},
            }
        },
    )


def _call_xtb_single_point(work: Path) -> Any:
    runner = object.__new__(xtb_runner.XTBRunner)
    return runner.single_point(work / "missing.xyz")


def _call_avgflow_generate_raw_ensemble(work: Path) -> Any:
    work.mkdir(parents=True, exist_ok=True)
    repo = work / "avgflow_repo"
    repo.mkdir(exist_ok=True)
    checkpoint = work / "avgflow.ckpt"
    checkpoint.write_text("checkpoint", encoding="utf-8")
    config = {
        "v5": {
            "avgflow": {
                "enabled": True,
                "repo": str(repo),
                "python": sys.executable,
                "checkpoint": str(checkpoint),
                "max_atoms_exclusive": 1000,
            }
        }
    }
    return avgflow_interface.generate_raw_ensemble(
        species={"species_id": "sp-1", "mapped_smiles": "CCO"},
        obligation={"run_id": "run-1", "obligation_id": "ob-1"},
        options={"parameters": {"target_accepted": 1}},
        directory=work / "avgflow_generation",
        config=config,
    )


def _call_gsm_run_process(work: Path) -> Any:
    return gsm_interface._run_process(
        ["/bin/true"], directory=work, log_path=work / "gsm.log", timeout=5, threads=1
    )


def _call_multiwfn_version(work: Path) -> Any:
    runner = object.__new__(multiwfn_runner.MultiwfnRunner)
    runner.multiwfn_path = "Multiwfn"
    return runner._get_multiwfn_version()


def _call_multiwfn_script(work: Path) -> Any:
    runner = object.__new__(multiwfn_runner.MultiwfnRunner)
    runner.multiwfn_path = "Multiwfn"
    runner.timeout_sec = 5
    return runner._run_multiwfn_script(work / "input.fchk", "1\n")


def _call_run_isostat(work: Path) -> Any:
    return isostat_runner.run_isostat(
        work / "isostat",
        work / "input.xyz",
        work / "out",
        2.0,
        2.0,
        298.15,
        1,
        5.0,
    )


def _call_run_shermo(work: Path) -> Any:
    return shermo_module.run_shermo_record(
        work / "shermo", work / "freq.log", 0.0, work / "thermo.sum", ShermoOptions()
    )


CALL_SITES = {
    "utils.orca_interface.ORCAInterface._execute_orca_process": _call_execute_orca_process,
    "utils.orca_interface.ORCAInterface._run_orca_no_timeout": _call_run_orca_no_timeout,
    "utils.qc_interface.GaussianRunner.run": _call_gaussian_runner_run,
    "utils.qc_interface.CRESTInterface.run_conformer_search": _call_crest_conformer_search,
    "utils.qc_interface.CRESTInterface.run_batch_optimization": _call_crest_batch_optimization,
    "utils.qc_interface.try_formchk": _call_try_formchk,
    "utils.qc_interface.GaussianInterface.optimize": _call_gaussian_optimize,
    "utils.qc_interface.GaussianInterface.constrained_optimize": _call_gaussian_constrained_optimize,
    "utils.xtb_runner.XTBRunner.optimize": _call_xtb_optimize,
    "utils.xtb_runner.XTBRunner._run_command": _call_xtb_run_command,
    "utils.xtb_runner.XTBRunner.single_point": _call_xtb_single_point,
    "steps.conformer_search.xtb_thermo.run_xtb_enso": _call_run_xtb_enso,
    "utils.qc_interface.CRESTInterface.run_conformer_ensemble": _call_crest_conformer_ensemble,
    "utils.qc_jobs.run_crest_ensemble": _call_run_crest_ensemble,
    "utils.avgflow_interface.generate_raw_ensemble": _call_avgflow_generate_raw_ensemble,
    "utils.gsm_interface._run_process": _call_gsm_run_process,
    "utils.multiwfn_runner.MultiwfnRunner._get_multiwfn_version": _call_multiwfn_version,
    "utils.multiwfn_runner.MultiwfnRunner._run_multiwfn_script": _call_multiwfn_script,
    "utils.isostat_runner.run_isostat": _call_run_isostat,
    "utils.thermo.shermo.run_shermo_record": _call_run_shermo,
}


def test_call_table_covers_every_registered_site() -> None:
    assert set(CALL_SITES) == set(EXPECTED_LAUNCH_SITES)


def test_every_registered_site_requires_permit(
    tmp_path: Path, block_real_subprocess: None
) -> None:
    """D-5: no permit at any registered launch site -> LaunchForbidden."""

    failures: list[str] = []
    for index, site in enumerate(EXPECTED_LAUNCH_SITES):
        work = tmp_path / f"site-{index}"
        work.mkdir()
        try:
            CALL_SITES[site](work)
        except LaunchForbidden:
            continue
        except Exception as exc:  # noqa: BLE001 - report the wrong failure mode
            failures.append(f"{site}: raised {type(exc).__name__} instead of LaunchForbidden: {exc}")
            continue
        failures.append(f"{site}: returned without a permit (guard missing?)")
    assert failures == []


@pytest.mark.parametrize("site", sorted(EXPECTED_LAUNCH_SITES))
def test_registered_site_allows_matching_permit(
    site: str, tmp_path: Path, block_real_subprocess: None
) -> None:
    """A permit for the exact site/kind lets the launch site reach subprocess."""

    work = tmp_path / "site"
    work.mkdir()
    fields = _permit_fields(site)
    mint = mint_qc_permit if EXPECTED_LAUNCH_SITES[site] == QC else mint_postprocess_permit
    with mint(**fields):
        try:
            CALL_SITES[site](work)
        except LaunchForbidden as exc:  # pragma: no cover - failure path
            pytest.fail(f"{site} rejected a valid permit: {exc}")
        except Exception:  # noqa: BLE001 - the point is only "guard passed"
            pass


@pytest.mark.parametrize("site", sorted(EXPECTED_LAUNCH_SITES))
def test_registered_site_rejects_wrong_kind(site: str) -> None:
    kind = EXPECTED_LAUNCH_SITES[site]
    wrong_mint = mint_postprocess_permit if kind == QC else mint_qc_permit
    # Minting the wrong kind for this site is refused outright ...
    with pytest.raises(ValueError):
        with wrong_mint(**_permit_fields(site)):
            pass
    # ... and a valid permit for a different site does not cover this one.
    other_site = next(item for item in EXPECTED_LAUNCH_SITES if item != site)
    other_kind = EXPECTED_LAUNCH_SITES[other_site]
    other_mint = mint_qc_permit if other_kind == QC else mint_postprocess_permit
    with other_mint(**_permit_fields(other_site)):
        with pytest.raises(LaunchForbidden):
            require_launch_permit(site, kind)


# ---------------------------------------------------------------------------
# Static registry scan (D-5, second half: unregistered subprocess -> fail)
# ---------------------------------------------------------------------------
def test_static_scan_finds_every_site_and_no_violations() -> None:
    violations, matched = _scan_repository()
    assert violations == []
    counts = Counter(matched)
    missing = set(EXPECTED_LAUNCH_SITES) - set(counts)
    assert missing == set(), f"registered sites not found in source: {sorted(missing)}"
    duplicated = {site: count for site, count in counts.items() if count != 1}
    assert duplicated == {}, f"registered site appears more than once: {duplicated}"


def _scan_synthetic(body: str, registry: dict[str, str] | None = None):
    target = {"utils.synthetic.run": QC} if registry is None else registry
    return _scan_entries([("rph_core/utils/synthetic.py", body)], registry=target)


def test_scanner_flags_unregistered_subprocess_call() -> None:
    violations, _ = _scan_synthetic(
        "import subprocess\n"
        "def run():\n"
        "    return subprocess.run(['tool'])\n",
        registry={},
    )
    assert any("unregistered" in item for item in violations), violations


def test_scanner_flags_missing_guard() -> None:
    violations, matched = _scan_synthetic(
        "import subprocess\n"
        "def run():\n"
        "    return subprocess.run(['tool'])\n"
    )
    assert matched == ["utils.synthetic.run"]
    assert any("has no require_launch_permit()" in item for item in violations), violations


def test_scanner_flags_guard_after_subprocess_call() -> None:
    violations, _ = _scan_synthetic(
        "import subprocess\n"
        "from rph_core.utils.launch_guard import require_launch_permit\n"
        "def run():\n"
        "    result = subprocess.run(['tool'])\n"
        "    require_launch_permit('utils.synthetic.run', 'qc')\n"
        "    return result\n"
    )
    assert any("has no require_launch_permit()" in item for item in violations), violations


def test_scanner_flags_wrong_site_in_guard() -> None:
    violations, _ = _scan_synthetic(
        "import subprocess\n"
        "from rph_core.utils.launch_guard import require_launch_permit\n"
        "def run():\n"
        "    require_launch_permit('utils.other.run', 'qc')\n"
        "    return subprocess.run(['tool'])\n"
    )
    assert any("does not match registered site" in item for item in violations), violations


def test_scanner_flags_wrong_kind_in_guard() -> None:
    violations, _ = _scan_synthetic(
        "import subprocess\n"
        "from rph_core.utils.launch_guard import require_launch_permit\n"
        "def run():\n"
        "    require_launch_permit('utils.synthetic.run', 'postprocess')\n"
        "    return subprocess.run(['tool'])\n"
    )
    assert any("does not match registered kind" in item for item in violations), violations


def test_scanner_flags_direct_subprocess_import_and_os_launch() -> None:
    violations, _ = _scan_synthetic("from subprocess import run\n", registry={})
    assert any("from subprocess import" in item for item in violations), violations
    violations, _ = _scan_synthetic(
        "import os\n"
        "def run():\n"
        "    return os.system('tool')\n",
        registry={},
    )
    assert any("unregistered os.system" in item for item in violations), violations


def test_notify_is_explicitly_exempt() -> None:
    source = (REPO_ROOT / "rph_core/utils/notify.py").read_text(encoding="utf-8")
    assert "subprocess.run" in source
    violations, matched = _scan_entries(
        [("rph_core/utils/notify.py", source)]
    )
    assert violations == []
    assert matched == []


# ---------------------------------------------------------------------------
# Signing-site enforcement: qc permits only from RealExecutor, postprocess
# permits only from the field generator (plan section 11.1, D-5)
# ---------------------------------------------------------------------------
FIELDS_REL = "rph_features/fields.py"

#: The single authorized signing site per permit kind.  Any other source file
#: calling a minter is a violation, not an allowed extension point.
AUTHORIZED_MINT_SITES: dict[str, str] = {
    "mint_qc_permit": EXECUTOR_REL,
    "mint_postprocess_permit": FIELDS_REL,
}


def _mint_call_names(func: ast.expr) -> set[str]:
    """Return the mint-function names called through ``func`` (Name/Attribute)."""

    names: set[str] = set()
    if isinstance(func, ast.Name):
        names.add(func.id)
    elif isinstance(func, ast.Attribute):
        names.add(func.attr)
    return names & MINT_NAMES


def _scan_mint_sites(
    entries: Iterable[tuple[str, str]],
) -> tuple[set[str], dict[str, set[str]]]:
    """Return mint definitions and ``{origin: {mint names called}}``."""

    definitions: set[str] = set()
    calls: dict[str, set[str]] = {}
    for origin, text in entries:
        try:
            tree = ast.parse(text, filename=origin)
        except SyntaxError:  # pragma: no cover - defensive
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in MINT_NAMES
            ):
                definitions.add(origin)
            if isinstance(node, ast.Call):
                names = _mint_call_names(node.func)
                if names:
                    calls.setdefault(origin, set()).update(names)
    return definitions, calls


def _mint_violations(entries: Iterable[tuple[str, str]]) -> list[str]:
    """Return signing-site violations of ``mint_*_permit`` (D-5 semantics).

    The only authorized signing site of ``mint_qc_permit`` is
    ``rph_core/v5/planning/executor.py`` (real dispatch) and the only authorized
    signing site of ``mint_postprocess_permit`` is the field generator
    (``rph_features/fields.py``).  Definitions are allowed only in
    ``launch_guard.py``.  There is intentionally no allow-list beyond this and
    no way to widen it through configuration.
    """

    definitions, calls = _scan_mint_sites(entries)
    violations = [
        f"{origin} defines a mint function (only launch_guard.py may)"
        for origin in sorted(definitions)
        if origin != LAUNCH_GUARD_REL
    ]
    for origin in sorted(calls):
        for name in sorted(calls[origin]):
            expected = AUTHORIZED_MINT_SITES[name]
            if origin != expected:
                violations.append(f"{origin} calls {name} (authorized: {expected})")
    return violations


def test_mint_functions_defined_only_in_launch_guard() -> None:
    definitions, _ = _scan_mint_sites(_iter_repo_sources())
    assert definitions == {LAUNCH_GUARD_REL}


def test_mint_call_sites_have_exactly_one_authorized_signer_per_kind() -> None:
    _, calls = _scan_mint_sites(_iter_repo_sources())
    assert calls == {
        EXECUTOR_REL: {"mint_qc_permit"},
        FIELDS_REL: {"mint_postprocess_permit"},
    }, f"unexpected mint call sites: { {key: sorted(value) for key, value in calls.items()} }"


def test_qc_mint_is_executor_only_and_postprocess_mint_is_field_only() -> None:
    _, calls = _scan_mint_sites(_iter_repo_sources())
    for origin, names in calls.items():
        for name in names:
            assert origin == AUTHORIZED_MINT_SITES[name], (origin, name)
    assert "mint_qc_permit" not in calls.get(FIELDS_REL, set())
    assert "mint_postprocess_permit" not in calls.get(EXECUTOR_REL, set())
    # The repository scan must not pass vacuously.
    assert _mint_violations(_iter_repo_sources()) == []


def test_mint_direction_negative_controls() -> None:
    """Off-site mints (or swapped kinds) must be flagged by the scanner."""

    illegal_postprocess = (
        EXECUTOR_REL,
        "from rph_core.utils.launch_guard import mint_postprocess_permit\n"
        "with mint_postprocess_permit(site='x'):\n"
        "    pass\n",
    )
    illegal_qc = (
        FIELDS_REL,
        "import rph_core.utils.launch_guard as g\n"
        "with g.mint_qc_permit(site='x'):\n"
        "    pass\n",
    )
    unauthorized = (
        "rph_core/utils/random_module.py",
        "from rph_core.utils import launch_guard\n"
        "launch_guard.mint_postprocess_permit(site='utils.isostat_runner.run_isostat')\n",
    )
    violations = _mint_violations([illegal_postprocess, illegal_qc, unauthorized])
    assert any("executor.py calls mint_postprocess_permit" in item for item in violations)
    assert any("fields.py calls mint_qc_permit" in item for item in violations)
    assert any("random_module.py calls mint_postprocess_permit" in item for item in violations)
    # The same scanner accepts the authorized pairs.
    assert _mint_violations(
        [
            (
                EXECUTOR_REL,
                "from rph_core.utils.launch_guard import mint_qc_permit\n"
                "mint_qc_permit(site='utils.qc_interface.try_formchk')\n",
            ),
            (
                FIELDS_REL,
                "import rph_core.utils.launch_guard as g\n"
                "g.mint_postprocess_permit(site='utils.isostat_runner.run_isostat')\n",
            ),
        ]
    ) == []


# ---------------------------------------------------------------------------
# RealExecutor.execute is the only qc signing point, and only while executing
# ---------------------------------------------------------------------------
def _make_executor(tmp_path: Path):
    from rph_core.v5.planning import executor as executor_module

    graph = {"graph_id": "graph-test", "species": [], "steps": []}
    return executor_module.RealExecutor(
        graph=graph,
        config={},
        run_dir=tmp_path,
        run_id="run-test",
    ), executor_module


def _obligation() -> dict[str, Any]:
    return {
        "obligation_id": "ob-1",
        "job_key": "job-1",
        "level": "L2",
        "job_type": "single_point",
        "profile_id": "p",
        "role": "ts",
        # Rule A4 (R3-3): a real dispatch needs an explicit electronic state.
        # Only the test fixture gains the two fields; the guard assertions below
        # are unchanged.
        "charge": 0,
        "multiplicity": 1,
    }


def test_real_executor_mints_qc_permits_while_executing(tmp_path: Path) -> None:
    executor, executor_module = _make_executor(tmp_path)
    captured: dict[str, Any] = {}

    def fake_handler(obligation: dict[str, Any]):
        captured["permits"] = active_launch_permits()
        # A real launch site must be covered by the active permit stack.
        captured["launch_site_permit"] = require_launch_permit(
            "utils.orca_interface.ORCAInterface._execute_orca_process", QC
        )
        return executor_module.JobOutcome(
            status="done",
            job_type="single_point",
            level="L2",
            obligation_id="ob-1",
        )

    executor._run_single_point = fake_handler  # type: ignore[method-assign]
    outcome = executor.execute(_obligation(), attempt=2)

    assert outcome.status == "done"
    permits = captured["permits"]
    assert {permit["site"] for permit in permits} == set(QC_LAUNCH_SITES)
    assert all(permit["kind"] == QC for permit in permits)
    assert all(permit["execution_mode"] == "real" for permit in permits)
    assert all(permit["obligation_id"] == "ob-1" for permit in permits)
    assert all(permit["job_key"] == "job-1" for permit in permits)
    assert all(permit["attempt"] == 2 for permit in permits)
    assert all(permit["run_id"] == "run-test" for permit in permits)
    assert captured["launch_site_permit"]["site"] == (
        "utils.orca_interface.ORCAInterface._execute_orca_process"
    )
    # Permits are scoped to the execute() call and vanish afterwards.
    assert active_launch_permits() == ()


def test_real_executor_clears_permits_when_handler_raises(tmp_path: Path) -> None:
    executor, executor_module = _make_executor(tmp_path)

    def exploding_handler(obligation: dict[str, Any]):
        assert active_launch_permits() != ()
        raise RuntimeError("boom")

    executor._run_single_point = exploding_handler  # type: ignore[method-assign]
    outcome = executor.execute(_obligation())

    assert outcome.status == "failed"
    assert "boom" in (outcome.error or "")
    assert active_launch_permits() == ()


def test_dry_run_and_skeleton_paths_never_mint(tmp_path: Path) -> None:
    from rph_core.v5.planning import runner as runner_module

    obligation = {**_obligation(), "engine": "orca"}
    dry_run = runner_module._resolve_executor({"kind": "dry_run"})
    assert runner_module._execute_skeleton(obligation, dry_run)["status"] == "done"
    assert active_launch_permits() == ()

    skeleton = runner_module._resolve_executor(
        {"kind": "real_skeleton", "executables": {"orca": str(tmp_path / "missing-orca")}}
    )
    outcome = runner_module._execute_skeleton(obligation, skeleton)
    assert outcome["status"] == "failed"
    assert outcome["error"].startswith("executable_not_found")
    assert active_launch_permits() == ()


# ---------------------------------------------------------------------------
# Field generation is the only postprocess signing site (plan section 11.1)
# ---------------------------------------------------------------------------
def _field_context(tmp_path: Path):
    """A real, integrity-verified source asset that the A5 gate admits."""

    from rph_features import sources

    run = tmp_path / "field_run"
    run.mkdir(parents=True, exist_ok=True)
    asset = {
        "asset_id": "qc_field_source",
        "species_id": "sp_1",
        "step_id": None,
        "profile_id": "v5_L2_test",
        "level": "L2",
        "job_type": "single_point",
        "role": "precursor",
        "status": "done",
        "geometry_sha256": "",
        "engine": "orca",
        "execution_mode": "real",
        "observed_engine_version": "6.1.0",
        "synthetic": False,
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "integrity": {"status": "verified", "errors": []},
        "units": {},
        "files": [],
        "evidence": {},
        "energy": None,
        "run_id": "run-fields",
        "obligation_id": "ob-field-1",
        "job_key": "job-field-1",
        "attempt": 2,
    }
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-fields",
        "profile_id": "v5_L2_test",
        "assets": [asset],
    }
    return sources.normalize_asset_index(payload, work_dir=run)


def _field_generation_requests() -> list[dict[str, Any]]:
    return [{"asset_id": "qc_field_source", "kind": "orbital_cube"}]


def test_field_generator_mints_a_scoped_postprocess_permit(tmp_path: Path) -> None:
    from rph_features import fields

    ctx = _field_context(tmp_path)
    captured: dict[str, Any] = {}

    def generator(entry: dict[str, Any]):
        captured["permits"] = active_launch_permits()
        captured["permit"] = require_launch_permit(entry["permit_site"], POSTPROCESS)
        return {
            "relative_path": "assets/generated.cube",
            "sha256": "f" * 64,
            "size_bytes": 10,
            "mime_type": "application/octet-stream",
        }

    payload = fields.build_field_asset_manifest(
        ctx, generation_requests=_field_generation_requests(), generator=generator
    )
    entry = payload["entries"][0]
    assert entry["status"] == "generated"
    assert entry["permit_kind"] == POSTPROCESS
    permits = captured["permits"]
    assert len(permits) == 1, "field generation must mint exactly one permit"
    permit = permits[0]
    assert permit["kind"] == POSTPROCESS
    assert permit["site"] in POSTPROCESS_LAUNCH_SITES
    assert permit["run_id"] == "run-fields"
    assert permit["obligation_id"] == "ob-field-1"
    assert permit["job_key"] == "job-field-1"
    assert permit["attempt"] == 2
    assert permit["execution_mode"] == "real"
    assert captured["permit"]["site"] == permit["site"]
    # Scoped like every other permit: gone once the generation returned.
    assert active_launch_permits() == ()


def test_field_generation_clears_the_permit_when_the_generator_raises(
    tmp_path: Path,
) -> None:
    from rph_features import fields

    ctx = _field_context(tmp_path)

    def exploding_generator(entry: dict[str, Any]):
        assert active_launch_permits() != ()
        raise RuntimeError("generator boom")

    with pytest.raises(RuntimeError, match="generator boom"):
        fields.build_field_asset_manifest(
            ctx,
            generation_requests=_field_generation_requests(),
            generator=exploding_generator,
        )
    assert active_launch_permits() == ()


def test_field_generation_rejects_a_non_postprocess_site(tmp_path: Path) -> None:
    from rph_core.v5.contracts import ContractError
    from rph_features import fields

    ctx = _field_context(tmp_path)
    requests = [
        {
            "asset_id": "qc_field_source",
            "kind": "orbital_cube",
            # A qc launch site cannot hold a postprocess permit.
            "site": "utils.qc_interface.try_formchk",
        }
    ]
    with pytest.raises(ContractError, match="not a registered postprocess launch site"):
        fields.build_field_asset_manifest(
            ctx, generation_requests=requests, generator=lambda entry: {}
        )
    assert active_launch_permits() == ()

