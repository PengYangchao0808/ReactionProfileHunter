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
from rph_core.v5.planning.executor import JobOutcome, RealExecutor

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
    resource_class: str | None = None,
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
        resource_class=resource_class,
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
            if "method" in config_spec:
                assert spec["method"] == config_spec["method"]
            else:
                assert spec.get("method") is None
            assert spec["task"] == config_spec["task"]
            assert spec.get("engine") == config_spec["engine"]
        # Flattened FidelityProfile-style fields are derived from the job specs.
        assert profile["geometry_method"]
        assert profile["cores_per_worker"] == v5_config["resources"]["cores_per_worker"]

    l4 = _profile("L4", config=config)
    # 2026-12-10 caliber: ETKDGv3 + GFN-FF generation on the CPU,
    # electronic-energy ranking in the refinement job, r2SCAN-3c ranking
    # single point.  CREST and AvgFlow stay behind explicit engine switches.
    assert l4["jobs"]["conformer_generate"]["resource_class"] == "cpu"
    assert l4["jobs"]["conformer_generate"]["engine"] == "etkdg"
    assert l4["jobs"]["conformer_generate"]["parameters"]["target_accepted"] == 256
    assert l4["jobs"]["conformer_generate"]["parameters"]["fallback_frames"] == 200
    assert l4["jobs"]["conformer_generate"]["parameters"]["preselect_window_kcal"] == 6.0
    assert l4["jobs"]["conformer_generate"]["parameters"]["num_conformers"] == 2000
    assert l4["jobs"]["conformer_generate"]["parameters"]["gfnff"]["opt_level"] == "tight"
    assert l4["jobs"]["conformer_search"]["parameters"]["stereo_gate"] is False
    assert l4["jobs"]["conformer_search"]["parameters"]["stereo"]["min_accepted"] == 200
    assert l4["jobs"]["conformer_search"]["resource_class"] == "cpu"
    assert (
        l4["jobs"]["conformer_search"]["retention_rule"]
        == "electronic_energy_only"
    )
    assert l4["jobs"]["conformer_search"]["parameters"]["relaxation"]["opt_level"] == "tight"
    assert l4["jobs"]["conformer_search"]["parameters"]["thermochemistry"]["enabled"] is False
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
    assert l2["jobs"]["geometry_opt"]["method"] == "B97-3c"
    assert l2["jobs"]["ts_opt"]["route"] == "OptTS"
    assert l2["jobs"]["frequency"]["method"] == "B97-3c"
    assert l2["jobs"]["irc"]["method"] == "B97-3c"
    assert l2["jobs"]["irc"]["directions"] == "both"
    assert l2["jobs"]["single_point"]["method"] == "r2SCAN-3c"
    assert l2["jobs"]["single_point_bridge"]["method"] == "wB97M-V"
    assert l2["jobs"]["single_point_bridge"]["basis"] == "def2-TZVPP"
    assert l2["irc_enabled"] is True
    assert l2["bridge_sp_method"] == "wB97M-V"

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
        ("L4", {"conformer_generate": 2, "conformer_search": 2, "single_point": 2}),
        ("L3", {"frequency": 3, "path_scan": 3, "single_point": 9, "ts_opt": 3}),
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


def test_opt_ts_defaults_to_a_calculated_initial_hessian() -> None:
    """Both OptTS levels ask ORCA for a real starting Hessian by default."""

    from rph_core.utils.qc_jobs import _orca_geom_block
    from rph_core.v5.planning import executor as executor_module

    for level in ("L2", "L3"):
        obligations = _plan(level)
        ts_opt = next(item for item in obligations if item["job_type"] == "ts_opt")
        assert ts_opt["job_options"]["initial_hessian"] == "calculate"
        spec = executor_module._qc_spec(
            ts_opt, resources={"cores_per_worker": 1, "memory_gb_per_worker": 2}
        )
        assert spec.initial_hessian == "calculate"
        block = _orca_geom_block(spec)
        assert "Calc_Hess true" in block
        # Frequency / single-point jobs must not inherit the OptTS Hessian.
        frequency = next(item for item in obligations if item["job_type"] == "frequency")
        assert "initial_hessian" not in frequency["job_options"]


def test_ts_spec_falls_back_to_calc_hess_for_legacy_configs() -> None:
    """A frozen plan has no ``initial_hessian`` key but must keep Calc_Hess.

    The executor has always requested a calculated starting Hessian for TS
    jobs; the explicit key only makes that choice configurable and part of the
    job identity.  An explicit ``model`` must still win.
    """

    from rph_core.v5.planning import executor as executor_module

    legacy = {
        "job_type": "ts_opt",
        "level": "L3",
        "role": "ts",
        "charge": 0,
        "multiplicity": 1,
        "job_options": {"engine": "orca", "task": "ts_freq", "method": "XTB2"},
    }
    spec = executor_module._qc_spec(legacy, resources={"cores_per_worker": 1})
    assert spec.initial_hessian == "calculate"

    explicit = dict(legacy)
    explicit["job_options"] = {**legacy["job_options"], "initial_hessian": "model"}
    assert executor_module._qc_spec(explicit, resources={"cores_per_worker": 1}).initial_hessian == "model"

    non_ts = {
        "job_type": "frequency",
        "level": "L3",
        "role": "ts",
        "charge": 0,
        "multiplicity": 1,
        "job_options": {"engine": "orca", "task": "freq", "method": "XTB2"},
    }
    assert executor_module._qc_spec(non_ts, resources={"cores_per_worker": 1}).initial_hessian == "model"


