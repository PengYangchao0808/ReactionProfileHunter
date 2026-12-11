"""Unit tests for the RDKit-dependent functions (the optional ``topology`` extra)."""

from __future__ import annotations

import pytest

pytest.importorskip("rdkit", reason="the `topology` extra (rdkit) is not installed")

from rdkit import Chem, RDLogger  # noqa: E402

from acp_chem_core import atom_uid as au  # noqa: E402
from acp_chem_core import identity as idm  # noqa: E402
from acp_chem_core import mapping as am  # noqa: E402
from acp_chem_core.topology import embedding as emb  # noqa: E402
from acp_chem_core.topology import species as ts  # noqa: E402

RDLogger.DisableLog("rdApp.*")  # invalid-SMILES tests would otherwise print RDKit errors

ContractError = ts.ContractError


def elements(smiles: str) -> list[str]:
    return [atom.GetSymbol() for atom in Chem.MolFromSmiles(smiles).GetAtoms()]


# ---------------------------------------------------------------------------
# parsing / canonical SMILES / stereo / formula
# ---------------------------------------------------------------------------


def test_parse_smiles_raises_value_error_like_the_original():
    assert ts.parse_smiles(" CCO ").GetNumAtoms() == 3
    for bad in ("", "   ", "C1CC", "not-a-smiles", "[C"):
        with pytest.raises(ValueError):
            ts.parse_smiles(bad)


def test_canonical_smiles_is_isomeric():
    assert ts.canonical_smiles("OC(C)C") == "CC(C)O"
    assert ts.canonical_smiles("C[C@H](N)C(=O)O") == "C[C@H](N)C(=O)O"
    assert ts.canonical_smiles("N#CC") == "CC#N"
    # Verbatim behaviour: atom-map numbers are kept by the canonical writer ...
    assert ts.canonical_smiles("[CH3:1][OH:2]") == "[CH3:1][OH:2]"
    # ... and only the dedicated map-stripping helpers remove them.
    assert ts.unmapped_canonical_smiles(Chem.MolFromSmiles("[CH3:1][OH:2]")) == "CO"
    assert ts.canonical_molecule_identity("[CH3:1][OH:2]") == "CO"


def test_strip_atom_maps_variants():
    mapped = Chem.MolFromSmiles("[CH3:7][CH2:8][OH:9]")
    stripped = ts.strip_atom_maps(mapped)
    assert isinstance(stripped, Chem.Mol)
    assert [atom.GetAtomMapNum() for atom in stripped.GetAtoms()] == [0, 0, 0]
    assert Chem.MolToSmiles(stripped) == "CCO"
    assert [atom.GetAtomMapNum() for atom in mapped.GetAtoms()] == [7, 8, 9]   # copy, input untouched
    assert ts.unmapped_canonical_smiles(mapped) == "CCO"


def test_canonical_molecule_identity_ignores_atom_maps():
    assert ts.canonical_molecule_identity("[CH3:1][OH:2]") == ts.canonical_molecule_identity("OC") == "CO"
    assert ts.canonical_molecule_identity("C[C@H](N)C(=O)O") == "C[C@H](N)C(=O)O"
    assert ts.molecule_identity_from_smiles("[CH3:1][OH:2]").canonical_smiles == "CO"
    with pytest.raises(ValueError, match="Invalid SMILES"):
        ts.canonical_molecule_identity("C1CC")


def test_formula_charge_and_atom_counts():
    assert ts.molecule_formula("CCO") == "C2H6O"
    assert ts.formal_charge("C[N+](C)=N") == 1
    assert ts.formal_charge("[O-][N+](=O)[O-]") == -1
    assert ts.formal_charge("CCO") == 0
    assert ts.atom_count("CCO") == 3
    assert ts.atom_counts("CCO") == {"C": 2, "O": 1, "H": 6}
    assert ts.atom_counts("[O-][N+](=O)[O-]") == {"N": 1, "O": 3}
    assert ts.atom_counts("C[C@H](N)C(=O)O") == {"C": 3, "N": 1, "O": 2, "H": 7}


