"""IRC endpoint identity-matching tests.

Endpoint perception can return a different resonance/charge representation of
the same species (row_003's nitrone came back as ``C-[O+]``/``N-[O-]`` instead
of ``C=[N+]([O-])``).  The matcher accepts that as an explicitly recorded
``skeleton`` match; genuinely different or ambiguous skeletons must not match.
"""

from __future__ import annotations

from rph_core.v5.planning.executor import _match_endpoint_identity, _skeleton_signature


def test_skeleton_signature_ignores_bond_orders_and_charges() -> None:
    # Acetaldehyde vs ethanol: same heavy-atom skeleton, different bond orders.
    assert _skeleton_signature("CC=O") == _skeleton_signature("CCO")
    assert _skeleton_signature("CC=O") != _skeleton_signature("CCCO")


def test_resonance_form_matches_by_skeleton() -> None:
    species = {"sp_reactant": {"canonical_smiles": "CC=O"}}
    perceived = "CCO"
    matched, kind = _match_endpoint_identity(
        perceived,
        "CCO",
        ["sp_reactant"],
        species,
        perceived_skeleton=_skeleton_signature(perceived),
    )
    assert (matched, kind) == ("sp_reactant", "skeleton")


def test_different_skeleton_still_rejected() -> None:
    species = {"sp_reactant": {"canonical_smiles": "CC=O"}}
    perceived = "CCCO"
    matched, kind = _match_endpoint_identity(
        perceived,
        "CCCO",
        ["sp_reactant"],
        species,
        perceived_skeleton=_skeleton_signature(perceived),
    )
    assert (matched, kind) == (None, None)


def test_ambiguous_skeleton_matches_are_not_guessed() -> None:
    species = {
        "sp_a": {"canonical_smiles": "CC=O"},
        "sp_b": {"canonical_smiles": "CCO"},
    }
    perceived = "CCO"
    matched, kind = _match_endpoint_identity(
        perceived,
        "CCO",
        ["sp_a", "sp_b"],
        species,
        perceived_skeleton=_skeleton_signature(perceived),
    )
    # sp_b matches exactly (isomeric); sp_a would only match by skeleton, so the
    # exact hit wins and is not ambiguous.
    assert (matched, kind) == ("sp_b", "isomeric")


# ---------------------------------------------------------------------------
# Bimolecular steps: the reverse IRC endpoint is the reactant complex
# ---------------------------------------------------------------------------


def _write_xyz(path, fragments, *, gap: float = 9.0):
    """Write a multi-fragment XYZ made of embedded fragment geometries."""

    from rdkit import Chem
    from rdkit.Chem import AllChem

    atoms = []
    for index, smiles in enumerate(fragments):
        molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
        assert AllChem.EmbedMolecule(molecule, randomSeed=0xC0FFEE) == 0
        AllChem.MMFFOptimizeMolecule(molecule)
        conformer = molecule.GetConformer()
        shift = index * gap
        for atom_index in range(molecule.GetNumAtoms()):
            position = conformer.GetAtomPosition(atom_index)
            atoms.append(
                (
                    molecule.GetAtomWithIdx(atom_index).GetSymbol(),
                    position.x + shift,
                    position.y,
                    position.z,
                )
            )
    lines = [str(len(atoms)), "synthetic"]
    lines.extend(f"{symbol:2s} {x:14.8f} {y:14.8f} {z:14.8f}" for symbol, x, y, z in atoms)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_combined_side_smiles_joins_every_reactant() -> None:
    from rph_core.v5.planning.executor import _combined_side_smiles

    species = {"a": {"canonical_smiles": "CCO"}, "b": {"canonical_smiles": "C=C"}}
    combined = _combined_side_smiles(["a", "b"], species, isomeric=False)
    from rdkit import Chem

    expected = Chem.MolToSmiles(Chem.MolFromSmiles("CCO.C=C"), isomericSmiles=False)
    assert combined == expected
    assert _combined_side_smiles(["a"], species, isomeric=False) is None


def test_endpoint_side_accepts_a_combined_id() -> None:
    from rph_core.v5.planning.assets import _endpoint_side

    side = {"sp_r1", "sp_r2"}
    # The whole side recorded as a combined id (bimolecular IRC endpoint).
    assert _endpoint_side("sp_r1+sp_r2", side, label="reactants") == "reactants"
    # A single member keeps the historical behaviour.
    assert _endpoint_side("sp_r1", side, label="reactants") == "reactants"
    assert _endpoint_side("sp_r1", {"sp_r1"}, label="reactants") == "reactants"
    # An id from nowhere, or a combination crossing the side, never matches.
    assert _endpoint_side("sp_other", side, label="reactants") is None
    assert _endpoint_side("sp_r1+sp_other", side, label="reactants") is None


def test_bimolecular_endpoint_matches_the_reactant_complex(tmp_path) -> None:
    from rph_core.v5.planning.executor import identify_irc_endpoints

    graph = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_complex_test",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": [
            {"species_id": "sp_r1", "role": "active_species", "smiles": "CCO",
             "canonical_smiles": "CCO", "formula": "C2H6O", "charge": 0, "multiplicity": 1},
            {"species_id": "sp_r2", "role": "dipolarophile", "smiles": "C=C",
             "canonical_smiles": "C=C", "formula": "C2H4", "charge": 0, "multiplicity": 1},
            {"species_id": "sp_p", "role": "product", "smiles": "CCOCC",
             "canonical_smiles": "CCOCC", "formula": "C4H10O", "charge": 0, "multiplicity": 1},
        ],
        "steps": [
            {
                "step_id": "st_complex",
                "pathway_id": "pw",
                "reactants": ["sp_r1", "sp_r2"],
                "products": ["sp_p"],
                "bond_edits": [{"op": "form", "a": 1, "b": 2}],
            }
        ],
        "pathways": [
            {"pathway_id": "pw", "kind": "main", "product_species_id": "sp_p",
             "step_ids": ["st_complex"], "review_status": "approved"}
        ],
    }
    product = _write_xyz(tmp_path / "product.xyz", ["CCOCC"])
    complex_ = _write_xyz(tmp_path / "complex.xyz", ["CCO", "C=C"])

    result = identify_irc_endpoints(
        graph, "st_complex", product, complex_, charge=0
    )
    assert result["forward"] == "sp_p"
    assert result["reverse"] == "sp_r1+sp_r2"
    assert result["identity_ok"] is True
    assert result["match_kind"] == "complex"
