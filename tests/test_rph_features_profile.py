"""``energy_profile.v1`` (design section 8.5): Delta E = sum nu_i E_i.

Covers A-4 (different level/method/reference/energy-kind energies may not be
subtracted) and A-5 (mono- vs bimolecular comparisons require a declared standard
state), plus the stoichiometry requirement of decision D-023.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.v5 import contracts
from rph_features import pairs, profile, schema, sources, specs

PROFILE_ID = "v5_L2_r2scan3c_v1"
METHOD = "r2SCAN-3c"


# ---------------------------------------------------------------------------
# Graph / asset builders
# ---------------------------------------------------------------------------


def _graph(
    *,
    with_stoichiometry: bool = True,
    standard_state: dict | None = None,
    reactant_ref: str = "gas",
    product_ref: str = "gas",
    reactant_kind: str = "electronic_energy",
    product_kind: str = "electronic_energy",
    second_pathway: bool = False,
) -> dict:
    species = [
        {"species_id": "sp_a", "role": "reactant", "smiles": "C=O", "formula": "CH2O", "charge": 0, "multiplicity": 1},
        {"species_id": "sp_b", "role": "reactant", "smiles": "C=N", "formula": "CH3N", "charge": 0, "multiplicity": 1},
        {"species_id": "sp_p", "role": "product", "smiles": "C=CO", "formula": "C2H4O", "charge": 0, "multiplicity": 1},
        {"species_id": "sp_c", "role": "reactant", "smiles": "CC", "formula": "C2H6", "charge": 0, "multiplicity": 1},
        {"species_id": "sp_q", "role": "product", "smiles": "CCO", "formula": "C2H6O", "charge": 0, "multiplicity": 1},
    ]
    step = {
        "step_id": "st_bi",
        "pathway_id": "pw_bi",
        "reactants": ["sp_a", "sp_b"],
        "products": ["sp_p"],
        "bond_edits": [{"op": "form", "a": 0, "b": 1, "order": 1.0}],
    }
    if with_stoichiometry:
        step["stoichiometry"] = [
            {"species_id": "sp_a", "nu": 1},
            {"species_id": "sp_b", "nu": 1},
            {"species_id": "sp_p", "nu": 1},
        ]
    if standard_state is not None:
        step["standard_state"] = standard_state
    pathways = [
        {
            "pathway_id": "pw_bi",
            "kind": "main" if second_pathway else "main",
            "product_species_id": "sp_p",
            "step_ids": ["st_bi"],
            "review_status": "approved",
        }
    ]
    steps = [step]
    if second_pathway:
        mono = {
            "step_id": "st_mono",
            "pathway_id": "pw_mono",
            "reactants": ["sp_c"],
            "products": ["sp_q"],
            "bond_edits": [{"op": "form", "a": 0, "b": 1, "order": 1.0}],
            "stoichiometry": [
                {"species_id": "sp_c", "nu": 1},
                {"species_id": "sp_q", "nu": 1},
            ],
        }
        if standard_state is not None:
            mono["standard_state"] = standard_state
        steps.append(mono)
        pathways.append(
            {
                "pathway_id": "pw_mono",
                "kind": "competitive",
                "product_species_id": "sp_q",
                "step_ids": ["st_mono"],
                "review_status": "approved",
            }
        )
    graph = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_profile_test",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": species[: (3 if not second_pathway else 5)],
        "steps": steps,
        "pathways": pathways,
        "derivation": {"research_mode": "predict"},
    }
    # The per-species energy overrides are carried on the assets below; they are
    # re-stamped here so the test can vary one species at a time.
    graph["_reactant_ref"] = reactant_ref
    graph["_product_ref"] = product_ref
    graph["_reactant_kind"] = reactant_kind
    graph["_product_kind"] = product_kind
    return graph


def _asset(
    asset_id: str,
    *,
    species_id: str,
    hartree: float,
    reference: str = "gas",
    kind: str = "electronic_energy",
    method: str = METHOD,
    level: str = "L2",
    execution_mode: str = "real",
    observed_version: str | None = "6.1.0",
    integrity: str = "verified",
    **overrides,
) -> dict:
    payload = {
        "asset_id": asset_id,
        "species_id": species_id,
        "step_id": None,
        "profile_id": f"v5_L2_{method}",
        "level": level,
        "job_type": "single_point",
        "role": "precursor",
        "status": "done",
        "geometry_sha256": "",
        "engine": "orca",
        "execution_mode": execution_mode,
        "observed_engine_version": observed_version,
        "synthetic": execution_mode != "real",
        "input_digest": "sha256:" + "1" * 64,
        "output_digest": "sha256:" + "2" * 64,
        "input_fingerprint": "sha256:" + "3" * 64,
        "geometry_ref": "a" * 64,
        "atom_order_ref": "sha256:" + "4" * 64,
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "integrity": {"status": integrity, "errors": []},
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": [],
        "energy": {
            "value": hartree,
            "unit": "hartree",
            "kind": kind,
            "model_profile_ref": f"v5_L2_{method}",
            "reference": reference,
            "ensemble_scope": "single_conformer",
            "method": method,
            "basis": None,
            "hartree": hartree,
        },
        "evidence": {"multiplicity": 1},
        "derivation": {"research_mode": "predict"},
    }
    payload.update(overrides)
    return payload


def _context(tmp_path: Path, graph: dict):
    graph_assets = {
        "sp_a": _asset(
            "qc_a",
            species_id="sp_a",
            hartree=-100.0,
            reference=graph["_reactant_ref"],
            kind=graph["_reactant_kind"],
        ),
        "sp_b": _asset(
            "qc_b",
            species_id="sp_b",
            hartree=-101.0,
            reference=graph["_reactant_ref"],
            kind=graph["_reactant_kind"],
        ),
        "sp_p": _asset(
            "qc_p",
            species_id="sp_p",
            hartree=-202.0,
            reference=graph["_product_ref"],
            kind=graph["_product_kind"],
            role="product",
        ),
        "sp_c": _asset("qc_c", species_id="sp_c", hartree=-80.0),
        "sp_q": _asset("qc_q", species_id="sp_q", hartree=-80.5, role="product"),
    }
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-profile",
        "profile_id": PROFILE_ID,
        "assets": [graph_assets[species_id] for species_id in sorted(graph_assets)],
    }
    return sources.normalize_asset_index(payload, work_dir=run)


def _point(payload: dict, step_id: str) -> dict:
    for point in payload["points"]:
        if point["step_id"] == step_id:
            return point
    raise AssertionError(f"no profile point for {step_id}")


# ---------------------------------------------------------------------------
# Delta E = sum nu_i E_i
# ---------------------------------------------------------------------------


def test_energy_profile_delta_e_from_stoichiometry(tmp_path: Path) -> None:
    graph = _graph(standard_state={"state": "solution", "concentration_molar": 0.1})
    context = _context(tmp_path, graph)
    payload = profile.build_energy_profile(graph, context)
    schema.validate_energy_profile(payload)
    assert payload["deterministic"] is True
    assert payload["reference"]["method"] == METHOD
    assert payload["reference"]["energy_kind"] == "electronic_energy"

    point = _point(payload, "st_bi")
    assert point["status"] == "ok"
    assert point["stoichiometry"] is True
    assert point["standard_state"]["state"] == "solution"
    expected = (-202.0 - (-100.0 + -101.0)) * HARTREE_TO_KCAL
    assert point["delta_e_kcal"] == pytest.approx(expected, abs=1e-6)
    assert point["execution_mode"] == "real"

    pathway = next(p for p in payload["pathways"] if p["pathway_id"] == "pw_bi")
    assert pathway["status"] == "ok"
    assert pathway["delta_e_kcal"] == pytest.approx(expected, abs=1e-6)
    assert pathway["cumulative_energies_kcal"] == pytest.approx([expected], abs=1e-6)
    assert payload["comparisons"] == []


def test_missing_stoichiometry_is_a_structural_missing(tmp_path: Path) -> None:
    graph = _graph(with_stoichiometry=False)
    context = _context(tmp_path, graph)
    payload = profile.build_energy_profile(graph, context)
    point = _point(payload, "st_bi")
    assert point["status"] == "missing"
    assert point["reason"] == "stoichiometry_undeclared"
    assert point["delta_e_kcal"] is None
    pathway = next(p for p in payload["pathways"] if p["pathway_id"] == "pw_bi")
    assert pathway["status"] == "missing"
    assert pathway["reason"] == "stoichiometry_undeclared"


# ---------------------------------------------------------------------------
# A-4: no cross-reference / cross-kind subtraction
# ---------------------------------------------------------------------------


def test_a4_different_reference_is_not_subtracted(tmp_path: Path) -> None:
    graph = _graph(reactant_ref="gas", product_ref="solvent")
    payload = profile.build_energy_profile(graph, _context(tmp_path, graph))
    point = _point(payload, "st_bi")
    assert point["status"] == "missing"
    assert point["reason"] == "energy_reference_mismatch"


def test_a4_different_energy_kind_is_not_subtracted(tmp_path: Path) -> None:
    graph = _graph(product_kind="relative_energy")
    payload = profile.build_energy_profile(graph, _context(tmp_path, graph))
    point = _point(payload, "st_bi")
    assert point["status"] == "missing"
    assert point["reason"] == "energy_kind_mismatch"


def test_a4_different_method_or_level_is_not_subtracted(tmp_path: Path) -> None:
    graph = _graph()
    context = _context(tmp_path, graph)
    assets = list(context.assets)
    mutated = []
    for asset in assets:
        if asset["asset_id"] == "qc_p":
            asset = {**asset, "energy": {**asset["energy"], "method": "wB97M-V"}}
            asset = {**asset, "level": "L1"}
        mutated.append(asset)
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-profile",
        "profile_id": PROFILE_ID,
        "assets": mutated,
    }
    context = sources.normalize_asset_index(payload, work_dir=tmp_path / "run")
    profile_payload = profile.build_energy_profile(graph, context)
    point = _point(profile_payload, "st_bi")
    assert point["status"] == "missing"
    assert point["reason"] == "energy_reference_mismatch"


def test_dry_run_assets_never_produce_profile_points(tmp_path: Path) -> None:
    graph = _graph()
    context = _context(tmp_path, graph)
    mutated = [
        {**asset, "execution_mode": "dry_run", "synthetic": True}
        for asset in context.assets
    ]
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-profile",
        "profile_id": PROFILE_ID,
        "assets": mutated,
    }
    context = sources.normalize_asset_index(payload, work_dir=tmp_path / "run")
    profile_payload = profile.build_energy_profile(graph, context)
    point = _point(profile_payload, "st_bi")
    assert point["status"] == "missing"
    assert point["reason"] == "execution_mode_not_real"
    assert profile_payload["execution_modes"]["overall"] == "dry_run"


# ---------------------------------------------------------------------------
# A-5: mono- vs bimolecular comparison needs a standard state
# ---------------------------------------------------------------------------


def _step_features() -> dict:
    def value(barrier: float, reaction: float):
        return {
            "F3.delta_e_barrier_kcal": specs.FeatureValue.ok(
                barrier, execution_mode="real", source_asset_ids=("qc_a",)
            ),
            "F3.reaction_energy_kcal": specs.FeatureValue.ok(
                reaction, execution_mode="real", source_asset_ids=("qc_a",)
            ),
        }

    return {
        ("pw_bi", "st_bi"): value(20.0, -40.0),
        ("pw_mono", "st_mono"): value(25.0, -42.0),
    }


def _main_pathway() -> dict:
    return {"pathway_id": "pw_bi", "kind": "main"}


def _competitor_pathway() -> dict:
    return {"pathway_id": "pw_mono", "kind": "competitive"}


def test_a5_mono_vs_bimolecular_requires_standard_state() -> None:
    result = pairs.compute_pair_features(
        main_pathway=_main_pathway(),
        competitor=_competitor_pathway(),
        pathway_steps={"pw_bi": ["st_bi"], "pw_mono": ["st_mono"]},
        step_features=_step_features(),
        specs_bundle=specs.default_feature_specs(),
        pathway_context={
            "pw_bi": {"molecularity": 2, "standard_state_declared": False},
            "pw_mono": {"molecularity": 1, "standard_state_declared": False},
        },
    )
    feature = result["features"]["F4.delta_delta_e_barrier_kcal"]
    assert feature.status == "missing"
    assert feature.reason == "standard_state_undeclared"


def test_a5_declared_standard_state_allows_the_comparison() -> None:
    result = pairs.compute_pair_features(
        main_pathway=_main_pathway(),
        competitor=_competitor_pathway(),
        pathway_steps={"pw_bi": ["st_bi"], "pw_mono": ["st_mono"]},
        step_features=_step_features(),
        specs_bundle=specs.default_feature_specs(),
        pathway_context={
            "pw_bi": {"molecularity": 2, "standard_state_declared": True},
            "pw_mono": {"molecularity": 1, "standard_state_declared": True},
        },
    )
    feature = result["features"]["F4.delta_delta_e_barrier_kcal"]
    assert feature.status == "ok"
    assert feature.value == pytest.approx(-5.0, abs=1e-9)
    assert feature.execution_mode == "real"


def test_a5_same_molecularity_needs_no_standard_state() -> None:
    result = pairs.compute_pair_features(
        main_pathway=_main_pathway(),
        competitor=_competitor_pathway(),
        pathway_steps={"pw_bi": ["st_bi"], "pw_mono": ["st_mono"]},
        step_features=_step_features(),
        specs_bundle=specs.default_feature_specs(),
        pathway_context={
            "pw_bi": {"molecularity": 2, "standard_state_declared": False},
            "pw_mono": {"molecularity": 2, "standard_state_declared": False},
        },
    )
    feature = result["features"]["F4.delta_delta_e_barrier_kcal"]
    assert feature.status == "ok"


def test_profile_comparison_records_standard_state_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph(standard_state=None, second_pathway=True)
    context = _context(tmp_path, graph)
    monkeypatch.setattr(
        pairs,
        "competition_pairs",
        lambda _graph, _specs: [
            (
                {"pathway_id": "pw_bi", "kind": "main"},
                {"pathway_id": "pw_mono", "kind": "competitive"},
            )
        ],
    )
    payload = profile.build_energy_profile(graph, context)
    assert len(payload["comparisons"]) == 1
    comparison = payload["comparisons"][0]
    assert comparison["status"] == "missing"
    assert comparison["reason"] == "standard_state_undeclared"
    assert comparison["molecularity_a"] == 2
    assert comparison["molecularity_b"] == 1


def test_profile_comparison_ok_when_standard_state_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph(
        standard_state={"state": "solution", "concentration_molar": 0.1},
        second_pathway=True,
    )
    context = _context(tmp_path, graph)
    monkeypatch.setattr(
        pairs,
        "competition_pairs",
        lambda _graph, _specs: [
            (
                {"pathway_id": "pw_bi", "kind": "main"},
                {"pathway_id": "pw_mono", "kind": "competitive"},
            )
        ],
    )
    payload = profile.build_energy_profile(graph, context)
    comparison = payload["comparisons"][0]
    assert comparison["status"] == "ok"
    bi = -202.0 - (-100.0 + -101.0)
    mono = -80.5 - (-80.0)
    assert comparison["delta_delta_e_kcal"] == pytest.approx(
        (bi - mono) * HARTREE_TO_KCAL, abs=1e-6
    )