def test_is_stereo_defined():
    assert ts.is_stereo_defined("C[C@H](N)C(=O)O")
    assert not ts.is_stereo_defined("CC(N)C(=O)O")
    assert ts.is_stereo_defined("C/C=C/C")
    assert not ts.is_stereo_defined("CC=CC")


@pytest.mark.parametrize(
    "counts, expected",
    [
        ({"C": 2, "H": 6, "O": 1}, "C2H6O"),
        ({"O": 1, "H": 2}, "H2O"),               # no carbon: strictly alphabetical
        ({"N": 1, "H": 3}, "H3N"),
        ({"C": 1, "H": 1}, "CH"),
        ({"C": 1, "H": 0, "Cl": 2}, "CCl2"),     # zero counts are skipped
        ({}, ""),
    ],
)
def test_hill_formula(counts, expected):
    assert ts.hill_formula(counts) == expected


# ---------------------------------------------------------------------------
# map numbers
# ---------------------------------------------------------------------------


def test_map_number_to_index():
    assert ts.map_number_to_index(Chem.MolFromSmiles("[CH3:1][CH2:2][OH:3]")) == {1: 0, 2: 1, 3: 2}
    assert ts.map_number_to_index(Chem.MolFromSmiles("CCO")) == {}
    with pytest.raises(ValueError, match="duplicate atom-map number 1"):
        ts.map_number_to_index(Chem.MolFromSmiles("[CH3:1][OH:1]"))


def test_assign_external_maps():
    ethanol = {"smiles": "CCO"}
    assert ts.assign_external_maps(ethanol) == [1, 2, 3]
    assert ts.assign_external_maps([ethanol, {"smiles": "CO"}]) == [[1, 2, 3], [4, 5]]
    assert ts.assign_external_maps([ethanol], start=10) == [[10, 11, 12]]
    with pytest.raises(ContractError, match="at least one reactant species"):  # verbatim: [] is rejected
        ts.assign_external_maps([])
    with pytest.raises(ContractError):
        ts.assign_external_maps("CCO")             # a string is not a species mapping
    with pytest.raises(ContractError):
        ts.assign_external_maps([{"smiles": "CCO"}, "CCO"])
    with pytest.raises(ContractError):
        ts._species_sequence([])


def test_align_atom_maps_puts_map_numbers_in_canonical_order():
    assert ts.align_atom_maps(Chem.MolFromSmiles("[CH3:1][OH:2]"), "CO") == [1, 2]
    assert ts.align_atom_maps(Chem.MolFromSmiles("[CH3:2][OH:1]"), "CO") == [2, 1]
    with pytest.raises(ContractError, match="incomplete external maps"):
        ts.align_atom_maps(Chem.MolFromSmiles("[CH3:1]CO"), "CCO")
    with pytest.raises(ContractError, match="product atoms"):
        ts.align_atom_maps(Chem.MolFromSmiles("[CH3:1][OH:2]"), "CCO")
    with pytest.raises(ContractError, match="no graph isomorphism"):
        ts.align_atom_maps(Chem.MolFromSmiles("[CH3:1][NH2:2]"), "CO")


# ---------------------------------------------------------------------------
# the AtomUID ruling proved with RDKit: canonical order vs source order
# ---------------------------------------------------------------------------

#: (source SMILES, canonical SMILES): the two orders differ for every entry.
REORDERED = [
    ("OC(C)C", "CC(C)O"),
    ("ClC(Br)(F)I", "FC(Cl)(Br)I"),
    ("OCCN", "NCCO"),
    ("N#CC", "CC#N"),
    ("BrC(Cl)F", "FC(Cl)Br"),
]