def test_opt_ts_hessian_is_part_of_the_job_key() -> None:
    """Flipping the Hessian setting re-keys the OptTS chain, not the references."""

    base = _plan("L2")
    config = load_config()
    config["v5"]["levels"]["L2"]["jobs"]["ts_opt"]["initial_hessian"] = "model"
    changed = api.plan_jobs(_graph(), _profile("L2", config=config))

    def key(obligations: list[dict[str, Any]], job_type: str) -> str:
        return next(item["job_key"] for item in obligations if item["job_type"] == job_type)

    assert key(base, "ts_opt") != key(changed, "ts_opt")
    assert key(base, "geometry_opt") == key(changed, "geometry_opt")
    assert key(base, "single_point") == key(changed, "single_point")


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
    """The default L4 caliber gives both ends of the transformation a conformer.

    The reactant ensemble is what F2's pre-organisation descriptors are computed
    from; the product ensemble is what makes the product energy a conformational
    minimum instead of one embedded guess.  A conformer search for the active
    species only leaves every product-side F2 feature without a data source.
    The shipped default covers ``active_species`` and ``product``; the
    dipolarophile ensemble is an explicit per-run opt-in (see
    ``test_l4_conformer_roles_accepts_an_opt_in_third_role``), and intermediates
    never get a conformer ensemble under the fixed template (§14.8,
    L4_CONFORMER_ROLES).
    """

    graph = _graph()
    obligations = _plan("L4", graph)
    assert [item["job_type"] for item in obligations] == [
        "conformer_generate",
        "conformer_search",
        "single_point",
        "conformer_generate",
        "conformer_search",
        "single_point",
    ]
    # active species first (graph order), then the approved main-pathway
    # product; the pending pathway's alternative product must not be planned.
    assert [item["role"] for item in obligations] == [
        "active_species",
        "active_species",
        "active_species",
        "product",
        "product",
        "product",
    ]
    assert [item["species_id"] for item in obligations] == [
        "sp_active",
        "sp_active",
        "sp_active",
        "sp_product",
        "sp_product",
        "sp_product",
    ]
    for index in (0, 3):
        generate = obligations[index]
        search = obligations[index + 1]
        ranked = obligations[index + 2]
        assert generate["conformer_id"] is None
        assert search["conformer_id"] == "conf_0001"
        assert search["depends_on"] == [generate["obligation_id"]]
        assert ranked["depends_on"] == [search["obligation_id"]]
        # CREST GFN-FF generation runs on the CPU; the AvgFlow GPU engine is
        # an alternate config, not the default.
        assert generate["resource_class"] == "cpu"
        assert search["resource_class"] == "cpu"
    conformer_species = [
        item["species_id"] for item in obligations if item["job_type"] == "conformer_search"
    ]
    assert "sp_int" not in conformer_species
    assert "sp_byproduct" not in conformer_species
    assert "sp_ts" not in conformer_species


def test_l4_conformer_roles_accepts_an_opt_in_third_role() -> None:
    """The dipolarophile ensemble stays available as an explicit per-run opt-in.

    The shipped default keeps L4 at ``active_species`` + ``product`` (main's
    cost caliber: one 2000-seed ETKDG generation per role).  A run config that
    opts the dipolarophile in through ``v5.levels.L4.conformer_roles`` must get
    the whole two-job chain (``conformer_generate`` -> ``conformer_search`` ->
    ranked ``single_point``) for all three endpoints, with the same dependency
    wiring.  This keeps the branch-side G-2 requirement covered without
    changing the default batch cost.
    """

    config = load_config()
    config["v5"]["levels"]["L4"]["conformer_roles"] = [
        "active_species",
        "dipolarophile",
        "product",
    ]
    obligations = api.plan_jobs(_graph(), _profile("L4", config=config))

    assert job_type_counts(obligations) == {
        "conformer_generate": 3,
        "conformer_search": 3,
        "single_point": 3,
    }
    assert [item["role"] for item in obligations] == [
        "active_species",
        "active_species",
        "active_species",
        "dipolarophile",
        "dipolarophile",
        "dipolarophile",
        "product",
        "product",
        "product",
    ]
    assert [item["species_id"] for item in obligations] == [
        "sp_active",
        "sp_active",
        "sp_active",
        "sp_dipole",
        "sp_dipole",
        "sp_dipole",
        "sp_product",
        "sp_product",
        "sp_product",
    ]
    for index in (0, 3, 6):
        generate = obligations[index]
        search = obligations[index + 1]
        ranked = obligations[index + 2]
        assert generate["job_type"] == "conformer_generate"
        assert search["job_type"] == "conformer_search"
        assert ranked["job_type"] == "single_point"
        assert generate["conformer_id"] is None
        assert search["conformer_id"] == "conf_0001"
        assert search["depends_on"] == [generate["obligation_id"]]
        assert ranked["depends_on"] == [search["obligation_id"]]
        assert generate["resource_class"] == "cpu"
        assert search["resource_class"] == "cpu"
    conformer_species = [
        item["species_id"] for item in obligations if item["job_type"] == "conformer_search"
    ]
    assert conformer_species == ["sp_active", "sp_dipole", "sp_product"]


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


def test_plan_jobs_ignores_nested_review_bookkeeping() -> None:
    """Approving a pathway must not invalidate every other job's cache key.

    The cache key used to embed the graph content hash, which included the
    nested ``review_status``; flipping one pathway to approved therefore
    re-keyed (and recomputed) the whole batch.
    """

    first = api.plan_jobs(_graph(), _profile("L2"))
    approved = _graph()
    for species in approved["species"]:
        species["review_status"] = "approved"
        species["notes"] = "reviewed"
    for step in approved["steps"]:
        step["review_status"] = "approved"
    for pathway in approved["pathways"]:
        pathway["review_status"] = "approved"
        pathway["source_rows"] = ["row_synthetic_changed"]
    second = api.plan_jobs(approved, _profile("L2"))
    first_keys = {item["job_key"] for item in first}
    second_keys = {item["job_key"] for item in second}
    # Nothing was re-keyed: every job planned before the approval is still the
    # same job afterwards.  Approval may only *add* obligations.
    assert first_keys <= second_keys
    assert len(second_keys) > len(first_keys)
    # Provenance still records which graph revision produced the obligation.
    assert second[0]["graph_id"] == first[0]["graph_id"]
    assert second[0]["graph_content_hash"]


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


