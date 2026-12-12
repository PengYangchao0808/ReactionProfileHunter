"""Robustness audit of the V5 planning/execution pipeline (row_039 pre-batch test).

This module is an independent, **CPU-free** audit of the pipeline that the real
L4 -> L3 -> L2 -> L1 recompute of ``row_039`` depends on.  It never launches
ORCA, CREST or xTB:

* every executor call is the deterministic ``dry_run`` executor;
* the two places that exercise the real-executor code path monkeypatch
  :meth:`RealExecutor.execute` with a recorder that returns a ``JobOutcome``
  without touching a QC binary;
* the ``rph-c recheck`` fixture is a hand-crafted run directory with fake ORCA
  artefacts, so no QC process is started either.

The module deliberately uses the fresh local ``row_039`` graph/plans when they
exist (``.v5_local/row039/``) and falls back to the committed synthetic graph
fixture otherwise, so it stays green in a public checkout without local data.

Scenario map (see ``docs/V5_ROBUSTNESS_REPORT.md`` for observed results):

==============================  ============================================
plan determinism                re-plan L4/L2 twice -> byte-identical files
plan invariants                 acyclic deps, unique job_key, gas phase
dry-run idempotency             second run reuses every done asset
failure isolation               injected failure never aborts the batch
bounded retries                 max_attempts from ``v5.resources``
done-asset preservation         failed retry keeps the usable asset
interrupted run                 subset run + failed retry + resume
lease busy                      second owner refused, first row intact
CLI exit codes                  0 complete / 3 partial / 2 contract error
corrupt qc_asset                rejected before any mutation
malformed obligations           rejected before any mutation
recheck dry run                 byte-identical qc_asset.v1.json, exit 0
recheck apply                   backup written before the rewrite
geometry_index on resume        rebuilt from file-backed reused assets
==============================  ============================================

Regression tests for the bugs fixed in the working tree (BUG-1/2/3/8,
BUG-13/14 and the graph-scope half of BUG-12) run as normal tests.  The
remaining open item (the level/profile half of BUG-12) is marked
``xfail(strict=False)`` and references the bug id in
``docs/V5_ROBUSTNESS_REPORT.md``; if it is fixed the test reports XPASS instead
of failing.
"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from rph_core.utils.config_loader import load_config
from rph_core.v5 import contracts
from rph_core.v5.planning import api
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning import cli
from rph_core.v5.planning import obligations as obligations_module
from rph_core.v5.planning import recheck as recheck_module
from rph_core.v5.planning.executor import JobOutcome
from rph_core.v5.planning.store import JobStore

REPO_ROOT = Path(__file__).resolve().parents[1]
ROW039_ROOT = REPO_ROOT / ".v5_local" / "row039"
_DEFAULT_ROW039_GRAPH = ROW039_ROOT / "graph" / "reaction_graph.v1.json"
#: Audit hook: point the module at another reaction graph (e.g. the committed
#: synthetic fixture) to exercise the fallback path in a public checkout.
_GRAPH_OVERRIDE = os.environ.get("RPH_ROBUSTNESS_GRAPH")
ROW039_GRAPH = Path(_GRAPH_OVERRIDE) if _GRAPH_OVERRIDE else _DEFAULT_ROW039_GRAPH
USING_ROW039 = ROW039_GRAPH.resolve() == _DEFAULT_ROW039_GRAPH.resolve()
SYNTHETIC_GRAPH = (
    Path(__file__).resolve().parent / "v5_fixtures" / "planning" / "synthetic_graph.json"
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def config() -> Mapping[str, Any]:
    return load_config()


@pytest.fixture(scope="module")
def graph_path() -> Path:
    return ROW039_GRAPH if ROW039_GRAPH.is_file() else SYNTHETIC_GRAPH


@pytest.fixture(scope="module")
def graph(graph_path: Path) -> dict[str, Any]:
    payload = json.loads(graph_path.read_text(encoding="utf-8"))
    # A stored graph carries the content hash of the rule that compiled it.  The
    # metadata-stripping rule changed (nested review_status no longer hashes),
    # so recompute it here instead of asserting against a historical value.
    payload["content_hash"] = "sha256:" + contracts.content_hash(payload)
    return payload


def _plan(level: str, graph: Mapping[str, Any], config: Mapping[str, Any]) -> list[dict[str, Any]]:
    return api.plan_jobs(graph, api.load_profile(level, config=config))


def _run(
    out_dir: Path,
    graph: Mapping[str, Any],
    obligations: Sequence[Mapping[str, Any]],
    *,
    config: Mapping[str, Any],
    resources: Mapping[str, Any] | None = None,
    executor: Mapping[str, Any] | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    return api.run_pending(
        obligations,
        resources or {},
        out_dir=out_dir,
        graph=graph,
        executor=executor,
        resume=resume,
        config=config,
    )


def _read_asset_file(out_dir: Path) -> dict[str, Any]:
    return api.read_assets(out_dir / contracts.FILE_QC_ASSET)


def _asset_for(
    payload: Mapping[str, Any], job_key: str, *, status: str | None = None
) -> list[dict[str, Any]]:
    return [
        asset
        for asset in payload.get("assets") or []
        if str(asset.get("job_key")) == job_key
        and (status is None or str(asset.get("status")) == status)
    ]


def _ledger(out_dir: Path) -> JobStore:
    return JobStore(out_dir / contracts.FILE_JOB_STORE).connect()


def _payload_for_plan(
    graph: Mapping[str, Any], level: str, obligations: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    profile = api.load_profile(level)
    return {
        "schema_version": "obligations.v1",
        "graph_id": graph.get("graph_id"),
        "graph_content_hash": graph.get("content_hash")
        or f"sha256:{contracts.content_hash(graph)}",
        "level": profile["level"],
        "profile_id": profile["profile_id"],
        "obligations": list(obligations),
    }


def _write_obligations_file(
    path: Path,
    graph: Mapping[str, Any],
    level: str,
    obligations: Sequence[Mapping[str, Any]],
) -> Path:
    contracts.write_json(path, _payload_for_plan(graph, level, obligations))
    return path


def _no_qc_execute(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the real executor's dispatch with a recorder that never runs QC.

    Returns the list of obligation ids the runner tried to *execute* (as opposed
    to reuse).  Safe to install even if a future fix makes the runner dispatch a
    job: the recorder returns a ``failed`` outcome without touching any binary.
    """

    calls: list[str] = []

    def fake_execute(
        self: Any, obligation: Mapping[str, Any], *, run_id: str | None = None, attempt: int = 1
    ) -> JobOutcome:
        calls.append(str(obligation.get("obligation_id")))
        return JobOutcome(
            status="failed",
            job_type=str(obligation.get("job_type")),
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            error="audit recorder: no QC executed",
        )

    monkeypatch.setattr(
        "rph_core.v5.planning.executor.RealExecutor.execute", fake_execute
    )
    return calls