@pytest.mark.parametrize("source, canonical", REORDERED)
def test_fixture_orders_really_differ_and_the_permutation_round_trips(source, canonical):
    # 1. The two orders really differ (as SMILES strings and as element sequences).
    assert ts.canonical_smiles(source) == canonical != source
    assert elements(source) != elements(canonical)
    # 2. The permutation is the graph isomorphism between them.
    alignment = ts.canonical_to_source_permutation(source)
    assert alignment.match_count >= 1
    assert [elements(source)[s] for s in alignment.canonical_to_source] == elements(canonical)
    assert alignment.canonical_to_source != tuple(range(len(elements(source))))
    # 3. AtomUID <-> source position <-> XYZ position round-trips.
    order = au.atom_order("sp_x", alignment.canonical_to_source, atom_count=len(elements(canonical)))
    assert order.source_to_canonical == am.invert_permutation(alignment.canonical_to_source)
    for canonical_index in range(order.atom_count):
        uid = au.atom_uid("sp_x", canonical_index)
        source_position = order.uid_to_source(uid)
        assert elements(source)[source_position] == elements(canonical)[canonical_index]
        assert order.source_to_uid(source_position) == uid
        assert order.xyz_to_uid(order.uid_to_xyz(uid)) == uid


def test_unambiguous_fixture_has_the_hand_derived_permutation():
    alignment = ts.canonical_to_source_permutation("ClC(Br)(F)I")
    assert alignment.match_count == 1
    assert alignment.canonical_to_source == (3, 1, 0, 2, 4)


@pytest.mark.parametrize("source, canonical", REORDERED)
def test_a_mapped_source_gives_the_same_permutation(source, canonical):
    """RDKit orders the atoms of a mapped SMILES by atom-map number (a third order).

    Map numbers assigned in source order make the mapped canonical SMILES equal to
    the source order; the permutation must be the one for the *unmapped* canonical
    species SMILES in both cases.
    """
    molecule = ts.parse_smiles(source)
    count = molecule.GetNumAtoms()
    for atom, number in zip(molecule.GetAtoms(), range(1, count + 1), strict=True):
        atom.SetAtomMapNum(number)
    mapped = Chem.MolToSmiles(molecule)
    assert [atom.GetAtomMapNum() for atom in ts.parse_smiles(mapped).GetAtoms()] == list(range(1, count + 1))
    assert ts.canonical_to_source_permutation(mapped).canonical_to_source == (
        ts.canonical_to_source_permutation(source).canonical_to_source
    )
    assert ts.canonical_smiles(mapped) != canonical            # map numbers kept, order = map-number order


def test_symmetric_molecule_reports_its_ambiguity_but_stays_reversible():
    alignment = ts.canonical_to_source_permutation("CC(C)C")
    assert alignment.match_count > 1
    order = au.atom_order("sp_x", alignment.canonical_to_source)
    assert order.uid_to_xyz(order.source_to_uid(3)) == 3


def test_invalid_source_smiles_is_rejected():
    for bad in ("", "C1CC"):
        with pytest.raises(ValueError):
            ts.canonical_to_source_permutation(bad)


def test_atom_order_follows_the_xyz_block_of_an_embedded_species():
    """End to end: canonical AtomUID -> source position -> line of the XYZ an engine reads."""
    mapped = "[Cl:1][C:2]([Br:3])([F:4])[I:5]"           # source order Cl, C, Br, F, I (no hydrogen)
    geometry = emb.embed_species(mapped)
    assert geometry.heavy_atom_count == 5
    lines = geometry.xyz_text.splitlines()
    xyz_elements = [line.split()[0] for line in lines[2:]]
    assert xyz_elements == ["Cl", "C", "Br", "F", "I"]          # the mapped-SMILES order
    assert geometry.map_to_xyz == {1: 0, 2: 1, 3: 2, 4: 3, 5: 4}
    assert geometry.atom_count() == 5
    alignment = ts.canonical_to_source_permutation(mapped)
    assert alignment.canonical_to_source == (3, 1, 0, 2, 4)
    species = idm.species_identity("FC(Cl)(Br)I", charge=0, multiplicity=1)
    order = au.atom_order(species.id(), alignment.canonical_to_source, atom_count=5)
    assert order.uid_to_xyz(au.atom_uid(species.id(), 0)) == 3       # F: canonical atom 0
    with pytest.raises(ValueError, match="does not belong"):
        order.uid_to_xyz("sp_not_this_species:0")
    for canonical_index, symbol in enumerate(elements("FC(Cl)(Br)I")):
        assert xyz_elements[order.uid_to_xyz(au.atom_uid(species.id(), canonical_index))] == symbol
    # Appended hydrogens (V5 embedding of a species that has H) have no AtomUID of this species.
    hydride = emb.embed_species("[CH2:1]=[CH:2][CH:3]=[O:4]")
    assert hydride.atom_count() == 8 and hydride.heavy_atom_count == 4
    small = au.atom_order("sp_c3h4o", (0, 1, 2, 3))
    assert small.uid_to_xyz("sp_c3h4o:3") == 3
    for line in range(4, 8):
        with pytest.raises(LookupError):
            small.xyz_to_uid(line)