def test_run_reports_incomplete_when_no_pathway_is_approved(tmp_path: Path) -> None:
    """Four reference jobs must not masquerade as a finished mechanism."""

    graph = _graph()
    for pathway in graph["pathways"]:
        pathway["review_status"] = "pending"
    obligations = _plan("L2", graph)
    assert not any(item["job_type"] == "ts_opt" for item in obligations)

    out_dir = tmp_path / "run"
    summary = _run(out_dir, graph=graph, obligations=obligations)

    assert summary["status"] == "incomplete"
    assert str(summary["incomplete_reason"]).startswith("no_approved_pathway")
    manifest = json.loads((out_dir / contracts.FILE_RUN_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["status"] == "incomplete"
    assert manifest["mechanism"]["pathways_total"] == len(graph["pathways"])
    assert manifest["mechanism"]["pathways_approved"] == 0
    assert "ts_opt" in manifest["mechanism"]["required_job_types"]
    assert "ts_opt" not in manifest["mechanism"]["planned_job_types"]
    # The assets themselves are still honest: only the reference jobs ran.
    assert summary["counts"]["done"] == len(obligations)


def test_refinement_manifest_mirrors_real_evidence() -> None:
    """A real asset must not be labelled dry_run nor claim an unmeasured saddle."""

    from rph_core.v5.planning import assets as asset_module

    base = {
        "asset_id": "qc_ts",
        "role": "ts",
        "step_id": "st_demo",
        "status": "done",
        "species_id": None,
        "geometry_sha256": "a" * 64,
        "profile_id": "v5_L2_b973c_wb97mv_v1",
        "level": "L2",
        "run_id": "v5-20261204T000000Z-abcdef",
        "synthetic": False,
        "energy": {"method": "r2SCAN-3c"},
        "evidence": {
            "irc_endpoints": {"forward": "sp_product", "reverse": "sp_reactant"},
            "endpoint_ok": True,
            "identity_ok": True,
            "n_imag": 1,
            "ts_mode_valid": True,
            "frequencies_cm1": [-432.8, 12.0],
            "imaginary_frequencies_cm1": [-432.8],
        },
    }
    payload = asset_module.refinement_manifest_payload(base, run_id="v5-run-1")
    assert payload["fidelity"] == "v5_stage1_real"
    assert payload["run_id"] == "v5-run-1"
    structure = payload["structures"][0]
    assert structure["ts_classification"]["stationary_point_class"] == "valid_target_ts"
    assert structure["irc_status"] == "complete"
    assert structure["endpoint_ok"] is True
    assert structure["frequencies_cm1"] == [-432.8, 12.0]

    # Two imaginary modes is not a target TS, whatever the old template said.
    two_modes = json.loads(json.dumps(base))
    two_modes["evidence"]["n_imag"] = 2
    two_modes["evidence"]["imaginary_frequencies_cm1"] = [-432.8, -12.0]
    structure = asset_module.refinement_manifest_payload(two_modes)["structures"][0]
    assert structure["ts_classification"]["stationary_point_class"] == "not_valid_target_ts"

    # A mismatched endpoint is recorded as such instead of "complete".
    mismatched = json.loads(json.dumps(base))
    mismatched["evidence"]["endpoint_ok"] = False
    structure = asset_module.refinement_manifest_payload(mismatched)["structures"][0]
    assert structure["irc_status"] == "endpoint_mismatch"

    # The dry-run manifest stays deterministic: no run id, dry-run fidelity.
    dry = json.loads(json.dumps(base))
    dry["synthetic"] = True
    dry["run_id"] = None
    payload = asset_module.refinement_manifest_payload(dry)
    assert payload["fidelity"] == "v5_stage1_dry_run"
    assert payload["run_id"] is None


def test_refinement_manifest_takes_frequencies_from_the_sibling_ts_asset() -> None:
    """The IRC asset owns the endpoints; the Hessian lives on the TS job.

    Regression: the manifest classified the saddle from the IRC evidence alone,
    which never carries a frequency block, so every real run was recorded as
    ``minimum`` with zero imaginary modes and F3 rejected it as
    ``ts_evidence_invalid``.
    """

    from rph_core.v5.planning import assets as asset_module

    irc_asset = {
        "asset_id": "qc_irc",
        "role": "ts",
        "step_id": "st_demo",
        "job_type": "irc",
        "status": "done",
        "species_id": None,
        "geometry_sha256": "b" * 64,
        "profile_id": "v5_L2_b973c_wb97mv_v1",
        "level": "L2",
        "run_id": "v5-20261207T000000Z-abcdef",
        "synthetic": False,
        "energy": {"method": "B97-3c"},
        "evidence": {
            "irc_endpoints": {"forward": "sp_product", "reverse": "sp_reactant"},
            "endpoint_ok": True,
            "identity_ok": True,
        },
    }
    ts_opt_asset = {
        "asset_id": "qc_tsopt",
        "role": "ts",
        "step_id": "st_demo",
        "job_type": "ts_opt",
        "status": "done",
        "geometry_sha256": "b" * 64,
        "evidence": {
            "n_imag": 1,
            "ts_mode_valid": True,
            "frequencies_cm1": [-432.8, 12.0],
            "imaginary_frequencies_cm1": [-432.8],
        },
    }

    selected = asset_module.select_ts_frequency_evidence(irc_asset, [ts_opt_asset])
    assert selected is not None and selected["n_imag"] == 1

    payload = asset_module.refinement_manifest_payload(
        irc_asset, run_id="v5-run-1", frequency_evidence=selected
    )
    structure = payload["structures"][0]
    assert structure["ts_classification"]["stationary_point_class"] == "valid_target_ts"
    assert structure["ts_classification"]["imaginary_mode_count"] == 1
    assert structure["frequencies_cm1"] == [-432.8, 12.0]
    assert structure["imaginary_frequencies_cm1"] == [-432.8]

    # The sibling must belong to the same step: a different step is no evidence.
    other_step = json.loads(json.dumps(ts_opt_asset))
    other_step["step_id"] = "st_other"
    assert asset_module.select_ts_frequency_evidence(irc_asset, [other_step]) is None


def test_refinement_manifest_does_not_fabricate_a_minimum() -> None:
    """No measured Hessian must say ``unclassifiable``, never ``minimum``."""

    from rph_core.v5.planning import assets as asset_module

    irc_asset = {
        "asset_id": "qc_irc",
        "role": "ts",
        "step_id": "st_demo",
        "job_type": "irc",
        "status": "done",
        "geometry_sha256": "c" * 64,
        "profile_id": "v5_L2_b973c_wb97mv_v1",
        "level": "L2",
        "synthetic": False,
        "energy": {"method": "B97-3c"},
        "evidence": {
            "irc_endpoints": {"forward": "sp_product", "reverse": "sp_reactant"},
            "endpoint_ok": True,
            "identity_ok": True,
        },
    }
    structure = asset_module.refinement_manifest_payload(irc_asset)["structures"][0]
    classification = structure["ts_classification"]
    assert classification["stationary_point_class"] == "unclassifiable"
    assert classification["imaginary_mode_count"] is None
    assert "frequencies_cm1" not in structure


def test_attach_refinement_manifest_bridges_sibling_frequencies(tmp_path: Path) -> None:
    """End-to-end: the written sidecar carries the sibling TS frequencies."""

    from rph_core.v5.planning import assets as asset_module

    irc_asset = {
        "asset_id": "qc_irc",
        "role": "ts",
        "step_id": "st_demo",
        "job_type": "irc",
        "status": "done",
        "species_id": None,
        "geometry_sha256": "d" * 64,
        "profile_id": "v5_L2_b973c_wb97mv_v1",
        "level": "L2",
        "synthetic": False,
        "energy": {"method": "B97-3c"},
        "evidence": {
            "irc_endpoints": {"forward": "sp_product", "reverse": "sp_reactant"},
            "endpoint_ok": True,
            "identity_ok": True,
        },
    }
    ts_opt_asset = {
        "asset_id": "qc_tsopt",
        "role": "ts",
        "step_id": "st_demo",
        "job_type": "ts_opt",
        "status": "done",
        "geometry_sha256": "d" * 64,
        "evidence": {
            "n_imag": 1,
            "ts_mode_valid": True,
            "frequencies_cm1": [-366.3, 20.0],
            "imaginary_frequencies_cm1": [-366.3],
        },
    }
    relative = asset_module.attach_refinement_manifest(
        irc_asset, out_dir=tmp_path, sibling_assets=[ts_opt_asset]
    )
    assert relative == "assets/qc_irc/refinement_manifest.v1.json"
    written = json.loads((tmp_path / relative).read_text(encoding="utf-8"))
    structure = written["structures"][0]
    assert structure["ts_classification"]["stationary_point_class"] == "valid_target_ts"
    assert structure["imaginary_frequencies_cm1"] == [-366.3]
    # The sidecar path is recorded on the asset as before.
    assert irc_asset["evidence"]["refinement_manifest"] == relative
    assert any(
        item["kind"] == "refinement_manifest" for item in irc_asset.get("files", [])
    )


def test_validate_asset_file_warns_on_stale_ts_dependent_geometry() -> None:
    """A TS dependent must follow the accepted ts_opt geometry.

    Regression: re-seeding a TS re-uses the chemistry job key, so the accepted
    ``ts_opt`` geometry changes while an already-done ``single_point`` asset can
    stay ``done`` on the discarded geometry (rows 013/052 of the 2026-12 L2
    batch).  Its energy then backs a canonical label that describes a structure
    the run rejected.
    """

    from rph_core.v5.planning import assets as asset_module

    def _ts_asset(
        asset_id: str,
        job_type: str,
        attempt: int,
        geometry: str,
        *,
        evidence: dict | None = None,
    ) -> dict:
        return {
            "asset_id": asset_id,
            "level": "L2",
            "job_type": job_type,
            "role": "ts",
            "status": "done",
            "step_id": "st_demo",
            "species_id": None,
            "geometry_sha256": geometry,
            "engine": "orca",
            "units": {"energy": "hartree", "distance": "angstrom"},
            "files": [],
            "synthetic": False,
            "evidence": dict(evidence or {}),
            "energy": {"method": "B97-3c", "hartree": -100.0, "reference": "gas"},
            "attempt": attempt,
        }

    accepted = _ts_asset(
        "qc_tsopt2",
        "ts_opt",
        2,
        "a" * 64,
        evidence={
            "frequencies_cm1": [-366.3, 10.0],
            "imaginary_frequencies_cm1": [-366.3],
            "ts_mode_valid": True,
        },
    )
    stale_sp = _ts_asset("qc_sp_stale", "single_point", 1, "b" * 64)
    aligned_sp = _ts_asset("qc_sp_fresh_x", "single_point", 1, "a" * 64)
    aligned_sp["job_spec"] = "ts_energy"

    payload = asset_module.build_asset_file(
        run_id="v5-test",
        profile_id="v5_L2_b973c_wb97mv_v1",
        graph_id=None,
        assets=[accepted, stale_sp],
        level="L2",
    )
    report = asset_module.validate_asset_file(payload, None)
    codes = {warning["code"] for warning in report["warnings"]}
    assert "stale_ts_dependent_geometry" in codes
    assert report["ok"] is True
    flagged = [
        warning for warning in report["warnings"] if warning["code"] == "stale_ts_dependent_geometry"
    ]
    assert [item["asset_id"] for item in flagged] == ["qc_sp_stale"]

    aligned = asset_module.build_asset_file(
        run_id="v5-test",
        profile_id="v5_L2_b973c_wb97mv_v1",
        graph_id=None,
        assets=[accepted, aligned_sp],
        level="L2",
    )
    report = asset_module.validate_asset_file(aligned, None)
    assert not [
        warning for warning in report["warnings"] if warning["code"] == "stale_ts_dependent_geometry"
    ]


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


def test_real_run_does_not_reuse_synthetic_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph()
    obligations = _plan("L2", graph)[:3]
    out_dir = tmp_path / "run"
    first = _run(out_dir, graph=graph, obligations=obligations)
    assert first["counts"]["done"] == len(obligations)
    assert all(asset["synthetic"] is True for asset in _payload(out_dir)["assets"])

    class _FakeRealExecutor(_FakeQcExecutor):
        """A real-executor double producing verifiable rule-A2 files."""

    monkeypatch.setattr("rph_core.v5.planning.executor.RealExecutor", _FakeRealExecutor)
    second = _run(
        out_dir,
        graph=graph,
        obligations=obligations,
        executor={"kind": "qc"},
        resume=True,
    )
    # The fabricated assets cannot satisfy the real jobs.
    assert second["counts"]["executed"] == len(obligations)
    assert second["counts"]["reused"] == 0
    payload = _payload(out_dir)
    by_job_key: dict[str, list[dict[str, Any]]] = {}
    for asset in payload["assets"]:
        by_job_key.setdefault(str(asset["job_key"]), []).append(asset)
    for group in by_job_key.values():
        done = [asset for asset in group if asset["status"] == "done"]
        assert len(done) == 1
        assert done[0]["synthetic"] is False
        assert any(asset["status"] == "superseded" for asset in group)


def test_failed_real_attempt_supersedes_synthetic_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph()
    obligations = _plan("L2", graph)[:2]
    out_dir = tmp_path / "run"
    _run(out_dir, graph=graph, obligations=obligations)

    class _FailingRealExecutor:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def adopt_reused_asset(
            self,
            obligation: dict[str, Any],
            asset: dict[str, Any],
            *,
            run_dir: Path | None = None,
        ) -> bool:
            del obligation, asset, run_dir
            return False

        def execute(
            self, obligation: dict[str, Any], *, run_id: str | None = None, attempt: int = 1
        ) -> JobOutcome:
            del run_id, attempt
            return JobOutcome(
                status="failed",
                job_type=str(obligation["job_type"]),
                level=str(obligation["level"]),
                obligation_id=str(obligation["obligation_id"]),
                error="injected real failure",
            )

        def write_geometry_index(self) -> None:
            return None

    monkeypatch.setattr("rph_core.v5.planning.executor.RealExecutor", _FailingRealExecutor)
    second = _run(
        out_dir,
        graph=graph,
        obligations=obligations,
        executor={"kind": "qc"},
        resume=True,
    )
    assert second["counts"]["failed"] == len(obligations)
    payload = _payload(out_dir)
    for asset in payload["assets"]:
        if asset.get("synthetic") is not False:
            # A failed real attempt leaves no ``done`` target a superseded
            # entry could point at, so the fabricated evidence is demoted to
            # failed (never readable as a result).
            assert asset["status"] == "failed"
            assert asset["evidence"].get("superseded_reason")
        else:
            assert asset["status"] == "failed"


def test_run_pending_rejects_duplicate_job_keys(tmp_path: Path) -> None:
    obligations = _plan("L2")[:1]
    duplicated = [obligations[0], dict(obligations[0])]
    with pytest.raises(contracts.ContractError, match="duplicate job_key"):
        _run(tmp_path / "run", obligations=duplicated)


def test_run_pending_rejects_a_mapping_instead_of_a_sequence(tmp_path: Path) -> None:
    with pytest.raises(contracts.ContractError, match="sequence"):
        api.run_pending(
            {"obligations": _plan("L2")[:1]},  # type: ignore[arg-type]
            {},
            out_dir=tmp_path / "run",
            graph=_graph(),
            executor={"kind": "dry_run"},
        )


def test_run_pending_rejects_appending_a_different_graph(tmp_path: Path) -> None:
    out_dir = tmp_path / "run"
    graph = _graph()
    expected = _plan("L4", graph)
    first = _run(out_dir, level="L4", graph=graph, obligations=expected)
    # The two GPU generation jobs are skipped in a dry run; everything else is
    # a rehearsal and counts as done.
    assert first["counts"]["skipped"] == 2
    assert first["counts"]["done"] == len(expected) - 2
    asset_file = out_dir / contracts.FILE_QC_ASSET
    payload = json.loads(asset_file.read_text(encoding="utf-8"))
    payload["graph_id"] = "rg_some_other_graph"
    asset_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(contracts.ContractError, match="already holds graph"):
        _run(out_dir, level="L4", graph=graph, obligations=_plan("L4", graph))


def test_run_pending_validates_assets_before_writing(tmp_path: Path) -> None:
    obligation = dict(_plan("L2")[0])
    obligation["job_type"] = "frobnicate"
    out_dir = tmp_path / "run"
    with pytest.raises(contracts.ContractError, match="unknown job_type"):
        _run(out_dir, obligations=[obligation])
    assert not (out_dir / contracts.FILE_QC_ASSET).exists()


def test_cli_rejects_non_mapping_obligations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad_obligations.json"
    bad.write_text(json.dumps({"obligations": [1, 2, 3]}), encoding="utf-8")
    code = cli.main(
        [
            "run",
            "--graph",
            str(FIXTURE),
            "--obligations",
            str(bad),
            "--out",
            str(tmp_path / "out"),
            "--dry-run",
        ]
    )
    assert code == cli.EXIT_INPUT_ERROR
    assert "must be an object" in capsys.readouterr().err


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


def test_real_executor_adopts_reused_geometry_for_dependents(tmp_path: Path) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [],
        "pathways": [],
    }
    executor = RealExecutor(graph=graph, config={"v5": {}}, run_dir=tmp_path)
    asset_dir = tmp_path / "assets" / "qc_geom"
    asset_dir.mkdir(parents=True)
    optimized = asset_dir / "opt.xyz"
    optimized.write_text(
        "5\nmethane\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n",
        encoding="utf-8",
    )
    asset = {
        "asset_id": "qc_geom",
        "files": [
            {"kind": "input_xyz", "path": "assets/qc_geom/input.xyz"},
            {"kind": "opt_xyz", "path": "assets/qc_geom/opt.xyz"},
        ],
    }
    geometry_obligation = {
        "obligation_id": "ob_geom",
        "job_type": "geometry_opt",
        "species_id": "sp_x",
    }
    assert executor.adopt_reused_asset(geometry_obligation, asset, run_dir=tmp_path) is True
    assert executor.outputs_by_obligation["ob_geom"] == optimized
    assert executor.outputs_by_key[("species", "sp_x")] == optimized

    dependent = {
        "obligation_id": "ob_sp",
        "job_type": "single_point",
        "species_id": "sp_x",
        "depends_on": ["ob_geom"],
    }
    assert executor._input_for(dependent) == optimized

    missing_asset = {
        "asset_id": "qc_missing",
        "files": [{"kind": "opt_xyz", "path": "assets/qc_missing/opt.xyz"}],
    }
    missing_obligation = {
        "obligation_id": "ob_missing",
        "job_type": "geometry_opt",
        "species_id": "sp_x",
    }
    assert executor.adopt_reused_asset(missing_obligation, missing_asset, run_dir=tmp_path) is False
    assert "ob_missing" not in executor.outputs_by_obligation


def test_hf3c_route_is_a_self_contained_composite() -> None:
    from rph_core.utils.orca_interface import ORCAInterface

    interface = ORCAInterface(
        method="HF-3c",
        basis="",
        aux_basis="",
        nprocs=20,
        maxcore=1996,
        solvent="",
        solvent_model="CPCM",
        config=load_config(),
    )
    route = interface._render_route("sp")
    assert route.startswith("! HF-3c")
    assert "RIJCOSX" not in route
    assert "tightSCF" not in route


def test_frequency_honours_configured_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [],
        "pathways": [],
    }
    executor = RealExecutor(graph=graph, config={"v5": {}}, run_dir=tmp_path)
    base = tmp_path / "base.xyz"
    base.write_text("5\nx\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n", encoding="utf-8")
    executor.outputs_by_obligation["ob_dep"] = base
    captured: dict[str, str] = {}

    def _fake_frequency(spec: Any, *_args: Any, **_kwargs: Any) -> SimpleNamespace:
        captured["task"] = spec.task
        return SimpleNamespace(
            status="complete",
            frequencies_cm1=(0.0, 0.0, 0.0, 30.0),
            output_file=tmp_path / "freq.out",
            energy_hartree=-1.0,
            orca_version="6.1.1",
            error=None,
        )

    monkeypatch.setattr("rph_core.v5.planning.executor.qc_jobs.run_frequency", _fake_frequency)
    obligation = {
        "obligation_id": "ob_freq",
        "job_type": "frequency",
        "level": "L3",
        "role": "active_species",
        "species_id": "sp_x",
        "depends_on": ["ob_dep"],
        "job_options": {"task": "NumFreq", "method": "XTB2"},
        "charge": 0,
        "multiplicity": 1,
    }
    outcome = executor._run_frequency(obligation)
    assert captured["task"] == "NumFreq"
    assert outcome.status == "done"


