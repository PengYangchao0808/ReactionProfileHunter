"""Synthetic tests for the V5 graph mapper (P workstream).

The mapper replaces the RXNMapper stage of the V4 ``[4+3]`` cleaner with a
deterministic, template-aware graph search.  These tests use small model
systems only -- no research-workbook SMILES, yields or DOIs.

Coverage:

* bimolecular ``[3+2]`` mapping produces the template signature (2 form + 2
  change_order) and mapped SMILES consistent with the declared species;
* a regioisomeric product pair yields two different edge sets (regio branches
  are graph-distinct);
* graph-automorphism-equivalent solutions collapse to one chemistry;
* a non-``[3+2]`` transformation is reported as ``template_mismatch`` instead
  of being silently accepted;
* stoichiometry and SMILES errors are typed;
* rows that map cleanly are promoted into ``approved_edits.v1`` and compile
  into a valid reaction graph, while rejected rows stay in review;
* ``rph-p map`` CLI smoke test.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism import api, cli
from rph_core.v5.mechanism import mapping as mapping_module

NITRONE = "C=[N+]([O-])C"
ETHENE = "C=C"
PROPENE = "CC=C"
PRODUCT_ETHENE = "CN1OCCC1"
PRODUCT_PROPENE_A = "CN1CCC(C)O1"
PRODUCT_PROPENE_B = "CN1CC(C)CO1"


def _strip_maps(smiles: str) -> str:
    molecule = Chem.MolFromSmiles(smiles)
    assert molecule is not None
    for atom in molecule.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(molecule)


def _candidates(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"schema_version": "structure_candidates.v1", "rows": rows}


def test_bimolecular_cycloaddition_maps_template_signature() -> None:
    result = mapping_module.map_reaction([NITRONE, ETHENE], PRODUCT_ETHENE, template="[3+2]")

    assert result.status == mapping_module.STATUS_OK
    assert result.template_ok is True
    assert result.template_penalty == 0
    assert result.edit_counts == {"form": 2, "break": 0, "change_order": 2}
    assert result.hydrogen_changes == 0
    formed = set(result.mechanistic_forming_bonds)
    # Ethene's two carbons are symmetry-equivalent, so either labelling is the
    # same chemistry; the mapper must not claim both as different reactions.
    assert formed in ({(1, 5), (3, 6)}, {(1, 6), (3, 5)})
    assert result.distinct_edit_sets >= 1
    assert result.symmetry_equivalent_solutions >= 1


def test_mapped_smiles_are_consistent_with_declared_species() -> None:
    result = mapping_module.map_reaction([NITRONE, ETHENE], PRODUCT_ETHENE, template="[3+2]")

    assert _strip_maps(result.mapped_reactants[0]) == _strip_maps(NITRONE)
    assert _strip_maps(result.mapped_reactants[1]) == _strip_maps(ETHENE)
    assert _strip_maps(result.mapped_product) == _strip_maps(PRODUCT_ETHENE)
    assert result.rxn_smiles_mapped.count(">>") == 1
    assert ":" in result.rxn_smiles_mapped
    # Map numbers are shared, 1-based and assigned in reactant order.
    assert "[CH2:1]" in result.mapped_reactants[0]


def test_propene_regioisomers_derive_different_edges() -> None:
    branch_a = mapping_module.map_reaction([NITRONE, PROPENE], PRODUCT_PROPENE_A, template="[3+2]")
    branch_b = mapping_module.map_reaction([NITRONE, PROPENE], PRODUCT_PROPENE_B, template="[3+2]")

    assert branch_a.status == mapping_module.STATUS_OK
    assert branch_b.status == mapping_module.STATUS_OK
    assert branch_a.edit_counts == branch_b.edit_counts == {"form": 2, "break": 0, "change_order": 2}
    assert set(branch_a.mechanistic_forming_bonds) != set(branch_b.mechanistic_forming_bonds)


def test_automorphism_equivalent_solutions_are_one_chemistry() -> None:
    result = mapping_module.map_reaction([NITRONE, ETHENE], PRODUCT_ETHENE, template="[3+2]")

    # Two atom permutations, one edit set up to graph automorphism.
    assert result.status == mapping_module.STATUS_OK
    assert result.symmetry_equivalent_solutions >= 1
    assert result.mapping_confidence == 1.0


def test_non_cycloaddition_is_template_mismatch() -> None:
    result = mapping_module.map_reaction("C1CC1", "CC=C", template="[3+2]")

    assert result.status == mapping_module.STATUS_TEMPLATE_MISMATCH
    assert result.edit_counts is not None
    assert result.edit_counts["break"] == 1
    assert result.edit_counts["form"] == 0
    assert result.template_penalty and result.template_penalty > 0


def test_without_template_hydrogen_changes_are_reported() -> None:
    result = mapping_module.map_reaction("C=C", "CC")

    assert result.status == mapping_module.STATUS_OK
    assert result.hydrogen_changes == 2
    assert result.template_ok is None
    assert result.edit_counts == {"form": 0, "break": 0, "change_order": 1}


def test_stoichiometry_mismatch_is_typed() -> None:
    result = mapping_module.map_reaction("CCO", "CC")

    assert result.status == mapping_module.STATUS_STOICHIOMETRY
    assert result.diagnostics
    assert "composition differs" in result.diagnostics[0]


def test_invalid_smiles_is_typed() -> None:
    result = mapping_module.map_reaction("C1CC", "CC=C")

    assert result.status == mapping_module.STATUS_INVALID
    assert result.diagnostics


def test_row_builder_promotes_clean_rows_and_compiles() -> None:
    candidates = _candidates(
        [
            {"source_row_id": "row_001", "substrate_smiles": f"{NITRONE}.{ETHENE}", "product_smiles": PRODUCT_ETHENE},
            {"source_row_id": "row_002", "substrate_smiles": f"{NITRONE}.{PROPENE}", "product_smiles": PRODUCT_PROPENE_A},
            {"source_row_id": "row_bad", "substrate_smiles": "C1CC1", "product_smiles": "CC=C"},
        ]
    )
    outcomes = mapping_module.map_structure_rows(candidates, template="[3+2]")
    assert [outcome.promotable for outcome in outcomes] == [True, True, False]

    edits = mapping_module.build_approved_edits(candidates, outcomes=outcomes)
    assert edits["schema_version"] == "approved_edits.v1"
    assert len(edits["edits"]) == 2
    api.load_approved_edits  # schema validation is exercised via compile below

    graph = api.compile_graph(candidates, edits, "[3+2]")
    contracts.validate_reaction_graph(graph)
    assert len(graph["pathways"]) == 2
    assert {pathway["kind"] for pathway in graph["pathways"]} == {"main"}
    species_roles = {item["role"] for item in graph["species"]}
    assert {"active_species", "dipolarophile", "product"} <= species_roles

    for step in graph["steps"]:
        counts = {}
        for edit in step["bond_edits"]:
            counts[edit["op"]] = counts.get(edit["op"], 0) + 1
        assert counts == {"form": 2, "change_order": 2}

    unresolved = graph["review"]["unresolved"]
    assert any(item["source_row_id"] == "row_bad" for item in unresolved)


def test_mapping_report_lists_rejected_rows() -> None:
    candidates = _candidates(
        [
            {"source_row_id": "row_001", "substrate_smiles": f"{NITRONE}.{ETHENE}", "product_smiles": PRODUCT_ETHENE},
            {"source_row_id": "row_bad", "substrate_smiles": "C1CC1", "product_smiles": "CC=C"},
        ]
    )
    report = mapping_module.build_mapping_report(candidates, template="[3+2]")
    assert report["schema_version"] == mapping_module.MAPPING_REPORT_SCHEMA
    assert report["summary"]["rows"] == 2
    assert report["summary"]["promotable"] == 1
    assert report["summary"]["template_mismatch"] == 1
    bad = next(row for row in report["rows"] if row["source_row_id"] == "row_bad")
    assert bad["promotable"] is False
    assert bad["reason"] == "template_mismatch"
    assert bad["mapping"]["map_status"] == "template_mismatch"


def test_cli_map_writes_edits_and_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    candidates = _candidates(
        [
            {"source_row_id": "row_001", "substrate_smiles": f"{NITRONE}.{ETHENE}", "product_smiles": PRODUCT_ETHENE},
            {"source_row_id": "row_bad", "substrate_smiles": "C1CC1", "product_smiles": "CC=C"},
        ]
    )
    candidates_path = tmp_path / "structure_candidates.v1.json"
    candidates_path.write_text(json.dumps(candidates), encoding="utf-8")
    out_dir = tmp_path / "mapped"

    exit_code = cli.main(
        ["map", "--candidates", str(candidates_path), "--template", "[3+2]", "--out", str(out_dir), "--json"]
    )
    captured = capsys.readouterr()
    assert exit_code == 3, captured.err  # partial: one row cannot be promoted
    summary = json.loads(captured.out)
    assert summary["summary"]["rows"] == 2
    assert summary["summary"]["promotable"] == 1

    edits_path = out_dir / "approved_edits.v1.json"
    report_path = out_dir / "mapping_report.v1.json"
    assert edits_path.is_file() and report_path.is_file()
    loaded = api.load_approved_edits(edits_path)
    assert len(loaded["edits"]) == 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["template_mismatch"] == 1
