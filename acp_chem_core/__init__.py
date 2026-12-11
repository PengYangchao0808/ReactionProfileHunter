"""acp-chem-core: the shared chemistry / geometry kernel (numpy-only base).

Public surface (39 functions and their types; every one is a moved RPH
function, see the ledger in ``reports/chem-core.md``):

* :mod:`acp_chem_core.units`      -- CODATA 2018 constants and unit conversions
* :mod:`acp_chem_core.geometry`   -- distances, angles, RMSD, Kabsch, mirror
* :mod:`acp_chem_core.identity`   -- the six identity levels (molecule, species,
                                     conformer, reaction, computation, asset)
* :mod:`acp_chem_core.atom_uid`   -- the AtomUID ruling and its reversible
                                     ``AtomUID <-> source position <-> XYZ position`` map
* :mod:`acp_chem_core.mapping`    -- pure atom-map handling (no RDKit)

``acp_chem_core.atom_uid`` stays bound to the *module*; its builder function of
the same name is therefore not re-exported here (use
``acp_chem_core.atom_uid.atom_uid`` or the :class:`AtomUID` class).

RDKit-dependent functions live in :mod:`acp_chem_core.topology` (optional extra
``topology``) and are deliberately **not** imported here, so this package
imports without RDKit.
"""

from acp_chem_core.atom_uid import AtomOrderMap, AtomUID, atom_order
from acp_chem_core.geometry import (
    COVALENT_RADII,
    Superposition,
    angle,
    as_coordinates,
    bond_graph,
    center,
    centroid,
    connected_components,
    dihedral,
    distance,
    distance_matrix,
    kabsch,
    kabsch_rmsd,
    mirror,
    rmsd,
    torsion_deg,
)
from acp_chem_core.identity import (
    AssetIdentity,
    ComputationIdentity,
    ConformerIdentity,
    ContractError,
    MoleculeIdentity,
    ReactionIdentity,
    SpeciesIdentity,
    asset_identity,
    computation_identity,
    conformer_identity,
    molecule_identity,
    reaction_identity,
    species_identity,
)
from acp_chem_core.mapping import (
    UNMAPPED_SENTINEL,
    assign_map_numbers,
    canonicalize_bond_pair,
    canonicalize_bond_pairs,
    invert_permutation,
    is_permutation,
    map_numbers_complete,
    map_numbers_to_indices,
    permute,
    validate_index_range,
    validate_permutation,
)
from acp_chem_core.units import (
    BOHR_TO_ANGSTROM,
    DEFAULT_TEMPERATURE_K,
    HARTREE_TO_EV,
    HARTREE_TO_KCAL,
    R_J_MOL_K,
    R_KCAL_MOL_K,
    angstrom_to_bohr,
    bohr_to_angstrom,
    celsius_to_kelvin,
    ev_to_hartree,
    hartree_to_ev,
    hartree_to_kcal,
    kcal_to_hartree,
    kelvin_to_celsius,
)

__version__ = "0.1.0"

__all__ = [
    "AtomOrderMap",
    "AtomUID",
    "AssetIdentity",
    "BOHR_TO_ANGSTROM",
    "ComputationIdentity",
    "ConformerIdentity",
    "ContractError",
    "COVALENT_RADII",
    "DEFAULT_TEMPERATURE_K",
    "HARTREE_TO_EV",
    "HARTREE_TO_KCAL",
    "MoleculeIdentity",
    "ReactionIdentity",
    "R_J_MOL_K",
    "R_KCAL_MOL_K",
    "SpeciesIdentity",
    "Superposition",
    "UNMAPPED_SENTINEL",
    "__version__",
    "angle",
    "angstrom_to_bohr",
    "as_coordinates",
    "asset_identity",
    "assign_map_numbers",
    "atom_order",
    "bond_graph",
    "bohr_to_angstrom",
    "canonicalize_bond_pair",
    "canonicalize_bond_pairs",
    "celsius_to_kelvin",
    "center",
    "centroid",
    "computation_identity",
    "connected_components",
    "conformer_identity",
    "dihedral",
    "distance",
    "distance_matrix",
    "ev_to_hartree",
    "hartree_to_ev",
    "hartree_to_kcal",
    "invert_permutation",
    "is_permutation",
    "kabsch",
    "kabsch_rmsd",
    "kcal_to_hartree",
    "kelvin_to_celsius",
    "map_numbers_complete",
    "map_numbers_to_indices",
    "mirror",
    "molecule_identity",
    "permute",
    "reaction_identity",
    "rmsd",
    "species_identity",
    "torsion_deg",
    "validate_index_range",
    "validate_permutation",
]