def test_ts_seed_policy_defaults_to_energy_peak() -> None:
    config = load_config()
    assert config["v5"]["planning"]["select"]["ts_seed_policy"] == "energy_peak"


def test_frequency_reuses_ts_opt_spectrum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [{"step_id": "st_x", "reactants": ["sp_x"], "products": []}],
        "pathways": [],
    }
    executor = RealExecutor(graph=graph, config={"v5": {}}, run_dir=tmp_path)
    ts_geometry = tmp_path / "ts.xyz"
    ts_geometry.write_text(
        "5\nts\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n",
        encoding="utf-8",
    )
    ts_output = tmp_path / "ts.out"
    ts_output.write_text(
        "FINAL SINGLE POINT ENERGY      -943.199450202644\n", encoding="utf-8"
    )
    executor.outputs_by_obligation["ob_ts"] = ts_geometry
    executor.frequencies_by_key[("ts", "st_x")] = (0.0, 0.0, 0.0, -59.91, 30.0)
    executor.ts_geometries["st_x"] = ts_geometry
    executor.ts_output_files["st_x"] = ts_output

    def _forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("frequency must be reused from ts_opt, not recomputed")

    monkeypatch.setattr("rph_core.v5.planning.executor.qc_jobs.run_frequency", _forbidden)
    obligation = {
        "obligation_id": "ob_freq",
        "job_type": "frequency",
        "level": "L2",
        "role": "ts",
        "step_id": "st_x",
        "depends_on": ["ob_ts"],
        "charge": 0,
        "multiplicity": 1,
    }
    outcome = executor._run_frequency(obligation)
    assert outcome.status == "done"
    assert outcome.evidence["reused_from"] == "ts_opt"
    assert outcome.evidence["n_imag"] == 1
    assert outcome.evidence["imaginary_frequencies_cm1"] == [-59.91]
    assert outcome.output_file == ts_output
    assert outcome.energy_hartree == pytest.approx(-943.199450202644)