def _xyz_text(smiles: str, seed: int = 0xC0FFEE) -> str:
    """Embed a small molecule with RDKit and render it as a one-frame XYZ."""

    from rdkit import Chem
    from rdkit.Chem import AllChem

    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert molecule is not None
    assert AllChem.EmbedMolecule(molecule, randomSeed=seed) == 0
    AllChem.MMFFOptimizeMolecule(molecule)
    conformer = molecule.GetConformer()
    lines = [str(molecule.GetNumAtoms()), smiles]
    for index, atom in enumerate(molecule.GetAtoms()):
        position = conformer.GetAtomPosition(index)
        lines.append(
            f"{atom.GetSymbol():<3s} {position.x:14.8f} {position.y:14.8f} {position.z:14.8f}"
        )
    return "\n".join(lines) + "\n"


RECHECK_GRAPH: dict[str, Any] = {
    "schema_version": "reaction_graph.v1",
    "graph_id": "rg_robustness_recheck",
    "revision": 1,
    "reaction_type": "[3+2]",
    "species": [
        {
            "species_id": "sp_R",
            "role": "active_species",
            "smiles": "CCO",
            "canonical_smiles": "CCO",
            "formula": "C2H6O",
            "charge": 0,
            "multiplicity": 1,
        },
        {
            "species_id": "sp_P",
            "role": "product",
            "smiles": "CC=O",
            "canonical_smiles": "CC=O",
            "formula": "C2H4O",
            "charge": 0,
            "multiplicity": 1,
        },
    ],
    "steps": [
        {
            "step_id": "st_recheck",
            "pathway_id": "pw_recheck",
            "reactants": ["sp_R"],
            "products": ["sp_P"],
            "bond_edits": [{"op": "form", "a": 1, "b": 2}],
        }
    ],
    "pathways": [
        {
            "pathway_id": "pw_recheck",
            "kind": "main",
            "product_species_id": "sp_P",
            "step_ids": ["st_recheck"],
            "review_status": "approved",
        }
    ],
}


def _write_recheck_fixture(run_dir: Path) -> dict[str, Any]:
    """Create a run dir with one failed IRC asset and recoverable ORCA files."""

    run_dir.mkdir(parents=True, exist_ok=True)
    graph_dir = run_dir / "graph"
    graph_dir.mkdir(parents=True, exist_ok=True)
    contracts.write_json(graph_dir / "reaction_graph.v1.json", RECHECK_GRAPH)

    job_dir = run_dir / "work" / "jobs" / "ob_recheck_irc"
    job_dir.mkdir(parents=True, exist_ok=True)
    out_file = job_dir / "job_recheck_irc.out"
    out_file.write_text(
        "some ORCA chatter\n"
        f"{recheck_module.NORMAL_TERMINATION_MARKER}\n"
        "FINAL SINGLE POINT ENERGY  -234.567890\n",
        encoding="utf-8",
    )
    # Forward endpoint (product) and reverse endpoint (reactant); the ORCA
    # naming is what the job-scoped endpoint discovery expects.
    (job_dir / "job_recheck_irc_IRC_F.xyz").write_text(_xyz_text("CC=O"), encoding="utf-8")
    (job_dir / "job_recheck_irc_IRC_B.xyz").write_text(_xyz_text("CCO"), encoding="utf-8")
    # The rendered input deck is part of the rule-A2 provenance of a recovered
    # real asset: without it the attempt is deliberately unrecoverable.
    (job_dir / "job_recheck_irc.inp").write_text(
        "! r2SCAN-3c IRC\n%pal nprocs 1\nend\n", encoding="utf-8"
    )

    # The recovered real asset must declare the exact input geometry the IRC
    # started from; recheck never reconstructs it from the output (rule A2).
    # The file lives in the preserved job directory, not in ``assets/``: a
    # dry-run recheck must not create the asset directory at all.
    preserved_input = job_dir / "ts_input.xyz"
    preserved_input.write_text(_xyz_text("CCO"), encoding="utf-8")

    old_asset = {
        "asset_id": "qc_recheck_old",
        "job_key": "a" * 64,
        "obligation_id": "ob_recheck_irc",
        "run_id": "v5-robustness-recheck",
        "species_id": None,
        "step_id": "st_recheck",
        "profile_id": "v5_L2_robustness_recheck",
        "level": "L2",
        "job_type": "irc",
        "job_spec": "irc",
        "job_spec_options": {"method": "r2SCAN-3c", "basis": "", "solvent": ""},
        "role": "ts",
        "status": "failed",
        "geometry_sha256": "deadbeef",
        "engine": "orca",
        "engine_version": "6.1.1",
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": [
            {
                "kind": "input_xyz",
                "path": "work/jobs/ob_recheck_irc/ts_input.xyz",
                "sha256": contracts.sha256_file(preserved_input),
                "role": "input",
            }
        ],
        "energy": None,
        "evidence": {"error": "old IRC verdict was inconclusive"},
        "synthetic": False,
        "error": "old IRC verdict was inconclusive",
        "attempt": 1,
        "charge": 0,
        "multiplicity": 1,
    }
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "v5-robustness-recheck",
        "profile_id": "v5_L2_robustness_recheck",
        "graph_id": "rg_robustness_recheck",
        "level": "L2",
        "units": {"energy": "hartree", "distance": "angstrom"},
        "created_utc": "2026-01-01T00:00:00Z",
        "assets": [old_asset],
    }
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)
    return payload


