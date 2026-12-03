#!/usr/bin/env python
"""Build the frozen synthetic RPH-P Minimal Wave-0 fixtures.

Run from the repository root::

    .\\.venv\\Scripts\\python.exe scripts/v5/build_rph_p_minimal_fixtures.py

The generated files live in ``tests/rph_p_fixtures/`` and are committed: they
are the shared contract fixtures every workstream branches from.  The builder
derives the atom-map tables from RDKit instead of hand-writing them, then
self-checks every core step by replaying the bond edits from the reactants to
the product.

Fixtures
--------
``record_direct_predict.json`` / ``record_direct_explain.json``
    Direct nitrone [3+2] record (C-phenyl-N-methylnitrone + ethene).
``species_candidates_direct.json``
    Frozen output shape of ``transform_species`` for the direct record.
``core_graph_direct_nitrone.json``
    Core graph with two stereochemically distinct attack pathways that reach
    the *same* product species (independent TS work orders).
``record_condensation_predict.json`` / ``record_condensation_explain.json``
    In-situ nitrone record: N-methylhydroxylamine + benzaldehyde (+ ethene).
    The active species (nitrone) is deliberately absent; only the explain
    record carries the observed isoxazolidine.
``completed_graph_direct_nitrone.json``
    The direct core graph compiled with a synthetic peripheral dissipation
    channel (condensation precursor route) and the three frozen specs.
``fixtures.json``
    Machine-readable manifest: expected statuses/counts used by the contract
    and benchmark tests.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rph_core.v5 import contracts  # noqa: E402
from rph_core.v5.mechanism.minimal import models  # noqa: E402

FIXTURE_DIR = REPO_ROOT / "tests" / "rph_p_fixtures"


# ---------------------------------------------------------------------------
# chemistry helpers
# ---------------------------------------------------------------------------


def canonical(smiles: str) -> str:
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise ValueError(f"invalid fixture SMILES {smiles!r}")
    return Chem.MolToSmiles(molecule, isomericSmiles=True)


def formula(smiles: str) -> str:
    return rdMolDescriptors.CalcMolFormula(Chem.MolFromSmiles(smiles))


def rwmol_with_maps(smiles: str, maps: list[int]) -> Chem.RWMol:
    molecule = Chem.MolFromSmiles(smiles)
    if len(maps) != molecule.GetNumAtoms():
        raise ValueError(f"{smiles}: expected {molecule.GetNumAtoms()} maps, got {len(maps)}")
    editable = Chem.RWMol(molecule)
    for atom, map_number in zip(editable.GetAtoms(), maps, strict=True):
        atom.SetAtomMapNum(int(map_number))
    return editable


def combine_mols(mols: list[Chem.Mol]) -> tuple[Chem.RWMol, list[list[int]]]:
    """Copy ``mols`` into one RWMol, keeping atom maps; return per-mol indices."""

    combined = Chem.RWMol(mols[0])
    indices: list[list[int]] = [list(range(mols[0].GetNumAtoms()))]
    for molecule in mols[1:]:
        local: list[int] = []
        for atom in molecule.GetAtoms():
            index = combined.AddAtom(Chem.Atom(atom))
            combined.GetAtomWithIdx(index).SetAtomMapNum(atom.GetAtomMapNum())
            local.append(index)
        indices.append(local)
    for molecule in mols[1:]:
        for bond in molecule.GetBonds():
            left = molecule.GetAtomWithIdx(bond.GetBeginAtomIdx()).GetAtomMapNum()
            right = molecule.GetAtomWithIdx(bond.GetEndAtomIdx()).GetAtomMapNum()
            combined.AddBond(_index_of(combined, left), _index_of(combined, right), bond.GetBondType())
    return combined, indices


def _index_of(molecule: Chem.Mol, map_number: int) -> int:
    for atom in molecule.GetAtoms():
        if atom.GetAtomMapNum() == map_number:
            return atom.GetIdx()
    raise KeyError(map_number)


def apply_bond_changes(
    combined: Chem.RWMol,
    changes: list[dict],
    charge_overrides: dict[int, int],
) -> Chem.Mol:
    for change in changes:
        left = _index_of(combined, change["a"])
        right = _index_of(combined, change["b"])
        bond = combined.GetBondBetweenAtoms(left, right)
        if change["op"] == "form":
            if bond is None:
                combined.AddBond(left, right, Chem.BondType.SINGLE)
        elif change["op"] == "break":
            if bond is not None:
                combined.RemoveBond(left, right)
        elif change["op"] == "change_order":
            if bond is None:
                raise ValueError(f"cannot change a missing bond {change}")
            bond.SetBondType(Chem.BondType.DOUBLE if float(change["order"]) > 1.5 else Chem.BondType.SINGLE)
        else:
            raise ValueError(f"unknown op {change['op']}")
    for map_number, charge in charge_overrides.items():
        combined.GetAtomWithIdx(_index_of(combined, map_number)).SetFormalCharge(int(charge))
    product = combined.GetMol()
    Chem.SanitizeMol(product)
    return product


def strip_maps(molecule: Chem.Mol) -> str:
    editable = Chem.RWMol(molecule)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    plain = editable.GetMol()
    Chem.SanitizeMol(plain)
    return Chem.MolToSmiles(plain, isomericSmiles=True)


def map_table_for_species(product_mapped: Chem.Mol, species_smiles: str) -> list[int]:
    """Return external map numbers aligned with ``species_smiles`` parse order."""

    target = Chem.MolFromSmiles(species_smiles)
    query = Chem.Mol(product_mapped)
    matches = target.GetSubstructMatches(query, uniquify=False)
    if not matches:
        raise ValueError(f"cannot align mapped product with {species_smiles}")
    for match in matches:
        maps: list[int] = []
        consistent = True
        for query_index, target_index in enumerate(match):
            map_number = query.GetAtomWithIdx(query_index).GetAtomMapNum()
            maps.append(map_number)
        if len(set(maps)) == len(maps) and 0 not in maps:
            return maps
        consistent = consistent  # pragma: no cover - defensive
    raise ValueError(f"no bijective map assignment for {species_smiles}")


def species_dict(
    smiles: str,
    role: str,
    *,
    maps: list[int] | None = None,
    activation_mode: str = "DIRECT",
    precursor_ids: list[str] | None = None,
    source_rows: list[str] | None = None,
) -> dict:
    molecule = Chem.MolFromSmiles(smiles)
    canonical_smiles = Chem.MolToSmiles(molecule, isomericSmiles=True)
    identity = {
        "smiles": canonical_smiles,
        "charge": Chem.GetFormalCharge(molecule),
        "multiplicity": 1,
    }
    species_id = models.make_id("sp", identity)
    atom_uids = [str(models.atom_uid(species_id, index)) for index in range(molecule.GetNumAtoms())]
    atom_maps = maps if maps is not None else [None] * molecule.GetNumAtoms()
    payload = {
        "species_id": species_id,
        "role": role,
        "smiles": canonical_smiles,
        "formula": rdMolDescriptors.CalcMolFormula(molecule),
        "charge": int(identity["charge"]),
        "multiplicity": 1,
        "stereo_defined": canonical_smiles != Chem.MolToSmiles(molecule, isomericSmiles=False),
        "activation_mode": activation_mode,
        "atom_uids": atom_uids,
        "atom_maps": atom_maps,
        "precursor_ids": precursor_ids or [],
        "source_rows": source_rows or [],
        "extras": {},
    }
    models.validate_species(payload, label="fixture species")
    return payload


def bond_change(
    op: str,
    a: tuple[dict, int],
    b: tuple[dict, int],
    order: float,
    species_by_id: dict[str, dict],
) -> dict:
    left_species, left_index = a
    right_species, right_index = b
    return models.BondChange(
        op=op,
        a=models.atom_uid(left_species["species_id"], left_index),
        b=models.atom_uid(right_species["species_id"], right_index),
        order=order,
    ).to_dict()


def step_and_path(
    *,
    reactants: list[dict],
    product: dict,
    changes: list[dict],
    stereo_id: str,
    kind: str,
    site_id: str,
    regio_id: str,
    template_rule: str,
    index: int,
) -> tuple[dict, dict]:
    pathway_id = models.make_id(
        "path",
        {
            "product": product["species_id"],
            "kind": kind,
            "stereo_id": stereo_id,
            "site_id": site_id,
            "regio_id": regio_id,
        },
    )
    step_id = models.make_id(
        "st",
        {
            "pathway_id": pathway_id,
            "reactants": sorted(item["species_id"] for item in reactants),
            "products": [product["species_id"]],
            "changes": changes,
        },
    )
    step = models.ReactionStep(
        step_id=step_id,
        pathway_id=pathway_id,
        reactants=tuple(item["species_id"] for item in reactants),
        products=(product["species_id"],),
        bond_changes=tuple(models.BondChange.from_dict(change) for change in changes),
        site_id=site_id,
        regio_id=regio_id,
        stereo_id=stereo_id,
        template_rule=template_rule,
        review_status="approved",
        description=f"concerted 1,3-dipolar cycloaddition, {stereo_id} approach",
    ).to_dict()
    pathway = models.ReactionPath(
        path_id=pathway_id,
        kind=kind,
        product_species_id=product["species_id"],
        step_ids=(step_id,),
        site_id=site_id,
        regio_id=regio_id,
        stereo_id=stereo_id,
        degeneracy=1,
        constraints={"faces": [stereo_id]},
        review_status="approved",
        coverage="complete",
        evidence={"rule_id": template_rule, "verified": True},
    ).to_dict()
    return step, pathway


# ---------------------------------------------------------------------------
# fixture chemistry
# ---------------------------------------------------------------------------


def build_direct_reaction() -> tuple[list[dict], list[dict], dict]:
    """C-phenyl-N-methylnitrone + ethene -> 2-methyl-3-phenylisoxazolidine."""

    nitrone = "C[N+]([O-])=Cc1ccccc1"
    ethene = "C=C"
    # canonical parse order of the nitrone: C(methyl), N, O, C(methylene), phenyl...
    nitrone_maps = [1, 2, 3, 4] + list(range(5, 5 + 6))
    ethene_maps = [11, 12]
    nitrone_species = species_dict(nitrone, "active_species", maps=nitrone_maps)
    ethene_species = species_dict(ethene, "dipolarophile", maps=ethene_maps)

    mapped_nitrone = rwmol_with_maps(nitrone_species["smiles"], nitrone_maps)
    mapped_ethene = rwmol_with_maps(ethene_species["smiles"], ethene_maps)
    combined, _ = combine_mols([mapped_nitrone, mapped_ethene])
    # map layout inside canonical nitrone SMILES: C1(methyl) N2 O3 C4(=C) ...
    changes = [
        {"op": "form", "a": 3, "b": 11, "order": 1.0},
        {"op": "form", "a": 4, "b": 12, "order": 1.0},
        {"op": "change_order", "a": 2, "b": 4, "order": 1.0},
        {"op": "change_order", "a": 11, "b": 12, "order": 1.0},
    ]
    product_mapped = apply_bond_changes(combined, changes, {2: 0, 3: 0})
    product_smiles = strip_maps(product_mapped)
    product_maps = map_table_for_species(product_mapped, product_smiles)
    product_species = species_dict(product_smiles, "product", maps=product_maps)
    _assert_replay(
        [nitrone_species, ethene_species],
        changes,
        product_species,
        charge_overrides={2: 0, 3: 0},
    )

    species = [nitrone_species, ethene_species, product_species]
    step_a, path_a = step_and_path(
        reactants=[nitrone_species, ethene_species],
        product=product_species,
        changes=[
            bond_change("form", (nitrone_species, 2), (ethene_species, 0), 1.0, {}),
            bond_change("form", (nitrone_species, 3), (ethene_species, 1), 1.0, {}),
            bond_change("change_order", (nitrone_species, 1), (nitrone_species, 3), 1.0, {}),
            bond_change("change_order", (ethene_species, 0), (ethene_species, 1), 1.0, {}),
        ],
        stereo_id="re",
        kind="main",
        site_id="nitrone_C=N+-O-",
        regio_id="O-W",
        template_rule="nitrone_3_2_direct",
        index=0,
    )
    step_b, path_b = step_and_path(
        reactants=[nitrone_species, ethene_species],
        product=product_species,
        changes=step_a["bond_changes"],
        stereo_id="si",
        kind="stereo_branch",
        site_id="nitrone_C=N+-O-",
        regio_id="O-W",
        template_rule="nitrone_3_2_direct",
        index=1,
    )
    graph = {
        "schema_version": models.SCHEMA_CORE_GRAPH,
        "graph_id": "",
        "core_graph_hash": "",
        "reaction_type": "nitrone_3_2",
        "template_rule": "nitrone_3_2_direct",
        "activation_mode": "DIRECT",
        "mode": "predict",
        "status": "READY",
        "species": species,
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
        "source": {
            "record_id": "direct_nitrone_explain_001",
            "source_rows": ["fixture-row-001"],
            "notes": "synthetic Wave-0 fixture; not a literature observation",
        },
    }
    graph["core_graph_hash"] = models.core_graph_hash(graph)
    graph["graph_id"] = models.make_id("cg", {"core_graph_hash": graph["core_graph_hash"]})
    models.validate_core_graph(graph)
    return species, [step_a, step_b], graph


def _assert_replay(
    reactants: list[dict],
    changes: list[dict],
    product: dict,
    *,
    charge_overrides: dict[int, int],
) -> None:
    mapped = [
        rwmol_with_maps(item["smiles"], [int(map_number) for map_number in item["atom_maps"]])
        for item in reactants
    ]
    combined, _ = combine_mols(mapped)
    replayed = apply_bond_changes(combined, changes, charge_overrides)
    if strip_maps(replayed) != product["smiles"]:
        raise AssertionError(f"replay mismatch: {strip_maps(replayed)} != {product['smiles']}")


def build_direct_record(graph: dict) -> tuple[dict, dict]:
    species_by_id = {item["species_id"]: item for item in graph["species"]}
    roles = {item["role"]: item for item in graph["species"]}
    nitrone = roles["active_species"]
    ethene = roles["dipolarophile"]
    product = roles["product"]
    compounds = [
        {
            "role": "active_species",
            "smiles": nitrone["smiles"],
            "formula": nitrone["formula"],
            "charge": nitrone["charge"],
            "multiplicity": nitrone["multiplicity"],
            "label": "C-phenyl-N-methylnitrone",
        },
        {
            "role": "dipolarophile",
            "smiles": ethene["smiles"],
            "formula": ethene["formula"],
            "charge": ethene["charge"],
            "multiplicity": ethene["multiplicity"],
            "label": "ethene",
        },
    ]
    base = {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": "direct_nitrone_001",
        "reaction_type": "nitrone_3_2",
        "activation_mode": "DIRECT",
        "compounds": compounds,
        "conditions": {"temperature_c": 25.0, "solvent": "CH2Cl2", "time_h": 12.0},
        "source_rows": ["fixture-row-001"],
        "notes": "synthetic Wave-0 direct nitrone record",
    }
    predict = dict(base)
    predict["mode"] = "predict"
    predict["record_id"] = "direct_nitrone_predict_001"
    predict["observed"] = {}
    explain = dict(base)
    explain["mode"] = "explain"
    explain["record_id"] = "direct_nitrone_explain_001"
    explain["observed"] = {
        "product_smiles": product["smiles"],
        "product_id": product["species_id"],
        "yield": None,
        "rr": None,
        "dr": None,
    }
    models.validate_record(predict)
    models.validate_record(explain)
    return predict, explain


def build_species_candidates(graph: dict) -> dict:
    species_by_role = {item["role"]: item for item in graph["species"]}
    candidates = [
        species_by_role["active_species"],
        species_by_role["dipolarophile"],
    ]
    payload = {
        "schema_version": models.SCHEMA_SPECIES_CANDIDATES,
        "candidates_id": "",
        "record_id": "direct_nitrone_predict_001",
        "mode": "predict",
        "status": "READY",
        "activation_mode": "DIRECT",
        "candidates": candidates,
        "role_assignments": {
            "active_species": [species_by_role["active_species"]["species_id"]],
            "dipolarophile": [species_by_role["dipolarophile"]["species_id"]],
        },
        "recovery": {
            "rule_id": "direct_active_species",
            "rule_version": "1.0.0",
            "steps": [],
            "conditions": {},
        },
        "alternatives": [],
        "diagnostics": [],
        "coverage": {"complete": True},
        "rules": [
            {
                "rule_id": "nitrone_3_2_direct",
                "version": "1.0.0",
                "content_hash": "sha256:" + contracts.hash_json({"fixture": "nitrone_3_2_direct"}),
                "kind": "core",
                "family": "nitrone_3_2",
            }
        ],
    }
    payload["candidates_id"] = models.make_id(
        "cand",
        {
            "record_id": payload["record_id"],
            "mode": payload["mode"],
            "activation_mode": payload["activation_mode"],
            "candidates": [
                {"species_id": item["species_id"], "role": item["role"], "smiles": item["smiles"]}
                for item in candidates
            ],
        },
    )
    models.validate_species_candidates(payload)
    return payload


def build_condensation_records(active_nitrone: dict, product: dict) -> tuple[dict, dict]:
    hydroxylamine = {
        "role": "precursor",
        "smiles": canonical("CNO"),
        "label": "N-methylhydroxylamine",
        "formula": formula("CNO"),
        "charge": 0,
        "multiplicity": 1,
    }
    aldehyde = {
        "role": "precursor",
        "smiles": canonical("O=Cc1ccccc1"),
        "label": "benzaldehyde",
        "formula": formula("O=Cc1ccccc1"),
        "charge": 0,
        "multiplicity": 1,
    }
    ethene = {
        "role": "dipolarophile",
        "smiles": canonical("C=C"),
        "label": "ethene",
        "formula": formula("C=C"),
        "charge": 0,
        "multiplicity": 1,
    }
    base = {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": "condensation_nitrone_001",
        "reaction_type": "nitrone_3_2",
        "activation_mode": "CONDENSATION",
        "compounds": [hydroxylamine, aldehyde, ethene],
        "conditions": {"temperature_c": 25.0, "solvent": "toluene", "time_h": 16.0},
        "source_rows": ["fixture-row-002"],
        "notes": (
            "synthetic Wave-0 in-situ nitrone record: the active nitrone is absent; "
            "condensation of the hydroxylamine with the aldehyde releases water"
        ),
    }
    predict = dict(base)
    predict["mode"] = "predict"
    predict["record_id"] = "condensation_nitrone_predict_001"
    predict["observed"] = {}
    explain = dict(base)
    explain["mode"] = "explain"
    explain["record_id"] = "condensation_nitrone_explain_001"
    explain["observed"] = {
        "product_smiles": product["smiles"],
        "product_id": product["species_id"],
        "yield": None,
        "rr": None,
        "dr": None,
        "byproducts": [{"smiles": "O", "formula": "H2O", "role": "byproduct"}],
    }
    models.validate_record(predict)
    models.validate_record(explain)
    return predict, explain


def build_completed_graph(graph: dict, candidates: dict) -> dict:
    core = dict(graph)
    role = {item["role"]: item for item in core["species"]}
    nitrone = role["active_species"]
    ethene = role["dipolarophile"]
    product = role["product"]
    hydroxylamine = species_dict(
        canonical("CNO"), "precursor", activation_mode="CONDENSATION"
    )
    aldehyde = species_dict(
        canonical("O=Cc1ccccc1"), "precursor", activation_mode="CONDENSATION"
    )
    water = species_dict(canonical("O"), "byproduct", activation_mode="CONDENSATION")
    # Peripherals are not projected, but give them atom maps for completeness.
    species = [nitrone, ethene, product, hydroxylamine, aldehyde, water]
    edges = [
        models.dissipation_edge(
            edge_id="de_precursor_condensation",
            stage=1,
            loss_type="GENERATION_LOSS",
            kind="EXPLICIT_EDGE",
            reactants=[
                {"species_id": hydroxylamine["species_id"], "stoichiometry": 1},
                {"species_id": aldehyde["species_id"], "stoichiometry": 1},
            ],
            products=[
                {"species_id": nitrone["species_id"], "stoichiometry": 1},
                {"species_id": water["species_id"], "stoichiometry": 1},
            ],
            trigger={
                "rule_id": "nitrone_condensation",
                "version": "1.0.0",
                "condition": "aldehyde + N-alkylhydroxylamine",
            },
            evidence={
                "status": "confirmed",
                "detail": "fixture condensation route; no quantitative yield attached",
            },
            descriptor_slots=["delta_g_condensation", "water_activity"],
            compute_class="DESCRIPTOR_ONLY",
            details={"molecularity": 2, "stage_loss_tag": "GENERATION_LOSS"},
        ),
        models.dissipation_edge(
            edge_id="de_active_species_hydrolysis",
            stage=2,
            loss_type="ACTIVE_SPECIES_LOSS",
            kind="HYPOTHETICAL_EDGE",
            reactants=[{"species_id": nitrone["species_id"], "stoichiometry": 1}],
            products=[],
            trigger={"rule_id": "nitrone_hydrolysis", "version": "1.0.0", "condition": "trace water"},
            evidence={"status": "pending", "detail": "hypothetical first-order loss; needs kinetics"},
            descriptor_slots=["water_fraction"],
            compute_class="NO_COMPUTE",
            details={},
        ),
        models.dissipation_edge(
            edge_id="de_product_degradation",
            stage=3,
            loss_type="PRODUCT_DEGRADATION",
            kind="EFFECTIVE_CHANNEL",
            reactants=[{"species_id": product["species_id"], "stoichiometry": 1}],
            products=[],
            trigger={"rule_id": "isoxazolidine_ring_opening", "version": "1.0.0", "condition": "acidic workup"},
            evidence={"status": "effective", "detail": "channel recorded without a new QC job"},
            descriptor_slots=["ph", "workup_time_h"],
            compute_class="NO_COMPUTE",
            details={},
        ),
    ]
    dissipation = {
        "schema_version": models.SCHEMA_DISSIPATION,
        "spec_id": models.make_id("dsp", {"core": core["core_graph_hash"], "edges": edges}),
        "core_graph_hash": core["core_graph_hash"],
        "status": "READY",
        "edges": edges,
        "masks": {
            "stage1": ["GENERATION_LOSS"],
            "stage2": ["ACTIVE_SPECIES_LOSS", "NON_CORE_COMPETITION"],
            "stage3": ["PRODUCT_DEGRADATION", "REVERSE_PROCESS"],
            "direct_activation_closes_generation_loss": False,
        },
        "diagnostics": [],
        "coverage": {"complete": True, "explicit_edges": 1, "hypothetical_edges": 1, "effective_channels": 1},
        "rules": [],
    }
    models.validate_dissipation(dissipation)

    path_ids = [path["path_id"] for path in core["pathways"]]
    reaction_nodes = [
        models.reaction_node(
            reaction_id="rn_core_cycloaddition",
            kind="core_cycloaddition",
            reactants=[
                {"species_id": nitrone["species_id"], "stoichiometry": 1},
                {"species_id": ethene["species_id"], "stoichiometry": 1},
            ],
            products=[{"species_id": product["species_id"], "stoichiometry": 1}],
            bond_changes=core["steps"][0]["bond_changes"],
            path_ids=path_ids,
            evidence_state="confirmed",
            description="concerted nitrone [3+2] cycloaddition",
        ),
        models.reaction_node(
            reaction_id="rn_precursor_condensation",
            kind="precursor_activation",
            reactants=[
                {"species_id": hydroxylamine["species_id"], "stoichiometry": 1},
                {"species_id": aldehyde["species_id"], "stoichiometry": 1},
            ],
            products=[
                {"species_id": nitrone["species_id"], "stoichiometry": 1},
                {"species_id": water["species_id"], "stoichiometry": 1},
            ],
            stage=1,
            edge_ids=["de_precursor_condensation"],
            evidence_state="confirmed",
            trigger={"rule_id": "nitrone_condensation", "version": "1.0.0"},
            description="in-situ nitrone generation",
        ),
        models.reaction_node(
            reaction_id="rn_active_species_loss",
            kind="dissipation",
            reactants=[{"species_id": nitrone["species_id"], "stoichiometry": 1}],
            products=[],
            stage=2,
            edge_ids=["de_active_species_hydrolysis"],
            evidence_state="hypothetical",
            trigger={"rule_id": "nitrone_hydrolysis", "version": "1.0.0"},
            description="hypothetical active-species loss",
        ),
        models.reaction_node(
            reaction_id="rn_product_degradation",
            kind="dissipation",
            reactants=[{"species_id": product["species_id"], "stoichiometry": 1}],
            products=[],
            stage=3,
            edge_ids=["de_product_degradation"],
            evidence_state="effective",
            trigger={"rule_id": "isoxazolidine_ring_opening", "version": "1.0.0"},
            description="effective product-degradation channel",
        ),
    ]
    compute_spec = {
        "schema_version": models.SCHEMA_COMPUTE_SPEC,
        "level": None,
        "pathways": [
            {
                "path_id": path_id,
                "job_class": "FULL_CORE_PES",
                "reaction_ids": ["rn_core_cycloaddition"],
                "jobs": [
                    {"job_type": "peb_scan", "reason": "independent attack initial guess"},
                    {"job_type": "ts_opt", "reason": "one TS per attack path"},
                    {"job_type": "frequency", "reason": "one imaginary mode"},
                    {"job_type": "irc", "reason": "bidirectional endpoint identity"},
                ],
            }
            for path_id in path_ids
        ],
        "edges": [
            {
                "edge_id": edge["edge_id"],
                "job_class": edge["compute_class"],
                "descriptor_slots": edge["descriptor_slots"],
            }
            for edge in edges
        ],
        "resolution": {
            "endpoint_assets_reused": True,
            "ts_jobs_per_path": 1,
            "descriptor_only_edges": 1,
            "no_compute_edges": 2,
        },
    }
    feature_spec = {
        "schema_version": models.SCHEMA_FEATURE_SPEC,
        "species": [
            {
                "species_id": item["species_id"],
                "role": item["role"],
                "features": {
                    "electronic": ["homo", "lumo", "partial_charges"],
                    "conformer": ["relative_energy"],
                },
            }
            for item in (nitrone, ethene, product)
        ],
        "pathways": [
            {
                "path_id": path_id,
                "features": {
                    "barrier_kcal": None,
                    "reaction_energy_kcal": None,
                    "ts_geometry": None,
                    "attack_regio": "O-W",
                    "attack_stereo": path["stereo_id"],
                },
            }
            for path, path_id in zip(core["pathways"], path_ids, strict=True)
        ],
        "competition_sets": [
            {"set_id": "cs_core_reference", "path_ids": path_ids, "reference_state": "free_reactants"}
        ],
    }
    model_spec = {
        "schema_version": models.SCHEMA_MODEL_SPEC,
        "equation": models.MODEL_EQUATION,
        "loss_equation": models.MODEL_LOSS_EQ,
        "target": "P_target = sum_i g_i * exp(-beta * dG_i^ddagger) over the denominator set",
        "stages": [
            {
                "stage": 1,
                "loss_terms": ["GENERATION_LOSS"],
                "features": ["delta_g_condensation", "water_activity"],
                "mask": {"applies": True, "reason": "in-situ precursor route"},
            },
            {
                "stage": 2,
                "loss_terms": ["ACTIVE_SPECIES_LOSS", "NON_CORE_COMPETITION"],
                "features": ["water_fraction"],
                "mask": {"applies": True},
            },
            {
                "stage": 3,
                "loss_terms": ["PRODUCT_DEGRADATION", "REVERSE_PROCESS"],
                "features": ["ph", "workup_time_h"],
                "mask": {"applies": True},
            },
        ],
        "denominator_sets": [
            {
                "set_id": "den_core_reference",
                "path_ids": path_ids,
                "reference_state": {
                    "reactants": [nitrone["species_id"], ethene["species_id"]],
                    "approximation": "parallel_competition",
                },
                "parallel_competition_assumed": True,
            }
        ],
        "masks": {
            "direct_activation_closes_generation_loss": False,
            "one_count_per_loss": True,
            "single_observation_shared_stage_parameters": True,
        },
        "parameters": {
            "loss_weights": {"stage1": ["ws1"], "stage2": ["ws2"], "stage3": ["ws3"]},
            "loss_bias": {"stage1": ["bs1"], "stage2": ["bs2"], "stage3": ["bs3"]},
            "scales": {"stage1": "ms1", "stage2": "ms2", "stage3": "ms3"},
        },
        "evaluation_protocol": {
            "temperature_unit": "kelvin",
            "energy_unit": "kcal/mol",
            "beta": "1/(R*T)",
            "error_model": "log-residual",
        },
        "diagnostics": [],
    }
    completed = {
        "schema_version": models.SCHEMA_COMPLETED_GRAPH,
        "graph_id": "",
        "completed_graph_hash": "",
        "core_graph_hash": core["core_graph_hash"],
        "status": "READY",
        "core_graph": core,
        "species": species,
        "reactions": reaction_nodes,
        "compute_spec": compute_spec,
        "feature_spec": feature_spec,
        "model_spec": model_spec,
        "validation": {"status": "READY", "report_id": "vr_fixture_direct_nitrone"},
        "diagnostics": [],
        "coverage": {
            "complete": True,
            "core_paths": len(path_ids),
            "dissipation_edges": len(edges),
            "unknown_processes": [],
        },
        "rules": core["rules"],
    }
    completed["completed_graph_hash"] = models.completed_graph_hash(completed)
    completed["graph_id"] = models.make_id(
        "crg", {"completed_graph_hash": completed["completed_graph_hash"]}
    )
    models.validate_completed_graph(completed)
    return completed


def write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path.relative_to(REPO_ROOT)}")


def main() -> int:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    species, steps, graph = build_direct_reaction()
    predict, explain = build_direct_record(graph)
    candidates = build_species_candidates(graph)
    condensation_predict, condensation_explain = build_condensation_records(
        role_by_id(graph)["active_species"], role_by_id(graph)["product"]
    )
    completed = build_completed_graph(graph, candidates)

    write(FIXTURE_DIR / "record_direct_predict.json", predict)
    write(FIXTURE_DIR / "record_direct_explain.json", explain)
    write(FIXTURE_DIR / "species_candidates_direct.json", candidates)
    write(FIXTURE_DIR / "core_graph_direct_nitrone.json", graph)
    write(FIXTURE_DIR / "record_condensation_predict.json", condensation_predict)
    write(FIXTURE_DIR / "record_condensation_explain.json", condensation_explain)
    write(FIXTURE_DIR / "completed_graph_direct_nitrone.json", completed)
    manifest = {
        "schema_version": "rph_p_fixture_manifest.v1",
        "description": "Frozen synthetic Wave-0 fixtures for RPH-P Minimal V1.0",
        "rule_set_version": models.RULE_SET_VERSION,
        "fixtures": {
            "record_direct_predict.json": {
                "kind": "record",
                "mode": "predict",
                "expected_status": "READY",
            },
            "record_direct_explain.json": {
                "kind": "record",
                "mode": "explain",
                "expected_status": "READY",
            },
            "record_condensation_predict.json": {
                "kind": "record",
                "mode": "predict",
                "expected_status": "NEEDS_COMPLETION",
                "expected_diagnostics": [models.DIAG_MISSING_ACTIVE_SPECIES],
            },
            "record_condensation_explain.json": {
                "kind": "record",
                "mode": "explain",
                "expected_status": "NEEDS_COMPLETION",
                "expected_diagnostics": [models.DIAG_MISSING_ACTIVE_SPECIES],
            },
            "species_candidates_direct.json": {
                "kind": "species_candidates",
                "expected_status": "READY",
            },
            "core_graph_direct_nitrone.json": {
                "kind": "core_graph",
                "expected_status": "READY",
                "expected_paths": 2,
                "expected_products": 1,
                "expected_forming_bonds_per_path": 2,
            },
            "completed_graph_direct_nitrone.json": {
                "kind": "completed_graph",
                "expected_status": "READY",
                "expected_paths": 2,
                "expected_dissipation_edges": 3,
                "expected_full_core_pes_paths": 2,
            },
        },
        "goldens": {
            "direct_core_graph_hash": graph["core_graph_hash"],
            "direct_completed_graph_hash": completed["completed_graph_hash"],
            "direct_product_species_id": role_by_id(graph)["product"]["species_id"],
            "direct_path_ids": sorted(path["path_id"] for path in graph["pathways"]),
        },
    }
    write(FIXTURE_DIR / "fixtures.json", manifest)
    print("fixtures built")
    return 0


def role_by_id(graph: dict) -> dict[str, dict]:
    return {item["role"]: item for item in graph["species"]}


if __name__ == "__main__":
    raise SystemExit(main())
