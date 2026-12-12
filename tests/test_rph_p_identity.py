"""Identity-null semantics for RPH-P + rule A4/H-2 acceptance (R3-3).

Design reference: section 6.5 (identity null), section 2 A4 (real dispatch gate)
and section 13 H-2 (identity conflict).  The frozen Wave-0 goldens are covered by
``tests/test_rph_p_contract.py``; this module adds the *null* fixture under
``tests/rph_p_fixtures/null_identity/`` and proves that an undeclared
charge/multiplicity flows through P -> C as an explicit ``null`` instead of being
silently folded into the legacy 0/1 defaults.

No QC process is launched: the dispatch-gate assertion monkeypatches the whole
``qc_jobs`` surface.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import api, compat, models, molecule
from rph_core.v5.mechanism.minimal import validate as pvalidate
from rph_core.v5.planning import api as capi
from rph_core.v5.planning import executor as executor_module

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"
NULL_FIXTURES = FIXTURES / "null_identity"


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def null_record() -> dict[str, Any]:
    return json.loads((NULL_FIXTURES / "record_predict_null_identity.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. identity hashing: null participates, legacy defaults unchanged
# ---------------------------------------------------------------------------


def test_null_identity_hash_differs_from_neutral_singlet() -> None:
    neutral = models.species_id_for("CCO", 0, 1)
    unresolved = models.species_id_for("CCO", None, None)
    cation = models.species_id_for("CCO", 1, 1)
    triplet = models.species_id_for("CCO", 0, 3)
    assert len({neutral, unresolved, cation, triplet}) == 4
    # An explicit null is distinguishable on either field alone.
    assert models.species_id_for("CCO", None, 1) not in {neutral, unresolved}
    assert models.species_id_for("CCO", 0, None) not in {neutral, unresolved}
    assert models.species_identity_hash("CCO", None, None) != models.species_identity_hash(
        "CCO", 0, 1
    )


def test_legacy_identity_defaults_are_unchanged() -> None:
    # The existing call sites (and every golden fixture) rely on the frozen
    # 0/1 defaults; null is opt-in, never the default.
    assert models.species_id_for("CCO") == models.species_id_for("CCO", 0, 1)
    assert models.species_identity_hash("CCO") == models.species_identity_hash("CCO", 0, 1)
    protein = molecule.build_species("CCO", "precursor")
    assert protein["charge"] == 0 and protein["multiplicity"] == 1
    assert protein["species_id"] == models.species_id_for("CCO", 0, 1)


def test_core_graph_hash_treats_null_identity_as_chemistry() -> None:
    graph = load("core_graph_direct_nitrone.json")
    nulled = copy.deepcopy(graph)
    product = next(item for item in nulled["species"] if item["role"] == "product")
    product["charge"] = None
    product["multiplicity"] = None
    assert models.core_graph_hash(nulled) != models.core_graph_hash(graph)
    # Repeating the null variant is deterministic.
    assert models.core_graph_hash(copy.deepcopy(nulled)) == models.core_graph_hash(nulled)


# ---------------------------------------------------------------------------
# 2. Species payload / dataclass round trip
# ---------------------------------------------------------------------------


def test_null_species_payload_round_trips() -> None:
    species = molecule.build_species(
        "C[N+]([O-])=Cc1ccccc1",
        "active_species",
        declared_charge=None,
        declared_multiplicity=None,
    )
    assert species["charge"] is None
    assert species["multiplicity"] is None
    assert species["species_id"] == models.species_id_for(
        species["smiles"], None, None
    )
    models.validate_species(species)
    roundtrip = models.Species.from_dict(species).to_dict()
    assert roundtrip["charge"] is None
    assert roundtrip["multiplicity"] is None
    assert roundtrip["species_id"] == species["species_id"]


def test_build_species_explicit_null_does_not_infer() -> None:
    inferred = molecule.build_species("C[N+]([O-])=Cc1ccccc1", "active_species")
    unresolved = molecule.build_species(
        "C[N+]([O-])=Cc1ccccc1",
        "active_species",
        declared_charge=None,
        declared_multiplicity=None,
    )
    assert inferred["charge"] == 0 and inferred["multiplicity"] == 1
    assert unresolved["charge"] is None and unresolved["multiplicity"] is None
    assert inferred["species_id"] != unresolved["species_id"]


def test_build_species_declared_values_are_checked() -> None:
    # A declared charge that contradicts the structure is an explicit error, not
    # a silent correction.
    with pytest.raises(contracts.ContractError, match="declared charge"):
        molecule.build_species(
            "C[N+]([O-])=Cc1ccccc1",
            "active_species",
            declared_charge=1,
            declared_multiplicity=1,
        )
    with pytest.raises(contracts.ContractError, match="multiplicity"):
        molecule.build_species(
            "CCO", "precursor", declared_charge=None, declared_multiplicity=0
        )
    with pytest.raises(contracts.ContractError):
        molecule.build_species("CCO", "precursor", declared_charge="zero")


def test_validate_species_allows_null_and_rejects_non_integer() -> None:
    payload = molecule.build_species("CCO", "precursor", declared_charge=None, declared_multiplicity=None)
    models.validate_species(payload)
    for field, value in (("charge", "0"), ("charge", True), ("multiplicity", 0), ("multiplicity", 1.5)):
        broken = copy.deepcopy(payload)
        broken[field] = value
        with pytest.raises(contracts.ContractError):
            models.validate_species(broken)


def test_declared_charge_total_skips_unresolved_identity() -> None:
    assert pvalidate._declared_charge_total([{"charge": 0}, {"charge": 1}]) == 1
    assert pvalidate._declared_charge_total([{"charge": 0}, {"charge": None}]) is None
    assert pvalidate._declared_charge_total([{"charge": 0}, {"charge": "x"}]) is None


# ---------------------------------------------------------------------------
# 3. H-2: alias conflict
# ---------------------------------------------------------------------------


def _record_with_aliases(aliases: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": "alias_conflict_001",
        "reaction_type": "nitrone_3_2",
        "activation_mode": "DIRECT",
        "compounds": [
            {"role": "active_species", "smiles": "C[N+]([O-])=Cc1ccccc1", "label": label}
            for label in aliases
        ],
        "mode": "predict",
        "observed": {},
    }


def test_same_alias_two_structures_raises_identity_conflict() -> None:
    record = {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": "alias_conflict_002",
        "reaction_type": "nitrone_3_2",
        "activation_mode": "DIRECT",
        "compounds": [
            {"role": "active_species", "smiles": "CCO", "label": "reagent X"},
            {"role": "dipolarophile", "smiles": "C=C", "label": "reagent X"},
        ],
        "mode": "predict",
        "observed": {},
    }
    with pytest.raises(contracts.IdentityConflict) as excinfo:
        models.validate_record(record)
    assert excinfo.value.code == "identity_conflict"
    assert isinstance(excinfo.value, contracts.ContractError)
    assert "reagent X" in str(excinfo.value)


def test_identity_conflict_via_aliases_list_and_charge_difference() -> None:
    same_structure = _record_with_aliases(["nitrone"])
    same_structure["compounds"].append(
        {"role": "active_species", "smiles": "c1ccccc1C=[N+](C)[O-]", "aliases": ["nitrone"]}
    )
    # Same canonical structure under the same alias is allowed.
    models.validate_record(same_structure)

    # Same SMILES but a different declared electronic state is a different
    # identity, so the shared alias must conflict.
    charged = copy.deepcopy(same_structure)
    charged["compounds"][1]["charge"] = 1
    with pytest.raises(contracts.IdentityConflict):
        models.validate_record(charged)


# ---------------------------------------------------------------------------
# 4. end-to-end: null identity flows P -> C -> planning
# ---------------------------------------------------------------------------


def _null_pipeline() -> dict[str, Any]:
    record = null_record()
    inspection = api.inspect_reaction(record, mode="predict")
    candidates = api.transform_species(record, inspection, mode="predict")
    core = api.identify_center(candidates, mode="predict")
    validation = api.validate_reaction(core)
    dissipation = api.enumerate_dissipation(core, inspection, candidates)
    completed = api.compile_graph(core, dissipation, candidates)
    graph = compat.project_reaction_graph(completed)
    return {
        "record": record,
        "inspection": inspection,
        "candidates": candidates,
        "core": core,
        "validation": validation,
        "completed": completed,
        "graph": graph,
    }


def test_null_identity_fixture_is_ready_and_diagnosed() -> None:
    record = null_record()
    models.validate_record(record)
    inspection = api.inspect_reaction(record, mode="predict")
    assert inspection["status"] == "READY"
    assert inspection["diagnostics"], "the null identity must be reported, not hidden"
    codes = [item["code"] for item in inspection["diagnostics"]]
    assert codes.count(models.DIAG_IDENTITY_UNRESOLVED) == len(record["compounds"])
    for component in inspection["components"]:
        assert component["charge"] is None
        assert component["multiplicity"] is None

    candidates = api.transform_species(record, inspection, mode="predict")
    models.validate_species_candidates(candidates)
    assert candidates["status"] == "READY"
    assert [item["charge"] for item in candidates["candidates"]] == [None, None]


def test_null_identity_explain_balance_is_flagged_not_faked() -> None:
    record = null_record()
    record["mode"] = "explain"
    record["observed"] = {"product_smiles": "CN1OCCC1c1ccccc1"}
    inspection = api.inspect_reaction(record, mode="explain")
    models.validate_inspection(inspection)
    balance = inspection["balance"]
    # A null reactant charge/spin must not be summed as neutral/singlet: the
    # balance stays unverifiable and the inspection asks for a human decision.
    assert balance["state"] == "identity_unresolved"
    assert balance["charge_delta"] is None
    assert balance["spin_delta"] is None
    assert balance["balanced"] is None
    assert inspection["status"] == "REVIEW_REQUIRED"


def test_null_identity_core_graph_validates_with_null_semantics() -> None:
    pipeline = _null_pipeline()
    core = pipeline["core"]
    assert core["status"] == "READY"
    # The independently replayed audit must accept the null identity and skip
    # (not fail) the unverifiable charge/spin checks.
    report = pipeline["validation"]
    assert report["valid"] is True
    skipped = [
        check
        for check in report["checks"]
        if check["check_id"] in {pvalidate.CHECK_SPECIES_CHARGE, pvalidate.CHECK_SPECIES_MULTIPLICITY}
        and check["status"] == "skip"
    ]
    assert skipped, report["checks"]
    for species in core["species"]:
        if species["role"] == "product":
            # Products built by the reaction executor keep the legacy inference.
            assert species["charge"] == 0
        else:
            assert species["charge"] is None
            assert species["multiplicity"] is None
            assert species["species_id"] == models.species_id_for(
                species["smiles"], None, None
            )


def test_compat_projection_preserves_null_identity() -> None:
    graph = _null_pipeline()["graph"]
    contracts.validate_reaction_graph(graph)
    by_role = {species["role"]: species for species in graph["species"]}
    for role in ("active_species", "dipolarophile"):
        species = by_role[role]
        assert species["charge"] is None
        assert species["multiplicity"] is None
        assert species["identity_hash"] == models.species_identity_hash(
            species["smiles"], None, None
        )
    assert by_role["product"]["charge"] == 0
    assert by_role["product"]["multiplicity"] == 1


def test_planning_preserves_null_and_keeps_step_convention() -> None:
    graph = _null_pipeline()["graph"]
    obligations = capi.plan_jobs(graph, capi.load_profile("L2"))
    assert obligations
    species_obligations = [item for item in obligations if item["species_id"]]
    null_obligations = [
        item for item in species_obligations if item["charge"] is None or item["multiplicity"] is None
    ]
    assert null_obligations, "a species-level null identity must reach the obligation"
    assert {item["job_type"] for item in null_obligations} <= {
        "geometry_opt",
        "frequency",
        "single_point",
    }
    # Step-complex obligations inherit the declared reactant state; the null
    # reactant identity makes the complex state unresolved (never a fabricated
    # 0/1), so rule A4 refuses the real TS/IRC/PEB dispatch as well.
    step_obligations = [item for item in obligations if item["species_id"] is None]
    assert step_obligations
    assert {(item["charge"], item["multiplicity"]) for item in step_obligations} == {
        (None, None)
    }


def test_dispatch_gate_refuses_null_identity_before_qc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    graph = _null_pipeline()["graph"]
    obligations = capi.plan_jobs(graph, capi.load_profile("L2"))
    null_obligation = next(
        item for item in obligations if item["species_id"] and item["charge"] is None
    )
    calls: list[str] = []

    def _forbidden(*args: Any, **kwargs: Any) -> Any:  # pragma: no cover - must not run
        calls.append("qc")
        raise AssertionError("the qc layer must not be touched when identity is unresolved")

    for name in (
        "run_optimization",
        "run_frequency",
        "run_single_point",
        "run_surface_scan",
        "run_irc",
    ):
        monkeypatch.setattr(executor_module.qc_jobs, name, _forbidden)
    monkeypatch.setattr(
        executor_module,
        "QCJobSpec",
        lambda *args, **kwargs: pytest.fail("QCJobSpec must not be constructed"),  # type: ignore[assignment]
    )
    monkeypatch.setattr(
        executor_module,
        "mint_qc_permit",
        lambda *args, **kwargs: pytest.fail("no launch permit may be minted"),  # type: ignore[assignment]
    )

    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path, run_id="run-null")
    with pytest.raises(executor_module.IdentityUnresolved) as excinfo:
        executor.execute(null_obligation)
    assert executor_module.IDENTITY_UNRESOLVED in str(excinfo.value)
    assert excinfo.value.code == executor_module.IDENTITY_UNRESOLVED
    assert calls == []
    assert not (tmp_path / "work" / "jobs").exists()
