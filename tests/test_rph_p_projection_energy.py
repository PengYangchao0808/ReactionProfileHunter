"""R3-2b: projection of D-022 ``standard_state`` / D-023 ``stoichiometry``.

The P compatibility projection (``compat.project_reaction_graph``) now writes the
two optional elementary-step fields that RPH-F consumes:

* ``stoichiometry: [{species_id, nu}]`` derived from the step participants
  (products positive, reactants negative, repeated participants counted,
  net-zero species omitted) so ``energy_profile`` can compute
  ``Delta E = sum(nu_i E_i)`` (decision D-023);
* ``standard_state`` passed through verbatim when — and only when — the upstream
  minimal graph declares it (decision D-022, never inferred).

Also covers the frozen ``reaction_graph.v1`` contract addition: both fields stay
optional, so old graphs keep validating; when present they are type-checked.
The last section bridges to ``rph_features.profile.build_energy_profile``
(read-only import) and verifies a projected graph really produces a numeric
Delta E, which is the R3-5 finding R1 fix.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import api, compat, models
from rph_features import profile, schema, sources

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"

ACTIVE_ID = "sp_6f30ccc74518"
DIPOLAROPHILE_ID = "sp_132860eeec41"
PRODUCT_ID = "sp_90effaabd8e4"

PROFILE_ID = "v5_L2_r2scan3c_v1"
METHOD = "r2SCAN-3c"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def core_graph() -> dict:
    return load("core_graph_direct_nitrone.json")


def completed_graph() -> dict:
    return load("completed_graph_direct_nitrone.json")


# --------------------------------------------------------------------------- #
# D-023 stoichiometry derivation
# --------------------------------------------------------------------------- #


def test_projection_writes_positive_stoichiometry_for_every_step() -> None:
    for graph in (core_graph(), completed_graph()):
        legacy = compat.project_reaction_graph(graph)
        contracts.validate_reaction_graph(legacy)
        assert legacy["steps"]
        for step in legacy["steps"]:
            stoichiometry = step["stoichiometry"]
            assert [entry["species_id"] for entry in stoichiometry] == sorted(
                (ACTIVE_ID, DIPOLAROPHILE_ID, PRODUCT_ID)
            )
            by_species = {entry["species_id"]: entry["nu"] for entry in stoichiometry}
            # D-023 convention consumed by rph_features.profile: positive
            # coefficient, the side is implied by reactants/products.
            assert by_species == {
                ACTIVE_ID: 1,
                DIPOLAROPHILE_ID: 1,
                PRODUCT_ID: 1,
            }


def _rescaled_core(**step_changes) -> dict:
    core = copy.deepcopy(core_graph())
    core["steps"][0].update(step_changes)
    core["core_graph_hash"] = models.core_graph_hash(core)
    models.validate_core_graph(core)
    return core


def test_projection_counts_repeated_participants() -> None:
    core = _rescaled_core(
        reactants=[ACTIVE_ID, ACTIVE_ID, DIPOLAROPHILE_ID],
        products=[PRODUCT_ID],
    )
    legacy = compat.project_reaction_graph(core)
    by_species = {
        entry["species_id"]: entry["nu"] for entry in legacy["steps"][0]["stoichiometry"]
    }
    assert by_species[ACTIVE_ID] == 2


def test_projection_omits_species_that_cancel_on_both_sides() -> None:
    core = _rescaled_core(
        reactants=[ACTIVE_ID, DIPOLAROPHILE_ID, PRODUCT_ID],
        products=[PRODUCT_ID],
    )
    legacy = compat.project_reaction_graph(core)
    species = {entry["species_id"] for entry in legacy["steps"][0]["stoichiometry"]}
    assert PRODUCT_ID not in species, "a species on both sides cancels and is omitted"
    assert species == {ACTIVE_ID, DIPOLAROPHILE_ID}


def test_legacy_graph_without_optional_fields_still_validates() -> None:
    legacy = compat.project_reaction_graph(core_graph())
    old_style = copy.deepcopy(legacy)
    for step in old_style["steps"]:
        step.pop("stoichiometry", None)
        step.pop("standard_state", None)
    old_style["content_hash"] = contracts.content_hash(old_style)
    contracts.validate_reaction_graph(old_style)
    # The projected graph keeps validating after the optional keys are removed,
    # i.e. an old reaction_graph.v1 (never carrying them) is still accepted.
    assert all("stoichiometry" not in step for step in old_style["steps"])


# --------------------------------------------------------------------------- #
# D-022 standard_state pass-through (declared only, never inferred)
# --------------------------------------------------------------------------- #


def test_projection_omits_standard_state_when_not_declared() -> None:
    legacy = compat.project_reaction_graph(core_graph())
    for step in legacy["steps"]:
        assert "standard_state" not in step


def _declared_core(declaration: dict) -> dict:
    core = copy.deepcopy(core_graph())
    for step in core["steps"]:
        step["standard_state"] = dict(declaration)
    # standard_state is not part of the chemistry hash; validation re-checks the
    # declared hash and the declaration shape only.
    models.validate_core_graph(core)
    return core


def test_projection_passes_through_declared_standard_state() -> None:
    declaration = {
        "state": "solution",
        "concentration_molar": 0.1,
        "declared_by": "lead",
    }
    legacy = compat.project_reaction_graph(_declared_core(declaration))
    contracts.validate_reaction_graph(legacy)
    for step in legacy["steps"]:
        assert step["standard_state"] == declaration
    # The declaration is provenance/convention, not chemistry: the projected
    # species/pathways are unchanged, and the projection stays deterministic.
    again = compat.project_reaction_graph(_declared_core(declaration))
    assert again == legacy


def test_projection_rejects_malformed_declaration() -> None:
    core = copy.deepcopy(core_graph())
    core["steps"][0]["standard_state"] = {"concentration_molar": 0.1}  # no state
    with pytest.raises(contracts.ContractError, match="standard_state"):
        models.validate_core_graph(core)
    with pytest.raises(contracts.ContractError, match="standard_state"):
        compat.project_reaction_graph(core)


def test_minimal_step_round_trips_the_declared_standard_state() -> None:
    step_payload = copy.deepcopy(core_graph()["steps"][0])
    step_payload["standard_state"] = {"state": "gas"}
    step = models.ReactionStep.from_dict(step_payload)
    assert step.to_dict()["standard_state"] == {"state": "gas"}
    # Absent declaration stays absent after the round trip (old graphs unchanged).
    step_payload.pop("standard_state")
    assert "standard_state" not in models.ReactionStep.from_dict(step_payload).to_dict()


# --------------------------------------------------------------------------- #
# RPH-F bridge: energy_profile.v1 Delta E = sum(nu_i E_i)
# --------------------------------------------------------------------------- #


def _asset(
    asset_id: str,
    *,
    species_id: str,
    hartree: float,
    role: str = "precursor",
    reference: str = "gas",
    kind: str = "electronic_energy",
    method: str = METHOD,
    level: str = "L2",
    execution_mode: str = "real",
    integrity: str = "verified",
    observed_version: str | None = "6.1.0",
) -> dict:
    return {
        "asset_id": asset_id,
        "species_id": species_id,
        "step_id": None,
        "profile_id": f"v5_L2_{method}",
        "level": level,
        "job_type": "single_point",
        "role": role,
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


#: Electronic energies of the three frozen nitrone species (hartree).
ENERGIES = {ACTIVE_ID: -400.0, DIPOLAROPHILE_ID: -150.0, PRODUCT_ID: -550.5}


def _context(tmp_path: Path, energies: dict[str, float] | None = None):
    table = ENERGIES if energies is None else energies
    assets = [
        _asset(f"qc_{index}", species_id=species_id, hartree=hartree)
        for index, (species_id, hartree) in enumerate(sorted(table.items()))
    ]
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-projection-energy",
        "profile_id": PROFILE_ID,
        "assets": assets,
    }
    return sources.normalize_asset_index(payload, work_dir=run)


def _expected_delta_e() -> float:
    return (
        ENERGIES[PRODUCT_ID] - (ENERGIES[ACTIVE_ID] + ENERGIES[DIPOLAROPHILE_ID])
    ) * HARTREE_TO_KCAL


def test_projected_step_is_consumed_by_the_f_stoichiometry_reader() -> None:
    legacy = compat.project_reaction_graph(core_graph())
    for step in legacy["steps"]:
        stoichiometry, reason = profile.step_stoichiometry(step)
        assert reason is None
        assert stoichiometry == {ACTIVE_ID: 1, DIPOLAROPHILE_ID: 1, PRODUCT_ID: 1}
        # The side (reactant/product) comes from the step lists, not a sign.
        assert set(stoichiometry) <= set(step["reactants"]) | set(step["products"])


def test_energy_profile_computes_delta_e_from_projected_stoichiometry(tmp_path) -> None:
    legacy = compat.project_reaction_graph(core_graph())
    context = _context(tmp_path)
    payload = profile.build_energy_profile(legacy, context)
    schema.validate_energy_profile(payload)
    assert payload["deterministic"] is True
    assert payload["reference"]["method"] == METHOD
    assert payload["reference"]["energy_kind"] == "electronic_energy"
    # The graph-level B2 derivation written by R3-2 reaches the profile.
    assert payload["derivation"]["research_mode"] == "predict"

    point = payload["points"][0]
    assert point["stoichiometry"] is True, point["reason"]
    assert point["status"] == "ok", point["reason"]
    assert point["delta_e_kcal"] == pytest.approx(_expected_delta_e(), abs=1e-6)
    assert point["reactant_energy_hartree"] == pytest.approx(-550.0, abs=1e-9)
    assert point["product_energy_hartree"] == pytest.approx(-550.5, abs=1e-9)
    assert payload["pathways"][0]["delta_e_kcal"] == pytest.approx(
        _expected_delta_e(), abs=1e-6
    )


def test_energy_profile_reads_the_projected_standard_state(tmp_path) -> None:
    declaration = {"state": "solution", "concentration_molar": 0.1, "declared_by": "lead"}
    legacy = compat.project_reaction_graph(_declared_core(declaration))
    payload = profile.build_energy_profile(legacy, _context(tmp_path))
    point = payload["points"][0]
    assert point["standard_state"] == declaration


def test_energy_profile_marks_an_old_graph_as_stoichiometry_undeclared(tmp_path) -> None:
    legacy = compat.project_reaction_graph(core_graph())
    old_style = copy.deepcopy(legacy)
    for step in old_style["steps"]:
        step.pop("stoichiometry", None)
    old_style["content_hash"] = contracts.content_hash(old_style)
    contracts.validate_reaction_graph(old_style)
    payload = profile.build_energy_profile(old_style, _context(tmp_path))
    point = payload["points"][0]
    assert point["stoichiometry"] is False
    assert point["status"] == "missing"
    assert point["reason"] == "stoichiometry_undeclared"
    assert point["delta_e_kcal"] is None


def test_energy_profile_delta_e_sign_follows_product_minus_reactants(tmp_path) -> None:
    # Raising the product above the reactants must flip Delta E to positive; the
    # projected positive coefficients + role-carrying participant lists must not
    # lose the sign of the reaction energy.
    excited = dict(ENERGIES)
    excited[PRODUCT_ID] = -540.0  # 10.5 hartree above the reactant sum (-550.0)
    legacy = compat.project_reaction_graph(core_graph())
    payload = profile.build_energy_profile(legacy, _context(tmp_path, excited))
    point = payload["points"][0]
    assert point["status"] == "ok", point["reason"]
    assert point["delta_e_kcal"] == pytest.approx((10.0) * HARTREE_TO_KCAL, abs=1e-6)
    assert point["delta_e_kcal"] > 0


# --------------------------------------------------------------------------- #
# R3-2d: record-carried D-051 declarations -> projected step standard_state -> A-5
# --------------------------------------------------------------------------- #

DEFAULT_DECLARATION = {
    "state": "solution",
    "concentration_molar": 0.1,
    "declared_by": "reviewer-1",
}


def _record_with_standard_states(declarations) -> dict:
    record = copy.deepcopy(load("record_direct_predict.json"))
    record["provenance"] = {"standard_states": dict(declarations)}
    models.validate_record(record)
    return record


def _projected_step_ids(record: dict, tmp_path: Path) -> list[str]:
    out = tmp_path / "learn"
    result = api.run_record(record, mode="predict", out_dir=out)
    assert result["projection"]["status"] == "projected", result["projection"]
    graph = json.loads((out / models.FILE_REACTION_GRAPH).read_text(encoding="utf-8"))
    return [step["step_id"] for step in graph["steps"]]


def test_record_standard_states_are_attached_to_projected_steps(tmp_path: Path) -> None:
    record = load("record_direct_predict.json")
    step_ids = _projected_step_ids(record, tmp_path)
    assert step_ids

    declared = _record_with_standard_states({step_id: DEFAULT_DECLARATION for step_id in step_ids}
    )
    first = tmp_path / "declared_a"
    second = tmp_path / "declared_b"
    result = api.run_record(declared, mode="predict", out_dir=first)
    assert result["projection"]["status"] == "projected"
    api.run_record(declared, mode="predict", out_dir=second)
    # Deterministic: the declaration is covered by the projected content hash.
    assert (first / models.FILE_REACTION_GRAPH).read_bytes() == (
        second / models.FILE_REACTION_GRAPH
    ).read_bytes()

    graph = json.loads((first / models.FILE_REACTION_GRAPH).read_text(encoding="utf-8"))
    contracts.validate_reaction_graph(graph)
    for step in graph["steps"]:
        assert step["standard_state"] == DEFAULT_DECLARATION


def test_unmatched_record_standard_states_are_skipped(tmp_path: Path) -> None:
    record = _record_with_standard_states(
        {"st_not_in_this_projection": DEFAULT_DECLARATION}
    )
    core = core_graph()
    legacy = compat.project_reaction_graph(core, record=record)
    contracts.validate_reaction_graph(legacy)
    assert all("standard_state" not in step for step in legacy["steps"])


def test_malformed_record_standard_states_raise(tmp_path: Path) -> None:
    record = load("record_direct_predict.json")
    step_ids = _projected_step_ids(record, tmp_path)
    malformed = _record_with_standard_states({step_ids[0]: {"concentration_molar": 0.1}}
    )
    with pytest.raises(contracts.ContractError, match="standard_state"):
        compat.project_reaction_graph(core_graph(), record=malformed)

    out = tmp_path / "malformed"
    result = api.run_record(malformed, mode="predict", out_dir=out)
    assert result["projection"]["status"] == "unresolved"
    assert "standard_state" in result["projection"]["reason"]
    assert not (out / models.FILE_REACTION_GRAPH).exists()


def test_conflicting_record_and_graph_standard_states_raise() -> None:
    core = _declared_core({"state": "gas"})  # the minimal steps already declare gas
    step_ids = [step["step_id"] for step in core["steps"]]
    record = _record_with_standard_states({step_ids[0]: {"state": "solution", "declared_by": "reviewer-1"}},
    )
    with pytest.raises(contracts.ContractError, match="conflicting standard states"):
        compat.project_reaction_graph(core, record=record)
    # The same declaration on both carriers is accepted and written once.
    agreeing = _record_with_standard_states({step_ids[0]: {"state": "gas"}})
    legacy = compat.project_reaction_graph(core, record=agreeing)
    for step in legacy["steps"]:
        assert step["standard_state"] == {"state": "gas"}


# --- F bridge: the rule-A5 comparison can now be computed ------------------- #


def _mono_bimolecular_core() -> dict:
    """The direct nitrone core graph plus one monomolecular competitive pathway."""

    core = copy.deepcopy(core_graph())
    product = next(item for item in core["species"] if item["role"] == "product")
    active = next(item for item in core["species"] if item["role"] == "active_species")
    core["species"].append(
        {
            "species_id": "sp_mono_product",
            "role": "product",
            "smiles": product["smiles"],
            "formula": product["formula"],
            "charge": 0,
            "multiplicity": 1,
        }
    )
    step_id = "st_mono_test"
    core["steps"].append(
        {
            "step_id": step_id,
            "pathway_id": "path_mono_test",
            "reactants": [active["species_id"]],
            "products": ["sp_mono_product"],
            "bond_changes": [
                {
                    "op": "change_order",
                    "a": f"{active['species_id']}:0",
                    "b": f"{active['species_id']}:1",
                    "order": 2.0,
                    "a_xyz_index": None,
                    "b_xyz_index": None,
                }
            ],
            "site_id": core.get("template_rule", ""),
            "regio_id": "",
            "stereo_id": "",
            "template_rule": str(core.get("template_rule") or ""),
            "transition_state_id": None,
            "review_status": "approved",
            "description": "synthetic monomolecular comparison pathway",
        }
    )
    core["pathways"].append(
        {
            "path_id": "path_mono_test",
            "kind": "competitive",
            "product_species_id": "sp_mono_product",
            "step_ids": [step_id],
            "site_id": "",
            "regio_id": "",
            "stereo_id": "",
            "degeneracy": 1,
            "constraints": {},
            "review_status": "approved",
            "coverage": "complete",
            "evidence": {},
        }
    )
    core["core_graph_hash"] = models.core_graph_hash(core)
    core["graph_id"] = models.make_id("cg", {"core_graph_hash": core["core_graph_hash"]})
    models.validate_core_graph(core)
    return core


def _mono_bimolecular_assets(tmp_path: Path):
    energies = dict(ENERGIES)
    energies["sp_mono_product"] = -300.0
    assets = [
        _asset(f"qc_{index}", species_id=species_id, hartree=hartree)
        for index, (species_id, hartree) in enumerate(sorted(energies.items()))
    ]
    run = tmp_path / "a5_run"
    run.mkdir(parents=True, exist_ok=True)
    return sources.normalize_asset_index(
        {
            "schema_version": "qc_asset.v1",
            "run_id": "run-a5",
            "profile_id": PROFILE_ID,
            "assets": assets,
        },
        work_dir=run,
    )


def _a5_profile(tmp_path: Path, monkeypatch, core: dict, record: dict | None):
    import rph_features.pairs as feature_pairs

    legacy = compat.project_reaction_graph(core, record=record)
    contracts.validate_reaction_graph(legacy)
    bimolecular = next(
        pathway
        for pathway in legacy["pathways"]
        if len(
            next(step for step in legacy["steps"] if step["step_id"] == pathway["step_ids"][0])[
                "reactants"
            ]
        )
        == 2
    )
    monkeypatch.setattr(
        feature_pairs,
        "competition_pairs",
        lambda _graph, _specs: [
            (
                {"pathway_id": bimolecular["pathway_id"], "kind": "main"},
                {"pathway_id": "path_mono_test", "kind": "competitive"},
            )
        ],
    )
    payload = profile.build_energy_profile(legacy, _mono_bimolecular_assets(tmp_path))
    schema.validate_energy_profile(payload)
    return payload, legacy


def test_a5_comparison_computes_once_the_record_declares_standard_states(
    tmp_path: Path, monkeypatch
) -> None:
    core = _mono_bimolecular_core()
    step_ids = [step["step_id"] for step in core["steps"]]
    record = _record_with_standard_states({step_id: DEFAULT_DECLARATION for step_id in step_ids}
    )
    payload, legacy = _a5_profile(tmp_path, monkeypatch, core, record)

    # The declaration reached both compared elementary steps.
    for step in legacy["steps"]:
        assert step["standard_state"] == DEFAULT_DECLARATION
    declared_points = {
        point["step_id"]: point["standard_state"] for point in payload["points"]
    }
    assert declared_points["st_mono_test"]["state"] == "solution"

    assert len(payload["comparisons"]) == 1
    comparison = payload["comparisons"][0]
    assert comparison["standard_state_a"] is True
    assert comparison["standard_state_b"] is True
    assert comparison["status"] == "ok", comparison["reason"]
    assert comparison["reason"] is None
    assert comparison["delta_delta_e_kcal"] is not None
    assert comparison["delta_delta_e_kcal"] != 0.0


def test_a5_comparison_stays_missing_without_a_standard_state(
    tmp_path: Path, monkeypatch
) -> None:
    core = _mono_bimolecular_core()
    payload, legacy = _a5_profile(tmp_path, monkeypatch, core, None)
    assert all("standard_state" not in step for step in legacy["steps"])
    comparison = payload["comparisons"][0]
    assert comparison["standard_state_a"] is False
    assert comparison["standard_state_b"] is False
    assert comparison["status"] == "missing"
    assert comparison["reason"] == "standard_state_undeclared"
    assert comparison["delta_delta_e_kcal"] is None
