"""Unit tests: the AtomUID ruling and the reversible ``AtomUID <-> source <-> XYZ`` map.

The fixture is hand-verified here (no RDKit needed); ``test_topology.py`` proves
with RDKit that these really are the canonical and source orders.
"""

from __future__ import annotations

import pytest

from acp_chem_core import atom_uid as au

# CHFClBr written in a non-canonical order.
SOURCE_SMILES = "ClC(Br)(F)I"
CANONICAL_SMILES = "FC(Cl)(Br)I"
CANONICAL_ELEMENTS = ["F", "C", "Cl", "Br", "I"]
SOURCE_ELEMENTS = ["Cl", "C", "Br", "F", "I"]
#: canonical_to_source[c] = position of canonical atom c in the source order.
CANONICAL_TO_SOURCE = (3, 1, 0, 2, 4)


def test_atom_uid_string_parse_and_ordering_are_the_frozen_rph_p_minimal_rules():
    uid = au.atom_uid("sp_abc", 3)
    assert str(uid) == "sp_abc:3"
    assert au.AtomUID.parse("sp_abc:3") == uid
    assert au.AtomUID.parse(uid) is uid
    assert au.AtomUID.parse("  sp_abc:3 ") == uid
    assert au.AtomUID(species_id="sp_a", atom_index=2) < au.AtomUID(species_id="sp_a", atom_index=10)
    assert au.AtomUID(species_id="sp_a", atom_index=1) < au.AtomUID(species_id="sp_b", atom_index=0)
    assert (au.atom_uid("x", 1) == au.atom_uid("x", 1)) and hash(au.atom_uid("x", 1)) == hash(au.atom_uid("x", 1))
    for bad in ("sp_abc", "sp_abc:x", "sp_abc:-1", ":3", "abc:3.0", "", None):
        with pytest.raises(au.ContractError):
            au.AtomUID.parse(bad)  # type: ignore[arg-type]
    # Legacy quirk kept verbatim: the *last* ":" separates species id and index.
    assert au.AtomUID.parse("sp_abc:3:4") == au.atom_uid("sp_abc:3", 4)
    # Legacy coercions kept verbatim: species id is stripped (None -> ""), index goes through int().
    assert au.atom_uid("  sp_a  ", "4").species_id == "sp_a"
    assert au.atom_uid(None, 4).species_id == ""  # type: ignore[arg-type]
    assert au.atom_uid("sp_a", 4).atom_index == 4


def test_atom_order_fixture_two_orders_really_differ():
    """The canonical order of CHFClBr differs from the order the source SMILES lists its atoms."""
    assert CANONICAL_ELEMENTS != SOURCE_ELEMENTS
    assert CANONICAL_TO_SOURCE != tuple(range(len(CANONICAL_ELEMENTS)))
    assert [SOURCE_ELEMENTS[s] for s in CANONICAL_TO_SOURCE] == CANONICAL_ELEMENTS
    order = au.atom_order("sp_fixture", CANONICAL_TO_SOURCE)
    assert order.species_id == "sp_fixture"
    assert order.atom_count == 5


def test_atom_order_round_trips_uid_source_xyz():
    order = au.atom_order("sp_fixture", CANONICAL_TO_SOURCE)
    # Every canonical atom is the right element on both sides of the permutation.
    for canonical_index, source_position in enumerate(CANONICAL_TO_SOURCE):
        uid = au.atom_uid("sp_fixture", canonical_index)
        assert order.uid_to_source(uid) == source_position
        assert order.uid_to_xyz(uid) == source_position          # V4 sidecar: xyz_idx == smiles_idx
        assert order.source_to_uid(source_position) == uid        # source -> AtomUID
        assert order.xyz_to_uid(source_position) == uid           # XYZ -> AtomUID
    assert order.source_to_canonical == (2, 1, 3, 0, 4)
    for source_position, canonical_index in enumerate(order.source_to_canonical):
        assert order.canonical_to_source[canonical_index] == source_position
    assert order.xyz_to_source == {s: s for s in range(5)}
    assert order.source_positions_to_xyz([3, 2]) == (3, 2)        # e.g. the forming bond F-Br


def test_atom_order_binds_an_explicit_xyz_layout():
    """V5 ``embed_species`` order: source order = mapped-SMILES order, hydrogens appended after."""
    order = au.atom_order("sp_fixture", CANONICAL_TO_SOURCE, source_to_xyz=(10, 11, 12, 13, 14))
    assert order.uid_to_xyz(au.atom_uid("sp_fixture", 0)) == 13   # F is the 4th source atom
    assert order.xyz_to_uid(13) == au.atom_uid("sp_fixture", 0)
    # The default is the V4 generation sidecar convention (identity).
    assert au.atom_order("sp_fixture", CANONICAL_TO_SOURCE).source_to_xyz == (0, 1, 2, 3, 4)