def test_frequency_reuse_is_skipped_for_a_different_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [{"step_id": "st_x", "reactants": ["sp_x"], "products": []}],
        "pathways": [],
    }
    executor = RealExecutor(graph=graph, config={"v5": {}}, run_dir=tmp_path)
    base_geometry = tmp_path / "base.xyz"
    base_geometry.write_text("5\nx\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n", encoding="utf-8")
    other_geometry = tmp_path / "other.xyz"
    other_geometry.write_text("5\ny\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n", encoding="utf-8")
    executor.outputs_by_obligation["ob_ts"] = base_geometry
    executor.frequencies_by_key[("ts", "st_x")] = (0.0, 0.0, 0.0, -59.91, 30.0)
    executor.ts_geometries["st_x"] = other_geometry
    executor.ts_output_files["st_x"] = tmp_path / "old.out"

    calls = {"n": 0}

    def _fake_frequency(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        calls["n"] += 1
        return SimpleNamespace(
            status="complete",
            frequencies_cm1=(0.0, 0.0, 0.0, -70.0, 40.0),
            output_file=tmp_path / "fresh.out",
            energy_hartree=-943.2,
            orca_version="6.1.1",
            error=None,
        )

    monkeypatch.setattr("rph_core.v5.planning.executor.qc_jobs.run_frequency", _fake_frequency)
    obligation = {
        "obligation_id": "ob_freq",
        "job_type": "frequency",
        "level": "L2",
        "role": "ts",
        "step_id": "st_x",
        "depends_on": ["ob_ts"],
        "charge": 0,
        "multiplicity": 1,
    }
    outcome = executor._run_frequency(obligation)
    assert calls["n"] == 1
    assert "reused_from" not in outcome.evidence
    assert outcome.evidence["imaginary_frequencies_cm1"] == [-70.0]


def test_adopt_reused_ts_asset_loads_spectrum(tmp_path: Path) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [{"step_id": "st_x", "reactants": ["sp_x"], "products": []}],
        "pathways": [],
    }
    executor = RealExecutor(graph=graph, config={"v5": {}}, run_dir=tmp_path)
    asset_dir = tmp_path / "assets" / "qc_ts"
    asset_dir.mkdir(parents=True)
    for name in ("input.xyz", "opt.xyz"):
        (asset_dir / name).write_text(
            "5\nts\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n",
            encoding="utf-8",
        )
    (asset_dir / "output.out").write_text(
        "FINAL SINGLE POINT ENERGY      -943.199450202644\n", encoding="utf-8"
    )
    asset = {
        "asset_id": "qc_ts",
        "files": [
            {"kind": "input_xyz", "path": "assets/qc_ts/input.xyz"},
            {"kind": "opt_xyz", "path": "assets/qc_ts/opt.xyz"},
            {"kind": "log", "path": "assets/qc_ts/output.out"},
        ],
        "evidence": {
            "frequencies_cm1": [0.0, 0.0, 0.0, -59.91, 30.0],
            "imaginary_frequencies_cm1": [-59.91],
        },
    }
    obligation = {
        "obligation_id": "ob_ts",
        "job_type": "ts_opt",
        "step_id": "st_x",
    }
    assert executor.adopt_reused_asset(obligation, asset, run_dir=tmp_path) is True
    assert executor.frequencies_by_key[("ts", "st_x")] == (0.0, 0.0, 0.0, -59.91, 30.0)
    assert executor.ts_geometries["st_x"] == asset_dir / "opt.xyz"
    assert executor.ts_output_files["st_x"] == asset_dir / "output.out"


