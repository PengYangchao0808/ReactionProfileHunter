"""Synthetic tests for the V5 Agent P chemistry-definition workstream.

Coverage follows the implementation contract section 4 (P acceptance):

* a single conserved [3+2] edge (#3 style),
* two explicit products for one source row -> two pathways (#31 style),
* two reactants retained as separate species (#24-28 style),
* in-situ/deprotection net changes handled by the precursor -> active-species
  layer (#33/#34 style),
* non-conserved rows reported in ``review.*`` without fabricated edges,
* a missing byproduct is never replaced by a copy of the main product,
* content hash stable against labels/conditions/source notes,
* both bond-edit sources (explicit atom-map edits and auto-derivation),
* ``resolve_peb_forming_bonds`` is called before PEB inputs are generated,
* ``rph-p compile`` CLI smoke test.

All structures are small synthetic model systems.  No real workbook data,
yields, DOIs or SMILES from the research table are used here.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from rph_core.utils.atom_mapping import PebMappingResult, PebResolutionError
from rph_core.v5 import contracts
from rph_core.v5.mechanism import api, checks, cli, peb_inputs, templates

FIXTURE_DIR = Path(__file__).resolve().parent / "v5_fixtures" / "mechanism"
NITRONE_MAPPED = "[CH2:1]=[N+:2]([O-:3])[CH3:4]"
ETHENE_MAPPED = "[CH2:5]=[CH2:6]"
PRODUCT_MAPPED = "[CH3:4][N:2]1[CH2:1][CH2:5][CH2:6][O:3]1"
PRODUCT_SMILES = "CN1OCCC1"


def _fixture_payloads() -> tuple[dict[str, Any], dict[str, Any]]:
    candidates = json.loads((FIXTURE_DIR / "structure_candidates.v1.json").read_text(encoding="utf-8"))
    edits = json.loads((FIXTURE_DIR / "approved_edits.v1.json").read_text(encoding="utf-8"))
    return candidates, edits


def _cycle_species(prefix: str) -> list[dict[str, Any]]:
    return [
        {
            "species_id": f"sp_{prefix}_nitrone",
            "role": "active_species",
            "smiles": "C=[N+]([O-])C",
            "mapped_smiles": NITRONE_MAPPED,
            "charge": 0,
            "multiplicity": 1,
        },
        {
            "species_id": f"sp_{prefix}_ethene",
            "role": "dipolarophile",
            "smiles": "C=C",
            "mapped_smiles": ETHENE_MAPPED,
            "charge": 0,
            "multiplicity": 1,
        },
        {
            "species_id": f"sp_{prefix}_product",
            "role": "product",
            "smiles": PRODUCT_SMILES,
            "mapped_smiles": PRODUCT_MAPPED,
            "charge": 0,
            "multiplicity": 1,
        },
    ]


def _nitrone_ethene_edit(
    source_row_id: str,
    edit_id: str,
    *,
    prefix: str,
    reaction_type: str = "[3+2]",
    approved: bool = True,
    bond_edits: list[dict[str, Any]] | None = None,
    endpoint_basis: str = "explicit_product",
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "step_id": f"st_{prefix}_cycloaddition",
        "pathway_id": f"pw_{prefix}_main",
        "reactants": [f"sp_{prefix}_nitrone", f"sp_{prefix}_ethene"],
        "products": [f"sp_{prefix}_product"],
        "transition_state_id": None,
        "review_status": "approved",
    }
    if bond_edits is not None:
        step["bond_edits"] = bond_edits
    pathway: dict[str, Any] = {
        "pathway_id": f"pw_{prefix}_main",
        "kind": "main",
        "product_species_id": f"sp_{prefix}_product",
        "step_ids": [f"st_{prefix}_cycloaddition"],
        "endpoint_basis": endpoint_basis,
        "review_status": "approved",
    }
    return {
        "edit_id": edit_id,
        "source_row_id": source_row_id,
        "approved": approved,
        "reaction_type": reaction_type,
        "review_status": "approved",
        "notes": "synthetic test edit",
        "species": _cycle_species(prefix),
        "steps": [step],
        "pathways": [pathway],
    }


def _row(source_row_id: str, product_smiles: str = PRODUCT_SMILES) -> dict[str, Any]:
    return {
        "source_row_id": source_row_id,
        "experiment_id": f"exp_{source_row_id}",
        "substrate_smiles": "C=[N+]([O-])C.C=C",
        "product_smiles": product_smiles,
        "doi": f"10.0000/v5.test.{source_row_id}",
    }


def _payloads_with_extra_row(
    source_row_id: str,
    edit: dict[str, Any] | None,
    *,
    product_smiles: str = PRODUCT_SMILES,
) -> tuple[dict[str, Any], dict[str, Any]]:
    candidates, edits = _fixture_payloads()
    candidates["rows"].append(_row(source_row_id, product_smiles))
    if edit is not None:
        edits["edits"].append(edit)
    return candidates, edits


def _pathway_ids_for_row(graph: dict[str, Any], source_row_id: str) -> list[str]:
    provenance = graph.get("provenance") or {}
    return [
        pathway_id
        for pathway_id, info in (provenance.get("pathways") or {}).items()
        if source_row_id in (info.get("source_rows") or [])
    ]


def _species_by_id(graph: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(species["species_id"]): species for species in graph["species"]}


def _steps_by_id(graph: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(step["step_id"]): step for step in graph["steps"]}


def _review_reasons(graph: dict[str, Any], section: str) -> set[str]:
    return {str(entry.get("reason")) for entry in (graph.get("review") or {}).get(section) or []}


@pytest.fixture(scope="module")
def compiled_graph() -> dict[str, Any]:
    candidates, edits = _fixture_payloads()
    return api.compile_graph(candidates, edits)


# ---------------------------------------------------------------------------
# Graph contract
# ---------------------------------------------------------------------------


def test_compiled_graph_satisfies_exchange_contract(compiled_graph: dict[str, Any]) -> None:
    contracts.validate_reaction_graph(compiled_graph)
    assert compiled_graph["schema_version"] == contracts.SCHEMA_REACTION_GRAPH
    assert str(compiled_graph["graph_id"]).startswith("rg_")
    assert str(compiled_graph["content_hash"]).startswith("sha256:")
    assert compiled_graph["reaction_type"] == "[3+2]"
    assert compiled_graph["template"]["steps"] == 1
    assert compiled_graph["template"]["bond_edits_per_step"] == 2
    assert compiled_graph["source"]["rows"] == [
        "row_101",
        "row_102",
        "row_103",
        "row_104",
        "row_105",
    ]
    assert compiled_graph["species"]
    assert compiled_graph["steps"]
    assert compiled_graph["pathways"]
    forbidden = {"conditions", "yield", "dr", "temperature", "solvent"}
    assert not forbidden & set(compiled_graph)
    assert "yield" not in json.dumps(compiled_graph["species"])


def test_graph_ids_and_content_hash_are_content_derived(compiled_graph: dict[str, Any]) -> None:
    candidates, edits = _fixture_payloads()
    recompiled = api.compile_graph(candidates, edits)
    assert recompiled["graph_id"] == compiled_graph["graph_id"]
    assert recompiled["content_hash"] == compiled_graph["content_hash"]
    assert api.graph_content_hash(compiled_graph) == compiled_graph["content_hash"]
    assert api.graph_content_hash(compiled_graph) == "sha256:" + contracts.content_hash(
        compiled_graph
    )


def test_revision_is_part_of_graph_identity() -> None:
    candidates, edits = _fixture_payloads()
    graph_v1 = api.compile_graph(candidates, edits, revision=1)
    graph_v2 = api.compile_graph(candidates, edits, revision=2)
    assert graph_v2["revision"] == 2
    assert graph_v2["graph_id"] != graph_v1["graph_id"]


# ---------------------------------------------------------------------------
# Single conserved edge / two reactants (#3, #24-28 styles)
# ---------------------------------------------------------------------------


def test_single_conserved_edge_is_compiled(compiled_graph: dict[str, Any]) -> None:
    pathway_ids = _pathway_ids_for_row(compiled_graph, "row_101")
    assert pathway_ids == ["pw_101_main"]
    pathways = {pathway["pathway_id"]: pathway for pathway in compiled_graph["pathways"]}
    pathway = pathways["pw_101_main"]
    assert pathway["kind"] == "main"
    assert pathway["product_species_id"] == "sp_101_product"
    steps = _steps_by_id(compiled_graph)
    step = steps["st_101_cycloaddition"]
    forming = [edit for edit in step["bond_edits"] if edit["op"] == "form"]
    assert len(forming) == 2
    assert step["atom_map_pairs"] == [[1, 5], [3, 6]]
    assert step["template_rule"] == "nitrone_3_2_two_sigma_bonds"
    assert all(edit["a_xyz_idx"] is None and edit["b_xyz_idx"] is None for edit in forming)
    assert all(edit["a_smiles_idx"] is not None for edit in forming)
    species = _species_by_id(compiled_graph)
    assert species["sp_101_nitrone"]["role"] == "active_species"
    assert species["sp_101_ethene"]["role"] == "dipolarophile"
    assert species["sp_101_product"]["role"] == "product"
    assert species["sp_101_nitrone"]["formula"] == "C2H5NO"
    assert species["sp_101_product"]["formula"] == "C4H9NO"


def test_two_reactants_are_retained_as_species(compiled_graph: dict[str, Any]) -> None:
    step = _steps_by_id(compiled_graph)["st_101_cycloaddition"]
    assert len(step["reactants"]) == 2
    species = _species_by_id(compiled_graph)
    roles = {species[species_id]["role"] for species_id in step["reactants"]}
    assert roles == {"active_species", "dipolarophile"}
    assert len(step["products"]) == 1
    assert species[step["products"][0]]["role"] == "product"


def test_derived_bond_edits_match_explicit_bond_edits(compiled_graph: dict[str, Any]) -> None:
    derived_step = _steps_by_id(compiled_graph)["st_101_cycloaddition"]
    derived_changes = {
        (edit["op"], min(edit["a"], edit["b"]), max(edit["a"], edit["b"]))
        for edit in derived_step["bond_edits"]
    }
    explicit_edits = [
        {"op": "form", "a": 1, "b": 5, "order": 1.0},
        {"op": "form", "a": 3, "b": 6, "order": 1.0},
        {"op": "change_order", "a": 1, "b": 2, "order": 1.0},
        {"op": "change_order", "a": 5, "b": 6, "order": 1.0},
    ]
    candidates, edits = _fixture_payloads()
    candidates["rows"] = [_row("row_201")]
    edits["edits"] = [
        _nitrone_ethene_edit("row_201", "ed_row_201", prefix="201", bond_edits=explicit_edits)
    ]
    graph = api.compile_graph(candidates, edits)
    explicit_step = _steps_by_id(graph)["st_201_cycloaddition"]
    explicit_changes = {
        (edit["op"], min(edit["a"], edit["b"]), max(edit["a"], edit["b"]))
        for edit in explicit_step["bond_edits"]
    }
    assert explicit_changes == derived_changes
    provenance = graph["provenance"]["steps"]["st_201_cycloaddition"]
    assert provenance["derivation"] == "explicit"
    assert (
        compiled_graph["provenance"]["steps"]["st_101_cycloaddition"]["derivation"] == "derived"
    )


# ---------------------------------------------------------------------------
# Two explicit products for one source row (#31 style)
# ---------------------------------------------------------------------------


def test_two_explicit_products_produce_two_pathways(compiled_graph: dict[str, Any]) -> None:
    pathway_ids = _pathway_ids_for_row(compiled_graph, "row_102")
    assert len(pathway_ids) == 2
    pathways = {
        pathway["pathway_id"]: pathway
        for pathway in compiled_graph["pathways"]
        if pathway["pathway_id"] in pathway_ids
    }
    assert {pathway["kind"] for pathway in pathways.values()} == {"main", "regio_branch"}
    species = _species_by_id(compiled_graph)
    product_ids = {pathway["product_species_id"] for pathway in pathways.values()}
    product_identities = {species[product_id]["identity_hash"] for product_id in product_ids}
    assert len(product_identities) == 2
    assert all(len(pathway["step_ids"]) == 1 for pathway in pathways.values())


# ---------------------------------------------------------------------------
# Layered net change (#33/#34 style)
# ---------------------------------------------------------------------------


def test_net_change_row_uses_precursor_to_active_species_layer(
    compiled_graph: dict[str, Any],
) -> None:
    species = _species_by_id(compiled_graph)
    active = species["sp_103_active"]
    precursor = species["sp_103_precursor"]
    assert precursor["role"] == "precursor"
    assert active["role"] == "active_species"
    assert active["origin"]["precursor_species_ids"] == ["sp_103_precursor"]
    assert precursor["formula"] == "C7H17NOSi"
    assert active["formula"] == "C3H7NO"
    step = _steps_by_id(compiled_graph)["st_103_cycloaddition"]
    assert "sp_103_precursor" not in step["reactants"]
    assert set(step["reactants"]) == {"sp_103_active", "sp_103_ethene"}
    # Only the conserved active-species edge is compiled.
    assert _pathway_ids_for_row(compiled_graph, "row_103") == ["pw_103_main"]
    assert compiled_graph["provenance"]["precursor_layers"]["sp_103_active"] == [
        "sp_103_precursor"
    ]
    net_change_notes = compiled_graph["provenance"]["net_change_notes"]
    assert any("sp_103_active" in note and "C7H17NOSi" in note for note in net_change_notes)
    assert not {
        entry
        for entry in compiled_graph["review"]["divergent_pairs"]
        if entry["source_row_id"] == "row_103"
    }


# ---------------------------------------------------------------------------
# No fabricated edges: non-conserved rows and missing byproducts
# ---------------------------------------------------------------------------


def test_non_conserved_row_is_reported_not_compiled(compiled_graph: dict[str, Any]) -> None:
    assert _pathway_ids_for_row(compiled_graph, "row_104") == []
    divergent = [
        entry
        for entry in compiled_graph["review"]["divergent_pairs"]
        if entry["source_row_id"] == "row_104"
    ]
    assert divergent
    assert any(entry["reason"] == "formula_mismatch" for entry in divergent)
    formula_entries = [entry for entry in divergent if entry["reason"] == "formula_mismatch"]
    assert formula_entries[0]["precursor_formula"] == "C2H7NO"
    assert formula_entries[0]["product_formula"] == "C2H5NO"
    # The failing step and its species never become graph content.
    assert not any(species_id.startswith("sp_104_") for species_id in _species_by_id(compiled_graph))
    assert not any(
        step["step_id"].startswith("st_104_") for step in compiled_graph["steps"]
    )


def test_missing_byproduct_is_not_copied_from_main_product(compiled_graph: dict[str, Any]) -> None:
    species = _species_by_id(compiled_graph)
    assert not any(item["role"] == "byproduct" for item in species.values())
    row_104_product_key = checks.molecule_keys("C=[N+]([O-])C")
    copied_products = {
        species[pathway["product_species_id"]]["canonical_smiles"]
        for pathway in compiled_graph["pathways"]
        if pathway["product_species_id"] in species
    }
    assert row_104_product_key["canonical_smiles"] not in copied_products
    # The non-conserved row contributes no species at all.
    assert not any(
        item["species_id"].startswith("sp_104_") for item in species.values()
    )


def test_no_approved_edit_row_is_unresolved(compiled_graph: dict[str, Any]) -> None:
    assert _pathway_ids_for_row(compiled_graph, "row_105") == []
    unresolved = [
        entry
        for entry in compiled_graph["review"]["unresolved"]
        if entry["source_row_id"] == "row_105"
    ]
    assert any(entry["reason"] == "no_approved_edit" for entry in unresolved)


def test_side_pathway_reusing_main_product_is_rejected() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_301", _nitrone_ethene_edit("row_301", "ed_row_301", prefix="301")
    )
    edit = edits["edits"][-1]
    edit["pathways"].append(
        {
            "pathway_id": "pw_301_side",
            "kind": "side_reaction",
            "product_species_id": "sp_301_product",
            "step_ids": ["st_301_cycloaddition"],
            "review_status": "approved",
        }
    )
    graph = api.compile_graph(candidates, edits)
    assert _pathway_ids_for_row(graph, "row_301") == ["pw_301_main"]
    assert "missing_byproduct_structure" in _review_reasons(graph, "pending_branches")


def test_byproduct_duplicate_structure_is_rejected() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_302", _nitrone_ethene_edit("row_302", "ed_row_302", prefix="302")
    )
    edit = edits["edits"][-1]
    edit["species"].append(
        {
            "species_id": "sp_302_byproduct",
            "role": "byproduct",
            "smiles": PRODUCT_SMILES,
            "mapped_smiles": PRODUCT_MAPPED,
            "charge": 0,
            "multiplicity": 1,
        }
    )
    edit["steps"].append(
        {
            "step_id": "st_302_side",
            "pathway_id": "pw_302_side",
            "reactants": ["sp_302_nitrone", "sp_302_ethene"],
            "products": ["sp_302_byproduct"],
            "review_status": "approved",
        }
    )
    edit["pathways"].append(
        {
            "pathway_id": "pw_302_side",
            "kind": "side_reaction",
            "product_species_id": "sp_302_byproduct",
            "step_ids": ["st_302_side"],
            "review_status": "approved",
        }
    )
    graph = api.compile_graph(candidates, edits)
    assert _pathway_ids_for_row(graph, "row_302") == ["pw_302_main"]
    assert "byproduct_duplicates_main_product" in _review_reasons(graph, "unresolved")
    assert not any(
        species["species_id"] == "sp_302_byproduct" for species in graph["species"]
    )


def test_dr_value_is_not_branch_evidence() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_303",
        _nitrone_ethene_edit(
            "row_303", "ed_row_303", prefix="303", endpoint_basis="dr_value_major_minor"
        ),
    )
    graph = api.compile_graph(candidates, edits)
    assert _pathway_ids_for_row(graph, "row_303") == []
    assert "dr_value_not_evidence" in _review_reasons(graph, "pending_branches")


def test_product_not_in_explicit_candidates_is_pending() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_304",
        _nitrone_ethene_edit("row_304", "ed_row_304", prefix="304"),
        product_smiles="CC(C)C",
    )
    graph = api.compile_graph(candidates, edits)
    assert _pathway_ids_for_row(graph, "row_304") == []
    assert "product_struct_not_in_explicit_candidates" in _review_reasons(
        graph, "pending_branches"
    )


# ---------------------------------------------------------------------------
# Atom mapping / template checks
# ---------------------------------------------------------------------------


def test_non_unique_atom_mapping_is_unresolved() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_305", _nitrone_ethene_edit("row_305", "ed_row_305", prefix="305")
    )
    edit = edits["edits"][-1]
    for species in edit["species"]:
        if species["species_id"] == "sp_305_product":
            species["mapped_smiles"] = "[CH3:4][N:2]1[CH2:1][CH2:5][CH2:5][O:3]1"
    graph = api.compile_graph(candidates, edits)
    assert "non_unique_atom_mapping" in _review_reasons(graph, "unresolved")
    assert _pathway_ids_for_row(graph, "row_305") == []


def test_reaction_type_mismatch_is_unresolved() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_306",
        _nitrone_ethene_edit(
            "row_306", "ed_row_306", prefix="306", reaction_type="[4+2]"
        ),
    )
    graph = api.compile_graph(candidates, edits)
    assert "reaction_type_mismatch" in _review_reasons(graph, "unresolved")
    assert _pathway_ids_for_row(graph, "row_306") == []


def test_unapproved_edit_is_not_compiled() -> None:
    candidates, edits = _payloads_with_extra_row(
        "row_307",
        _nitrone_ethene_edit("row_307", "ed_row_307", prefix="307", approved=False),
    )
    graph = api.compile_graph(candidates, edits)
    assert "edit_not_approved" in _review_reasons(graph, "unresolved")
    assert _pathway_ids_for_row(graph, "row_307") == []


# ---------------------------------------------------------------------------
# Content-hash stability against labels / provenance
# ---------------------------------------------------------------------------


def test_content_hash_is_stable_against_labels_and_source_notes(
    compiled_graph: dict[str, Any],
) -> None:
    baseline_hash = api.graph_content_hash(compiled_graph)
    relabelled = copy.deepcopy(compiled_graph)
    relabelled["source"]["rows"].append("row_999")
    relabelled["provenance"]["notes"].append("source-row note changed")
    relabelled["provenance"]["edits"]["row_101"][0]["notes"] = "changed edit note"
    relabelled["review"]["unresolved"].append(
        {"source_row_id": "row_999", "reason": "relabel_only"}
    )
    relabelled["created_utc"] = "2000-01-01T00:00:00Z"
    assert api.graph_content_hash(relabelled) == baseline_hash
    # The validator recomputes the content hash from the same subset, so the
    # relabelled graph is still contract-valid.
    contracts.validate_reaction_graph(relabelled)

    candidates, edits = _fixture_payloads()
    for row in candidates["rows"]:
        row["yield"] = "n.r."
        row["dr"] = ">20:1"
        row["note"] = "changed label text"
    for edit in edits["edits"]:
        edit["notes"] = "changed source note text"
    recompiled = api.compile_graph(candidates, edits)
    assert recompiled["content_hash"] == compiled_graph["content_hash"]
    assert recompiled["graph_id"] == compiled_graph["graph_id"]


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------


def test_write_and_read_graph_roundtrip(tmp_path: Path, compiled_graph: dict[str, Any]) -> None:
    output_path = api.write_graph(compiled_graph, tmp_path)
    assert output_path == tmp_path / contracts.FILE_REACTION_GRAPH
    assert output_path.is_file()
    loaded = api.read_graph(output_path)
    assert loaded["graph_id"] == compiled_graph["graph_id"]
    assert loaded["content_hash"] == compiled_graph["content_hash"]
    assert loaded["pathways"] == compiled_graph["pathways"]


def test_read_graph_rejects_tampered_content_hash(tmp_path: Path) -> None:
    candidates, edits = _fixture_payloads()
    graph = copy.deepcopy(api.compile_graph(candidates, edits))
    graph["content_hash"] = "sha256:deadbeef"
    path = tmp_path / "tampered.json"
    path.write_text(json.dumps(graph), encoding="utf-8")
    with pytest.raises(contracts.ContractError):
        api.read_graph(path)


def test_load_helpers_reject_wrong_schema(tmp_path: Path) -> None:
    bad = tmp_path / "bad_candidates.json"
    bad.write_text(json.dumps({"schema_version": "wrong.v9", "rows": []}), encoding="utf-8")
    with pytest.raises(contracts.ContractError):
        api.load_candidates(bad)
    with pytest.raises(contracts.ContractError):
        api.load_candidates(tmp_path / "missing.json")


def test_compile_graph_accepts_filesystem_paths() -> None:
    graph = api.compile_graph(
        FIXTURE_DIR / "structure_candidates.v1.json",
        FIXTURE_DIR / "approved_edits.v1.json",
    )
    contracts.validate_reaction_graph(graph)
    assert graph["graph_id"].startswith("rg_")


def test_compile_rejects_only_unconserved_rows() -> None:
    candidates, edits = _fixture_payloads()
    candidates["rows"] = [row for row in candidates["rows"] if row["source_row_id"] == "row_104"]
    edits["edits"] = [edit for edit in edits["edits"] if edit["source_row_id"] == "row_104"]
    with pytest.raises(contracts.ContractError):
        api.compile_graph(candidates, edits)


def test_unknown_or_invalid_template_is_rejected() -> None:
    candidates, edits = _fixture_payloads()
    with pytest.raises(contracts.ContractError):
        api.compile_graph(candidates, edits, template="[9+9]")
    with pytest.raises(contracts.ContractError):
        api.compile_graph(candidates, edits, revision=0)


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


def test_mechanism_template_local_rule() -> None:
    template = templates.load_template("[3+2]")
    assert template.name == "[3+2]"
    assert template.rule_id == "nitrone_3_2_two_sigma_bonds"
    assert template.bond_edits_per_step == 2
    assert template.steps == 1
    assert template.to_graph_payload()["bond_edits_per_step"] == 2
    other = templates.load_template("[4+2]")
    assert other.bond_edits_per_step is None
    with pytest.raises(contracts.ContractError):
        templates.load_template("[9+9]")


# ---------------------------------------------------------------------------
# PEB input adapter: resolve_peb_forming_bonds must be called
# ---------------------------------------------------------------------------


def _fake_mapping(step: dict[str, Any]) -> PebMappingResult:
    pairs = [
        (int(edit["a"]), int(edit["b"]))
        for edit in step["bond_edits"]
        if edit["op"] == "form"
    ]
    smiles_pairs = [(index, index + 1) for index in range(len(pairs))]
    xyz_pairs = [(index, index + 1) for index in range(len(pairs))]
    return PebMappingResult(
        forming_bonds_map_space=tuple(pairs),
        forming_bonds_product_smiles=tuple(smiles_pairs),
        forming_bonds_product_xyz_0based=tuple(xyz_pairs),
        forming_bonds_product_xyz_1based=tuple((left + 1, right + 1) for left, right in xyz_pairs),
        confidence="high",
        diagnostics={"source": "unit-test-stub"},
    )


def test_build_peb_inputs_calls_resolver_before_generating_inputs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    compiled_graph: dict[str, Any],
) -> None:
    step = _steps_by_id(compiled_graph)["st_101_cycloaddition"]
    calls: dict[str, Any] = {}

    def fake_resolver(**kwargs: Any) -> PebMappingResult:
        calls.update(kwargs)
        return _fake_mapping(step)

    monkeypatch.setattr(peb_inputs, "resolve_peb_forming_bonds", fake_resolver)
    payload = peb_inputs.build_peb_inputs(
        compiled_graph,
        atom_map_smiles_path=tmp_path / "s0" / "atom_map_smiles.json",
        smiles_to_xyz_map_path=tmp_path / "s1" / "smiles_to_xyz_map.json",
        product_xyz_path=tmp_path / "s1" / "product_min.xyz",
        step_id="st_101_cycloaddition",
    )
    assert calls, "resolve_peb_forming_bonds must be called before PEB inputs are built"
    assert calls["atom_map_smiles_path"] == tmp_path / "s0" / "atom_map_smiles.json"
    assert calls["smiles_to_xyz_map_path"] == tmp_path / "s1" / "smiles_to_xyz_map.json"
    assert calls["product_xyz_path"] == tmp_path / "s1" / "product_min.xyz"
    assert calls["allow_legacy_index_space"] is False
    assert payload["resolution"] == "resolve_peb_forming_bonds"
    assert payload["step_id"] == "st_101_cycloaddition"
    assert payload["forming_bonds_map_space"] == [[1, 5], [3, 6]]
    assert payload["forming_bonds_product_xyz_0based"] == [[0, 1], [1, 2]]
    assert payload["qc_calls"] == 0
    written = peb_inputs.write_peb_inputs(payload, tmp_path / "peb_inputs.v1.json")
    assert json.loads(written.read_text(encoding="utf-8"))["step_id"] == "st_101_cycloaddition"


def test_build_peb_inputs_rejects_mismatched_resolution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    compiled_graph: dict[str, Any],
) -> None:
    wrong = PebMappingResult(
        forming_bonds_map_space=((1, 2), (3, 4)),
        forming_bonds_product_smiles=((0, 1), (2, 3)),
        forming_bonds_product_xyz_0based=((0, 1), (2, 3)),
        forming_bonds_product_xyz_1based=((1, 2), (3, 4)),
        confidence="high",
        diagnostics={},
    )
    monkeypatch.setattr(peb_inputs, "resolve_peb_forming_bonds", lambda **_: wrong)
    with pytest.raises(peb_inputs.PebInputError):
        peb_inputs.build_peb_inputs(
            compiled_graph,
            atom_map_smiles_path=tmp_path / "s0.json",
            smiles_to_xyz_map_path=tmp_path / "s1.json",
            product_xyz_path=tmp_path / "p.xyz",
            step_id="st_101_cycloaddition",
        )


def test_build_peb_inputs_wraps_resolver_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    compiled_graph: dict[str, Any],
) -> None:
    def failing_resolver(**_kwargs: Any) -> PebMappingResult:
        raise PebResolutionError("sidecar confidence is not high")

    monkeypatch.setattr(peb_inputs, "resolve_peb_forming_bonds", failing_resolver)
    with pytest.raises(peb_inputs.PebInputError):
        peb_inputs.build_peb_inputs(
            compiled_graph,
            atom_map_smiles_path=tmp_path / "s0.json",
            smiles_to_xyz_map_path=tmp_path / "s1.json",
            product_xyz_path=tmp_path / "p.xyz",
        )


def test_select_step_requires_forming_bonds(compiled_graph: dict[str, Any]) -> None:
    changed = copy.deepcopy(compiled_graph)
    for step in changed["steps"]:
        for edit in step["bond_edits"]:
            edit["op"] = "break"
    changed["content_hash"] = api.graph_content_hash(changed)
    with pytest.raises(peb_inputs.PebInputError):
        peb_inputs.select_step(changed)


# ---------------------------------------------------------------------------
# CLI smoke tests
# ---------------------------------------------------------------------------


def _cli_compile_args(tmp_path: Path) -> list[str]:
    return [
        "compile",
        "--candidates",
        str(FIXTURE_DIR / "structure_candidates.v1.json"),
        "--edits",
        str(FIXTURE_DIR / "approved_edits.v1.json"),
        "--template",
        "[3+2]",
        "--out",
        str(tmp_path),
        "--json",
    ]


def test_cli_compile_writes_valid_graph(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = cli.main(_cli_compile_args(tmp_path))
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    summary = json.loads(captured.out)
    output_path = tmp_path / contracts.FILE_REACTION_GRAPH
    assert output_path.is_file()
    graph = api.read_graph(output_path)
    contracts.validate_reaction_graph(graph)
    assert summary["graph_id"] == graph["graph_id"]
    assert summary["content_hash"] == graph["content_hash"]
    assert summary["counts"]["species"] == len(graph["species"])
    assert summary["counts"]["pathways"] == len(graph["pathways"])
    assert summary["output"] == str(output_path)
    assert summary["counts"]["divergent_pairs"] >= 1


def test_cli_compile_human_output_and_error_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = [arg for arg in _cli_compile_args(tmp_path) if arg != "--json"]
    assert cli.main(args) == 0
    captured = capsys.readouterr()
    assert "compiled rg_" in captured.out
    assert (tmp_path / contracts.FILE_REACTION_GRAPH).is_file()

    missing = tmp_path / "missing_candidates.json"
    error_code = cli.main(
        [
            "compile",
            "--candidates",
            str(missing),
            "--edits",
            str(FIXTURE_DIR / "approved_edits.v1.json"),
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert error_code == 2

    bad = tmp_path / "bad_candidates.json"
    bad.write_text(json.dumps({"schema_version": "wrong.v9", "rows": []}), encoding="utf-8")
    error_code = cli.main(
        [
            "compile",
            "--candidates",
            str(bad),
            "--edits",
            str(FIXTURE_DIR / "approved_edits.v1.json"),
            "--out",
            str(tmp_path / "out2"),
        ]
    )
    assert error_code == 2
