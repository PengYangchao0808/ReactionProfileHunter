from collections import Counter

import pytest

from rph_preparation.compiler import compile_reaction
from rph_preparation.grammar import enumerate_rewrites, find_reactive_sites
from rph_preparation.molecule import ChemistryError, normalize_edits, prepare_species, replay
from rph_preparation.network import get_reachable_markings
from rph_preparation.validate import validate_graph


def _compile(*reactants, **config):
    return compile_reaction({"reaction_id": "synthetic", "reviewed": True, "reactants": list(reactants)}, config)


def _products(graph, rule_id):
    return {
        tuple(sorted(graph["species"][sid]["smiles"] for sid in step["outputs"].values()))
        for step in graph["transitions"].values() if step["rule_id"] == rule_id
    }


def _inventory(*smiles):
    species = [prepare_species(text) for text in smiles]
    return {sp["species_id"]: sp for sp in species}, Counter(sp["species_id"] for sp in species)


def test_explicit_hydrogens_isotope_and_canonical_order():
    first = prepare_species("[2H]O[C@H](Cl)F")
    second = prepare_species("F[C@@H](Cl)O[2H]")
    assert first == second
    assert [(atom["element"], atom["isotope"]) for atom in first["atoms"]].count(("H", 2)) == 1
    assert [(atom["element"], atom["isotope"]) for atom in first["atoms"]].count(("H", 0)) == 1
    assert len(next(a for a in first["atoms"] if a["chiral_neighbors"])["chiral_neighbors"]) == 4
    assert first["species_id"] != prepare_species("[2H]O[C@@H](Cl)F")["species_id"]
    assert first["species_id"] != prepare_species("O[C@H](Cl)F")["species_id"]


def test_both_nitrone_pairings_and_symmetric_alkene_exact_deduplication():
    dipole = "C[N+]([O-])=Cc1ccccc1"
    rule = "cycloaddition.nitrone_32"
    symmetric = _compile(dipole, "C=C")
    asymmetric = _compile(dipole, "CC=C")
    assert _products(symmetric, rule) == {("CN1OCC[C@H]1c1ccccc1",), ("CN1OCC[C@@H]1c1ccccc1",)}
    assert len(symmetric["transitions"]) == 2
    assert len(_products(asymmetric, rule)) == 8
    assert len(asymmetric["transitions"]) == 8
    assert validate_graph(asymmetric)["valid"]


def test_ez_partitions_products_and_symmetric_substrates_deduplicate_with_stereo():
    rule = "cycloaddition.nitrone_32"
    dipole = "C[N+]([O-])=Cc1ccccc1"
    e = _compile(dipole, "C/C=C/C")
    z = _compile(dipole, "C/C=C\\C")
    assert len(e["transitions"]) == len(z["transitions"]) == 4
    assert _products(e, rule).isdisjoint(_products(z, rule))
    assert all(path["stereo_constraints"] == ["alkene_geometry_retained"]
               for graph in (e, z) for step in graph["transitions"].values() for path in step["paths"])


def test_selective_cycloaddition_preserves_adjacent_double_bond_geometry():
    graph = _compile("C[N+]([O-])=C", "C/C=C/C=C/C")
    paths = _products(graph, "cycloaddition.nitrone_32")
    assert len(paths) == 4
    assert all("/C=C/" in p[0] for p in paths)
    assert validate_graph(graph)["valid"]


def test_intramolecular_and_self_dimer_slots_respect_inventory():
    tethered = "C[N+]([O-])=CCCCC=C"
    accepted = _compile(tethered, include_self_reaction_scenarios=False)
    hypothetical = _compile(tethered)
    dimer = _compile({"smiles": tethered, "count": 2})
    assert {len(step["inputs"]) for step in accepted["transitions"].values()} == {1}
    reachability = get_reachable_markings(hypothetical, "declared")["transitions"]
    assert all(reachability[step_id]["forward"] == "PROVEN_UNREACHABLE"
               for step_id, step in hypothetical["transitions"].items() if len(step["inputs"]) == 2)
    for step in dimer["transitions"].values():
        if len(step["inputs"]) == 2:
            assert step["inputs"]["r0"] == step["inputs"]["r1"]
            assert {row["source"][0] for row in step["atom_map"]} == {"r0", "r1"}
    assert any(len(step["inputs"]) == 2 for step in dimer["transitions"].values())
    assert validate_graph(dimer)["valid"]


def test_preserves_existing_center_and_isotopic_condensation_water():
    graph = _compile("C[N+]([O-])=C[C@H](F)Cl", "C=C")
    output = _products(graph, "cycloaddition.nitrone_32")
    assert output == {("CN1OCC[C@H]1[C@H](F)Cl",), ("CN1OCC[C@@H]1[C@H](F)Cl",)}
    condensation = _compile("CNO[2H]", "CC=O", "C=C")
    assert _products(condensation, "activation.nitrone_condensation") == {("CC=[N+](C)[O-]", "[2H]O")}
    assert _products(condensation, "cycloaddition.nitrone_32")
    assert validate_graph(condensation)["valid"]


def test_furan_dearomatization_and_diene_replay():
    oxyallyl = "[O-]C(=C)[CH2+]"
    furan = _compile(oxyallyl, "c1ccoc1")
    diene = _compile(oxyallyl, "C=CC=C")
    assert _products(furan, "cycloaddition.oxyallyl_43_furan") == {("O=C1C[C@H]2C=C[C@@H](C1)O2",)}
    assert _products(diene, "cycloaddition.oxyallyl_43_diene") == {("O=C1CCC=CCC1",)}
    assert validate_graph(furan)["valid"] and validate_graph(diene)["valid"]


def test_dmdo_requires_declared_oxidant_and_both_isotope_transfer_channels():
    allenamide = "C=C=CN(C)C"
    unactivated = _compile(allenamide, "c1ccoc1")
    graph = _compile(allenamide, "CC1(C)[18O]O1", "c1ccoc1")
    assert unactivated["transitions"] == {}
    assert _products(graph, "activation.oxyallyl_dmdo") == {
        ("C=C([18O-])[CH+]N(C)C", "CC(C)=O"), ("C=C([O-])[CH+]N(C)C", "CC(C)=[18O]"),
    }
    assert all(intent.get("step_id") != step_id for step_id, step in graph["transitions"].items()
               if step["rule_id"] == "activation.oxyallyl_dmdo" for intent in graph["compute_intents"])
    assert validate_graph(graph)["valid"]


def test_strict_edits_and_site_bindings():
    species, inventory = _inventory("C[N+]([O-])=C", "C=C")
    rule = "cycloaddition.nitrone_32"
    sites = find_reactive_sites({"species": species}, rule_id=rule)
    drafts, diagnostics = enumerate_rewrites(species, inventory, {"rule_id": rule, "bindings": list(sites)})
    assert drafts and not diagnostics
    first = drafts[0]
    assert replay(species, first["inputs"], first["edits"]) == (first["products"], first["atom_map"])
    with pytest.raises(ChemistryError, match="unsupported edit fields"):
        normalize_edits({"add_atom": [], **first["edits"]})
    with pytest.raises(ChemistryError, match="duplicate atom or target"):
        normalize_edits({"bonds": first["edits"]["bonds"] * 2})
    _, notes = enumerate_rewrites(species, inventory, {"rule_id": rule, "max_candidates": 1})
    assert any(note["code"] == "ENUMERATION_TRUNCATED" for note in notes)
