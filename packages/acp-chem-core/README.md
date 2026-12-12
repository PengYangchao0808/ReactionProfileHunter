# acp-chem-core

The shared chemistry / geometry kernel of ReactionProfileHunter: an
independently buildable distribution (`acp-chem-core` 0.1.0, import package
`acp_chem_core`) that **moves** existing pure functions out of `rph_core`,
`rph_e` and `rph_features`.  It invents no new chemistry.

```text
pip install acp-chem-core                 # numpy only: units, geometry, identity, atom_uid, mapping
pip install "acp-chem-core[topology]"     # adds RDKit: canonical SMILES, stereo, embedding, species
```

| module | content | moved from |
|---|---|---|
| `acp_chem_core.units` | CODATA **2018** constants, energy / length / temperature conversions, every disagreeing legacy value under its own name | `rph_core/utils/constants.py`, inline conversions in `rph_features`, `censo_lite`, `fchk_reader`, `geometry_tools`, `xtb_thermo` |
| `acp_chem_core.geometry` | distances, distance matrix, angle, dihedral, RMSD, Kabsch superposition (`allow_reflection=False` default), mirroring | `rph_core/utils/geometry_tools.py`, `steps/conformer_search/torsion_signature.py`, `utils/identity.py` |
| `acp_chem_core.identity` | the six identity levels: molecule, species, conformer, reaction, computation, asset | `v5/mechanism/minimal/models.py`, `v5/mechanism/checks.py`, `utils/reaction_identity.py`, `v5/planning/integrity.py`, `v5/planning/assets.py` |
| `acp_chem_core.atom_uid` | the AtomUID ruling and the reversible `AtomUID <-> source position <-> XYZ position` map | `v5/mechanism/minimal/models.py` |
| `acp_chem_core.mapping` | pure atom-map handling: map-number validation, sentinel, permutation checks | `v5/mechanism/checks.py`, `minimal/molecule.py`, `utils/atom_mapping.py` |
| `acp_chem_core.topology` (**extra**) | canonical SMILES, stereo perception, species-from-SMILES, embedding, canonical <-> source order | `minimal/molecule.py`, `mechanism/checks.py`, `v5/planning/geometry.py`, `utils/artifact_reconciler.py` |

Rules the kernel keeps

* **`None` means unknown.**  `charge` / `multiplicity` are *required keyword
  arguments* of every species builder and may be `None`.  `None` survives every
  builder unchanged; no builder substitutes `0`, `1` or an inferred
  "radicals + 1" multiplicity.
* **No silent re-hashing.**  Ids and hashes are byte-identical with the existing
  RPH builders (proved by `tests/test_equivalence.py`).
* **Pure.**  No subprocess, sqlite, CLI parsing, `os.environ`, printing,
  logging, network, file IO or relative-parent imports; numpy is the only base
  dependency (`tests/test_purity.py`).
* **RDKit is optional.**  It is imported by exactly one module,
  `acp_chem_core/topology/_rdkit.py`.

## The AtomUID ruling

**Decision.**  An `AtomUID` is `<species_id>:<i>` where `i` is the 0-based
position of the atom in the **re-parsed canonical SMILES** of the species.  The
*source file order* and the *XYZ position* are presentations of the same atoms,
never identities; each is bound to the identity by one reversible
`AtomOrderMap`:

```text
AtomUID  --canonical_to_source[c]-->  source position  --source_to_xyz[s]-->  XYZ position
```

### The conflict

RPH carries two incompatible ideas of "which atom is atom number 3":

1. **Re-parsed canonical atom order** (RPH-P Minimal, frozen in
   `minimal/models.py`): `atom_index == i` labels the atom at position `i` of
   parsing the species' canonical SMILES.  `species_id` and every `AtomUID`
   are therefore invariant to renumbering or reordering the input.
2. **ACP source file order**: the order in which the source file lists the
   atoms -- the mapped SMILES as written (V4 `smiles_idx`, V5
   `map number -> xyz index`), which is also the order of the XYZ block a QC
   engine reads (`geometry_index.json`, `atom_order_ref.v1`).

The two orders differ whenever the source SMILES is not already canonical.  A
fixture: `ClC(Br)(F)I` has the canonical SMILES `FC(Cl)(Br)I`.