# ---------------------------------------------------------------------------
# species from SMILES: no silent defaults
# ---------------------------------------------------------------------------


def test_infer_species_state_is_explicit():
    assert ts.infer_species_state("CCO") == (0, 1)
    assert ts.infer_species_state("C[N+](C)=N") == (1, 1)
    assert ts.infer_species_state("C") == (0, 1)          # a radical still "singlet" by this legacy rule


def test_build_species_requires_the_electronic_state():
    import inspect

    parameters = inspect.signature(ts.build_species).parameters
    for name in ("charge", "multiplicity"):
        assert parameters[name].default is inspect.Parameter.empty
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
    for kwargs in ({}, {"charge": 0}, {"multiplicity": 1}):
        with pytest.raises(TypeError):
            ts.build_species("CCO", "precursor", **kwargs)


def test_build_species_resolved_and_unresolved():
    resolved = ts.build_species("C[N+](C)=N", "precursor", charge=1, multiplicity=1, atom_maps=[1, 2, 3, 4])
    assert resolved["smiles"] == "C[N+](C)=N" and resolved["formula"] == "C2H7N2+"  # CH3-N+(=NH)-CH3
    assert resolved["charge"] == 1 and resolved["multiplicity"] == 1
    assert resolved["species_id"] == idm.species_identity("C[N+](C)=N", charge=1, multiplicity=1).id()
    assert resolved["atom_uids"] == [f"{resolved['species_id']}:{i}" for i in range(4)]
    assert resolved["atom_maps"] == [1, 2, 3, 4]
    assert resolved["activation_mode"] == "DIRECT" and resolved["role"] == "precursor"
    unresolved = ts.build_species("C", "precursor", charge=None, multiplicity=None)
    assert unresolved["charge"] is None and unresolved["multiplicity"] is None   # no 0 / 1 / "radicals + 1"
    assert unresolved["atom_maps"] == [None]
    assert unresolved["species_id"] == idm.species_identity("C", charge=None, multiplicity=None).id()
    assert unresolved["species_id"] != idm.species_identity("C", charge=0, multiplicity=1).id()
    half = ts.build_species("C", "precursor", charge=0, multiplicity=None)
    assert half["multiplicity"] is None and half["charge"] == 0


def test_build_species_rejects_inconsistent_declarations():
    with pytest.raises(ContractError, match="does not match"):
        ts.build_species("C[N+](C)=N", "precursor", charge=0, multiplicity=1)
    with pytest.raises(ContractError, match=">= 1"):
        ts.build_species("CCO", "precursor", charge=0, multiplicity=0)
    with pytest.raises(ContractError, match="atom maps"):
        ts.build_species("CCO", "precursor", charge=0, multiplicity=1, atom_maps=[1, 2])
    with pytest.raises(ContractError, match="duplicate atom-map number"):
        ts.build_species("CCO", "precursor", charge=0, multiplicity=1, atom_maps=[1, 1, 2])
    for bad in (True, "x"):
        with pytest.raises(ContractError):
            ts.build_species("CCO", "precursor", charge=bad, multiplicity=1)
        with pytest.raises(ContractError):
            ts.build_species("CCO", "precursor", charge=0, multiplicity=bad)