def test_atom_order_never_maps_a_position_that_is_not_an_atom_of_the_species():
    # Three heavy atoms only; XYZ lines 3..5 are hydrogens appended by AddHs.
    order = au.atom_order("sp_c2h3n", (2, 1, 0), source_to_xyz=(0, 1, 2))
    assert order.atom_count == 3 and order.source_atom_count == 3
    with pytest.raises(LookupError, match="not an atom of species"):
        order.xyz_to_uid(3)
    with pytest.raises(LookupError, match="source position"):
        order.source_to_uid(3)
    with pytest.raises(LookupError):
        order.source_to_uid(-1)
    # A source with explicit hydrogens beyond the canonical (heavy-atom) SMILES.
    with_hydrogens = au.atom_order("sp_c2h3n", (2, 1, 0), source_to_xyz=(0, 1, 2, 3, 4, 5))
    assert with_hydrogens.source_atom_count == 6
    with pytest.raises(LookupError):
        with_hydrogens.xyz_to_uid(5)          # an explicit hydrogen has no AtomUID here
    with pytest.raises(LookupError):
        with_hydrogens.source_to_uid(4)
    assert with_hydrogens.uid_to_xyz(au.atom_uid("sp_c2h3n", 2)) == 0


def test_atom_order_rejects_foreign_species_and_out_of_range_atoms():
    order = au.atom_order("sp_fixture", CANONICAL_TO_SOURCE)
    with pytest.raises(ValueError, match="does not belong"):
        order.uid_to_source(au.atom_uid("sp_other", 0))
    with pytest.raises(ValueError, match="does not belong"):
        order.uid_to_xyz("sp_other:0")
    with pytest.raises(LookupError, match="outside"):
        order.source_to_uid(order.uid_to_source(au.atom_uid("sp_fixture", 5)))
    with pytest.raises(LookupError, match="outside"):
        order.uid_to_source("sp_fixture:5")


@pytest.mark.parametrize(
    "bad",
    [
        (3, 1, 0, 2),            # too short for the species' five atoms
        (3, 1, 0, 2, 2),         # duplicate
        (3, 1, 0, 2, 5),         # out of range
        (3, 1, 0, 2, -1),
        (3, 1, 0, 2, "x"),
        (3, 1, 0, 2, 4.5),       # non-integral index is not truncated
    ],
)
def test_atom_order_rejects_a_non_permutation(bad):
    with pytest.raises(ValueError):
        au.atom_order("sp_fixture", bad, atom_count=5)
    # Without the pinned atom count a shorter permutation is simply a smaller map ...
    assert au.atom_order("sp_fixture", (3, 1, 0, 2)).atom_count == 4
    # ... but the non-integral entry is always rejected.
    with pytest.raises(ValueError):
        au.atom_order("sp_fixture", (0, 1.5))


@pytest.mark.parametrize(
    "source_to_xyz, message",
    [
        ((0, 1, 2, 3), "source position"),          # a canonical atom without an XYZ line
        ((0, 1, 2, 3, 3), "injective"),             # two atoms on one line
        ((0, 1, 2, 3, -1), "non-negative"),
        ((0, 1, 2, 3, "x"), "integers"),
    ],
)
def test_atom_order_rejects_a_bad_xyz_layout(source_to_xyz, message):
    with pytest.raises(ValueError, match=message):
        au.atom_order("sp_fixture", CANONICAL_TO_SOURCE, source_to_xyz=source_to_xyz)


def test_atom_order_rejects_an_empty_species_id():
    with pytest.raises(ValueError, match="species_id"):
        au.atom_order("   ", CANONICAL_TO_SOURCE)


def test_atom_order_payload_round_trip():
    order = au.atom_order("sp_fixture", CANONICAL_TO_SOURCE, source_to_xyz=(0, 1, 2, 3, 4))
    payload = order.to_payload()
    assert payload == {
        "schema_version": au.ATOM_ORDER_SCHEMA,
        "species_id": "sp_fixture",
        "canonical_to_source": [3, 1, 0, 2, 4],
        "source_to_xyz": [0, 1, 2, 3, 4],
    }
    restored = au.AtomOrderMap.from_payload(payload)
    assert restored == order
    assert restored.uid_to_xyz("sp_fixture:2") == 0
    assert au.ATOM_ORDER_SCHEMA == "atom_order_map.v1"
    with pytest.raises(ValueError, match="unsupported atom order schema"):
        au.AtomOrderMap.from_payload({**payload, "schema_version": "atom_order_map.v2"})
    with pytest.raises(ValueError, match="permutation"):
        au.AtomOrderMap.from_payload({**payload, "canonical_to_source": [0, 0, 1, 2, 3]})


def test_atom_order_is_immutable_and_comparable():
    first = au.atom_order("sp_fixture", CANONICAL_TO_SOURCE)
    assert first == au.atom_order("sp_fixture", CANONICAL_TO_SOURCE)
    assert first != au.atom_order("sp_fixture", CANONICAL_TO_SOURCE, source_to_xyz=(5, 6, 7, 8, 9))
    with pytest.raises(Exception):
        first.species_id = "x"  # type: ignore[misc]