def test_species_geometry_records_the_prior_geometry_in_the_index(tmp_path: Path) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [],
        "pathways": [],
    }
    prior_dir = tmp_path / "prior"
    prior_dir.mkdir()
    prior_geometry = prior_dir / "prior.xyz"
    prior_geometry.write_text(
        "5\nmethane\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n",
        encoding="utf-8",
    )
    (prior_dir / "geometry_index.json").write_text(
        json.dumps(
            {
                "schema_version": "v5_geometry_index.v1",
                "entries": [
                    {"key_type": "species", "key_id": "sp_x", "path": str(prior_geometry)}
                ],
            }
        ),
        encoding="utf-8",
    )
    executor = RealExecutor(
        graph=graph,
        config={"v5": {}},
        run_dir=tmp_path / "run",
        prior_dirs=[prior_dir],
    )
    resolved, _map_table = executor._species_geometry("sp_x")
    # The level must publish the prior geometry it actually used, not the
    # RDKit start.xyz that building the map table writes.
    assert resolved == prior_geometry
    assert executor.outputs_by_key[("species", "sp_x")] == prior_geometry


def test_species_geometry_prefers_current_level_optimized_geometry(tmp_path: Path) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [],
        "pathways": [],
    }
    prior_dir = tmp_path / "prior"
    prior_dir.mkdir()
    prior_geometry = prior_dir / "prior.xyz"
    prior_geometry.write_text(
        "5\nmethane\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n",
        encoding="utf-8",
    )
    (prior_dir / "geometry_index.json").write_text(
        json.dumps(
            {
                "schema_version": "v5_geometry_index.v1",
                "entries": [
                    {"key_type": "species", "key_id": "sp_x", "path": str(prior_geometry)}
                ],
            }
        ),
        encoding="utf-8",
    )
    executor = RealExecutor(
        graph=graph,
        config={"v5": {}},
        run_dir=tmp_path / "run",
        prior_dirs=[prior_dir],
    )
    optimized = tmp_path / "run" / "opt" / "opt.xyz"
    optimized.parent.mkdir(parents=True)
    optimized.write_text(
        "5\nmethane\nC 0 0 0\nH 1.1 0 0\nH 0 1.1 0\nH 0 0 1.1\nH -1.1 -1.1 -1.1\n",
        encoding="utf-8",
    )
    executor.outputs_by_key[("species", "sp_x")] = optimized
    resolved, _map_table = executor._species_geometry("sp_x")
    assert resolved == optimized
    assert executor.outputs_by_key[("species", "sp_x")] == optimized