```text
canonical "FC(Cl)(Br)I"    F(0) C(1) Cl(2) Br(3) I(4)
source    "ClC(Br)(F)I"   Cl(0) C(1) Br(2) F(3) I(4)
canonical_to_source     = (3, 1, 0, 2, 4)      # F is source atom 3, Cl is source atom 0
```

A third order exists as well: RDKit writes the atoms of a **mapped** SMILES in
atom-map-number order, so the "canonical" SMILES of a mapped molecule is its
map-number order.  It is likewise a presentation order (map number -> source
position is `acp_chem_core.mapping.map_numbers_to_indices`), never an identity;
`canonical_to_source_permutation` therefore always aligns against the
**map-stripped** canonical SMILES.

`tests/test_topology.py` proves with RDKit that the orders really differ and
that the map round-trips; `tests/test_atom_uid.py` proves the same on the
hand-derived fixture without RDKit.

```python
from acp_chem_core.topology import species
from acp_chem_core import atom_uid

alignment = species.canonical_to_source_permutation("ClC(Br)(F)I")   # (3, 1, 0, 2, 4), 1 isomorphism
order = atom_uid.atom_order("sp_x", alignment.canonical_to_source)    # xyz_idx == source position
order.uid_to_xyz("sp_x:0")        # 3   -> F, the atom on XYZ line 3
order.xyz_to_uid(3)               # AtomUID("sp_x", 0)
order.source_to_uid(0)            # AtomUID("sp_x", 2)   -> Cl
```

For a geometry whose XYZ order differs from the source order pass the layout
explicitly, e.g. the V5 embedding (heavy atoms first, hydrogens appended):
`atom_order(species_id, canonical_to_source, source_to_xyz=(0, 1, 2))`; XYZ
lines outside the map (the appended hydrogens) raise `LookupError` instead of
being mapped onto some "nearest" atom.

### Rejected alternative: define the AtomUID by the source file position

* **Not invariant.**  Writing the same molecule as `OC(C)C` instead of `CC(C)O`
  would give every atom a different identity.  Ids could not be joined across
  files, and the frozen RPH-P golden fixtures (`species_id`, `atom_uids`,
  `core_graph_hash`) would all change -- the "no silent re-hashing" rule.
* **Not unique.**  RDKit's `AddHs` / embedding changes the order (hydrogens are
  appended), and symmetric molecules admit several source orders; a position is
  a property of one file, not of an atom.
* **Already contradicted by the contracts in force.**  `validate.py`
  (`CHECK_SPECIES_ATOM_UIDS`) rejects a species whose `atom_uids` do not follow
  the canonical SMILES order.

What *is* kept from the source-order side is the thing it is actually good
for: the QC engine's XYZ order is never reordered, and every index a file
carries can be resolved to its `AtomUID` and back through the map above.

## Layout and artifact status

The import package lives at the **repository root** (next to `rph_core`,
`rph_e`): this repository guarantees that a plain checkout works without
installation (`bin/*` and `tests/conftest.py` put only the repo root on
`sys.path`), so a kernel under `packages/<name>/` could never be reached by
its consumers.

```text
RPH/
  acp_chem_core/                  import package: _canonical, units, geometry, identity,
                                  mapping, atom_uid, topology/
  packages/acp-chem-core/         distribution project (the import package is mapped in
     pyproject.toml               explicitly: package-dir = {"": "../.."})
     README.md
     tests/                       conftest, test_units, test_geometry, test_identity,
                                  test_atom_uid, test_mapping, test_topology,
                                  test_purity, test_equivalence
```

| artifact | status |
|---|---|
| standalone kernel **wheel** (`acp_chem_core-0.1.0-py3-none-any.whl`) | **verified** (built from a byte-identical snapshot of the checkout; installed and exercised in two throwaway venvs) |
| standalone kernel **sdist** | **NOT verified** -- the import package sits outside the project directory, so an sdist would need a manifest that reaches `../..` |
| repository-root distribution (`reaction-profile-hunter`) | bundles the same single source; wiring it into the root `pyproject.toml` is the lead's integration step |

Run from the RPH checkout root:

```text
python -m pytest -q packages/acp-chem-core/tests
```