# ---------------------------------------------------------------------------
# Plan determinism / invariants
# ---------------------------------------------------------------------------


def _graph_copy_with_current_hash(source: Path, tmp_path: Path) -> Path:
    """A stored graph carries the hash of the rule that compiled it."""

    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["content_hash"] = "sha256:" + contracts.content_hash(payload)
    target = tmp_path / "reaction_graph.current.json"
    contracts.write_json(target, payload)
    return target


@pytest.mark.parametrize("level", ["L4", "L2"])
def test_plan_is_byte_deterministic(
    tmp_path: Path, graph_path: Path, level: str
) -> None:
    graph_file = _graph_copy_with_current_hash(graph_path, tmp_path)
    first = tmp_path / f"{level}_first"
    second = tmp_path / f"{level}_second"
    assert cli.main(["plan", "--graph", str(graph_file), "--level", level, "--out", str(first)]) == 0
    assert cli.main(["plan", "--graph", str(graph_file), "--level", level, "--out", str(second)]) == 0
    first_file = first / "obligations.json"
    second_file = second / "obligations.json"
    assert first_file.is_file() and second_file.is_file()
    assert first_file.read_bytes() == second_file.read_bytes()
    payload = json.loads(first_file.read_text(encoding="utf-8"))
    obligations = payload["obligations"]
    assert obligations
    assert len({item["job_key"] for item in obligations}) == len(obligations)


def test_stored_row039_plans_match_a_fresh_plan(
    config: Mapping[str, Any],
) -> None:
    if not USING_ROW039 or not ROW039_GRAPH.is_file():
        pytest.skip("row_039 local plans are not present in this checkout")
    graph = json.loads(ROW039_GRAPH.read_text(encoding="utf-8"))
    batch_levels = list(
        ((config.get("v5", {}) or {}).get("batch", {}) or {}).get("levels")
        or contracts.LEVELS
    )
    for level in batch_levels:
        batch_plan = (
            ROW039_ROOT / "batch_protocol" / f"plan_{level}" / "obligations.json"
        )
        plan_file = (
            batch_plan
            if batch_plan.is_file()
            else ROW039_ROOT / f"plan_{level}" / "obligations.json"
        )
        if not plan_file.is_file():
            pytest.skip(f"{plan_file} is not present")
        stored = json.loads(plan_file.read_text(encoding="utf-8"))
        stored_obligations = stored["obligations"]
        schemas = {
            str(item.get("cache_key", {}).get("schema_version") or "")
            for item in stored_obligations
        }
        if schemas and obligations_module.JOB_KEY_SCHEMA not in schemas:
            pytest.skip(
                f"{plan_file} was planned with {sorted(schemas)}; the key schema is "
                f"now {obligations_module.JOB_KEY_SCHEMA}"
            )
        graph = json.loads(ROW039_GRAPH.read_text(encoding="utf-8"))
        graph["content_hash"] = "sha256:" + contracts.content_hash(graph)
        fresh = _plan(level, graph, config)
        assert fresh == stored_obligations, f"fresh {level} plan drifted from {plan_file}"


@pytest.mark.parametrize("level", ["L4", "L3", "L2", "L1"])
def test_plan_invariants_dependencies_keys_and_gas_phase(
    graph: Mapping[str, Any], config: Mapping[str, Any], level: str
) -> None:
    obligations = _plan(level, graph, config)
    assert obligations

    job_keys = [str(item["job_key"]) for item in obligations]
    obligation_ids = [str(item["obligation_id"]) for item in obligations]
    assert len(set(job_keys)) == len(job_keys), f"{level} has duplicate job_key"
    assert len(set(obligation_ids)) == len(obligation_ids)

    position = {obligation_id: index for index, obligation_id in enumerate(obligation_ids)}
    for index, item in enumerate(obligations):
        assert str(item["job_type"]) in contracts.JOB_TYPES
        assert str(item["level"]) == level
        # Gas-phase contract: every QC job spec carries an explicit empty
        # solvent.  GPU generation never touches a QC engine and has no solvent.
        if item["job_type"] != "conformer_generate":
            assert item["job_options"].get("solvent") == ""
        assert item.get("reference_phase") == "gas"
        assert len(str(item["job_key"])) == 64
        for dependency in item["depends_on"]:
            assert dependency in position, f"{item['obligation_id']} depends on unknown {dependency}"
            assert position[dependency] < index, (
                f"{item['obligation_id']} depends on later obligation {dependency}"
            )