def test_real_executor_adopts_input_geometry_for_reused_frequency(tmp_path: Path) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [{"step_id": "st_x", "reactants": ["sp_x"], "products": []}],
        "pathways": [],
    }
    executor = RealExecutor(graph=graph, config={"v5": {}}, run_dir=tmp_path)
    asset_dir = tmp_path / "assets" / "qc_freq"
    asset_dir.mkdir(parents=True)
    ts_geometry = asset_dir / "input.xyz"
    ts_geometry.write_text(
        "5\nts\nC 0 0 0\nH 1 0 0\nH 0 1 0\nH 0 0 1\nH -1 -1 -1\n",
        encoding="utf-8",
    )
    asset = {
        "asset_id": "qc_freq",
        "files": [{"kind": "input_xyz", "path": "assets/qc_freq/input.xyz"}],
    }
    frequency_obligation = {
        "obligation_id": "ob_freq",
        "job_type": "frequency",
        "step_id": "st_x",
        "role": "ts",
    }
    assert executor.adopt_reused_asset(frequency_obligation, asset, run_dir=tmp_path) is True
    assert executor.outputs_by_obligation["ob_freq"] == ts_geometry

    irc = {
        "obligation_id": "ob_irc",
        "job_type": "irc",
        "step_id": "st_x",
        "depends_on": ["ob_freq"],
    }
    assert executor._input_for(irc) == ts_geometry


def test_run_pending_real_executor_re_adopts_reused_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph()
    obligations = _plan("L1", graph)[:3]
    calls: list[str] = []

    class _RecordingExecutor(_FakeQcExecutor):
        """Records the runner's re-adoption calls for each reused obligation."""

        def adopt_reused_asset(
            self, obligation: dict[str, Any], asset: dict[str, Any], *, run_dir: Path | None = None
        ) -> bool:
            del asset, run_dir
            calls.append(str(obligation["obligation_id"]))
            return True

    monkeypatch.setattr("rph_core.v5.planning.executor.RealExecutor", _RecordingExecutor)
    out_dir = tmp_path / "run"
    first = _run(
        out_dir,
        level="L1",
        graph=graph,
        obligations=obligations,
        executor={"kind": "qc"},
    )
    assert first["counts"]["done"] == len(obligations)
    calls.clear()

    second = _run(
        out_dir,
        level="L1",
        graph=graph,
        obligations=obligations,
        executor={"kind": "qc"},
        resume=True,
    )
    assert second["counts"]["reused"] == len(obligations)
    assert calls == [str(obligation["obligation_id"]) for obligation in obligations]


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
    generate = l4_obligations[0]
    conformer = l4_obligations[1]
    ranked_sp = l4_obligations[2]
    assert generate["job_type"] == "conformer_generate"
    assert conformer["job_type"] == "conformer_search"
    assert ranked_sp["job_type"] == "single_point"
    assert conformer["depends_on"] == [generate["obligation_id"]]
    assert ranked_sp["conformer_scope"] == "ranked_retained_conformers"
    assert ranked_sp["depends_on"] == [conformer["obligation_id"]]
    l4_run = tmp_path / "l4"
    _run(l4_run, graph=graph, obligations=l4_obligations)
    l4_assets = _payload(l4_run)["assets"]
    generate_asset = next(
        asset for asset in l4_assets if asset["job_type"] == "conformer_generate"
    )
    # A dry run must never fake a finished GPU generation: no frames, no energy.
    assert generate_asset["status"] == "skipped"
    assert generate_asset["energy"] is None
    assert generate_asset["files"] == []
    assert generate_asset["evidence"]["not_executed"] is True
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


