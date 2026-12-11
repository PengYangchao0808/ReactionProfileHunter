"""Tests for the V5 planning/execution workstream (Agent C, contract section 3.2).

All fixtures are synthetic: the reaction graph is hand-written to the
``reaction_graph.v1`` contract (independently of Agent P's compiler) and no QC
process is ever launched.  The suite covers obligation expansion/counts/
dependencies/determinism, dry-run assets + contract/evidence validation,
SQLite idempotency/lease/retry/resume, failure isolation, usable-output
preservation (superseded semantics), resource admission, profile/config
consistency and the ``rph-c`` CLI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rph_core.utils.config_loader import load_config
from rph_core.v5 import contracts
from rph_core.v5.planning import api
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning import cli
from rph_core.v5.planning.obligations import job_type_counts
from rph_core.v5.planning.store import JobStore

FIXTURE = Path(__file__).resolve().parent / "v5_fixtures" / "planning" / "synthetic_graph.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _graph() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _profile(level: str, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
    return api.load_profile(level, config=config or load_config())


def _plan(level: str, graph: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return api.plan_jobs(graph or _graph(), _profile(level))


def _run(
    out_dir: Path,
    *,
    level: str = "L2",
    graph: dict[str, Any] | None = None,
    obligations: list[dict[str, Any]] | None = None,
    executor: dict[str, Any] | None = None,
    resume: bool = False,
    resources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved_graph = graph or _graph()
    resolved_obligations = obligations if obligations is not None else _plan(level, resolved_graph)
    return api.run_pending(
        resolved_obligations,
        resources or {},
        out_dir=out_dir,
        graph=resolved_graph,
        executor=executor,
        resume=resume,
    )


def _payload(out_dir: Path) -> dict[str, Any]:
    return api.read_assets(out_dir / contracts.FILE_QC_ASSET)


def _by_job_key(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(asset["job_key"]): asset for asset in payload["assets"]}


def _of_type(payload: dict[str, Any], job_type: str) -> list[dict[str, Any]]:
    return [asset for asset in payload["assets"] if asset["job_type"] == job_type]


def _mutated(payload: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(payload))


def _asset_view(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        str(asset["job_key"]): {
            "energy": asset["energy"],
            "evidence": asset["evidence"],
            "geometry_sha256": asset["geometry_sha256"],
            "files": asset["files"],
            "status": asset["status"],
        }
        for asset in payload["assets"]
    }


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


def test_profiles_match_config_and_plan_section_five() -> None:
    config = load_config()
    v5_config = config["v5"]

    from rph_core.steps.fidelity_profile import FidelityProfile

    v4_profile_ids = {
        FidelityProfile.from_config(config, "S3").profile_id,
        FidelityProfile.from_config(config, "S4").profile_id,
    }

    for level in contracts.LEVELS:
        profile = _profile(level, config=config)
        assert profile["schema_version"] == "v5_profile.v1"
        assert profile["level"] == level
        assert profile["profile_id"] == v5_config["levels"][level]["profile_id"]
        assert profile["profile_id"] not in v4_profile_ids
        assert profile["units"]["energy"] == "hartree"
        for name, spec in profile["jobs"].items():
            config_spec = v5_config["levels"][level]["jobs"][name]
            assert spec["method"] == config_spec["method"]
            assert spec["task"] == config_spec["task"]
            assert spec.get("engine") == config_spec["engine"]
        # Flattened FidelityProfile-style fields are derived from the job specs.
        assert profile["geometry_method"]
        assert profile["cores_per_worker"] == v5_config["resources"]["cores_per_worker"]

    l4 = _profile("L4", config=config)
    assert l4["jobs"]["conformer_search"]["method"] == "GFN2-xTB"
    assert l4["jobs"]["single_point"]["method"] == "r2SCAN-3c"
    assert l4["optional_jobs"]["single_point_b97_3c"]["method"] == "B97-3c"
    assert "b97_3c" in l4["optional_jobs"]["single_point_b97_3c"]["label"]

    l3 = _profile("L3", config=config)
    assert l3["jobs"]["ts_opt"]["method"] == "XTB2"
    assert l3["jobs"]["ts_opt"]["route"] == "OptTS"
    assert l3["jobs"]["frequency"]["method"] == "XTB2"
    assert l3["jobs"]["frequency"]["task"] == "NumFreq"
    assert l3["jobs"]["single_point"]["method"] == "r2SCAN-3c"

    l2 = _profile("L2", config=config)
    assert l2["jobs"]["geometry_opt"]["method"] == "r2SCAN-3c"
    assert l2["jobs"]["ts_opt"]["route"] == "OptTS"
    assert l2["jobs"]["frequency"]["method"] == "r2SCAN-3c"
    assert l2["jobs"]["irc"]["directions"] == "both"
    assert l2["jobs"]["single_point_bridge"]["method"] == "wB97X-3c"
    assert l2["irc_enabled"] is True
    assert l2["bridge_sp_method"] == "wB97X-3c"

    l1 = _profile("L1", config=config)
    assert l1["geometry_method"] == "wB97X-D4"
    assert l1["geometry_basis"] == "def2-SVP"
    assert l1["jobs"]["single_point"]["method"] == "revDSD-PBEP86-D4/2021"
    assert l1["jobs"]["single_point"]["route_extras"] == "def2-TZVPP/C"
    assert l1["jobs"]["single_point"]["basis"] == "def2-TZVPP"
    assert l1["optional_jobs"]["single_point_def2_tzvp"]["basis"] == "def2-TZVP"
    assert l1["irc_enabled"] is False


def test_profile_honours_config_override() -> None:
    config = load_config()
    config["v5"]["levels"]["L2"]["jobs"]["geometry_opt"]["method"] = "Custom-Method"
    profile = _profile("L2", config=config)
    assert profile["geometry_method"] == "Custom-Method"
    obligation = api.plan_jobs(_graph(), profile)[0]
    assert obligation["job_type"] == "geometry_opt"
    assert obligation["method"] == "Custom-Method"
    assert obligation["cache_key"]["job"]["method"] == "Custom-Method"


def test_load_profile_rejects_unknown_level_and_missing_section() -> None:
    with pytest.raises(contracts.ContractError):
        api.load_profile("L9", config=load_config())
    with pytest.raises(contracts.ContractError):
        api.load_profile("L2", config={"schema_version": "rph_v4_config_v1"})
    with pytest.raises(contracts.ContractError):
        api.load_profile("L2", config={"v5": {"levels": {}}})


# ---------------------------------------------------------------------------
# Obligation planning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "level, expected_counts",
    [
        ("L4", {"conformer_search": 3, "single_point": 3}),
        ("L3", {"frequency": 3, "peb_scan": 3, "single_point": 9, "ts_opt": 3}),
        (
            "L2",
            {
                "frequency": 9,
                "geometry_opt": 6,
                "irc": 3,
                "peb_scan": 3,
                "single_point": 18,
                "ts_opt": 3,
            },
        ),
        (
            "L1",
            {"frequency": 9, "geometry_opt": 6, "single_point": 9, "ts_opt": 3},
        ),
    ],
)
def test_plan_jobs_counts(level: str, expected_counts: dict[str, int]) -> None:
    obligations = _plan(level)
    assert job_type_counts(obligations) == expected_counts
    assert len(obligations) == sum(expected_counts.values())
    assert all(item["level"] == level for item in obligations)
    assert all(item["profile_id"] == _profile(level)["profile_id"] for item in obligations)


def test_plan_jobs_only_plans_approved_pathways() -> None:
    obligations = _plan("L2")
    assert not any(item["pathway_id"] == "pw_pending" for item in obligations)
    assert not any(item["step_id"] == "st_pending" for item in obligations)
    assert not any(item["species_id"] in {"sp_ts_pending", "sp_alt_product"} for item in obligations)
    assert {item["pathway_id"] for item in obligations if item["pathway_id"]} == {
        "pw_main",
        "pw_competitive",
    }
    approved_species = {item["species_id"] for item in obligations if item["species_id"]}
    assert {"sp_active", "sp_int", "sp_product", "sp_byproduct"} <= approved_species


def test_plan_jobs_species_phase_precedes_edge_phase() -> None:
    obligations = _plan("L2")
    edge_indexes = [
        index for index, item in enumerate(obligations) if item["job_type"] == "peb_scan"
    ]
    assert edge_indexes == [24, 30, 36]
    # All 24 species-reference obligations come first, and the edge seed for
    # the first approved step is the first edge-phase obligation.
    assert obligations[24]["job_type"] == "peb_scan"
    assert obligations[24]["step_id"] == "st_cycle_a"
    assert all(item["step_id"] is None for item in obligations[:24])


def test_plan_jobs_l4_covers_both_endpoint_roles_and_product_conformers() -> None:
    """L4 must give *both* ends of the transformation a conformer ensemble (G-2).

    The reactant ensemble is what F2's pre-organisation descriptors are computed
    from; the product ensemble is what makes the product energy a conformational
    minimum instead of one embedded guess.  A conformer search for the active
    species only leaves every product-side F2 feature without a data source.
    Both reactant endpoints (``active_species`` *and* the dipolarophile) and the
    product are endpoints; intermediates never get a conformer ensemble under the
    fixed template (§14.8, L4_CONFORMER_ROLES).
    """

    graph = _graph()
    obligations = _plan("L4", graph)
    assert [item["job_type"] for item in obligations] == [
        "conformer_search",
        "single_point",
        "conformer_search",
        "single_point",
        "conformer_search",
        "single_point",
    ]
    # active species first (graph order), then the dipolarophile, then the
    # approved main-pathway product; intermediates are not endpoints here and the
    # pending pathway's alternative product must not be planned.
    assert [item["role"] for item in obligations] == [
        "active_species",
        "active_species",
        "dipolarophile",
        "dipolarophile",
        "product",
        "product",
    ]
    assert [item["species_id"] for item in obligations] == [
        "sp_active",
        "sp_active",
        "sp_dipole",
        "sp_dipole",
        "sp_product",
        "sp_product",
    ]
    for index in (0, 2, 4):
        assert obligations[index]["conformer_id"] == "conf_0001"
        assert obligations[index + 1]["depends_on"] == [obligations[index]["obligation_id"]]
    conformer_species = [
        item["species_id"] for item in obligations if item["job_type"] == "conformer_search"
    ]
    assert "sp_int" not in conformer_species
    assert "sp_byproduct" not in conformer_species
    assert "sp_ts" not in conformer_species


def test_plan_jobs_dependencies_resolve_forward_and_are_ordered() -> None:
    obligations = _plan("L2")
    by_id = {item["obligation_id"]: item for item in obligations}
    position = {item["obligation_id"]: index for index, item in enumerate(obligations)}
    for item in obligations:
        for dependency in item["depends_on"]:
            assert dependency in by_id
            assert position[dependency] < position[item["obligation_id"]]

    product_frequency = next(
        item
        for item in obligations
        if item["job_type"] == "frequency" and item["species_id"] == "sp_product"
    )
    assert by_id[product_frequency["depends_on"][0]]["job_type"] == "geometry_opt"

    irc_obligations = [item for item in obligations if item["job_type"] == "irc"]
    assert len(irc_obligations) == 3
    for item in irc_obligations:
        assert by_id[item["depends_on"][0]]["job_type"] == "frequency"
        assert item["role"] == "ts"
        assert item["reactants"] and item["products"]

    ts_opt = [item for item in obligations if item["job_type"] == "ts_opt"]
    for item in ts_opt:
        assert len(item["depends_on"]) == 1
        assert by_id[item["depends_on"][0]]["job_type"] == "peb_scan"

    # L2 same-geometry bridge: every stationary species carries two SP specs.
    single_points = [item for item in obligations if item["job_type"] == "single_point"]
    assert {item["job_spec"] for item in single_points} == {"single_point", "single_point_bridge"}


def test_plan_jobs_is_deterministic_and_job_key_is_hash_json() -> None:
    first = api.plan_jobs(_graph(), _profile("L2"))
    second = api.plan_jobs(_graph(), _profile("L2"))
    assert first == second
    assert contracts.canonical_json(first) == contracts.canonical_json(second)

    for item in first:
        assert item["job_key"] == contracts.hash_json(item["cache_key"])
        assert len(item["job_key"]) == 64
        assert item["obligation_id"].startswith("ob_")

    # Provenance/label/review edits never change the cache keys (content_hash
    # excludes those fields).
    edited = _graph()
    edited["notes"] = "label-only edit"
    edited["source"] = {"rows": ["row_synthetic_changed"]}
    edited["review"] = {"unresolved": [], "divergent_pairs": [], "pending_branches": []}
    third = api.plan_jobs(edited, _profile("L2"))
    assert [item["job_key"] for item in third] == [item["job_key"] for item in first]


def test_plan_jobs_requires_a_valid_graph() -> None:
    broken = _graph()
    broken["steps"][0]["reactants"] = ["sp_missing"]
    with pytest.raises(contracts.ContractError):
        api.plan_jobs(broken, _profile("L2"))


# ---------------------------------------------------------------------------
# Dry-run execution and assets
# ---------------------------------------------------------------------------


def test_run_pending_dry_run_emits_contract_assets(tmp_path: Path) -> None:
    graph = _graph()
    obligations = _plan("L2", graph)
    result = _run(tmp_path / "run", graph=graph, obligations=obligations)
    run_dir = tmp_path / "run"

    assert result["status"] == "complete"
    assert result["dry_run"] is True
    assert result["counts"]["done"] == len(obligations)
    assert result["counts"]["failed"] == 0
    # The dry-run executor writes no QC output files (xyz/out/log); only the
    # deterministic refinement-manifest sidecars for TS evidence are created.
    qc_outputs = [
        path
        for path in (run_dir / "assets").rglob("*")
        if path.is_file() and path.suffix not in {".json"}
    ]
    assert qc_outputs == []

    payload = _payload(run_dir)
    contracts.validate_qc_asset(payload)  # raises on structural violation
    report = api.validate_assets(payload, graph)
    assert report["ok"] is True, report["errors"]
    assert report["checked"] == len(obligations)

    by_job = _by_job_key(payload)
    outcome_by_obligation = {
        item["obligation_id"]: item for item in result["obligations"]
    }
    for item in obligations:
        asset = by_job[item["job_key"]]
        outcome = outcome_by_obligation[item["obligation_id"]]
        # Per-obligation outcome and its asset entry always agree.
        assert asset["status"] == outcome["status"] == "done"
        assert asset["level"] == item["level"]
        assert asset["profile_id"] == item["profile_id"]
        assert asset["job_type"] == item["job_type"]
        assert asset["role"] in contracts.SPECIES_ROLES
        # Stable 64-hex geometry digest.
        assert len(asset["geometry_sha256"]) == 64
        int(asset["geometry_sha256"], 16)
        # Energy: from the profile's method, hartree, gas reference.
        assert asset["energy"]["method"] == item["method"]
        assert isinstance(asset["energy"]["hartree"], float)
        assert asset["energy"]["reference"] == "gas"
        assert asset["units"]["energy"] == "hartree"
        # Files are audit references only: relative paths with stable hashes.
        for file_entry in asset["files"]:
            path = Path(file_entry["path"])
            assert not path.is_absolute()
            assert ".." not in path.parts
            assert len(file_entry["sha256"]) == 64
        assert item["job_type"] == asset["job_type"]

        # F-facing evidence: charges/centers/orbitals are complete enough for
        # F1/F3 to resolve real values (see the F integration test below).
        evidence = asset["evidence"]
        assert len(evidence["charges"]) == item["expected_atom_count"]
        assert evidence["charge_model"] == "mulliken"
        assert evidence["reaction_center_atoms"]
        assert evidence["reaction_center_bonds"]
        if asset["job_type"] == "single_point":
            assert evidence["homo_hartree"] < evidence["lumo_hartree"]
            assert evidence["homo_lumo_gap_hartree"] > 0
        if item["job_type"] == "ts_opt":
            assert len(evidence["forming_distances_angstrom"]) == len(
                evidence["reaction_center_bonds"]
            )
            assert 100.0 <= evidence["center_angle_degree"] <= 150.0

    # Frequency evidence: minimum 0 imaginary modes, TS exactly one target mode.
    for asset in payload["assets"]:
        if asset["job_type"] not in {"frequency", "ts_opt"}:
            continue
        frequencies = asset["evidence"]["frequencies_cm1"]
        negative = [value for value in frequencies if value < 0]
        expected = 1 if asset["role"] == "ts" else 0
        assert len(negative) == expected
        if expected == 1:
            assert asset["evidence"]["ts_mode_valid"] is True

    # IRC evidence: forward/reverse connect the graph step's two sides.
    steps = {step["step_id"]: step for step in graph["steps"]}
    irc_assets = [
        asset
        for asset in payload["assets"]
        if asset["job_type"] == "irc" and asset["status"] == "done"
    ]
    assert len(irc_assets) == 3
    for asset in irc_assets:
        step = steps[asset["step_id"]]
        endpoints = asset["evidence"]["irc_endpoints"]
        assert endpoints["forward"] == step["products"][0]
        assert endpoints["reverse"] == step["reactants"][0]
        assert endpoints["forward"] != endpoints["reverse"]
        assert asset["evidence"]["endpoint_ok"] is True
        assert asset["evidence"]["identity_ok"] is True

    # Every edge-bound TS asset carries a minimal refinement_manifest_v1 sidecar
    # whose geometry hash matches the asset.
    payload_by_id = {asset["asset_id"]: asset for asset in payload["assets"]}
    ts_assets = [asset for asset in payload["assets"] if asset["role"] == "ts"]
    assert ts_assets
    for asset in ts_assets:
        relative = asset["evidence"].get("refinement_manifest")
        assert relative, f"TS asset {asset['asset_id']} has no manifest pointer"
        manifest_path = run_dir / relative
        assert manifest_path.is_file()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["schema_version"] == "refinement_manifest_v1"
        assert manifest["profile_id"] == asset["profile_id"]
        structure = manifest["structures"][0]
        assert structure["geometry_hash"] == asset["geometry_sha256"]
        assert structure["role"] == "ts"
        assert structure["irc_status"] == "complete"
        assert structure["ts_classification"]["stationary_point_class"] == "valid_target_ts"
        assert payload_by_id[asset["asset_id"]]["geometry_sha256"] == asset["geometry_sha256"]
    assert len({asset["step_id"] for asset in ts_assets}) == 3


def test_dry_run_assets_are_byte_stable_for_same_job_key(tmp_path: Path) -> None:
    graph = _graph()
    obligations = _plan("L2", graph)
    first = _run(tmp_path / "first", graph=graph, obligations=obligations)
    second = _run(tmp_path / "second", graph=graph, obligations=obligations)
    assert first["counts"]["done"] == second["counts"]["done"]
    view_first = _asset_view(_payload(tmp_path / "first"))
    view_second = _asset_view(_payload(tmp_path / "second"))
    # Every derived value is a pure function of the cache key.
    for job_key, payload in view_first.items():
        assert payload == view_second[job_key]


def test_run_pending_sqlite_idempotency_and_resume_reuse(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    obligations = _plan("L2")
    first = _run(out_dir, obligations=obligations)
    assert first["counts"]["executed"] == len(obligations)
    first_bytes = (out_dir / contracts.FILE_QC_ASSET).read_bytes()

    second = _run(out_dir, obligations=obligations, resume=True)
    assert second["counts"]["reused"] == len(obligations)
    assert second["counts"]["executed"] == 0
    assert second["counts"]["done"] == len(obligations)
    # A resumed no-op run rewrites the identical asset file.
    assert (out_dir / contracts.FILE_QC_ASSET).read_bytes() == first_bytes

    with JobStore(out_dir / contracts.FILE_JOB_STORE) as store:
        assert store.schema_version() == contracts.SCHEMA_JOB_STATE
        rows = store.all_rows()
        assert len(rows) == len(obligations)
        assert all(row["status"] == "done" for row in rows)
        assert all(int(row["attempts"]) == 1 for row in rows)
        assert len({row["job_key"] for row in rows}) == len(obligations)


def test_run_pending_resume_retries_only_failed_jobs(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    obligations = _plan("L2", graph)
    failing = obligations[40]
    first = _run(
        out_dir,
        graph=graph,
        obligations=obligations,
        executor={"kind": "dry_run", "fail_job_keys": [failing["job_key"]]},
    )
    assert first["status"] == "partial_failure"
    assert first["counts"]["failed"] == 1
    assert first["counts"]["done"] == len(obligations) - 1

    payload = _payload(out_dir)
    failed_assets = [
        asset for asset in payload["assets"] if asset["job_key"] == failing["job_key"]
    ]
    assert len(failed_assets) == 1
    assert failed_assets[0]["status"] == "failed"
    assert failed_assets[0]["energy"] is None

    second = _run(out_dir, graph=graph, obligations=obligations, resume=True)
    assert second["status"] == "complete"
    assert second["counts"]["reused"] == len(obligations) - 1
    assert second["counts"]["done"] == len(obligations)
    assert second["counts"]["failed"] == 0
    payload = _payload(out_dir)
    assert api.validate_assets(payload, graph)["ok"] is True
    recovered = [asset for asset in payload["assets"] if asset["job_key"] == failing["job_key"]]
    assert any(asset["status"] == "done" for asset in recovered)

    with JobStore(out_dir / contracts.FILE_JOB_STORE) as store:
        attempts = store.attempts(failing["job_key"])
        assert [entry["status"] for entry in attempts] == ["failed", "failed", "done"]
        other_row = store.get(obligations[0]["job_key"])
        assert other_row is not None and int(other_row["attempts"]) == 1


def test_run_pending_failure_is_isolated(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    obligations = _plan("L2", graph)
    failing = obligations[7]
    result = _run(
        out_dir,
        graph=graph,
        obligations=obligations,
        executor={"kind": "dry_run", "fail_job_types": [failing["job_type"]]},
    )
    # All jobs of that type fail; every other job still completes.
    expected_failed = sum(1 for item in obligations if item["job_type"] == failing["job_type"])
    assert result["status"] == "partial_failure"
    assert result["counts"]["failed"] == expected_failed
    assert result["counts"]["done"] == len(obligations) - expected_failed
    payload = _payload(out_dir)
    assert sum(1 for asset in payload["assets"] if asset["status"] == "failed") == expected_failed
    assert sum(1 for asset in payload["assets"] if asset["status"] == "done") == (
        len(obligations) - expected_failed
    )
    report = api.validate_assets(payload, graph)
    assert report["ok"] is True, report["errors"]


def test_failed_retry_never_replaces_usable_asset(tmp_path: Path) -> None:
    """A failed higher-level retry keeps the previously usable (done) asset."""

    out_dir = tmp_path / "run"
    graph = _graph()
    l2_obligations = _plan("L2", graph)
    first = _run(out_dir, graph=graph, obligations=l2_obligations)
    assert first["status"] == "complete"
    l2_payload = _payload(out_dir)
    l2_done = {
        asset["job_key"]: asset["asset_id"]
        for asset in l2_payload["assets"]
        if asset["status"] == "done"
    }
    assert len(l2_done) == len(l2_obligations)

    l1_obligations = _plan("L1", graph)
    second = _run(
        out_dir,
        graph=graph,
        obligations=l1_obligations,
        executor={
            "kind": "dry_run",
            "fail_job_keys": [item["job_key"] for item in l1_obligations],
        },
    )
    assert second["status"] == "failed"
    assert second["counts"]["failed"] == len(l1_obligations)

    payload = _payload(out_dir)
    preserved = {
        str(asset["job_key"]): asset["asset_id"]
        for asset in payload["assets"]
        if str(asset["job_key"]) in l2_done and asset["status"] == "done"
    }
    assert preserved == l2_done
    assert api.validate_assets(payload, graph)["ok"] is True
    # The failed L1 attempts are recorded as first-class failed assets.
    levels = {asset["level"] for asset in payload["assets"] if asset["status"] == "failed"}
    assert levels == {"L1"}


def test_run_pending_real_executor_is_a_skeleton_only(tmp_path: Path) -> None:
    graph = _graph()
    obligations = _plan("L2", graph)[:2]
    fake_executable = tmp_path / "orca.stub"
    fake_executable.write_text("stub", encoding="utf-8")

    skipped = _run(
        tmp_path / "skeleton",
        graph=graph,
        obligations=obligations,
        executor={"kind": "real", "executables": {"orca": str(fake_executable)}},
    )
    assert skipped["dry_run"] is False
    assert skipped["counts"]["skipped"] == 2
    assert skipped["counts"]["done"] == 0
    payload = _payload(tmp_path / "skeleton")
    assert all(asset["status"] == "skipped" for asset in payload["assets"])
    contracts.validate_qc_asset(payload)
    assert not (tmp_path / "skeleton" / "assets").exists()

    missing = _run(
        tmp_path / "missing",
        graph=graph,
        obligations=obligations,
        executor={"kind": "real", "executables": {}},
    )
    assert missing["status"] == "failed"
    assert missing["counts"]["failed"] == 2
    with pytest.raises(contracts.ContractError):
        _run(
            tmp_path / "bad",
            graph=graph,
            obligations=obligations,
            executor={"kind": "not-an-executor"},
        )


def test_run_pending_resource_admission(tmp_path: Path) -> None:
    graph = _graph()
    obligations = _plan("L2", graph)[:3]

    tight = _run(
        tmp_path / "tight",
        graph=graph,
        obligations=obligations,
        resources={
            "total_cores": 8,
            "cores_per_worker": 16,
            "total_memory_gb": 32,
            "memory_gb_per_worker": 8,
            "max_workers": 4,
        },
    )
    assert tight["resources"]["total_cores"] == 8
    assert tight["resources"]["cores_per_worker"] == 8
    assert tight["resources"]["effective_workers"] == 1

    roomy = _run(
        tmp_path / "roomy",
        graph=graph,
        obligations=obligations,
        resources={
            "total_cores": 32,
            "cores_per_worker": 8,
            "total_memory_gb": 64,
            "memory_gb_per_worker": 8,
            "max_workers": 4,
        },
    )
    assert roomy["resources"]["effective_workers"] == 4


# ---------------------------------------------------------------------------
# Evidence validation (negative cases)
# ---------------------------------------------------------------------------


def test_validate_assets_rejects_bad_imaginary_modes(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    _run(out_dir, graph=graph, obligations=_plan("L2", graph))
    payload = _payload(out_dir)

    # A minimum with an imaginary frequency is invalid.
    minimum_payload = _mutated(payload)
    minimum_asset = next(
        asset
        for asset in minimum_payload["assets"]
        if asset["job_type"] == "frequency" and asset["role"] == "product"
    )
    minimum_asset["evidence"]["frequencies_cm1"] = [-220.0, 100.0, 210.0]
    report = api.validate_assets(minimum_payload, graph)
    assert report["ok"] is False
    assert any(error["code"] == "imaginary_mode_mismatch" for error in report["errors"])

    # A TS without its target imaginary mode (and without ts_mode_valid) is invalid.
    ts_payload = _mutated(payload)
    ts_asset = next(asset for asset in ts_payload["assets"] if asset["job_type"] == "ts_opt")
    ts_asset["evidence"]["frequencies_cm1"] = [100.0, 200.0, 300.0]
    ts_asset["evidence"].pop("ts_mode_valid", None)
    report = api.validate_assets(ts_payload, graph)
    codes = {error["code"] for error in report["errors"]}
    assert "imaginary_mode_mismatch" in codes
    assert "ts_mode_invalid" in codes


def test_validate_assets_rejects_bad_units_paths_and_energy(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    _run(out_dir, graph=graph, obligations=_plan("L2", graph))
    payload = _payload(out_dir)

    bad_units = _mutated(payload)
    bad_units["assets"][0]["units"]["energy"] = "kcal/mol"
    report = api.validate_assets(bad_units, graph)
    assert any(error["code"] == "units_not_hartree" for error in report["errors"])

    bad_path = _mutated(payload)
    bad_path["assets"][0]["files"][0]["path"] = "../escape.xyz"
    report = api.validate_assets(bad_path, graph)
    assert any(error["code"] == "file_path_invalid" for error in report["errors"])

    bad_energy = _mutated(payload)
    bad_energy["assets"][0]["energy"]["hartree"] = "not-a-number"
    report = api.validate_assets(bad_energy, graph)
    assert any(error["code"] == "energy_value_invalid" for error in report["errors"])


def test_validate_assets_rejects_bad_irc_endpoints(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    _run(out_dir, graph=graph, obligations=_plan("L2", graph))
    payload = _payload(out_dir)

    identical = _mutated(payload)
    irc_asset = next(asset for asset in identical["assets"] if asset["job_type"] == "irc")
    endpoints = irc_asset["evidence"]["irc_endpoints"]
    endpoints["reverse"] = endpoints["forward"]
    report = api.validate_assets(identical, graph)
    assert any(error["code"] == "irc_endpoints_identical" for error in report["errors"])

    wrong_side = _mutated(payload)
    irc_asset = next(asset for asset in wrong_side["assets"] if asset["job_type"] == "irc")
    step = next(step for step in graph["steps"] if step["step_id"] == irc_asset["step_id"])
    irc_asset["evidence"]["irc_endpoints"]["forward"] = step["reactants"][0]
    irc_asset["evidence"]["irc_endpoints"]["reverse"] = step["reactants"][-1]
    report = api.validate_assets(wrong_side, graph)
    assert any(
        error["code"] in {"irc_endpoint_identity_mismatch", "irc_endpoints_identical"}
        for error in report["errors"]
    )


def test_validate_assets_superseded_semantics(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    _run(out_dir, graph=graph, obligations=_plan("L2", graph))
    payload = _payload(out_dir)
    done_asset = next(asset for asset in payload["assets"] if asset["status"] == "done")

    # A superseded entry must point at a usable done asset.
    superseded = _mutated(payload)
    clone = _mutated(done_asset)
    clone["asset_id"] = "qc_superseded_placeholder"
    clone["status"] = "superseded"
    clone["energy"] = None
    clone["files"] = []
    clone["evidence"] = {"superseded_by": done_asset["asset_id"]}
    superseded["assets"].append(clone)
    assert api.validate_assets(superseded, graph)["ok"] is True

    dangling = _mutated(superseded)
    dangling["assets"][-1]["evidence"]["superseded_by"] = "qc_missing_target"
    report = api.validate_assets(dangling, graph)
    assert any(error["code"] == "superseded_target_missing" for error in report["errors"])

    # A failed asset cannot claim to replace usable output.
    bad_failure = _mutated(payload)
    clone = _mutated(done_asset)
    clone["asset_id"] = "qc_failed_placeholder"
    clone["status"] = "failed"
    clone["energy"] = None
    clone["files"] = []
    clone["evidence"] = {"supersedes": done_asset["asset_id"]}
    bad_failure["assets"].append(clone)
    report = api.validate_assets(bad_failure, graph)
    assert any(
        error["code"] == "failed_asset_would_override_usable"
        for error in report["errors"]
    )


def test_validate_assets_requires_done_asset_to_match_graph(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    _run(out_dir, graph=graph, obligations=_plan("L2", graph))
    payload = _payload(out_dir)
    mutated = _mutated(payload)
    mutated["assets"][0]["species_id"] = "sp_not_in_graph"
    report = api.validate_assets(mutated, graph)
    assert any(error["code"] == "unknown_species" for error in report["errors"])


# ---------------------------------------------------------------------------
# Store primitives
# ---------------------------------------------------------------------------


def test_job_store_lease_idempotency_and_attempts(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "job_state.sqlite")
    store.connect()
    try:
        obligation = {
            "job_key": "a" * 64,
            "obligation_id": "ob_test",
            "level": "L2",
            "profile_id": "v5_test",
            "job_type": "geometry_opt",
            "species_id": "sp_test",
            "role": "product",
            "cache_key": {"x": 1},
        }
        store.ensure(obligation, max_attempts=2)
        assert store.get(obligation["job_key"])["status"] == "pending"
        store.ensure(obligation, max_attempts=2)  # idempotent insert
        assert store.row_count() == 1

        assert store.acquire(obligation["job_key"], owner="runner-a", lease_seconds=60) is True
        assert store.get(obligation["job_key"])["status"] == "running"
        assert store.acquire(obligation["job_key"], owner="runner-b", lease_seconds=60) is False

        store.mark_done(obligation["job_key"], asset_id="qc_done", owner="runner-a")
        row = store.get(obligation["job_key"])
        assert row["status"] == "done"
        assert row["asset_id"] == "qc_done"
        assert int(row["attempts"]) == 1

        # A failed retry preserves the usable asset and records the attempt.
        assert store.acquire(obligation["job_key"], owner="runner-b", lease_seconds=60) is True
        store.record_attempt(
            obligation["job_key"], status="failed", asset_id="qc_failed", error="boom"
        )
        store.mark_failed(
            obligation["job_key"],
            error="boom",
            owner="runner-b",
            preserve_asset_id="qc_done",
        )
        row = store.get(obligation["job_key"])
        assert row["status"] == "done"
        assert row["asset_id"] == "qc_done"
        assert row["last_error"] == "boom"
        assert [entry["status"] for entry in store.attempts(obligation["job_key"])] == ["failed"]

        # An expired lease can be stolen instead of deadlocking resume.
        store.connection.execute(
            "UPDATE jobs SET status='running', lease_owner='runner-c',"
            " lease_expires_utc='2000-01-01T00:00:00Z' WHERE job_key=?",
            (obligation["job_key"],),
        )
        store.connection.commit()
        assert store.acquire(obligation["job_key"], owner="runner-d", lease_seconds=60) is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_plan_run_resume_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_dir = tmp_path / "cli"
    graph_path = str(FIXTURE)

    assert cli.main(["plan", "--graph", graph_path, "--level", "L2", "--out", str(out_dir), "--json"]) == 0
    plan_summary = json.loads(capsys.readouterr().out)
    assert plan_summary["command"] == "plan"
    assert plan_summary["obligations"] == 42
    assert plan_summary["job_type_counts"]["irc"] == 3
    obligations_path = out_dir / "obligations.json"
    assert obligations_path.exists()

    run_dir = out_dir / "run"
    assert (
        cli.main(
            [
                "run",
                "--graph",
                graph_path,
                "--obligations",
                str(obligations_path),
                "--out",
                str(run_dir),
                "--dry-run",
                "--json",
            ]
        )
        == 0
    )
    run_summary = json.loads(capsys.readouterr().out)
    assert run_summary["status"] == "complete"
    assert run_summary["counts"]["done"] == 42
    payload = _payload(run_dir)
    contracts.validate_qc_asset(payload)
    assert api.validate_assets(payload, _graph())["ok"] is True

    assert (
        cli.main(
            [
                "resume",
                "--graph",
                graph_path,
                "--obligations",
                str(obligations_path),
                "--out",
                str(run_dir),
                "--dry-run",
                "--json",
            ]
        )
        == 0
    )
    resume_summary = json.loads(capsys.readouterr().out)
    assert resume_summary["command"] == "resume"
    assert resume_summary["counts"]["reused"] == 42
    assert resume_summary["counts"]["executed"] == 0

    assert cli.main(["plan", "--graph", str(tmp_path / "missing.json"), "--level", "L2", "--out", str(tmp_path / "x")]) == cli.EXIT_INPUT_ERROR


def test_cli_resources_argument(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    graph_path = str(FIXTURE)
    out_dir = tmp_path / "cli"
    assert cli.main(["plan", "--graph", graph_path, "--level", "L4", "--out", str(out_dir), "--json"]) == 0
    capsys.readouterr()
    resources_path = tmp_path / "resources.json"
    resources_path.write_text(
        json.dumps({"total_cores": 32, "cores_per_worker": 8, "total_memory_gb": 64,
                    "memory_gb_per_worker": 8, "max_workers": 4}),
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "run",
                "--graph",
                graph_path,
                "--obligations",
                str(out_dir / "obligations.json"),
                "--out",
                str(out_dir / "run"),
                "--dry-run",
                "--resources",
                str(resources_path),
                "--json",
            ]
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["resources"]["effective_workers"] == 4

# ---------------------------------------------------------------------------
# Step-level TS chains (graph without an explicit TS species -- V5 M0 default)
# ---------------------------------------------------------------------------


def _graph_without_ts_species() -> dict[str, Any]:
    graph = _graph()
    ts_ids = {
        str(species["species_id"])
        for species in graph["species"]
        if str(species.get("role")) == "ts"
    }
    graph["species"] = [
        species for species in graph["species"] if species["species_id"] not in ts_ids
    ]
    for step in graph["steps"]:
        step["transition_state_id"] = None
    return graph


def test_plan_jobs_emits_step_level_ts_chain_without_ts_species() -> None:
    graph = _graph_without_ts_species()
    obligations = _plan("L2", graph)
    assert job_type_counts(obligations) == {
        "frequency": 9,
        "geometry_opt": 6,
        "irc": 3,
        "peb_scan": 3,
        "single_point": 18,
        "ts_opt": 3,
    }
    assert not any(
        str(item.get("species_id") or "").startswith("sp_ts_") for item in obligations
    )

    ts_jobs = [item for item in obligations if item["step_id"] and item["role"] == "ts"]
    assert ts_jobs
    assert {item["step_id"] for item in ts_jobs} == {"st_cycle_a", "st_cycle_b", "st_comp"}
    assert {item["job_type"] for item in ts_jobs} <= {
        "ts_opt",
        "frequency",
        "irc",
        "single_point",
    }
    for item in ts_jobs:
        assert item["species_id"] is None
        assert item["step_id"]
        assert item["role"] == "ts"
    assert {
        item["job_spec"] for item in ts_jobs if item["job_type"] == "single_point"
    } == {"single_point", "single_point_bridge"}

    by_id = {item["obligation_id"]: item for item in obligations}
    ts_opt = [item for item in ts_jobs if item["job_type"] == "ts_opt"]
    for item in ts_opt:
        assert by_id[item["depends_on"][0]]["job_type"] == "peb_scan"
    irc = [item for item in ts_jobs if item["job_type"] == "irc"]
    for item in irc:
        assert by_id[item["depends_on"][0]]["job_type"] == "frequency"


def test_step_level_ts_dry_run_matches_explicit_ts_contract_and_L4_scope(
    tmp_path: Path,
) -> None:
    graph = _graph_without_ts_species()
    obligations = _plan("L2", graph)
    run_dir = tmp_path / "step_ts"
    result = _run(run_dir, graph=graph, obligations=obligations)
    assert result["status"] == "complete"
    payload = _payload(run_dir)
    report = api.validate_assets(payload, graph)
    assert report["ok"] is True, report["errors"]

    ts_assets = [asset for asset in payload["assets"] if asset["role"] == "ts"]
    assert len({asset["step_id"] for asset in ts_assets}) == 3
    assert all(asset["species_id"] is None for asset in ts_assets)
    for asset in ts_assets:
        manifest = run_dir / str(asset["evidence"]["refinement_manifest"])
        assert manifest.is_file()
        structure = json.loads(manifest.read_text(encoding="utf-8"))["structures"][0]
        assert structure["geometry_hash"] == asset["geometry_sha256"]

    l4_profile = _profile("L4")
    l4_obligations = api.plan_jobs(graph, l4_profile)
    conformer = l4_obligations[0]
    ranked_sp = l4_obligations[1]
    assert conformer["job_type"] == "conformer_search"
    assert ranked_sp["job_type"] == "single_point"
    assert ranked_sp["conformer_scope"] == "ranked_retained_conformers"
    assert ranked_sp["depends_on"] == [conformer["obligation_id"]]
    l4_run = tmp_path / "l4"
    _run(l4_run, graph=graph, obligations=l4_obligations)
    l4_assets = _payload(l4_run)["assets"]
    ranked_asset = next(
        asset for asset in l4_assets if asset["job_type"] == "single_point"
    )
    assert ranked_asset["evidence"]["per_conformer"] is True
    assert ranked_asset["evidence"]["ranked"] is True
    assert ranked_asset["evidence"]["conformer_scope"] == "ranked_retained_conformers"
    conformer_asset = next(
        asset for asset in l4_assets if asset["job_type"] == "conformer_search"
    )
    assert conformer_asset["evidence"]["retention_rule"] == "electronic_energy_only"
    assert conformer_asset["evidence"]["n_retained"] <= conformer_asset["evidence"][
        "n_conformers"
    ]
    assert api.validate_assets(_payload(l4_run), graph)["ok"] is True


def test_dry_run_evidence_never_drives_real_f3_values(tmp_path: Path) -> None:
    """End-to-end M0 check: plan -> run(dry) -> Agent F extraction (D-027).

    The dry-run executor fabricates deterministic evidence; the round-3 rule-A5
    gate must turn that evidence into ``missing`` feature rows instead of "real"
    values.  This assertion is deliberately parallel to
    ``test_v5_m0_integration.py`` (same-batch update mandated by D-027).
    """

    rph_features_api = pytest.importorskip("rph_features.api")
    graph = _graph_without_ts_species()
    obligations = _plan("L2", graph)
    run_dir = tmp_path / "f3"
    _run(run_dir, graph=graph, obligations=obligations)
    bundle = rph_features_api.extract_features(
        graph, run_dir / contracts.FILE_QC_ASSET, work_dir=run_dir
    )
    assert bundle["qc_calls"] == 0
    assert bundle["features_execution_mode"] == "dry_run"
    assert bundle["execution_modes"]["overall"] == "dry_run"
    assert bundle["execution_modes"]["real"] == 0
    assert bundle["execution_modes"]["dry_run"] > 0

    path_rows = bundle["tables"]["path"].to_dict("records")

    def values(feature_id: str) -> dict[str, dict[str, Any]]:
        return {
            str(row["entity_id"]): row
            for row in path_rows
            if str(row["feature_id"]) == feature_id
        }

    # No dry-run value may be presented as a real F3 feature.
    for feature_id in (
        "F3.delta_e_barrier_kcal",
        "F3.reaction_energy_kcal",
        "F3.ts_n_imaginary_frequencies",
        "F3.ts_mode_valid",
        "F3.irc_endpoint_ok",
        "F3.ts_forming_distance_1_angstrom",
    ):
        rows = values(feature_id)
        for step_id in ("st_cycle_a", "st_cycle_b", "st_comp"):
            row = rows[step_id]
            assert row["status"] == "missing", (feature_id, row)
            assert row["reason"] == "execution_mode_not_real", (feature_id, row)
            assert row["execution_mode"] == "dry_run"
            assert row["value"] is None or row["value"] != row["value"]

    # The declared refinement manifests are still read and recorded (they are
    # provenance of the dry-run, not a source of real numbers).
    gates = bundle["provenance"]["manifest_validation"]
    for step_id in ("st_cycle_a", "st_cycle_b", "st_comp"):
        assert gates[step_id]["status"] in {"valid", "not_declared"}

    species_rows = bundle["tables"]["species"].to_dict("records")

    def species_values(feature_id: str) -> dict[str, dict[str, Any]]:
        return {
            str(row["entity_id"]): row
            for row in species_rows
            if str(row["feature_id"]) == feature_id
        }

    for feature_id in ("F1.homo_hartree", "F1.lumo_hartree", "F1.center_charge_e"):
        for species_id, row in species_values(feature_id).items():
            assert row["status"] == "missing", (feature_id, species_id, row)
            assert row["execution_mode"] in {"dry_run", "unknown"}

    for asset_id, entry in bundle["provenance"]["source_assets"].items():
        assert entry["execution_mode"] == "dry_run"
        assert entry["feature_usable"] is False
        assert entry["gate_reason"] == "execution_mode_not_real"


def test_cli_run_defaults_to_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without --dry-run the CLI must still be dry-run (help text is the contract)."""

    out_dir = tmp_path / "cli_default"
    graph_path = str(FIXTURE)
    assert cli.main(["plan", "--graph", graph_path, "--level", "L2", "--out", str(out_dir)]) == 0
    capsys.readouterr()

    run_dir = out_dir / "run"
    assert (
        cli.main(
            [
                "run",
                "--graph",
                graph_path,
                "--obligations",
                str(out_dir / "obligations.json"),
                "--out",
                str(run_dir),
                "--json",
            ]
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["dry_run"] is True
    assert summary["counts"]["failed"] == 0
    assert summary["counts"]["done"] == 42
    assets = _payload(run_dir)["assets"]
    assert assets and all(asset.get("synthetic") is True for asset in assets)


def test_cli_run_real_selects_qc_executor(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``run --real`` dispatches to the real QC executor without launching QC.

    The CLI must pass ``{"kind": "qc"}`` to ``api.run_pending``; a previous
    version of this test asserted an ``--executable`` input error, which made
    the test launch a real job and hang once ``--real`` started selecting the
    QC executor.
    """

    out_dir = tmp_path / "cli_real"
    graph_path = str(FIXTURE)
    assert cli.main(["plan", "--graph", graph_path, "--level", "L2", "--out", str(out_dir)]) == 0
    capsys.readouterr()

    captured: dict[str, Any] = {}

    def fake_run_pending(obligations: Any, resources: Any, **kwargs: Any) -> dict[str, Any]:
        captured["obligations"] = obligations
        captured["resources"] = resources
        captured.update(kwargs)
        return {
            "status": "complete",
            "counts": {"done": len(obligations), "failed": 0, "skipped": 0, "reused": 0},
            "failures": [],
        }

    monkeypatch.setattr(api, "run_pending", fake_run_pending)
    run_dir = out_dir / "run"
    assert (
        cli.main(
            [
                "run",
                "--graph",
                graph_path,
                "--obligations",
                str(out_dir / "obligations.json"),
                "--out",
                str(run_dir),
                "--real",
                "--json",
            ]
        )
        == cli.EXIT_OK
    )
    assert captured["executor"] == {"kind": "qc"}
    summary = json.loads(capsys.readouterr().out)
    assert summary["command"] == "run"
    assert summary["status"] == "complete"
    # Nothing was executed: the fake executor returns without touching jobs.
    assert not (run_dir / "work" / "jobs").exists()


# ---------------------------------------------------------------------------
# Identity null semantics: obligations and dry-run assets (R3-3)
# ---------------------------------------------------------------------------


def _null_identity_graph() -> dict[str, Any]:
    """Contract-valid graph whose species all carry an explicit null identity."""

    return {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_null_identity_plan",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": [
            {
                "species_id": "sp_null_nitrone",
                "role": "active_species",
                "smiles": "C[N+]([O-])=C",
                "canonical_smiles": "C[N+]([O-])=C",
                "mapped_smiles": "[CH3:1][N+:2]([O-:3])=[CH2:4]",
                "formula": "C2H5NO",
                "charge": None,
                "multiplicity": None,
            },
            {
                "species_id": "sp_null_ethene",
                "role": "dipolarophile",
                "smiles": "C=C",
                "canonical_smiles": "C=C",
                "mapped_smiles": "[CH2:5]=[CH2:6]",
                "formula": "C2H4",
                "charge": None,
                "multiplicity": None,
            },
            {
                "species_id": "sp_null_product",
                "role": "product",
                "smiles": "CN1OCC1",
                "canonical_smiles": "CN1OCC1",
                "mapped_smiles": "[CH3:1][N:2]1[O:3][CH2:5][CH2:6]1",
                "formula": "C4H9NO",
                "charge": None,
                "multiplicity": None,
            },
        ],
        "steps": [
            {
                "step_id": "st_null",
                "pathway_id": "pw_null",
                "reactants": ["sp_null_nitrone", "sp_null_ethene"],
                "products": ["sp_null_product"],
                "bond_edits": [
                    {"op": "form", "a": 0, "b": 1, "order": 1.0},
                    {"op": "form", "a": 2, "b": 3, "order": 1.0},
                ],
            }
        ],
        "pathways": [
            {
                "pathway_id": "pw_null",
                "kind": "main",
                "product_species_id": "sp_null_product",
                "step_ids": ["st_null"],
                "review_status": "approved",
            }
        ],
    }


def test_plan_jobs_preserves_null_identity_on_species_obligations() -> None:
    graph = _null_identity_graph()
    contracts.validate_reaction_graph(graph)
    obligations = api.plan_jobs(graph, _profile("L2"))
    assert obligations

    species_obligations = [item for item in obligations if item["species_id"]]
    assert species_obligations
    for item in species_obligations:
        assert item["charge"] is None
        assert item["multiplicity"] is None
        assert item["species_id"] in {
            "sp_null_nitrone",
            "sp_null_ethene",
            "sp_null_product",
        }
    # A step-complex obligation has no species identity of its own: it inherits
    # the declared reactant state, which is unresolved here -- never 0/1.
    step_obligations = [item for item in obligations if item["species_id"] is None]
    assert step_obligations
    assert {(item["charge"], item["multiplicity"]) for item in step_obligations} == {
        (None, None)
    }


def test_plan_jobs_step_complex_inherits_declared_singlet_state() -> None:
    graph = _null_identity_graph()
    for species in graph["species"]:
        species["charge"] = 0
        species["multiplicity"] = 1
    contracts.validate_reaction_graph(graph)
    obligations = api.plan_jobs(graph, _profile("L2"))
    step_obligations = [item for item in obligations if item["species_id"] is None]
    assert step_obligations
    # Frozen Wave-0-style neutral closed-shell steps keep the historical 0/1
    # derived from their declared singlet reactants (behaviour unchanged).
    assert {(item["charge"], item["multiplicity"]) for item in step_obligations} == {
        (0, 1)
    }

    # An open-shell reactant makes the complex multiplicity unresolved.
    open_shell = _null_identity_graph()
    for species in open_shell["species"]:
        species["charge"] = 0
        species["multiplicity"] = 1
    open_shell["species"][0]["multiplicity"] = 3
    obligations = api.plan_jobs(open_shell, _profile("L2"))
    step_obligations = [item for item in obligations if item["species_id"] is None]
    assert step_obligations
    assert {(item["charge"], item["multiplicity"]) for item in step_obligations} == {
        (0, None)
    }


def test_plan_jobs_null_identity_spreads_into_job_keys() -> None:
    null_graph = _null_identity_graph()
    resolved_graph = json.loads(json.dumps(null_graph))
    for species in resolved_graph["species"]:
        species["charge"] = 0
        species["multiplicity"] = 1

    null_obligations = api.plan_jobs(null_graph, _profile("L2"))
    resolved_obligations = api.plan_jobs(resolved_graph, _profile("L2"))
    null_species_keys = {
        item["job_key"] for item in null_obligations if item["species_id"]
    }
    resolved_species_keys = {
        item["job_key"] for item in resolved_obligations if item["species_id"]
    }
    # The identity participates in the cache key, so an unresolved species is a
    # different cache identity -- and a null is never equal to 0/1.
    assert null_species_keys.isdisjoint(resolved_species_keys)
    # Re-planning is deterministic.
    assert [item["job_key"] for item in null_obligations] == [
        item["job_key"] for item in api.plan_jobs(null_graph, _profile("L2"))
    ]


def test_dry_run_asset_keeps_null_identity(tmp_path: Path) -> None:
    graph = _null_identity_graph()
    obligations = api.plan_jobs(graph, _profile("L2"))
    result = _run(tmp_path / "run", graph=graph, obligations=obligations)
    assert result["status"] == "complete"
    payload = _payload(tmp_path / "run")
    null_assets = [
        asset
        for asset in payload["assets"]
        if asset["species_id"] in {"sp_null_nitrone", "sp_null_ethene", "sp_null_product"}
    ]
    assert null_assets
    assert all(asset["charge"] is None for asset in null_assets)
    assert all(asset["multiplicity"] is None for asset in null_assets)
    # A synthetic asset must not invent an electronic state, and the asset file
    # is still structurally valid.
    assert all(asset["synthetic"] is True for asset in null_assets)
    assert api.validate_assets(payload, graph)["ok"] is True


# ---------------------------------------------------------------------------
# Reuse gate + attempt directories (R3-4): A-2 / F-1 / S4-9
# ---------------------------------------------------------------------------

_FAKE_GEOMETRY = {"value": "3\ng\nO 0 0 0.0\nH 0 0 1.0\nH 0 1 0.0\n"}


class _FakeQcExecutor:
    """A real-executor double that produces verifiable rule-A2 assets."""

    def __init__(self, **kwargs: Any) -> None:
        self.run_dir = Path(kwargs["run_dir"])
        self.config = kwargs.get("config") or {}

    def preview_input_geometry(self, item: dict[str, Any]) -> Path | None:
        path = self.run_dir / "work" / "preview_input.xyz"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_FAKE_GEOMETRY["value"], encoding="utf-8")
        return path

    def execute(
        self, item: dict[str, Any], *, run_id: str | None = None, attempt: int = 1
    ) -> Any:
        from rph_core.v5.planning.executor import JobOutcome

        geometry = self.preview_input_geometry(item)
        assert geometry is not None
        job_dir = (
            self.run_dir
            / "work"
            / "jobs"
            / str(item["obligation_id"])
            / f"attempt-{attempt}"
        )
        job_dir.mkdir(parents=True, exist_ok=True)
        deck = job_dir / "job.inp"
        deck.write_text("! r2SCAN-3c sp\n* xyz 0 1\n", encoding="utf-8")
        out_file = job_dir / "job.out"
        out_file.write_text(
            "FINAL SINGLE POINT ENERGY -10.0\n****ORCA TERMINATED NORMALLY****\n",
            encoding="utf-8",
        )
        return JobOutcome(
            status="done",
            job_type=str(item["job_type"]),
            level=str(item["level"]),
            obligation_id=str(item["obligation_id"]),
            input_geometry=geometry,
            result_geometry=geometry,
            output_file=out_file,
            input_deck=deck,
            job_directory=job_dir,
            terminated_normally=True,
            energy_hartree=-10.0,
            converged=True,
            orca_version="6.1.1",
            charge=item.get("charge"),
            multiplicity=item.get("multiplicity"),
        )

    def write_geometry_index(self) -> Path:
        return self.run_dir / "geometry_index.json"


def _single_point_obligation(graph: dict[str, Any]) -> dict[str, Any]:
    return next(
        item for item in _plan("L2", graph) if item["job_type"] == "single_point"
    )


def _fake_qc(monkeypatch: pytest.MonkeyPatch) -> None:
    import rph_core.v5.planning.executor as executor_pkg

    monkeypatch.setattr(executor_pkg, "RealExecutor", _FakeQcExecutor)


def test_real_run_reuses_a_matching_real_asset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    obligation = _single_point_obligation(graph)
    _fake_qc(monkeypatch)
    out_dir = tmp_path / "run"

    first = _run(out_dir, graph=graph, obligations=[obligation], executor={"kind": "qc"})
    assert first["status"] == "complete"
    assert first["counts"]["executed"] == 1
    asset = _payload(out_dir)["assets"][0]
    assert asset["execution_mode"] == "real"
    assert asset["input_fingerprint"].startswith("sha256:")

    second = _run(
        out_dir, graph=graph, obligations=[obligation], executor={"kind": "qc"}, resume=True
    )
    assert second["counts"]["reused"] == 1
    assert second["counts"]["executed"] == 0
    assert second["obligations"][0]["reuse_reason"] == "reusable"


def test_a2_changed_input_geometry_forces_reexecution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Negative case A-2: same job_key, changed geometry -> no reuse."""

    graph = _graph()
    obligation = _single_point_obligation(graph)
    _fake_qc(monkeypatch)
    out_dir = tmp_path / "run"
    monkeypatch.setitem(_FAKE_GEOMETRY, "value", "3\ng\nO 0 0 0.0\nH 0 0 1.0\nH 0 1 0.0\n")

    first = _run(out_dir, graph=graph, obligations=[obligation], executor={"kind": "qc"})
    assert first["status"] == "complete"
    old_asset = _payload(out_dir)["assets"][0]
    assert old_asset["status"] == "done"
    assert old_asset["attempt"] == 1

    # The upstream geometry changes, so the stored fingerprint no longer
    # describes the request.
    _FAKE_GEOMETRY["value"] = "3\ng\nO 0 0 0.2\nH 0 0 1.2\nH 0 1 0.2\n"
    second = _run(
        out_dir, graph=graph, obligations=[obligation], executor={"kind": "qc"}, resume=True
    )

    assert second["counts"]["reused"] == 0
    assert second["counts"]["executed"] == 1
    assert second["obligations"][0]["reuse_rejected_reason"] == "input_fingerprint_changed"
    payload = _payload(out_dir)
    by_id = {asset["asset_id"]: asset for asset in payload["assets"]}
    old_now = by_id[old_asset["asset_id"]]
    assert old_now["status"] == "superseded"
    new_asset = next(
        asset
        for asset in payload["assets"]
        if asset["status"] == "done" and asset["job_key"] == obligation["job_key"]
    )
    assert new_asset["attempt"] == 2
    assert old_now["superseded_by"] == new_asset["asset_id"]
    assert api.validate_assets(payload, graph)["ok"] is True


def test_f1_dry_run_asset_is_never_reused_for_a_real_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    obligation = _single_point_obligation(graph)
    out_dir = tmp_path / "run"
    monkeypatch.setitem(_FAKE_GEOMETRY, "value", "3\ng\nO 0 0 0.0\nH 0 0 1.0\nH 0 1 0.0\n")

    dry = _run(out_dir, graph=graph, obligations=[obligation])
    assert dry["counts"]["done"] == 1
    dry_asset = _payload(out_dir)["assets"][0]
    assert dry_asset["execution_mode"] == "dry_run"
    assert dry_asset["synthetic"] is True

    _fake_qc(monkeypatch)
    real = _run(
        out_dir, graph=graph, obligations=[obligation], executor={"kind": "qc"}, resume=True
    )

    # The synthetic record never satisfies a real request.
    assert real["counts"]["reused"] == 0
    assert real["counts"]["executed"] == 1
    payload = _payload(out_dir)
    real_assets = [
        asset for asset in payload["assets"] if asset["execution_mode"] == "real"
    ]
    assert len(real_assets) == 1 and real_assets[0]["status"] == "done"
    superseded = next(
        asset for asset in payload["assets"] if asset["asset_id"] == dry_asset["asset_id"]
    )
    assert superseded["status"] == "superseded"
    assert api.validate_assets(payload, graph)["ok"] is True


def test_dry_run_reuses_a_legacy_synthetic_asset(
    tmp_path: Path,
) -> None:
    """A pre-execution_mode dry-run record still satisfies a dry-run request."""

    graph = _graph()
    obligation = _single_point_obligation(graph)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    asset = asset_module.build_asset(
        obligation,
        graph=graph,
        run_id="v5-legacy-run",
        attempt=1,
        status="done",
        synthetic=True,
    )
    # Simulate a historical asset: no execution_mode yet (D-016).
    asset.pop("execution_mode")
    asset["evidence"] = {"legacy": True}
    payload = asset_module.build_asset_file(
        run_id="v5-legacy-run",
        profile_id=str(obligation["profile_id"]),
        graph_id=graph["graph_id"],
        assets=[asset],
        level=str(obligation["level"]),
        units={"energy": contracts.UNITS["energy_hartree"], "distance": contracts.UNITS["distance_angstrom"]},
    )
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)

    result = _run(run_dir, graph=graph, obligations=[obligation], resume=True)

    assert result["counts"]["reused"] == 1
    assert result["counts"]["executed"] == 0
    assert result["obligations"][0]["reuse_reason"] == "legacy_synthetic_asset"


def test_s4_9_identity_unresolved_is_recorded_failed_without_aborting(
    tmp_path: Path,
) -> None:
    """D-037: a rule-A4 refusal fails that obligation, never the whole batch."""

    graph = _null_identity_graph()
    contracts.validate_reaction_graph(graph)
    obligations = api.plan_jobs(graph, _profile("L2"))
    assert obligations

    result = api.run_pending(
        obligations,
        {},
        out_dir=tmp_path / "run",
        graph=graph,
        executor={"kind": "qc"},
        config={},
    )

    assert result["status"] == "failed"
    assert result["counts"]["failed"] == len(obligations)
    assert result["counts"]["done"] == 0
    assert len(result["failures"]) == len(obligations)
    for failure in result["failures"]:
        assert failure["reason"] == "identity_unresolved"
        assert "identity_unresolved" in (failure["error"] or "")
    # Rule A4 refuses before dispatch: no job directory and no QC launch at all.
    assert not (tmp_path / "run" / "work" / "jobs").exists()
    assert all(
        entry.get("reason") == "identity_unresolved" for entry in result["obligations"]
    )
    # Each refusal is recorded exactly once (no retries).
    with JobStore(tmp_path / "run" / contracts.FILE_JOB_STORE) as store:
        assert all(int(row["attempts"]) <= 1 for row in store.all_rows())
    payload = _payload(tmp_path / "run")
    contracts.validate_qc_asset(payload)
    assert all(asset["status"] == "failed" for asset in payload["assets"])