# ---------------------------------------------------------------------------
# Dry-run execution: idempotency, failure isolation, retries, preservation
# ---------------------------------------------------------------------------


def test_second_identical_dry_run_reuses_every_done_asset(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligations = _plan("L2", graph, config)
    out_dir = tmp_path / "run"

    first = _run(out_dir, graph, obligations, config=config)
    assert first["status"] == "complete"
    assert first["counts"]["executed"] == len(obligations)
    asset_path = out_dir / contracts.FILE_QC_ASSET
    first_bytes = asset_path.read_bytes()

    second = _run(out_dir, graph, obligations, config=config, resume=True)
    assert second["status"] == "complete"
    assert second["counts"]["reused"] == len(obligations)
    assert second["counts"]["executed"] == 0
    assert second["counts"]["failed"] == 0
    # The asset file is byte-identical: no timestamps or asset ids churn.
    assert asset_path.read_bytes() == first_bytes

    payload = _read_asset_file(out_dir)
    store = _ledger(out_dir)
    try:
        rows = {row["job_key"]: row for row in store.all_rows()}
        assert len(rows) == len(obligations)
        for asset in payload["assets"]:
            if asset["status"] != "done":
                continue
            row = rows[str(asset["job_key"])]
            assert row["status"] == "done"
            assert row["asset_id"] == asset["asset_id"]
        assert all(row["status"] == "done" for row in rows.values())
    finally:
        store.close()
    assert api.validate_assets(payload, graph)["ok"] is True


@pytest.mark.parametrize(
    "injection_field", ["fail_job_keys", "fail_job_types", "fail_obligation_ids"]
)
def test_injected_failure_is_isolated_and_retries_are_bounded(
    tmp_path: Path,
    graph: Mapping[str, Any],
    config: Mapping[str, Any],
    injection_field: str,
) -> None:
    obligations = _plan("L2", graph, config)
    target = next(item for item in obligations if item["job_type"] == "ts_opt")
    injected = {
        "fail_job_keys": [target["job_key"]],
        "fail_job_types": ["ts_opt"],
        "fail_obligation_ids": [target["obligation_id"]],
    }[injection_field]
    out_dir = tmp_path / "run"
    result = _run(
        out_dir,
        graph,
        obligations,
        config=config,
        resources={"max_attempts": 2},
        executor={"kind": "dry_run", injection_field: injected},
    )

    if injection_field == "fail_job_types":
        expected_failures = [item for item in obligations if item["job_type"] == "ts_opt"]
    else:
        expected_failures = [target]
    assert result["status"] == "partial_failure"
    assert result["counts"]["failed"] == len(expected_failures)
    assert result["counts"]["done"] == len(obligations) - len(expected_failures)
    assert len(result["failures"]) == len(expected_failures)
    failed_ids = {str(item["obligation_id"]) for item in expected_failures}
    assert {str(item["obligation_id"]) for item in result["failures"]} == failed_ids

    # Every later obligation still executed: one failure never aborts the batch.
    # (With ``fail_job_types`` a later obligation of the same type is also
    # injected, so those are excluded from the "must still run" set.)
    first_failed_index = min(
        index for index, item in enumerate(obligations) if item["obligation_id"] in failed_ids
    )
    later = [
        entry
        for entry in result["obligations"][first_failed_index + 1 :]
        if entry["obligation_id"] not in failed_ids
    ]
    assert later, "test graph has no obligation after the injected failure"
    assert all(entry["status"] == "done" for entry in later), [
        entry for entry in later if entry["status"] != "done"
    ]

    payload = _read_asset_file(out_dir)
    store = _ledger(out_dir)
    try:
        for failed in expected_failures:
            job_key = str(failed["job_key"])
            assert _asset_for(payload, job_key, status="done") == []
            assert len(_asset_for(payload, job_key, status="failed")) == 1
            row = store.get(job_key)
            assert row is not None and row["status"] == "failed"
            assert row["attempts"] == 2, "retries must be bounded by max_attempts"
            attempt_rows = store.attempts(job_key)
            assert [entry["status"] for entry in attempt_rows] == ["failed", "failed"]
    finally:
        store.close()
    assert api.validate_assets(payload, graph)["ok"] is True


def test_failed_retry_preserves_a_done_asset(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligations = _plan("L2", graph, config)
    out_dir = tmp_path / "run"
    _run(out_dir, graph, obligations, config=config)

    target = next(item for item in obligations if item["job_type"] == "ts_opt")
    job_key = str(target["job_key"])
    done_assets = _asset_for(_read_asset_file(out_dir), job_key, status="done")
    assert len(done_assets) == 1
    preserved_asset_id = str(done_assets[0]["asset_id"])

    retry = _run(
        out_dir,
        graph,
        obligations,
        config=config,
        resources={"max_attempts": 1},
        executor={"kind": "dry_run", "fail_obligation_ids": [target["obligation_id"]]},
    )
    assert retry["counts"]["done"] == len(obligations)
    assert retry["counts"]["failed"] == 0
    assert len(retry["failures"]) == 1
    failure = retry["failures"][0]
    assert failure["preserved_asset_id"] == preserved_asset_id

    payload = _read_asset_file(out_dir)
    assert [asset["asset_id"] for asset in _asset_for(payload, job_key, status="done")] == [
        preserved_asset_id
    ]
    failed_assets = _asset_for(payload, job_key, status="failed")
    assert len(failed_assets) == 1
    assert int(failed_assets[0]["attempt"]) == 2

    store = _ledger(out_dir)
    try:
        row = store.get(job_key)
        assert row is not None
        assert row["status"] == "done"
        assert row["asset_id"] == preserved_asset_id
        assert row["attempts"] == 2
        assert [entry["status"] for entry in store.attempts(job_key)] == ["done", "failed"]
    finally:
        store.close()
    assert api.validate_assets(payload, graph)["ok"] is True

    # The preserved asset is what a later resume reuses.
    resumed = _run(out_dir, graph, obligations, config=config, resume=True)
    assert resumed["counts"]["reused"] == len(obligations)
    assert resumed["counts"]["executed"] == 0
    assert _asset_for(_read_asset_file(out_dir), job_key, status="done")[0][
        "asset_id"
    ] == preserved_asset_id


def test_interrupted_run_is_resumable_without_losing_done_assets(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligations = _plan("L2", graph, config)
    out_dir = tmp_path / "run"
    done_prefix = obligations[: max(1, len(obligations) // 3)]

    # Simulate an interrupted run: only the first third finished.
    partial = _run(out_dir, graph, done_prefix, config=config)
    assert partial["counts"]["done"] == len(done_prefix)
    finished_asset_ids = {
        str(asset["asset_id"])
        for asset in _read_asset_file(out_dir)["assets"]
        if asset["status"] == "done"
    }

    # The retry of an already-finished job fails: the done assets must survive.
    target = done_prefix[0]
    retry = _run(
        out_dir,
        graph,
        obligations,
        config=config,
        resources={"max_attempts": 1},
        executor={"kind": "dry_run", "fail_obligation_ids": [target["obligation_id"]]},
    )
    assert retry["failures"][0]["preserved_asset_id"] in finished_asset_ids
    payload = _read_asset_file(out_dir)
    assert finished_asset_ids <= {
        str(asset["asset_id"]) for asset in payload["assets"] if asset["status"] == "done"
    }

    resumed = _run(out_dir, graph, obligations, config=config, resume=True)
    assert resumed["counts"]["reused"] == len(obligations)
    assert resumed["counts"]["executed"] == 0
    final_payload = _read_asset_file(out_dir)
    assert finished_asset_ids <= {
        str(asset["asset_id"]) for asset in final_payload["assets"] if asset["status"] == "done"
    }
    assert api.validate_assets(final_payload, graph)["ok"] is True


# ---------------------------------------------------------------------------
# Leases / concurrent owners
# ---------------------------------------------------------------------------


def test_lease_cannot_be_acquired_by_two_owners(tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]) -> None:
    obligation = _plan("L2", graph, config)[0]
    job_key = str(obligation["job_key"])
    store = JobStore(tmp_path / contracts.FILE_JOB_STORE).connect()
    try:
        store.ensure(obligation, max_attempts=2)
        assert store.acquire(job_key, owner="owner-A", lease_seconds=900) is True
        assert store.acquire(job_key, owner="owner-B", lease_seconds=900) is False
        row = store.get(job_key)
        assert row is not None
        assert row["status"] == "running"
        assert row["lease_owner"] == "owner-A"
        assert row["attempts"] == 1, "the refused owner must not consume an attempt"
        store.release(job_key, owner="owner-A")
        assert store.acquire(job_key, owner="owner-B", lease_seconds=900) is True
    finally:
        store.close()


def test_runner_isolates_a_busy_lease(tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]) -> None:
    obligations = _plan("L2", graph, config)
    busy = obligations[0]
    busy_key = str(busy["job_key"])
    out_dir = tmp_path / "run"

    store = JobStore(out_dir / contracts.FILE_JOB_STORE).connect()
    try:
        store.ensure(busy, max_attempts=2)
        assert store.acquire(busy_key, owner="owner-A", lease_seconds=900) is True
    finally:
        store.close()

    result = _run(out_dir, graph, obligations, config=config)
    assert result["status"] == "partial_failure"
    entry = next(item for item in result["obligations"] if str(item["job_key"]) == busy_key)
    assert entry["status"] == "skipped"
    assert entry["error"] == "lease_busy"
    assert _asset_for(_read_asset_file(out_dir), busy_key) == []

    store = _ledger(out_dir)
    try:
        row = store.get(busy_key)
        assert row is not None
        assert row["status"] == "running"
        assert row["lease_owner"] == "owner-A"
        assert row["attempts"] == 1, "the isolated runner must not touch the owner's row"
    finally:
        store.close()


def test_expired_lease_is_recoverable(tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]) -> None:
    """Document the crash-recovery semantics of an expired lease.

    The runner relies on expiry to recover a lease left behind by a killed
    process.  There is no heartbeat renewal, so a *live* job that outlives
    ``v5.resources.lease_seconds`` (900 s by default) is exposed to the same
    takeover -- see BUG-5 in the report.
    """

    obligation = _plan("L2", graph, config)[0]
    job_key = str(obligation["job_key"])
    store = JobStore(tmp_path / contracts.FILE_JOB_STORE).connect()
    try:
        store.ensure(obligation, max_attempts=2)
        assert store.acquire(job_key, owner="owner-A", lease_seconds=900) is True
        store.connection.execute(
            "UPDATE jobs SET lease_expires_utc = ? WHERE job_key = ?",
            ("2000-01-01T00:00:00Z", job_key),
        )
        store.connection.commit()
        assert store.acquire(job_key, owner="owner-B", lease_seconds=900) is True
        row = store.get(job_key)
        assert row is not None
        assert row["lease_owner"] == "owner-B"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# CLI exit codes / input validation
# ---------------------------------------------------------------------------


def _write_cli_inputs(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any], level: str = "L2"
) -> tuple[Path, Path, list[dict[str, Any]]]:
    graph_file = tmp_path / "reaction_graph.v1.json"
    contracts.write_json(graph_file, graph)
    obligations = _plan(level, graph, config)
    obligations_file = tmp_path / "obligations.json"
    _write_obligations_file(obligations_file, graph, level, obligations)
    return graph_file, obligations_file, obligations


def test_cli_exit_zero_on_complete_dry_run(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    graph_file, obligations_file, _ = _write_cli_inputs(tmp_path, graph, config)
    out_dir = tmp_path / "run"
    code = cli.main(
        [
            "run",
            "--graph",
            str(graph_file),
            "--obligations",
            str(obligations_file),
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    assert code == cli.EXIT_OK
    assert _read_asset_file(out_dir)["assets"]


def test_cli_exit_three_on_partial_failure(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    graph_file, obligations_file, obligations = _write_cli_inputs(tmp_path, graph, config)
    out_dir = tmp_path / "run"
    store = JobStore(out_dir / contracts.FILE_JOB_STORE).connect()
    try:
        store.ensure(obligations[0], max_attempts=2)
        assert store.acquire(str(obligations[0]["job_key"]), owner="owner-A", lease_seconds=900)
    finally:
        store.close()
    code = cli.main(
        [
            "run",
            "--graph",
            str(graph_file),
            "--obligations",
            str(obligations_file),
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    assert code == cli.EXIT_PARTIAL_FAILURE


def test_cli_exit_two_on_malformed_graph(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_graph = tmp_path / "bad_graph.json"
    contracts.write_json(bad_graph, {"schema_version": "reaction_graph.v1"})
    code = cli.main(
        ["plan", "--graph", str(bad_graph), "--level", "L2", "--out", str(tmp_path / "plan")]
    )
    captured = capsys.readouterr()
    assert code == cli.EXIT_INPUT_ERROR
    assert "rph-c:" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


def test_cli_exit_two_on_malformed_obligations(
    tmp_path: Path,
    graph: Mapping[str, Any],
    config: Mapping[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    graph_file, _, _ = _write_cli_inputs(tmp_path, graph, config)
    bad_obligations = tmp_path / "bad_obligations.json"
    bad_obligations.write_text("{this is not json", encoding="utf-8")
    code = cli.main(
        [
            "run",
            "--graph",
            str(graph_file),
            "--obligations",
            str(bad_obligations),
            "--out",
            str(tmp_path / "run"),
        ]
    )
    captured = capsys.readouterr()
    assert code == cli.EXIT_INPUT_ERROR
    assert "rph-c:" in captured.err
    assert "Traceback" not in captured.err


def test_corrupt_qc_asset_is_rejected_before_mutation(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligations = _plan("L2", graph, config)[:1]
    variants = {
        "invalid_json": b"{not json",
        "wrong_schema": json.dumps(
            {"schema_version": "qc_asset.v0", "run_id": "x", "profile_id": "p", "assets": []}
        ).encode("utf-8"),
        "missing_assets": json.dumps(
            {"schema_version": "qc_asset.v1", "run_id": "x", "profile_id": "p"}
        ).encode("utf-8"),
        "assets_not_a_list": json.dumps(
            {
                "schema_version": "qc_asset.v1",
                "run_id": "x",
                "profile_id": "p",
                "assets": {},
            }
        ).encode("utf-8"),
    }
    for name, content in variants.items():
        out_dir = tmp_path / name
        out_dir.mkdir()
        asset_path = out_dir / contracts.FILE_QC_ASSET
        asset_path.write_bytes(content)
        with pytest.raises(contracts.ContractError):
            _run(out_dir, graph, obligations, config=config)
        assert asset_path.read_bytes() == content, f"{name}: corrupt file was mutated"
        assert not (out_dir / contracts.FILE_JOB_STORE).exists(), (
            f"{name}: the ledger was created before contract validation"
        )


def test_duplicate_asset_id_in_qc_asset_is_rejected(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligations = _plan("L2", graph, config)
    base = tmp_path / "base"
    _run(base, graph, obligations, config=config)
    payload = _read_asset_file(base)
    payload["assets"] = [payload["assets"][0], copy.deepcopy(payload["assets"][0])]

    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    contracts.write_json(corrupt / contracts.FILE_QC_ASSET, payload)
    before = (corrupt / contracts.FILE_QC_ASSET).read_bytes()
    with pytest.raises(contracts.ContractError):
        _run(corrupt, graph, obligations, config=config)
    assert (corrupt / contracts.FILE_QC_ASSET).read_bytes() == before
    assert not (corrupt / contracts.FILE_JOB_STORE).exists()


def test_malformed_obligations_are_rejected_before_any_mutation(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    out_dir = tmp_path / "run"
    with pytest.raises(contracts.ContractError):
        _run(out_dir, graph, [{"job_key": "only-a-key"}], config=config)
    assert not out_dir.exists(), "run_pending created the run dir before validating obligations"


# ---------------------------------------------------------------------------
# rph-c recheck: dry run must not mutate; apply backs up first
# ---------------------------------------------------------------------------


def test_recheck_dry_run_leaves_qc_asset_byte_identical(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = tmp_path / "run"
    _write_recheck_fixture(run_dir)
    asset_path = run_dir / contracts.FILE_QC_ASSET
    before = asset_path.read_bytes()

    code = cli.main(["recheck", "--run", str(run_dir), "--json"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    summary = json.loads(captured.out)
    assert summary["status"] == "dry_run"
    assert summary["checked"] == 1
    assert len(summary["recoverable"]) == 1
    assert summary["recoverable"][0]["identity_ok"] is True
    assert asset_path.read_bytes() == before
    assert list(run_dir.glob("qc_asset.v1.json.pre-recheck-*")) == []
    assert not (run_dir / "assets").exists(), "a dry run must not write asset files"


def test_recheck_apply_backs_up_before_rewriting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = tmp_path / "run"
    _write_recheck_fixture(run_dir)
    asset_path = run_dir / contracts.FILE_QC_ASSET
    before = asset_path.read_bytes()

    code = cli.main(["recheck", "--run", str(run_dir), "--apply", "--json"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    summary = json.loads(captured.out)
    assert summary["status"] == "applied"
    assert summary["backup"]

    backup_path = Path(summary["backup"])
    assert backup_path.is_file()
    assert backup_path.read_bytes() == before, "backup must be byte-identical to the original"

    payload = _read_asset_file(run_dir)
    done_assets = [
        asset
        for asset in payload["assets"]
        if str(asset.get("job_type")) == "irc" and str(asset.get("status")) == "done"
    ]
    assert len(done_assets) == 1
    new_asset = done_assets[0]
    assert int(new_asset["attempt"]) == 2
    assert new_asset["evidence"]["supersedes"] == "qc_recheck_old"
    assert {entry["kind"] for entry in new_asset["files"]} >= {
        "log",
        "endpoint_forward",
        "endpoint_reverse",
    }
    for entry in new_asset["files"]:
        assert (run_dir / entry["path"]).is_file(), entry
    old_asset = next(asset for asset in payload["assets"] if asset["asset_id"] == "qc_recheck_old")
    assert old_asset["status"] == "superseded"
    assert old_asset["superseded_by"] == new_asset["asset_id"]
    report = asset_module.validate_asset_file(payload, RECHECK_GRAPH)
    assert report["ok"] is True, report["errors"]


# ---------------------------------------------------------------------------
# geometry_index.json must survive a resumed real run
# ---------------------------------------------------------------------------


def _materialize_asset_files(out_dir: Path, payload: dict[str, Any]) -> None:
    """Create the file-backed evidence a real run would have written."""

    for asset in payload["assets"]:
        # A file-backed run tree written before the ``execution_mode`` marker is
        # a *legacy* real asset: it keeps ``synthetic: false`` and no mode, which
        # the real-reuse gate accepts through the legacy adapter.  Flipping
        # ``synthetic`` while keeping ``execution_mode: dry_run`` would be a
        # contract violation (the mode derives the flag).
        asset.pop("execution_mode", None)
        asset["synthetic"] = False
        for entry in asset.get("files") or []:
            path = out_dir / str(entry["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            if str(entry.get("kind")) in {"input_xyz", "opt_xyz"}:
                path.write_text(_xyz_text("CCO"), encoding="utf-8")
            else:
                path.write_text("synthetic audit log\n", encoding="utf-8")


def test_geometry_index_is_rebuilt_from_reused_file_backed_assets(
    tmp_path: Path,
    graph: Mapping[str, Any],
    config: Mapping[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obligations = _plan("L2", graph, config)
    out_dir = tmp_path / "run"
    _run(out_dir, graph, obligations, config=config)

    payload = _read_asset_file(out_dir)
    _materialize_asset_files(out_dir, payload)
    contracts.write_json(out_dir / contracts.FILE_QC_ASSET, payload)

    sentinel = tmp_path / "sentinel.xyz"
    sentinel.write_text(_xyz_text("CCO"), encoding="utf-8")
    contracts.write_json(
        out_dir / "geometry_index.json",
        {
            "schema_version": "v5_geometry_index.v1",
            "created_utc": "2026-01-01T00:00:00Z",
            "entries": [
                {"key_type": "species", "key_id": "sentinel", "path": str(sentinel)},
                {"key_type": "ts", "key_id": "sentinel", "path": str(sentinel)},
            ],
        },
    )

    # The recorder guarantees no QC is launched even if the runner decides to
    # dispatch (all assets are already done, so it should not).
    calls = _no_qc_execute(monkeypatch)
    resumed = _run(
        out_dir,
        graph,
        obligations,
        config=config,
        executor={"kind": "qc"},
        resume=True,
    )
    # Rule A3 (merged semantics): a real request reuses an asset only when it is
    # a *real* execution record with a matching input fingerprint.  The fixtures
    # above are legacy file-backed dry-run assets (no ``execution_mode``), so
    # every obligation is refused instead of silently reused -- that refusal is
    # the A3 guarantee main's older "file-backed means reusable" rule lacked.
    assert resumed["counts"]["reused"] == 0
    assert resumed["counts"]["executed"] == len(obligations)
    # Bounded retries may dispatch one obligation more than once; what matters
    # is that every obligation really went to the executor.
    assert set(calls) == {str(item["obligation_id"]) for item in obligations}
    refused = {
        str(entry.get("reuse_rejected_reason"))
        for entry in resumed["obligations"]
        if entry.get("reuse_rejected_reason")
    }
    assert refused == {"not_a_real_asset"}

    # What the test is really about: the resume rewrites ``geometry_index.json``
    # from the executor's state, so stale sentinel entries never survive.
    index = json.loads((out_dir / "geometry_index.json").read_text(encoding="utf-8"))
    keys = {(entry["key_type"], entry["key_id"]) for entry in index["entries"]}
    assert ("species", "sentinel") not in keys
    assert ("ts", "sentinel") not in keys
    # Every surviving entry must point at a real file inside the run directory.
    for entry in index["entries"]:
        assert Path(entry["path"]).is_file(), entry



# ---------------------------------------------------------------------------
# Residual bug still open (documented in docs/V5_ROBUSTNESS_REPORT.md)
# ---------------------------------------------------------------------------


def test_synthetic_asset_is_superseded_even_when_the_real_attempt_fails(
    tmp_path: Path,
    graph: Mapping[str, Any],
    config: Mapping[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obligations = _plan("L2", graph, config)
    out_dir = tmp_path / "run"
    _run(out_dir, graph, obligations, config=config)
    assert len(_read_asset_file(out_dir)["assets"]) == len(obligations)

    _no_qc_execute(monkeypatch)
    retry = _run(
        out_dir, graph, obligations, config=config, executor={"kind": "qc"}, resume=True
    )
    assert retry["counts"]["failed"] == len(obligations)
    payload = _read_asset_file(out_dir)
    still_done_synthetic = [
        asset
        for asset in payload["assets"]
        if asset.get("synthetic") is True and str(asset.get("status")) == "done"
    ]
    assert still_done_synthetic == [], (
        "synthetic dry-run evidence must not stay 'done' once a real attempt was made"
    )


def test_recheck_apply_handles_a_real_first_attempt_asset(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    _write_recheck_fixture(run_dir)
    # Real assets are built by ``build_real_asset``: deterministic attempt-1 asset id
    # and (currently) no ``attempt`` field.
    payload = json.loads((run_dir / contracts.FILE_QC_ASSET).read_text(encoding="utf-8"))
    job_key = str(payload["assets"][0]["job_key"])
    payload["assets"][0]["asset_id"] = asset_module.asset_id_for(job_key, attempt=1)
    payload["assets"][0].pop("attempt", None)
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)

    summary = recheck_module.recheck_run(run_dir, apply=True)
    assert summary["status"] == "applied"
    assert summary["applied"][0]["attempt"] == 2
    final = _read_asset_file(run_dir)
    assert len({asset["asset_id"] for asset in final["assets"]}) == len(final["assets"])


# ---------------------------------------------------------------------------
# Regression tests for bugs fixed in the working tree
# (BUG-1/2/3/8/12; see docs/V5_ROBUSTNESS_REPORT.md section 5)
# ---------------------------------------------------------------------------


def test_real_run_does_not_reuse_synthetic_dry_run_assets(
    tmp_path: Path,
    graph: Mapping[str, Any],
    config: Mapping[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    obligations = _plan("L2", graph, config)
    out_dir = tmp_path / "run"
    _run(out_dir, graph, obligations, config=config)

    calls = _no_qc_execute(monkeypatch)
    _run(out_dir, graph, obligations, config=config, executor={"kind": "qc"}, resume=True)
    assert calls, (
        "the real run reused synthetic dry-run assets and never dispatched a real job"
    )


def test_cli_rejects_non_mapping_obligations_entries(
    tmp_path: Path, graph: Mapping[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    graph_file = tmp_path / "reaction_graph.v1.json"
    contracts.write_json(graph_file, graph)
    bad_obligations = tmp_path / "bad_obligations.json"
    bad_obligations.write_text(json.dumps({"obligations": [1, 2, 3]}), encoding="utf-8")
    code = cli.main(
        [
            "run",
            "--graph",
            str(graph_file),
            "--obligations",
            str(bad_obligations),
            "--out",
            str(tmp_path / "run"),
        ]
    )
    capsys.readouterr()
    assert code == cli.EXIT_INPUT_ERROR


def test_duplicate_job_key_is_rejected(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligations = _plan("L2", graph, config)
    duplicated = [copy.deepcopy(obligations[0]), copy.deepcopy(obligations[0])]
    with pytest.raises(contracts.ContractError):
        _run(tmp_path / "run", graph, duplicated, config=config)


def test_unknown_job_type_is_rejected_before_writing(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    obligation = copy.deepcopy(_plan("L2", graph, config)[0])
    obligation["job_type"] = "frobnicate"
    obligation["obligation_id"] = "ob_unknown_job_type"
    obligation["job_key"] = "f" * 64
    with pytest.raises(contracts.ContractError):
        _run(tmp_path / "run", graph, [obligation], config=config)


def test_mixing_graphs_in_one_out_dir_is_rejected(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    other_graph = copy.deepcopy(graph)
    other_graph["graph_id"] = f"{graph.get('graph_id')}_other"
    other_graph.pop("content_hash", None)
    assert other_graph["graph_id"] != graph.get("graph_id")
    out_dir = tmp_path / "run"
    _run(out_dir, graph, _plan("L2", graph, config), config=config)
    with pytest.raises(contracts.ContractError):
        _run(out_dir, other_graph, _plan("L2", other_graph, config), config=config)


@pytest.mark.xfail(
    reason=(
        "BUG-12 (partially fixed): a different graph is rejected, but an out_dir is still "
        "not scoped to one level/profile; L4 then L2 with the same graph is accepted"
    ),
    strict=False,
)
def test_mixing_levels_in_one_out_dir_is_rejected(
    tmp_path: Path, graph: Mapping[str, Any], config: Mapping[str, Any]
) -> None:
    out_dir = tmp_path / "run"
    _run(out_dir, graph, _plan("L4", graph, config), config=config)
    with pytest.raises(contracts.ContractError):
        _run(out_dir, graph, _plan("L2", graph, config), config=config)