def test_run_pending_class_filter_runs_only_the_node_share(tmp_path: Path) -> None:
    """A node runs only its resource class; a node with no share exits cleanly."""

    graph = _graph()
    obligations = _plan("L4", graph)

    gpu_run = tmp_path / "gpu_only"
    gpu = _run(
        gpu_run,
        level="L4",
        graph=graph,
        obligations=obligations,
        resource_class="gpu",
    )
    # L4's default caliber is CREST GFN-FF on the CPU, so a GPU node owns no
    # L4 obligation: everything is filtered out, nothing is faked as done, and
    # the node still exits successfully.  (Switch the generation job back to
    # ``engine: avgflow`` and this share becomes the two generation jobs.)
    assert gpu["counts"]["skipped"] == 6
    assert gpu["counts"]["done"] == 0
    assert gpu["counts"]["executed"] == 0
    assert gpu["status"] == "complete"
    assert gpu["run_manifest"]

    cpu_run = tmp_path / "cpu_only"
    cpu = _run(
        cpu_run,
        level="L4",
        graph=graph,
        obligations=obligations,
        resource_class="cpu",
    )
    # All six L4 obligations are CPU class.  The two generation jobs are
    # dry-run *skipped* (never a fabricated `done`); in a dry run the dependents
    # still receive contract-shaped synthetic evidence.
    assert cpu["counts"]["skipped"] == 2
    assert cpu["counts"]["done"] == 4
    assert cpu["counts"]["failed"] == 0
    assert cpu["status"] == "complete"


def test_dry_run_after_real_keeps_real_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rehearsal must never retire real done evidence (acceptance finding)."""

    graph = _graph()
    obligations = _plan("L2", graph)[:2]
    out_dir = tmp_path / "run"

    class _FakeRealExecutor(_FakeQcExecutor):
        """A real-executor double producing verifiable rule-A2 files."""

    monkeypatch.setattr("rph_core.v5.planning.executor.RealExecutor", _FakeRealExecutor)
    _run(out_dir, graph=graph, obligations=obligations, executor={"kind": "qc"})
    real_done = [
        asset
        for asset in _payload(out_dir)["assets"]
        if asset["status"] == "done" and asset["synthetic"] is False
    ]
    assert real_done

    _run(out_dir, graph=graph, obligations=obligations, executor={"kind": "dry_run"})
    assets = _payload(out_dir)["assets"]
    still_real = [
        asset
        for asset in assets
        if asset["status"] == "done" and asset["synthetic"] is False
    ]
    assert len(still_real) == len(real_done)
    for asset in assets:
        if asset["synthetic"] is True:
            assert asset["status"] in {"superseded", "failed"}


def test_l3_minimum_single_points_can_be_removed_via_config() -> None:
    """L3 may reuse the L4 reactant/product SPs instead of recomputing them."""
    baseline = job_type_counts(api.plan_jobs(_graph(), _profile("L3")))
    assert baseline["single_point"] == 9  # 3 pathways x (R, P, TS)

    config = load_config()
    config["v5"]["levels"]["L3"]["minimum_jobs"] = []
    profile = _profile("L3", config=config)
    trimmed = job_type_counts(api.plan_jobs(_graph(), profile))
    assert trimmed["single_point"] == 3  # TS only, one per pathway
    assert "path_scan" in trimmed


def test_ts_barrier_gate_uses_prior_level_reference_energy(tmp_path: Path) -> None:
    graph = {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [{"step_id": "st_x", "reactants": ["sp_x"], "products": []}],
        "pathways": [],
    }
    prior = tmp_path / "prior"
    prior.mkdir()
    (prior / "geometry_index.json").write_text(
        json.dumps({"schema_version": "v5_geometry_index.v1", "entries": []}),
        encoding="utf-8",
    )
    (prior / "qc_asset.v1.json").write_text(
        json.dumps(
            {
                "assets": [
                    {
                        "job_type": "single_point",
                        "status": "done",
                        "species_id": "sp_x",
                        "energy": {"hartree": -10.0},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    executor = RealExecutor(
        graph=graph,
        config={"v5": {}},
        run_dir=tmp_path / "run",
        prior_dirs=[prior],
    )
    obligation = {"level": "L3", "step_id": "st_x"}
    ok, note = executor._ts_barrier_ok(obligation, -9.99)
    assert ok is True
    assert note.startswith("barrier:")
    below, below_note = executor._ts_barrier_ok(obligation, -10.5)
    assert below is False
    assert below_note.startswith("ts_below_reactant")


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

    def adopt_reused_asset(
        self,
        obligation: dict[str, Any],
        asset: dict[str, Any],
        *,
        run_dir: Path | None = None,
    ) -> bool:
        # The merged runner re-adopts a reused asset before dispatching its
        # dependents; the double has no prior state to load.
        del obligation, asset, run_dir
        return True

    def write_geometry_index(self) -> Path:
        return self.run_dir / "geometry_index.json"


def _single_point_obligation(graph: dict[str, Any]) -> dict[str, Any]:
    """An isolated reference single point for the reuse-gate tests.

    Two merged behaviours shape this helper; both must stay explicit here so
    the adaptation is not mistaken for a weakened assertion:

    * main's run-status semantics report a reference-only subset as
      ``incomplete`` (no TS job was planned).  The branch-side tests in this
      block originally asserted ``status == "complete"``; only that incidental
      status expectation is adapted, every A3/A7 reuse and A-2 supersede
      assertion is kept unchanged.
    * the merged runner marks an obligation ``waiting_dependency`` when a
      planned upstream job of the same run has not produced a done asset.  These
      tests exercise the reuse gate itself, so they hand the runner the
      single-job shape of the obligation (no planned upstream).  The
      dependency-waiting behaviour has its own negative cases in
      ``tests/test_v5_l4_two_jobs.py`` and is not exercised here.
    """

    obligation = next(
        item for item in _plan("L2", graph) if item["job_type"] == "single_point"
    )
    return dict(obligation, depends_on=[])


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
    # main's run-status semantics: a reference-only subset is ``incomplete``
    # (no TS job was planned).  The branch-side test originally expected
    # ``complete``; the reuse gate below is independent of the run status.
    assert first["status"] == "incomplete"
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
    # main's run-status semantics: a reference-only subset is ``incomplete``
    # (no TS job was planned); the branch-side test originally expected
    # ``complete``.  See ``_single_point_obligation``.
    assert first["status"] == "incomplete"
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