def test_species_identity_from_smiles_canonicalises_and_needs_the_state():
    species = ts.species_identity_from_smiles("OC(C)C", charge=None, multiplicity=None)
    assert species.canonical_smiles == "CC(C)O" and species.unresolved_fields == ("charge", "multiplicity")
    with pytest.raises(TypeError):
        ts.species_identity_from_smiles("CCO")


# ---------------------------------------------------------------------------
# embedding
# ---------------------------------------------------------------------------


def test_map_to_heavy_index_ignores_hydrogens_and_unmapped_atoms():
    mapped = Chem.MolFromSmiles("[CH3:1][CH2:2][OH:3]")
    assert emb.map_to_heavy_index(mapped) == {1: 0, 2: 1, 3: 2}
    # MolFromSmiles drops bracket hydrogens; AddHs appends them after the heavy atoms.
    with_hydrogens = Chem.AddHs(Chem.MolFromSmiles("[CH3:1][OH:2]"))
    assert with_hydrogens.GetNumAtoms() == 6
    assert emb.map_to_heavy_index(with_hydrogens) == {1: 0, 2: 1}
    assert emb.map_to_heavy_index(Chem.MolFromSmiles("CCO")) == {}


def test_embed_species_is_deterministic_and_keeps_the_mapped_order():
    mapped = "[CH2:1]=[CH:2][CH:3]=[O:4]"
    first, second = emb.embed_species(mapped), emb.embed_species(mapped)
    assert first.xyz_text == second.xyz_text
    assert first.map_to_xyz == second.map_to_xyz == {1: 0, 2: 1, 3: 2, 4: 3}
    assert first.heavy_atom_count == 4 and first.smiles == mapped
    assert first.atom_count() == 8                        # acrolein C3H4O: 4 heavy atoms + 4 hydrogens
    assert [line.split()[0] for line in first.xyz_text.splitlines()[2:6]] == ["C", "C", "C", "O"]
    other_seed = emb.embed_species(mapped, seed=emb.DEFAULT_SEED + 1)
    assert other_seed.map_to_xyz == first.map_to_xyz
    assert emb.DEFAULT_SEED == 0xC0FFEE


def test_embed_species_rejects_an_invalid_smiles():
    # Verbatim behaviour: only a parse *failure* is "invalid" (an empty string is
    # a valid empty molecule for RDKit and is not rejected here either).
    with pytest.raises(emb.GeometryError, match="invalid mapped SMILES"):
        emb.embed_species("C1CC")


def test_linear_interpolation_guess_blends_through_map_numbers():
    reactant, product = "[CH2:1]=[CH:2][CH:3]=[CH2:4]", "[CH2:1][CH:2]=[CH:3][CH2:4]"
    start = emb.linear_interpolation_guess(reactant, product, t=0.0)
    end = emb.linear_interpolation_guess(reactant, product, t=1.0)
    middle = emb.linear_interpolation_guess(reactant, product)
    assert middle.heavy_atom_count == 4 and middle.map_to_xyz == {1: 0, 2: 1, 3: 2, 4: 3}
    assert middle.smiles == f"LST({reactant}>>{product})"
    assert middle.atom_count() > middle.heavy_atom_count
    assert start.xyz_text != end.xyz_text != middle.xyz_text
    assert emb.linear_interpolation_guess([reactant], product).xyz_text == middle.xyz_text


def test_linear_interpolation_guess_rejects_mismatched_or_invalid_input():
    with pytest.raises(emb.GeometryError, match="heavy-atom counts differ"):
        emb.linear_interpolation_guess("C", "CC")
    with pytest.raises(emb.GeometryError, match="not shared"):
        emb.linear_interpolation_guess("[CH2:1]=[CH:2]", "[CH2:1][CH3:9]")
    with pytest.raises(emb.GeometryError, match="invalid mapped SMILES"):
        emb.linear_interpolation_guess("C1CC", "CCC")
