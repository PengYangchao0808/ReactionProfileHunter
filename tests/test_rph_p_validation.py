"""Independent validation and benchmark tests for RPH-P Minimal V1.0 (Agent E).

Coverage
--------
1. the frozen Wave-0 core/completed fixtures validate as ``valid=True`` and the
   report payload itself satisfies :func:`models.validate_validation_report`;
2. the six acceptance fault classes are blocked with the documented check ids
   (element/isotope change, charge destruction, bad atom mapping, undeclared
   spectator skeleton change, spectator stereo flip, missing legal enumeration);
3. replay tampering (bond order, removed forming bond, atom maps) is caught;
4. validation is deterministic, non-mutating and provenance-insensitive;
5. the completed-graph layer catches reference, compute-coverage, denominator,
   model-spec, evidence-state, one-count-per-loss and self-certification faults;
6. the golden-count check flags a shortfall against a registered golden set;
7. the benchmark harness aggregates synthetic runners correctly, degrades to
   ``engine_unavailable``, marks the legacy baseline non-comparable, and writes
   deterministic JSON/JSONL output.

Fault fixtures are derived programmatically from the frozen Wave-0 files (never
written next to them): the frozen ``tests/rph_p_fixtures/fixtures.json`` manifest
test enumerates the top-level ``*.json`` files, so new audit artifacts live in
``tests/rph_p_fixtures/audit/``.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import api as minimal_api
from rph_core.v5.mechanism.minimal import models, molecule, validate

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES = TESTS_DIR / "rph_p_fixtures"
AUDIT_FIXTURES = FIXTURES / "audit"
GOLDENS_FILE = AUDIT_FIXTURES / "goldens.json"
BENCHMARK_SCRIPT = TESTS_DIR.parent / "scripts" / "v5" / "benchmark_rph_p_minimal.py"


# ---------------------------------------------------------------------------
# Fixture loading / sealing helpers
# ---------------------------------------------------------------------------


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def audit_goldens() -> dict[str, dict]:
    return json.loads(GOLDENS_FILE.read_text(encoding="utf-8"))["goldens"]


def fault_classes() -> dict[str, dict]:
    return json.loads(GOLDENS_FILE.read_text(encoding="utf-8"))["fault_classes"]


def core_fixture() -> dict:
    return load_fixture("core_graph_direct_nitrone.json")


def completed_fixture() -> dict:
    return load_fixture("completed_graph_direct_nitrone.json")


def reseal_core(graph: dict) -> dict:
    graph["core_graph_hash"] = models.core_graph_hash(graph)
    graph["graph_id"] = models.make_id("cg", {"core_graph_hash": graph["core_graph_hash"]})
    return graph


def reseal_completed(graph: dict) -> dict:
    graph["completed_graph_hash"] = models.completed_graph_hash(graph)
    graph["graph_id"] = models.make_id(
        "crg", {"completed_graph_hash": graph["completed_graph_hash"]}
    )
    return graph


def failing_check_ids(report: dict) -> set[str]:
    return {
        str(check["check_id"]) for check in report["checks"] if check["status"] == "fail"
    }


def check_status(report: dict, check_id: str, scope: str | None = None) -> set[str]:
    return {
        str(check["status"])
        for check in report["checks"]
        if check["check_id"] == check_id and (scope is None or check["scope"] == scope)
    }


def report_json(report: dict) -> str:
    return json.dumps(report, sort_keys=True, ensure_ascii=False)


def species_by_role(graph: dict, role: str) -> dict:
    return next(item for item in graph["species"] if item["role"] == role)


def replace_species(graph: dict, old_id: str, new_species: dict) -> dict:
    graph["species"] = [
        item for item in graph["species"] if item["species_id"] != old_id
    ] + [new_species]
    for step in graph["steps"]:
        step["reactants"] = [new_species["species_id"] if item == old_id else item for item in step["reactants"]]
        step["products"] = [new_species["species_id"] if item == old_id else item for item in step["products"]]
    for pathway in graph["pathways"]:
        if pathway["product_species_id"] == old_id:
            pathway["product_species_id"] = new_species["species_id"]
    return graph


# ---------------------------------------------------------------------------
# Programmatic builder: core graph with a *spectator* stereocentre
# ---------------------------------------------------------------------------
#
# The frozen direct fixture has no stereocentre outside the reaction centre, so
# a spectator stereo flip cannot be injected into it.  This builder derives a
# small nitrone [3+2] core graph whose nitrone carries a chiral substituent that
# does not take part in the cycloaddition.  It re-implements the replay locally
# (independent of any producer module) and mirrors the conventions of
# ``molecule.build_species``.


def _mapped_molecule(smiles: str, maps: list[int]) -> Chem.Mol:
    mol = Chem.MolFromSmiles(smiles)
    assert mol is not None
    assert len(maps) == mol.GetNumAtoms(), (smiles, len(maps), mol.GetNumAtoms())
    for atom, map_number in zip(mol.GetAtoms(), maps, strict=True):
        atom.SetAtomMapNum(int(map_number))
    return mol


def _combined(molecules: list[Chem.Mol]) -> Chem.RWMol:
    combined = Chem.RWMol(molecules[0])
    for source in molecules[1:]:
        offset = combined.GetNumAtoms()
        for atom in source.GetAtoms():
            combined.AddAtom(Chem.Atom(atom))
        for bond in source.GetBonds():
            combined.AddBond(
                offset + bond.GetBeginAtomIdx(),
                offset + bond.GetEndAtomIdx(),
                bond.GetBondType(),
            )
    return combined


def _strip_maps(mol: Chem.Mol) -> str:
    editable = Chem.RWMol(mol)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    plain = editable.GetMol()
    Chem.SanitizeMol(plain)
    return Chem.MolToSmiles(plain, isomericSmiles=True)


def _map_table(mapped_product: Chem.Mol, product_smiles: str) -> list[int]:
    target = Chem.MolFromSmiles(product_smiles)
    assert target is not None
    for match in target.GetSubstructMatches(mapped_product, uniquify=False):
        maps = [0] * target.GetNumAtoms()
        for query_index, target_index in enumerate(match):
            maps[target_index] = mapped_product.GetAtomWithIdx(query_index).GetAtomMapNum()
        if all(number > 0 for number in maps) and len(set(maps)) == len(maps):
            return maps
    raise AssertionError(f"cannot align mapped product with {product_smiles}")


def build_spectator_stereo_core_graph() -> dict:
    """Nitrone with a chiral spectator substituent + ethene -> isoxazolidine."""

    nitrone_smiles = "C[N+]([O-])=C[C@H](C)Cl"
    ethene_smiles = "C=C"
    nitrone_maps = [1, 2, 3, 4, 5, 6, 7]
    ethene_maps = [11, 12]
    nitrone = molecule.build_species(nitrone_smiles, "active_species", atom_maps=nitrone_maps)
    ethene = molecule.build_species(ethene_smiles, "dipolarophile", atom_maps=ethene_maps)
    # canonical nitrone atom order: C(methyl on N), N+, O-, Calpha, C(chiral), C(methyl), Cl
    combined = _combined(
        [
            _mapped_molecule(nitrone["smiles"], nitrone_maps),
            _mapped_molecule(ethene["smiles"], ethene_maps),
        ]
    )
    combined.AddBond(6, 7, Chem.BondType.SINGLE)  # O - Wa
    combined.AddBond(3, 8, Chem.BondType.SINGLE)  # Calpha - Wb
    combined.GetBondBetweenAtoms(4, 3).SetBondType(Chem.BondType.SINGLE)  # N=Calpha -> N-Calpha
    combined.GetBondBetweenAtoms(7, 8).SetBondType(Chem.BondType.SINGLE)  # Wa=Wb -> Wa-Wb
    combined.GetAtomWithIdx(4).SetFormalCharge(0)
    combined.GetAtomWithIdx(6).SetFormalCharge(0)
    mapped_product = combined.GetMol()
    Chem.SanitizeMol(mapped_product)
    product_smiles = _strip_maps(mapped_product)
    product_maps = _map_table(mapped_product, product_smiles)
    product = molecule.build_species(product_smiles, "product", atom_maps=product_maps)
    changes = [
        {
            "op": "form",
            "a": f"{nitrone['species_id']}:6",
            "b": f"{ethene['species_id']}:0",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
        {
            "op": "form",
            "a": f"{nitrone['species_id']}:3",
            "b": f"{ethene['species_id']}:1",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
        {
            "op": "change_order",
            "a": f"{nitrone['species_id']}:4",
            "b": f"{nitrone['species_id']}:3",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
        {
            "op": "change_order",
            "a": f"{ethene['species_id']}:0",
            "b": f"{ethene['species_id']}:1",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
    ]

    def step_and_path(stereo_id: str, kind: str) -> tuple[dict, dict]:
        path_id = models.make_id(
            "path",
            {"product": product["species_id"], "kind": kind, "stereo": stereo_id},
        )
        step_id = models.make_id("st", {"pathway_id": path_id, "changes": changes})
        step = {
            "step_id": step_id,
            "pathway_id": path_id,
            "reactants": [nitrone["species_id"], ethene["species_id"]],
            "products": [product["species_id"]],
            "bond_changes": changes,
            "site_id": "nitrone_C=N+-O-",
            "regio_id": "O-W",
            "stereo_id": stereo_id,
            "template_rule": "nitrone_3_2_direct",
            "transition_state_id": None,
            "review_status": "approved",
            "description": "synthetic spectator-stereo fixture",
        }
        pathway = {
            "path_id": path_id,
            "kind": kind,
            "product_species_id": product["species_id"],
            "step_ids": [step_id],
            "site_id": "nitrone_C=N+-O-",
            "regio_id": "O-W",
            "stereo_id": stereo_id,
            "degeneracy": 1,
            "constraints": {"faces": [stereo_id]},
            "review_status": "approved",
            "coverage": "complete",
            "evidence": {"rule_id": "nitrone_3_2_direct", "verified": True},
        }
        return step, pathway

    step_a, path_a = step_and_path("re", "main")
    step_b, path_b = step_and_path("si", "stereo_branch")
    graph = {
        "schema_version": models.SCHEMA_CORE_GRAPH,
        "graph_id": "",
        "core_graph_hash": "",
        "reaction_type": "nitrone_3_2",
        "template_rule": "nitrone_3_2_direct",
        "activation_mode": "DIRECT",
        "mode": "predict",
        "status": "READY",
        "species": [nitrone, ethene, product],
        "steps": [step_a, step_b],
        "pathways": [path_a, path_b],
        "rules": [
            {
                "rule_id": "nitrone_3_2_direct",
                "version": "1.0.0",
                "content_hash": "sha256:" + contracts.hash_json({"fixture": "nitrone_3_2_direct"}),
                "kind": "core",
                "family": "nitrone_3_2",
            }
        ],
        "diagnostics": [],
        "coverage": {"complete": True, "enumerated_paths": 2, "unsupported_sites": []},
        "source": {"record_id": "audit_spectator_stereo", "notes": "synthetic audit fixture"},
    }
    return reseal_core(graph)


def flip_spectator_stereo(graph: dict) -> dict:
    """Return a resealed copy whose product carries the opposite spectator configuration."""

    mutated = copy.deepcopy(graph)
    product = species_by_role(mutated, "product")
    nitrone = species_by_role(mutated, "active_species")
    # nitrone map number of the chiral spectator atom: atom index 1 of the
    # canonical nitrone, map number = nitrone["atom_maps"][1].
    spectator_map = int(nitrone["atom_maps"][1])
    product_index = [
        index for index, value in enumerate(product["atom_maps"]) if value == spectator_map
    ][0]
    mapped = _mapped_molecule(product["smiles"], [int(value) for value in product["atom_maps"]])
    atom = mapped.GetAtomWithIdx(product_index)
    opposite = (
        Chem.ChiralType.CHI_TETRAHEDRAL_CW
        if atom.GetChiralTag() == Chem.ChiralType.CHI_TETRAHEDRAL_CCW
        else Chem.ChiralType.CHI_TETRAHEDRAL_CCW
    )
    atom.SetChiralTag(opposite)
    flipped = molecule.build_species(
        _strip_maps(mapped), "product", atom_maps=[int(value) for value in product["atom_maps"]]
    )
    replace_species(mutated, product["species_id"], flipped)
    return reseal_core(mutated)


# ---------------------------------------------------------------------------
# Fault builders (one per acceptance fault class)
# ---------------------------------------------------------------------------


def fault_element_isotope_change() -> dict:
    """Class 1: declared product formula no longer matches the product chemistry."""

    graph = core_fixture()
    product = species_by_role(graph, "product")
    product["formula"] = "C10H12NO"
    return reseal_core(graph)


def fault_charge_destruction() -> dict:
    """Class 2: the product is rebuilt as a cation, so total charge is not conserved."""

    graph = core_fixture()
    product = species_by_role(graph, "product")
    charged = molecule.build_species("CN1[OH+]CCC1c1ccccc1", "product")
    replace_species(graph, product["species_id"], charged)
    return reseal_core(graph)


def fault_bad_atom_mapping() -> dict:
    """Class 3a: duplicated atom-map number inside the product species."""

    graph = core_fixture()
    product = species_by_role(graph, "product")
    product["atom_maps"][1] = product["atom_maps"][0]
    return reseal_core(graph)


def fault_mismatched_atom_map_endpoint() -> dict:
    """Class 3b: the dipolarophile carries a map number the product does not have."""

    graph = core_fixture()
    dipolarophile = species_by_role(graph, "dipolarophile")
    dipolarophile["atom_maps"][0] = 99
    return reseal_core(graph)


def fault_spectator_skeleton_change() -> dict:
    """Class 4: extra bond edit on the spectator phenyl ring (not the centre)."""

    graph = core_fixture()
    nitrone = species_by_role(graph, "active_species")
    for step in graph["steps"]:
        step["bond_changes"].append(
            {
                "op": "break",
                "a": f"{nitrone['species_id']}:4",
                "b": f"{nitrone['species_id']}:5",
                "order": 1.0,
                "a_xyz_index": None,
                "b_xyz_index": None,
            }
        )
    return reseal_core(graph)


def fault_spectator_stereo_flip() -> dict:
    """Class 5: the spectator chiral centre is reported with the opposite configuration."""

    return flip_spectator_stereo(build_spectator_stereo_core_graph())


def fault_missing_legal_enumeration() -> dict:
    """Class 6: one registered golden path is silently missing from the enumeration."""

    graph = core_fixture()
    graph["steps"] = graph["steps"][:1]
    graph["pathways"] = graph["pathways"][:1]
    graph["coverage"]["enumerated_paths"] = 1
    return reseal_core(graph)


FAULT_BUILDERS = {
    "element_isotope_change": fault_element_isotope_change,
    "charge_destruction": fault_charge_destruction,
    "bad_atom_mapping": fault_bad_atom_mapping,
    "spectator_skeleton_change": fault_spectator_skeleton_change,
    "spectator_stereo_flip": fault_spectator_stereo_flip,
    "missing_legal_enumeration": fault_missing_legal_enumeration,
}

#: Fault class 3b is the second half of the frozen "bad atom mapping" class.
EXTRA_ATOM_MAP_FAULT = fault_mismatched_atom_map_endpoint


# ---------------------------------------------------------------------------
# 1. Frozen fixtures validate as READY
# ---------------------------------------------------------------------------


CORE_CHECK_IDS = [
    validate.CHECK_CONTRACT_SCHEMA,
    validate.CHECK_CONTRACT_HASH,
    validate.CHECK_CONTRACT_GRAPH_ID,
    validate.CHECK_SPECIES_IDENTITY,
    validate.CHECK_SPECIES_CANONICAL,
    validate.CHECK_SPECIES_FORMULA,
    validate.CHECK_SPECIES_CHARGE,
    validate.CHECK_SPECIES_MULTIPLICITY,
    validate.CHECK_SPECIES_STEREO_FLAG,
    validate.CHECK_SPECIES_ATOM_UIDS,
    validate.CHECK_SPECIES_ATOM_MAPS,
    validate.CHECK_CORE_REFERENTIAL,
    validate.CHECK_CORE_COVERAGE,
    validate.CHECK_CORE_PATHWAY_PRODUCT,
    validate.CHECK_CORE_BOND_SEMANTICS,
    validate.CHECK_CORE_REPLAY_IDENTITY,
    validate.CHECK_CORE_CONSERVATION_FORMULA,
    validate.CHECK_CORE_CONSERVATION_CHARGE,
    validate.CHECK_CORE_CONSERVATION_SPIN,
    validate.CHECK_CORE_SPECTATOR_SKELETON,
    validate.CHECK_CORE_SPECTATOR_STEREO,
    validate.CHECK_CORE_ATOM_MAP_ENDPOINTS,
    validate.CHECK_CORE_CHARGE_CHANGES,
]

COMPLETED_CHECK_IDS = [
    validate.CHECK_CONTRACT_CORE_EMBED,
    validate.CHECK_COMPLETED_CLOSURE,
    validate.CHECK_COMPLETED_COMPUTE_COVERAGE,
    validate.CHECK_COMPLETED_DENOMINATORS,
    validate.CHECK_COMPLETED_MODEL_SPEC,
    validate.CHECK_COMPLETED_EVIDENCE_STATE,
    validate.CHECK_COMPLETED_ONE_COUNT_PER_LOSS,
    validate.CHECK_COMPLETED_VALIDATION_BLOCK,
]


@pytest.mark.parametrize(
    ("fixture_name", "expected_check_ids"),
    [
        ("core_graph_direct_nitrone.json", CORE_CHECK_IDS),
        ("completed_graph_direct_nitrone.json", CORE_CHECK_IDS + COMPLETED_CHECK_IDS),
    ],
)
def test_frozen_fixture_validates_ready(fixture_name: str, expected_check_ids: list[str]) -> None:
    graph = load_fixture(fixture_name)
    report = validate.validate_reaction(graph)

    assert report["valid"] is True
    assert report["status"] == "READY"
    assert report["graph_hash"]
    # the report payload itself satisfies the frozen report validator
    models.validate_validation_report(report)

    passing = {check["check_id"] for check in report["checks"] if check["status"] == "pass"}
    missing = sorted(set(expected_check_ids) - passing)
    assert not missing, f"expected passing checks are missing: {missing}"
    assert report["coverage"]["checks_fail"] == 0
    assert report["coverage"]["path_replays"] == 2
    assert report["coverage"]["path_replays_fail"] == 0
    core = graph.get("core_graph") if graph.get("schema_version") == models.SCHEMA_COMPLETED_GRAPH else graph
    expected_path_ids = {path["path_id"] for path in core["pathways"]}
    assert {item["path_id"] for item in report["path_replays"]} == expected_path_ids


def test_report_path_replays_carry_replayed_products() -> None:
    report = validate.validate_reaction(core_fixture())
    for replay in report["path_replays"]:
        assert replay["status"] == "pass"
        assert replay["bond_change_count"] == 4
        assert replay["replayed_products"] == ["CN1OCCC1c1ccccc1"]
        assert replay["issues"] == []


def test_api_validate_reaction_wires_the_independent_validator() -> None:
    report = minimal_api.validate_reaction(core_fixture())
    assert report["valid"] is True
    models.validate_validation_report(report)
    completed_report = minimal_api.validate_reaction(completed_fixture())
    assert completed_report["valid"] is True


def test_validate_reaction_rejects_non_graph_payloads() -> None:
    with pytest.raises(contracts.ContractError):
        validate.validate_reaction({"schema_version": "not_a_graph.v1"})
    with pytest.raises(contracts.ContractError):
        validate.validate_reaction(["not", "a", "mapping"])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. The six fault classes are blocked with the expected check ids
# ---------------------------------------------------------------------------


def test_fault_goldens_metadata_covers_six_classes() -> None:
    classes = fault_classes()
    assert {entry["class_id"] for entry in classes.values()} == {1, 2, 3, 4, 5, 6}
    assert set(classes) == set(FAULT_BUILDERS)
    for entry in classes.values():
        assert entry["expected_check_ids"], entry


@pytest.mark.parametrize("fault_id", sorted(FAULT_BUILDERS))
def test_fault_class_is_blocked_with_expected_check_id(fault_id: str) -> None:
    graph = FAULT_BUILDERS[fault_id]()
    goldens = audit_goldens().get("core_graph_direct_nitrone.json", {})
    report = validate.validate_reaction(graph, goldens=goldens)

    assert report["valid"] is False
    assert report["status"] == "INVALID"
    models.validate_validation_report(report)
    failing = failing_check_ids(report)
    expected = fault_classes()[fault_id]["expected_check_ids"]
    assert set(expected) <= failing, f"{fault_id}: expected {expected}, failing {sorted(failing)}"
    assert report["errors"]


def test_mismatched_atom_map_endpoint_is_blocked() -> None:
    report = validate.validate_reaction(EXTRA_ATOM_MAP_FAULT())
    assert report["valid"] is False
    assert validate.CHECK_CORE_ATOM_MAP_ENDPOINTS in failing_check_ids(report)


def test_isotope_change_breaks_conservation_not_only_the_declared_formula() -> None:
    """A chemistry-level isotope change must be caught by the conservation layer."""

    graph = core_fixture()
    product = species_by_role(graph, "product")
    isotopologue = molecule.build_species("CN1OCC[13C]1c1ccccc1", "product")
    replace_species(graph, product["species_id"], isotopologue)
    reseal_core(graph)

    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_CORE_CONSERVATION_FORMULA in failing_check_ids(report)


def test_fault_spectator_stereo_base_graph_is_valid() -> None:
    """The synthetic stereo fixture must be chemically sound before the fault."""

    base = build_spectator_stereo_core_graph()
    report = validate.validate_reaction(base)
    assert report["valid"] is True, report["errors"]
    assert "C[C@H](Cl)" in species_by_role(base, "product")["smiles"]


def test_fault_missing_enumeration_requires_goldens_to_be_detected() -> None:
    graph = fault_missing_legal_enumeration()
    without_goldens = validate.validate_reaction(graph)
    # the graph itself is internally consistent after resealing; only the
    # pre-registered golden count can expose the missing legal path.
    assert without_goldens["valid"] is True
    assert without_goldens["coverage"]["pathways"] == 1

    goldens = audit_goldens()["core_graph_direct_nitrone.json"]
    with_goldens = validate.validate_reaction(graph, goldens=goldens)
    assert with_goldens["valid"] is False
    assert {validate.CHECK_GOLDEN_PATH_COUNT, validate.CHECK_GOLDEN_PATH_IDS} <= failing_check_ids(
        with_goldens
    )
    assert with_goldens["coverage"]["path_replays"] == 1


# ---------------------------------------------------------------------------
# 3. Replay tampering
# ---------------------------------------------------------------------------


def test_tampered_bond_order_is_blocked() -> None:
    graph = core_fixture()
    graph["steps"][0]["bond_changes"][2]["order"] = 2.0
    reseal_core(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_CORE_BOND_SEMANTICS in failing_check_ids(report)


def test_removed_forming_bond_is_blocked() -> None:
    graph = core_fixture()
    graph["steps"][0]["bond_changes"] = [
        change for change in graph["steps"][0]["bond_changes"] if change["op"] != "form"
    ]
    reseal_core(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    failing = failing_check_ids(report)
    assert validate.CHECK_CORE_REPLAY_IDENTITY in failing
    assert validate.CHECK_CORE_BOND_SEMANTICS in failing


def test_tampered_reactant_atom_map_duplicate_is_blocked() -> None:
    graph = core_fixture()
    dipolarophile = species_by_role(graph, "dipolarophile")
    dipolarophile["atom_maps"] = [11, 11]
    reseal_core(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_SPECIES_ATOM_MAPS in failing_check_ids(report)


def test_tampered_product_atom_map_number_is_detected_across_the_step() -> None:
    graph = core_fixture()
    product = species_by_role(graph, "product")
    # keep the species-local bijection valid but make the cross-step map set wrong
    product["atom_maps"][0] = 99
    reseal_core(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_CORE_ATOM_MAP_ENDPOINTS in failing_check_ids(report)


# ---------------------------------------------------------------------------
# 3b. Contract revision 2: step-level charge_changes
# ---------------------------------------------------------------------------


def with_charge_changes(graph: dict, charges: list[tuple[int, int]]) -> dict:
    """Add ``charge_changes`` entries naming nitrone atoms ``(atom_index, to)``."""

    nitrone = species_by_role(graph, "active_species")
    entries = [
        {"atom": f"{nitrone['species_id']}:{atom_index}", "to": target}
        for atom_index, target in charges
    ]
    for step in graph["steps"]:
        step["charge_changes"] = list(entries)
    return reseal_core(graph)


def test_revision2_empty_charge_changes_on_fixtures_validate() -> None:
    """Revision-2 fixture shape (explicit empty charge_changes) is accepted."""

    graph = core_fixture()
    for step in graph["steps"]:
        step.setdefault("charge_changes", [])
    reseal_core(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is True, report["errors"]
    assert check_status(report, validate.CHECK_CORE_CHARGE_CHANGES) == {"pass"}


def test_explicit_charge_changes_are_applied_by_replay() -> None:
    """Nitrone N+/O- neutralisation expressed as frozen charge changes replays cleanly."""

    graph = with_charge_changes(core_fixture(), [(1, 0), (2, 0)])  # N, O
    report = validate.validate_reaction(graph)
    assert report["valid"] is True, report["errors"]
    for replay in report["path_replays"]:
        assert replay["status"] == "pass"
        assert replay["replayed_products"] == ["CN1OCCC1c1ccccc1"]
    passing = {check["check_id"] for check in report["checks"] if check["status"] == "pass"}
    assert validate.CHECK_CORE_CHARGE_CHANGES in passing


def test_charge_change_outside_the_step_is_blocked() -> None:
    graph = core_fixture()
    for step in graph["steps"]:
        step["charge_changes"] = [{"atom": "sp_unknown:0", "to": 0}]
    reseal_core(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_CORE_CHARGE_CHANGES in failing_check_ids(report)


def test_charge_change_that_breaks_valence_is_blocked() -> None:
    """N with three bonds and charge -1 cannot sanitise; the audit must say so."""

    graph = with_charge_changes(core_fixture(), [(1, -1), (2, 0)])
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_CORE_CHARGE_CHANGES in failing_check_ids(report)


def test_charge_change_that_contradicts_the_declared_product_is_blocked() -> None:
    """An explicit charge change must not be silently corrected by the heuristic."""

    graph = with_charge_changes(core_fixture(), [(1, 1), (2, 0)])
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_CORE_CHARGE_CHANGES in failing_check_ids(report)
    assert any("charge" in error for error in report["errors"])


# ---------------------------------------------------------------------------
# 4. Determinism, provenance-insensitivity and non-mutation
# ---------------------------------------------------------------------------


def test_validation_is_deterministic() -> None:
    graph = core_fixture()
    first = validate.validate_reaction(graph)
    second = validate.validate_reaction(copy.deepcopy(graph))
    assert report_json(first) == report_json(second)
    assert first["report_id"] == second["report_id"]


def test_provenance_edits_do_not_change_the_audit() -> None:
    graph = core_fixture()
    baseline = validate.validate_reaction(graph)

    provenance_edited = copy.deepcopy(graph)
    provenance_edited["mode"] = "explain"
    provenance_edited["source"] = {"record_id": "renamed", "source_rows": ["row-999"]}
    provenance_edited["notes"] = "renamed provenance"
    report = validate.validate_reaction(provenance_edited)

    assert report_json(baseline) == report_json(report)
    assert models.core_graph_hash(graph) == models.core_graph_hash(provenance_edited)


def test_validator_never_mutates_the_input_payload() -> None:
    graph = core_fixture()
    snapshot = copy.deepcopy(graph)
    validate.validate_reaction(graph)
    assert graph == snapshot

    completed = completed_fixture()
    completed_snapshot = copy.deepcopy(completed)
    validate.validate_reaction(completed)
    assert completed == completed_snapshot


# ---------------------------------------------------------------------------
# 5. Completed-graph layer
# ---------------------------------------------------------------------------


def test_completed_missing_compute_declaration_is_blocked() -> None:
    graph = completed_fixture()
    graph["compute_spec"]["pathways"] = graph["compute_spec"]["pathways"][:1]
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_COMPUTE_COVERAGE in failing_check_ids(report)


def test_completed_descriptor_only_core_path_is_blocked() -> None:
    graph = completed_fixture()
    for entry in graph["compute_spec"]["pathways"]:
        entry["job_class"] = "DESCRIPTOR_ONLY"
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_COMPUTE_COVERAGE in failing_check_ids(report)


def test_completed_unknown_path_in_denominator_set_is_blocked() -> None:
    graph = completed_fixture()
    graph["model_spec"]["denominator_sets"][0]["path_ids"].append("path_missing")
    reseal_completed(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_DENOMINATORS in failing_check_ids(report)


def test_completed_model_spec_drift_is_blocked() -> None:
    graph = completed_fixture()
    graph["model_spec"]["equation"] = "Y = product_of_something_else"
    reseal_completed(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_MODEL_SPEC in failing_check_ids(report)


def test_completed_hypothetical_edge_cannot_be_scheduled_as_explicit_pes() -> None:
    graph = completed_fixture()
    precursor = next(
        item for item in graph["reactions"] if item["reaction_id"] == "rn_precursor_condensation"
    )
    precursor["evidence_state"] = "hypothetical"
    for edge in graph["compute_spec"]["edges"]:
        if edge["edge_id"] == "de_precursor_condensation":
            edge["job_class"] = "FULL_CORE_PES"
    reseal_completed(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_EVIDENCE_STATE in failing_check_ids(report)


def test_completed_duplicate_edge_accounting_is_blocked() -> None:
    graph = completed_fixture()
    degradation = next(
        item for item in graph["reactions"] if item["reaction_id"] == "rn_product_degradation"
    )
    degradation["edge_ids"].append("de_active_species_hydrolysis")
    reseal_completed(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_ONE_COUNT_PER_LOSS in failing_check_ids(report)


def test_completed_reference_closure_is_blocked() -> None:
    graph = completed_fixture()
    graph["reactions"][0]["reactants"].append(
        {"species_id": "sp_unknown_species", "stoichiometry": 1}
    )
    reseal_completed(graph)
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_CLOSURE in failing_check_ids(report)


def test_completed_self_certified_validation_block_is_blocked() -> None:
    graph = completed_fixture()
    graph["validation"] = {
        "status": "READY",
        "valid": True,
        "checks": [
            {"check_id": "audit", "scope": "graph", "status": "pass", "message": "trust me"}
        ],
    }
    report = validate.validate_reaction(graph)
    assert report["valid"] is False
    assert validate.CHECK_COMPLETED_VALIDATION_BLOCK in failing_check_ids(report)


def test_completed_provenance_only_validation_block_is_accepted() -> None:
    report = validate.validate_reaction(completed_fixture())
    assert check_status(report, validate.CHECK_COMPLETED_VALIDATION_BLOCK) == {"pass"}


# ---------------------------------------------------------------------------
# 6. Golden enumeration counts
# ---------------------------------------------------------------------------


def test_check_goldens_passes_on_frozen_fixtures() -> None:
    goldens = audit_goldens()
    for name in ("core_graph_direct_nitrone.json", "completed_graph_direct_nitrone.json"):
        checks = validate.check_goldens(load_fixture(name), goldens[name])
        assert checks, name
        for check in checks:
            models.validation_check(
                check["check_id"], check["status"], scope=check["scope"], message=check["message"]
            )
            assert check["status"] == "pass", (name, check)
        ids = {check["check_id"] for check in checks}
        assert validate.CHECK_GOLDEN_PATH_COUNT in ids
        assert validate.CHECK_GOLDEN_FORMING_BONDS in ids


def test_golden_shortfall_is_reported() -> None:
    goldens = audit_goldens()["core_graph_direct_nitrone.json"]
    checks = validate.check_goldens(fault_missing_legal_enumeration(), goldens)
    failing = {check["check_id"]: check for check in checks if check["status"] == "fail"}
    assert validate.CHECK_GOLDEN_PATH_COUNT in failing
    assert failing[validate.CHECK_GOLDEN_PATH_COUNT]["details"]["missing"] == 1


# ---------------------------------------------------------------------------
# 7. Benchmark harness
# ---------------------------------------------------------------------------


def load_benchmark_module():
    spec = importlib.util.spec_from_file_location("rph_p_benchmark_audit", BENCHMARK_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def fake_graph(path_ids: list[str], *, product: str = "sp_product") -> dict:
    return {
        "schema_version": models.SCHEMA_CORE_GRAPH,
        "pathways": [
            {"path_id": path_id, "product_species_id": product} for path_id in path_ids
        ],
    }


def synthetic_case(
    case_id: str,
    *,
    expected_paths: int | None = None,
    applicability: str = "supported",
    human_reviewed: bool = False,
    registered_ids: list[str] | None = None,
) -> dict:
    goldens = {}
    if registered_ids is not None:
        goldens = {"expected_path_ids": registered_ids}
    return {
        "case_id": case_id,
        "family": "nitrone_3_2",
        "mode": "predict",
        "pre_labelled_applicability": applicability,
        "human_reviewed": human_reviewed,
        "record": {"record_id": case_id},
        "expected": {"expected_paths": expected_paths} if expected_paths is not None else {},
        "goldens": goldens,
    }


def test_benchmark_success_runner_produces_expected_ratios() -> None:
    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        return {
            "status": "READY",
            "graph": fake_graph(["path_a", "path_b"]),
            "validation": {"valid": True, "checks": []},
        }

    cases = [
        synthetic_case("case_1", expected_paths=2, registered_ids=["path_a", "path_b"]),
        synthetic_case("case_2", expected_paths=2, registered_ids=["path_a", "path_b"]),
    ]
    report = benchmark.run_benchmark(cases, runner=runner, clock=lambda: 0.0)

    assert report["schema_version"] == benchmark.SCHEMA_BENCHMARK
    assert report["engine_status"] == "ok"
    ratios = report["ratios"]
    assert ratios["ready_over_inputs"]["value"] == 1.0
    assert ratios["correct_ready_over_verified_in_rule_total"]["value"] == 1.0
    assert ratios["enumerated_goldens_over_registered_goldens"]["value"] == 1.0
    assert report["totals"]["exact_match_strength"] == 2
    assert {case["match_strength"] for case in report["cases"]} == {"exact"}
    json.dumps(report, sort_keys=True)


def test_benchmark_wrong_path_count_is_a_shortfall() -> None:
    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        return {
            "status": "READY",
            "graph": fake_graph(["path_a"]),
            "validation": {"valid": True, "checks": []},
        }

    cases = [
        synthetic_case("case_1", expected_paths=2, registered_ids=["path_a", "path_b"]),
        synthetic_case("case_2", expected_paths=1, registered_ids=["path_a"]),
    ]
    report = benchmark.run_benchmark(cases, runner=runner, clock=lambda: 0.0)

    by_id = {case["case_id"]: case for case in report["cases"]}
    assert by_id["case_1"]["match_strength"] == "shortfall"
    assert by_id["case_1"]["actual_paths"] == 1
    assert by_id["case_1"]["expected_paths"] == 2
    assert by_id["case_1"]["matched_golden_paths"] == 1
    assert by_id["case_1"]["correct_ready"] is False
    ratio = report["ratios"]["enumerated_goldens_over_registered_goldens"]
    assert (ratio["numerator"], ratio["denominator"]) == (2, 3)
    assert report["ratios"]["correct_ready_over_verified_in_rule_total"]["value"] == 0.5


def test_benchmark_failure_runner_is_recorded_not_raised() -> None:
    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        raise RuntimeError("synthetic failure")

    report = benchmark.run_benchmark(
        [synthetic_case("case_1", expected_paths=1)],
        runner=runner,
        clock=lambda: 0.0,
    )
    case = report["cases"][0]
    assert benchmark.ERROR_RUNNER_EXCEPTION in case["error_codes"]
    assert case["actual_status"] == "INVALID"
    assert report["totals"]["failed"] == 1
    assert report["ratios"]["ready_over_inputs"]["value"] == 0.0


def test_benchmark_invalid_validation_is_not_correct_ready() -> None:
    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        return {
            "status": "READY",
            "graph": fake_graph(["path_a"]),
            "validation": {
                "valid": False,
                "checks": [{"check_id": "core.conservation_charge", "status": "fail"}],
            },
        }

    report = benchmark.run_benchmark(
        [synthetic_case("case_1", expected_paths=1)], runner=runner, clock=lambda: 0.0
    )
    case = report["cases"][0]
    assert case["correct_ready"] is False
    assert "core.conservation_charge" in case["error_codes"]
    assert report["ratios"]["correct_ready_over_verified_in_rule_total"]["value"] == 0.0


def test_benchmark_engine_unavailable_report_semantics() -> None:
    """An unavailable engine must be reported, not raised (runner-injected)."""

    benchmark = load_benchmark_module()

    def unavailable_runner(case: dict) -> dict:
        return {
            "status": "engine_unavailable",
            "error_codes": ["engine_unavailable"],
            "detail": "synthetic unavailable tool",
        }

    report = benchmark.run_benchmark(
        [
            synthetic_case("case_1", expected_paths=2),
            synthetic_case("case_2", expected_paths=2),
        ],
        runner=unavailable_runner,
        clock=lambda: 0.0,
    )
    assert report["engine_status"] == "engine_unavailable"
    assert report["totals"]["engine_unavailable"] == 2
    assert report["totals"]["ready"] == 0
    assert report["ratios"]["ready_over_inputs"]["value"] == 0.0
    assert report["ratios"]["ready_over_inputs"]["comparable"] is False
    assert report["metrics_comparable"] is False
    assert all(
        case["match_strength"] == "engine_unavailable" for case in report["cases"]
    )


def test_benchmark_cli_degrades_to_engine_unavailable(tmp_path: Path) -> None:
    benchmark = load_benchmark_module()
    availability = benchmark.minimal_engine_availability()
    exit_code = benchmark.main(
        ["--engine", "minimal", "--out", str(tmp_path), "--fixtures-dir", str(FIXTURES)]
    )
    report = json.loads((tmp_path / "benchmark_report.json").read_text(encoding="utf-8"))
    lines = (tmp_path / "audit_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(report["cases"])
    if availability["available"]:
        # every workstream module is merged: the pipeline must run, not crash.
        assert exit_code in (0, 3)
        assert report["engine_status"] == "ok"
        assert report["totals"]["engine_unavailable"] == 0
        return
    # this audit worktree: recovery/centre/dissipation/compile are not merged yet
    assert availability["missing"]
    assert exit_code == 3
    assert report["engine_status"] == "engine_unavailable"
    assert report["engine_unavailable_reason"]
    assert report["totals"]["engine_unavailable"] == report["totals"]["records"] > 0
    assert all(case["actual_status"] == "engine_unavailable" for case in report["cases"])


def test_benchmark_baseline_without_inputs_is_marked_not_comparable(tmp_path: Path) -> None:
    benchmark = load_benchmark_module()
    exit_code = benchmark.main(
        ["--engine", "baseline", "--out", str(tmp_path), "--fixtures-dir", str(FIXTURES)]
    )
    assert exit_code == 3
    report = json.loads((tmp_path / "benchmark_report.json").read_text(encoding="utf-8"))
    baseline = report["baseline"]
    assert baseline["engine_status"] == benchmark.ERROR_NOT_COMPARABLE
    assert baseline["comparable"] is False
    assert "structure_candidates" in baseline["reason"]
    assert baseline["audit"]["reference"]["workbook_sha256"] == (
        "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf"
    )
    assert all(payload["comparable"] is False for payload in report["ratios"].values())


def test_benchmark_output_is_deterministic(tmp_path: Path) -> None:
    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        return {
            "status": "READY",
            "graph": fake_graph(["path_a", "path_b"]),
            "validation": {"valid": True, "checks": []},
        }

    cases = [synthetic_case("case_b", expected_paths=2), synthetic_case("case_a", expected_paths=2)]
    first = benchmark.run_benchmark(cases, runner=runner, clock=lambda: 0.0)
    second = benchmark.run_benchmark(
        list(reversed(cases)), runner=runner, clock=lambda: 0.0
    )
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert [case["case_id"] for case in first["cases"]] == ["case_a", "case_b"]

    first_path, first_log = benchmark.write_outputs(first, tmp_path / "one")
    second_path, second_log = benchmark.write_outputs(second, tmp_path / "two")
    assert first_path.read_text(encoding="utf-8") == second_path.read_text(encoding="utf-8")
    assert first_log.read_text(encoding="utf-8") == second_log.read_text(encoding="utf-8")


def test_discover_fixture_cases_uses_goldens_and_manifest() -> None:
    benchmark = load_benchmark_module()
    cases = benchmark.discover_fixture_cases(FIXTURES)
    by_id = {case["case_id"]: case for case in cases}
    assert "record_direct_predict" in by_id
    assert "record_condensation_predict" in by_id
    assert by_id["record_direct_predict"]["pre_labelled_applicability"] == "supported"
    # The in-situ condensation record is recovered by the registered
    # nitrone_condensation transform, so it reaches the same verified core
    # golden as the direct record (Wave 2 integration).
    assert by_id["record_condensation_predict"]["pre_labelled_applicability"] == "supported"
    direct = by_id["record_direct_predict"]
    assert direct["expected"]["expected_paths"] == 2
    assert direct["goldens"]["expected_paths"] == 2
    condensation = by_id["record_condensation_predict"]
    assert condensation["expected"]["expected_paths"] == 2
    assert condensation["goldens"]["expected_product_species_ids"] == ["sp_90effaabd8e4"]



def test_benchmark_consumes_run_record_artifacts_shape() -> None:
    """The real minimal runner returns artifacts; the harness must read them."""

    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        return {
            "status": "READY",
            "artifacts": {"completed_graph": completed_fixture()},
            "validation": {"valid": True, "checks": []},
        }

    report = benchmark.run_benchmark(
        [synthetic_case("case_1", expected_paths=2)], runner=runner, clock=lambda: 0.0
    )
    case = report["cases"][0]
    assert case["actual_paths"] == 2
    assert case["actual_products"] == 1
    assert case["actual_status"] == "READY"
    assert case["correct_ready"] is True
    assert case["graph_hash"]


def test_load_dataset_accepts_records_and_fixture_lists(tmp_path: Path) -> None:
    benchmark = load_benchmark_module()
    direct = load_fixture("record_direct_predict.json")
    dataset = tmp_path / "dataset.json"
    dataset.write_text(
        json.dumps(
            {
                "schema_version": "rph_p_benchmark_dataset.v1",
                "records": [
                    {"case_id": "inline", "record": direct, "expected": {"expected_paths": 2}},
                    str(FIXTURES / "record_direct_explain.json"),
                ],
            }
        ),
        encoding="utf-8",
    )
    cases = benchmark.load_dataset(dataset)
    by_id = {case["case_id"]: case for case in cases}
    assert set(by_id) == {"inline", "direct_nitrone_explain_001"}
    assert by_id["inline"]["record"]["record_id"] == direct["record_id"]
    assert by_id["inline"]["expected"]["expected_paths"] == 2
    assert by_id["direct_nitrone_explain_001"]["mode"] == "explain"
    single = benchmark.load_dataset(FIXTURES / "record_direct_predict.json")
    assert len(single) == 1
    assert single[0]["record"]["record_id"] == direct["record_id"]


def test_benchmark_report_contract_shape() -> None:
    benchmark = load_benchmark_module()

    def runner(case: dict) -> dict:
        return {
            "status": "READY",
            "graph": fake_graph(["path_a"]),
            "validation": {"valid": True, "checks": []},
        }

    report = benchmark.run_benchmark(
        [synthetic_case("case_1", expected_paths=1)], runner=runner, clock=lambda: 0.0
    )
    for key in (
        "schema_version",
        "engine",
        "engine_status",
        "input_version",
        "rule_version",
        "totals",
        "ratios",
        "groups",
        "cases",
        "baseline",
        "notes",
    ):
        assert key in report, key
    assert set(report["ratios"]) == {
        "ready_over_inputs",
        "correct_ready_over_human_reviewed_ready",
        "correct_ready_over_verified_in_rule_total",
        "enumerated_goldens_over_registered_goldens",
    }
    assert report["groups"]["nitrone_3_2"]["records"] == 1
    assert report["metrics_comparable"] is True

# ---------------------------------------------------------------------------
# 8. section-6.6 automatic projection gate (R3-2)
# ---------------------------------------------------------------------------


def test_projection_gate_requires_the_independent_validation_report() -> None:
    completed = completed_fixture()
    validation = minimal_api.validate_reaction(completed)
    assert minimal_api._projection_blocker("READY", completed, validation) is None
    cases = [
        ("READY", {"valid": False}, "validation.valid"),
        ("READY", {"valid": True, "status": "INVALID"}, "validation status"),
        (
            "READY",
            {
                "valid": True,
                "status": "READY",
                "graph_id": "crg_wrong",
                "graph_hash": validation["graph_hash"],
            },
            "graph_id",
        ),
        (
            "READY",
            {
                "valid": True,
                "status": "READY",
                "graph_id": validation["graph_id"],
                "graph_hash": "sha256:wrong",
            },
            "graph_hash",
        ),
        ("REVIEW_REQUIRED", validation, "result status"),
    ]
    for status, override, expected in cases:
        candidate = dict(validation)
        candidate.update(override)
        reason = minimal_api._projection_blocker(status, completed, candidate)
        assert reason and expected in reason, (status, override, reason)


def test_projected_graph_is_tamper_evident_through_its_content_hash() -> None:
    from rph_core.v5.mechanism.minimal import compat

    legacy = compat.project_reaction_graph(completed_fixture())
    contracts.validate_reaction_graph(legacy)
    # The new derivation/mechanism-status fields are covered by the content hash,
    # so editing them without resealing is caught by the contract validator.
    tampered = copy.deepcopy(legacy)
    tampered["derivation"]["input_digest"] = "sha256:" + "0" * 64
    with pytest.raises(contracts.ContractError):
        contracts.validate_reaction_graph(tampered)
    tampered = copy.deepcopy(legacy)
    tampered["mechanism_review_status"] = "human_approved"
    with pytest.raises(contracts.ContractError):
        contracts.validate_reaction_graph(tampered)
    # Resealing keeps the projection internally consistent.
    resealed = copy.deepcopy(legacy)
    resealed["derivation"]["input_digest"] = "sha256:" + "0" * 64
    resealed["content_hash"] = contracts.content_hash(resealed)
    contracts.validate_reaction_graph(resealed)
