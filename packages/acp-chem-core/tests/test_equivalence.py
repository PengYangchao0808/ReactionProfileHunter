"""Characterisation tests: the EXISTING RPH function versus the kernel function.

Every moved function is called side by side with its source on the same
deterministic inputs.  Verbatim code must agree bitwise (``==`` on floats, dict
equality, byte equality); where the kernel differs on purpose the difference is
named in a dedicated test and in the ledger.

These tests import the existing packages.  They are **skipped with a visible
reason** when the RPH checkout is not importable; in this checkout they run.
"""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem, RDLogger

pytest.importorskip(
    "rph_core",
    reason="rph_core is not importable: characterisation needs the RPH checkout",
)

from rph_core.steps.conformer_search import torsion_signature  # noqa: E402
from rph_core.utils import artifact_reconciler  # noqa: E402
from rph_core.utils import constants as rph_constants  # noqa: E402
from rph_core.utils import geometry_tools  # noqa: E402
from rph_core.utils import molecule_utils as rph_molecule_utils  # noqa: E402
from rph_core.utils import reaction_identity as rph_reaction_identity  # noqa: E402
from rph_core.v5 import contracts  # noqa: E402
from rph_core.v5.mechanism import checks  # noqa: E402
from rph_core.v5.mechanism.minimal import acp_snapshot  # noqa: E402
from rph_core.v5.mechanism.minimal import molecule as minimal_molecule  # noqa: E402
from rph_core.v5.mechanism.minimal import models as minimal_models  # noqa: E402
from rph_core.v5.planning import assets as planning_assets  # noqa: E402
from rph_core.v5.planning import geometry as planning_geometry  # noqa: E402
from rph_core.v5.planning import integrity as planning_integrity  # noqa: E402
from rph_core.v5.planning import obligations as planning_obligations  # noqa: E402

from acp_chem_core import atom_uid as au  # noqa: E402
from acp_chem_core import geometry as geo  # noqa: E402
from acp_chem_core import identity as idm  # noqa: E402
from acp_chem_core import mapping as am  # noqa: E402
from acp_chem_core import units  # noqa: E402
from acp_chem_core.topology import embedding as emb  # noqa: E402
from acp_chem_core.topology import species as ts  # noqa: E402

RDLogger.DisableLog("rdApp.*")

RNG = np.random.default_rng(20261210)
PLANAR = np.array([[0.0, 0.0, 0.0], [1.4, 0.0, 0.0], [1.4, 1.4, 0.0], [0.0, 1.4, 0.0]])
COLLINEAR = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0], [2.0, 1.0, 0.0]])
EMPTY = np.zeros((0, 3))


def random_geometries():
    return [
        EMPTY, np.zeros((1, 3)), RNG.normal(size=(2, 3)), RNG.normal(size=(3, 3)) * 2.0,
        RNG.normal(size=(7, 3)), PLANAR, COLLINEAR,
    ]


def rigid(coords, seed, shift=(3.0, -2.0, 0.5)):
    rng = np.random.default_rng(seed)
    rotation = np.linalg.qr(rng.normal(size=(3, 3)))[0]
    rotation[:, 0] *= np.linalg.det(rotation)
    return coords @ rotation.T + np.asarray(shift)


class Outcome(tuple):
    """``("returns", value)`` or ``("raises", exception type, message)``."""


def outcome(function, *args, **kwargs):
    """Run ``function`` with warnings muted and report value or exception type + message."""

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            return Outcome(("returns", function(*args, **kwargs)))
        except Exception as exc:  # noqa: BLE001 - the exception type is the result
            return Outcome(("raises", type(exc), str(exc)))


def same_exception_type(first: type, second: type) -> bool:
    """Same class, or the same-named exception of the two packages with the same direct base.

    The kernel cannot share class objects with RPH (no import allowed), so a moved
    ``ContractError(ValueError)`` / ``GeometryError(RuntimeError)`` is recognised by
    name and direct base; the message is compared separately.
    """

    if first is second:
        return True
    if (
        first.__name__ == second.__name__
        and first.__module__.startswith("acp_chem_core")
        and second.__module__.startswith("rph_")
        and issubclass(second, first)
    ):
        # Phase B (consumer migration): the migrated module kept its own exception class
        # as a subclass of the kernel's, so either name catches it.
        return True
    return (
        first.__name__ == second.__name__
        and first.__bases__[0].__name__ == second.__bases__[0].__name__
        and first.__module__.startswith("acp_chem_core")
        and second.__module__.startswith("rph_")
    )


def same_outcome(first: Outcome, second: Outcome):
    assert first[0] == second[0], f"{first} vs {second}"
    if first[0] == "raises":
        assert same_exception_type(first[1], second[1]), f"{first[1]} vs {second[1]}"
        if first[1] is not second[1]:
            # The moved code keeps the message of the original verbatim.
            assert first[2] == second[2], f"{first[2]!r} != {second[2]!r}"
        return
    value_a, value_b = first[1], second[1]
    if type(value_a) is not type(value_b) and hasattr(value_a, "__dataclass_fields__"):
        # Same dataclass shape in two packages (e.g. AtomUID): compare by field values.
        assert value_a.__dataclass_fields__.keys() == value_b.__dataclass_fields__.keys()
        for name in value_a.__dataclass_fields__:
            assert getattr(value_a, name) == getattr(value_b, name)
        return
    if isinstance(value_a, np.ndarray):
        np.testing.assert_array_equal(value_a, value_b)
    elif isinstance(value_a, float) and np.isnan(value_a):
        assert np.isnan(value_b)
    else:
        assert value_a == value_b


def source_constant(path: Path, name: str):
    """Read a module-level literal from a source file without importing it (no plotting deps)."""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if any(getattr(target, "id", None) == name for target in targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {path}")


# ===========================================================================
# geometry  (rph_core.utils.geometry_tools.GeometryUtils / kabsch_rmsd)
# ===========================================================================

GU = geometry_tools.GeometryUtils


@pytest.mark.parametrize("index", range(7))
def test_geometry_static_methods_are_bitwise_equal(index):
    coords = random_geometries()[index]
    count = len(coords)
    for i in range(count):
        for j in range(count):
            same_outcome(outcome(geo.distance, coords, i, j), outcome(GU.calculate_distance, coords, i, j))
    same_outcome(outcome(geo.distance_matrix, coords), outcome(GU.compute_distance_matrix, coords))
    for i, j, k, l in [(0, 0, 0, 0), (0, 1, 0, 1), (0, 1, 2, 3), (3, 2, 1, 0), (1, 0, 1, 0)]:
        if max(i, j, k, l) < count:
            same_outcome(outcome(geo.angle, coords, i, j, k), outcome(GU.calculate_angle, coords, i, j, k))
            same_outcome(
                outcome(geo.dihedral, coords, i, j, k, l), outcome(GU.calculate_dihedral, coords, i, j, k, l)
            )
    same_outcome(outcome(geo.rmsd, coords, coords), outcome(GU.calculate_rmsd, coords, coords))


def test_geometry_on_deterministic_perturbations():
    base = RNG.normal(size=(9, 3))
    perturbed = base + RNG.normal(scale=0.2, size=(9, 3))
    np.testing.assert_array_equal(geo.distance_matrix(base), GU.compute_distance_matrix(base))
    assert geo.rmsd(base, perturbed) == GU.calculate_rmsd(base, perturbed)
    for i, j, k, l in [(0, 1, 2, 3), (8, 6, 4, 2), (5, 3, 7, 1), (0, 4, 8, 2), (0, 3, 6, 8)]:
        assert geo.angle(base, i, j, k) == GU.calculate_angle(base, i, j, k)
        assert geo.dihedral(base, i, j, k, l) == GU.calculate_dihedral(base, i, j, k, l)
        for m in range(9):
            assert geo.distance(base, l, m) == GU.calculate_distance(base, l, m)


@pytest.mark.parametrize("index", range(7))
@pytest.mark.parametrize("kind", ["identical", "rigid", "mirrored", "perturbed"])
def test_kabsch_rmsd_is_bitwise_equal(index, kind):
    coords = random_geometries()[index]
    if kind == "identical":
        other = coords.copy()
    elif kind == "rigid":
        other = rigid(coords, seed=index)
    elif kind == "mirrored":
        other = geo.mirror(coords)
    else:
        other = coords + RNG.normal(scale=0.15, size=coords.shape)
    same_outcome(outcome(geo.kabsch_rmsd, coords, other), outcome(geometry_tools.kabsch_rmsd, coords, other))


def test_kabsch_rmsd_agrees_for_a_genuine_reflection_optimum():
    chiral = np.array([[0.0, 0, 0], [1.0, 0, 0], [0, 1.2, 0], [0, 0, 1.4], [-0.5, -0.6, -1.6]])
    mirrored = geo.mirror(rigid(chiral, 11, shift=(0, 0, 0)))
    original = geometry_tools.kabsch_rmsd(chiral, mirrored)
    assert original > 0.5
    assert geo.kabsch_rmsd(chiral, mirrored) == original                      # default = original behaviour
    assert geo.kabsch(chiral, mirrored).rmsd == original
    assert geo.kabsch_rmsd(chiral, mirrored, allow_reflection=True) < 1e-12   # the only new behaviour


def test_awkward_geometry_inputs_behave_exactly_like_the_original():
    nan = np.zeros((3, 3))
    nan[1, 1] = float("nan")
    inf = np.zeros((3, 3))
    inf[1, 1] = float("inf")
    cases = [
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, (EMPTY, EMPTY)),                 # nan + warnings
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, (np.zeros((1, 3)), np.ones((1, 3)))),  # one atom
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, (np.zeros((3, 3)), np.zeros((4, 3)))),  # mismatch
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, (np.eye(4)[:3], 2.0 * np.eye(4)[:3])),  # not (N, 3)
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, (nan, np.zeros((3, 3)))),
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, (inf, np.zeros((3, 3)))),
        (geo.kabsch_rmsd, geometry_tools.kabsch_rmsd, ([[0.0, 0, 0]], [[0.0, 0, 0]])),  # list
        (geo.rmsd, GU.calculate_rmsd, (EMPTY, EMPTY)),
        (geo.rmsd, GU.calculate_rmsd, (np.zeros((3, 3)), np.zeros((4, 3)))),
        (geo.distance, GU.calculate_distance, (np.zeros((3, 3)), 0, 5)),
        (geo.distance, GU.calculate_distance, (np.zeros((3, 3)) + [0, 0, 2.0], 0, -1)),  # negative index
        (geo.angle, GU.calculate_angle, (np.zeros((3, 3)), 0, 1, 2)),                 # 0/0 -> nan
        (geo.dihedral, GU.calculate_dihedral, (COLLINEAR, 0, 1, 2, 3)),
        (geo.distance_matrix, GU.compute_distance_matrix, (EMPTY,)),
        (geo.distance_matrix, GU.compute_distance_matrix, (np.zeros((1, 3)),)),
    ]
    for kernel, original, args in cases:
        same_outcome(outcome(kernel, *args), outcome(original, *args))
    assert outcome(geo.kabsch_rmsd, np.zeros((3, 3)), np.zeros((4, 3)))[1] is ValueError
    assert outcome(geo.kabsch_rmsd, nan, np.zeros((3, 3)))[1] is np.linalg.LinAlgError
    assert outcome(geo.kabsch_rmsd, [[0.0, 0, 0]], [[0.0, 0, 0]])[1] is AttributeError
    assert outcome(geo.distance, np.zeros((3, 3)), 0, 5)[1] is IndexError


@pytest.mark.parametrize("index", [2, 3, 4, 5])
def test_torsion_helper_is_bitwise_equal(index):
    coords = random_geometries()[index]
    for quad in [(0, 1, 2, 3), (3, 2, 1, 0), (0, 2, 1, 3)]:
        if max(quad) < len(coords):
            points = [coords[item] for item in quad]
            same_outcome(outcome(geo.torsion_deg, *points), outcome(torsion_signature._dihedral, *points))


def test_bond_perception_and_bond_pairs_are_verbatim():
    from rph_core.utils import bond_pairs, molecular_graph

    rng = np.random.default_rng(7)
    for size, symbols in ((2, ["O", "H"]), (3, ["O", "H", "H"]), (5, ["C", "C", "N", "O", "H"]), (0, [])):
        coords = np.zeros((size, 3)) if size == 0 else rng.normal(size=(size, 3)) * 1.2
        for scale in (1.25, 1.1):
            same_outcome(
                outcome(geo.bond_graph, coords, symbols, scale, 0.6),
                outcome(molecular_graph.build_bond_graph, coords, symbols, scale, 0.6),
            )
        graph = molecular_graph.build_bond_graph(coords, symbols) if size else {}
        assert geo.connected_components(graph) == molecular_graph.get_connected_components(graph)
    assert geo.COVALENT_RADII == molecular_graph.COVALENT_RADII
    for pairs in ([[3, 1], [1, 3], (2, 0)], [], [[1, 2, 3]], [[1, 1]], [("7", 2)]):
        same_outcome(outcome(am.canonicalize_bond_pairs, pairs), outcome(bond_pairs.canonicalize_bond_pairs, pairs))
    for i, j in ((3, 1), ("2", 5), (4, 4)):
        same_outcome(outcome(am.canonicalize_bond_pair, i, j), outcome(bond_pairs.canonicalize_bond_pair, i, j))


def test_documented_geometry_differences():
    # The transform-returning kabsch validates its input instead of failing later or silently.
    assert outcome(geo.kabsch, EMPTY, EMPTY)[1] is ValueError
    assert outcome(geo.kabsch, np.eye(4)[:3], np.eye(4)[:3])[1] is ValueError
    assert outcome(geo.kabsch_rmsd, EMPTY, EMPTY)[0] == "returns"           # verbatim: nan
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        assert np.isnan(geo.kabsch_rmsd(EMPTY, EMPTY))
    coords = random_geometries()[4]
    assert geo.kabsch(coords, rigid(coords, 4)).rmsd == geometry_tools.kabsch_rmsd(coords, rigid(coords, 4))


# ===========================================================================
# identity
# ===========================================================================

SPECIES_GRID = [
    ("CCO", 0, 1), ("CCO", 1, 1), ("CCO", 0, 3), ("CCO", None, None), ("CCO", None, 1), ("CCO", 0, None),
    ("C[N+](C)=N", 1, 1), ("C[C@H](N)C(=O)O", 0, 1), ("[O-][N+](=O)[O-]", -1, 1), ("C", 0, 2), ("C", None, None),
]


@pytest.mark.parametrize("smiles, charge, multiplicity", SPECIES_GRID)
def test_species_ids_and_hashes_are_byte_identical_in_both_namespaces(smiles, charge, multiplicity):
    species = idm.species_identity(smiles, charge=charge, multiplicity=multiplicity)
    assert species.id("minimal") == minimal_models.species_id_for(smiles, charge, multiplicity)
    assert species.hash("minimal") == minimal_models.species_identity_hash(smiles, charge, multiplicity)
    assert species.id("minimal") == minimal_models.make_id(
        "sp", {"smiles": smiles, "charge": charge, "multiplicity": multiplicity}
    )
    if charge is None or multiplicity is None:
        # The V5 namespace of the original cannot express null: int(None) raises TypeError.
        assert outcome(checks.identity_payload, smiles, charge, multiplicity)[1] is TypeError
        with pytest.raises(idm.ContractError):
            species.id("v5")
        return
    assert species.id("v5") == contracts.stable_id(
        "sp", checks.identity_payload(smiles, charge, multiplicity), length=12
    )
    assert species.hash("v5") == checks.species_identity_hash(smiles, charge, multiplicity)


def test_identity_int_is_the_function_three_rph_modules_duplicated():
    for value in (None, 0, 1, -2, 3, "4", 2.0, True, "x", 1.5):
        same_outcome(outcome(idm.identity_int, value), outcome(minimal_models._identity_int, value))
        same_outcome(outcome(idm.identity_int, value), outcome(planning_obligations._identity_int, value))
        same_outcome(
            outcome(idm.identity_int, value),
            # The original labels its message with the caller's label.
            outcome(minimal_molecule._declared_identity_int, value, label="charge/multiplicity"),
        )


def test_reaction_ids_and_cache_keys_are_byte_identical():
    parts = dict(
        reactant_smiles_canon="C[N+](C)=N>>c1ccccc1",
        product_smiles_canon="C1CC1",
        reaction_type=" 3+2 ",
        cyclo_mode="stepwise",
    )
    reaction = idm.reaction_identity(**parts)
    assert reaction.id() == rph_reaction_identity.generate_reaction_id(**parts)
    assert reaction.id().startswith("RXN_") and len(reaction.id()) == 12
    for signature in ("", "b97-3c|r2scan-3c"):
        assert reaction.cache_key(theory_signature=signature) == (
            rph_reaction_identity.generate_reaction_cache_key(**parts, theory_signature=signature)
        )


def test_asset_ids_are_byte_identical_for_every_attempt():
    for job_key in ("sp_x|L4|geometry_opt|1", "k", "", "ünïcode"):
        for attempt in (1, 2, 3, 15):
            assert idm.asset_identity(job_key, attempt=attempt).asset_id == planning_assets.asset_id_for(
                job_key, attempt=attempt
            )
    assert idm.asset_identity("k").asset_id == contracts.stable_id("qc", {"job_key": "k"})


def test_computation_fingerprints_are_byte_identical_including_null_identity():
    upstream = [
        {"obligation_id": "ob_b", "asset_id": "qc_2", "output_digest": "sha256:2"},
        {"obligation_id": "ob_a", "asset_id": "qc_1", "output_digest": None},
        {"asset_id": "qc_0"},
    ]
    for charge, multiplicity in [(0, 1), (None, None), (1, 3)]:
        obligation = {
            "job_key": "k", "job_type": "ts_opt", "job_spec": "optts", "level": "L2", "profile_id": "p",
            "engine": "orca", "engine_version": "6.0.1", "charge": charge, "multiplicity": multiplicity,
            "job_options": {"method": "r2scan-3c", "solvent": None},
        }
        for digest in ("c" * 64, None, ""):
            assert idm.computation_fingerprint(
                obligation, input_geometry_sha256=digest, upstream_assets=upstream
            ) == planning_integrity.input_fingerprint_from_sha256(
                obligation, input_geometry_sha256=digest, upstream_assets=upstream
            )
        assert idm.computation_fingerprint_payload(
            obligation, input_geometry_sha256="c" * 64, upstream_assets=upstream
        ) == planning_integrity.input_fingerprint_payload(
            obligation, input_geometry_sha256="c" * 64, upstream_assets=upstream
        )
    assert idm.INPUT_FINGERPRINT_SCHEMA == planning_integrity.INPUT_FINGERPRINT_SCHEMA
    built = idm.computation_identity({"job_key": "k", "charge": None}, input_geometry_sha256="c" * 64)
    assert built.fingerprint == planning_integrity.input_fingerprint_from_sha256(
        {"job_key": "k", "charge": None}, input_geometry_sha256="c" * 64
    )


def test_canonical_hashing_is_byte_identical():
    payloads = [
        {"smiles": "CCO", "charge": 0, "multiplicity": 1},
        {"a": 0.1 + 0.2, "b": (1, 2), "c": None, "d": {"é": "ü"}},
        {"a": 0.30000000001, "b": [3, 2, 1]},
        [],
        "text",
        7,
    ]
    from acp_chem_core._canonical import canonical_json, normalize_payload

    for payload in payloads:
        assert idm.hash_json(payload) == contracts.hash_json(payload)
        assert idm.hash_json(payload, length=8) == contracts.hash_json(payload, length=8)
        assert idm.stable_id("sp", payload) == contracts.stable_id("sp", payload)
        assert idm.stable_id("qc", payload, length=16) == contracts.stable_id("qc", payload, length=16)
        assert canonical_json(payload) == contracts.canonical_json(payload)
        assert normalize_payload(payload) == contracts.normalize_payload(payload)
    kernel_error = outcome(canonical_json, {"x": float("nan")})
    original_error = outcome(contracts.canonical_json, {"x": float("nan")})
    assert same_exception_type(kernel_error[1], original_error[1]) and kernel_error[2] == original_error[2]


def test_atom_uid_type_and_species_atom_uids_are_byte_identical():
    for species_id, index in (("sp_0123456789ab", 0), ("sp_x", 17)):
        kernel, original = au.atom_uid(species_id, index), minimal_models.atom_uid(species_id, index)
        assert str(kernel) == str(original)
        assert (kernel.species_id, kernel.atom_index) == (original.species_id, original.atom_index)
    for text in ("sp_x:3", "sp_x:-1", "sp_x:x", "sp:3:4", "nocolon", ""):
        # Values and exception types/messages, incl. the legacy "last colon" quirk of "sp:3:4".
        same_outcome(outcome(au.AtomUID.parse, text), outcome(minimal_models.AtomUID.parse, text))
    payload = ts.build_species("CCO", "precursor", charge=None, multiplicity=None)
    original = minimal_molecule.build_species("CCO", "precursor", declared_charge=None, declared_multiplicity=None)
    assert payload["atom_uids"] == original["atom_uids"]


# ===========================================================================
# units
# ===========================================================================

UTILS_DIR = Path(rph_constants.__file__).resolve().parent
REPO_ROOT = UTILS_DIR.parents[1]


def test_constants_are_the_existing_values_and_every_discrepancy_is_kept():
    assert units.HARTREE_TO_EV == rph_constants.HARTREE_TO_EV
    assert units.HARTREE_TO_KCAL == rph_constants.HARTREE_TO_KCAL
    assert units.BOHR_TO_ANGSTROM == rph_constants.BOHR_TO_ANGSTROM
    assert units.R_KCAL_MOL_K == rph_constants.R_KCAL_MOL_K
    assert units.R_J_MOL_K == rph_constants.R_J_MOL_K
    assert units.DEFAULT_TEMPERATURE_K == rph_constants.DEFAULT_TEMPERATURE_K
    step2 = UTILS_DIR.parent / "steps" / "step2_retro"
    # Disagreeing hartree->kcal literals (read from source text: 627.509 in six modules).
    for path in (
        step2 / "path_profile.py", step2 / "scan_trajectory.py", UTILS_DIR / "s2_profile_figures.py",
        UTILS_DIR / "scan_profile_plotter.py",
    ):
        assert source_constant(path, "HARTREE_TO_KCAL") == units.HARTREE_TO_KCAL_LEGACY_S2
    for path in (UTILS_DIR / "irc_trajectory.py", UTILS_DIR / "identity.py"):
        assert source_constant(path, "_KCAL_PER_HARTREE") == units.HARTREE_TO_KCAL_LEGACY_S2
    assert (
        source_constant(UTILS_DIR.parent / "steps" / "conformer_search" / "ensemble_thermo.py", "GAS_CONSTANT_KCAL_MOL_K")
        == units.R_KCAL_MOL_K_FULL_PRECISION
    )
    # h_to_ev is a local literal inside gaussian_log_parser (not a module constant).
    parser = (UTILS_DIR / "gaussian_log_parser.py").read_text(encoding="utf-8")
    assert "h_to_ev = 27.2114" in parser
    for relative, name, expected in (
        ("scripts/backfill_s1_ensemble_energies.py", "HARTREE_TO_KCAL", units.HARTREE_TO_KCAL_LEGACY_SCRIPT),
        ("scripts/backfill_s1_ensemble_energies.py", "R_KCAL_MOL_K", units.R_KCAL_MOL_K_LEGACY_SCRIPT),
        ("rph_benchmark/confsearch/evaluate.py", "HARTREE_TO_KCAL", units.HARTREE_TO_KCAL_LEGACY_BENCHMARK),
    ):
        path = REPO_ROOT / relative
        if path.is_file():
            assert source_constant(path, name) == expected


def test_hartree_to_kcal_is_bitwise_equal_with_the_rph_features_function():
    sources = pytest.importorskip("rph_features.sources", reason="rph_features needs pandas")
    for value in (0.0, 1.0, -1.5, 0.4, 123.456, 1e-9):
        assert units.hartree_to_kcal(value) == sources.hartree_to_kcal(value)
    assert outcome(units.hartree_to_kcal, None)[1] is outcome(sources.hartree_to_kcal, None)[1]


# ===========================================================================
# topology
# ===========================================================================

SMILES_CASES = [
    "CCO", "OC(C)C", "C[N+](C)=N", "[O-][N+](=O)[O-]", "C[C@H](N)C(=O)O", "CC(N)C(=O)O",
    "[CH3:1][CH2:2][OH:3]", "c1ccccc1", "C/C=C/C", "C", "ClC(Br)(F)I", "N#CC",
]


@pytest.mark.parametrize("smiles", SMILES_CASES)
def test_species_convention_functions_are_equal(smiles):
    molecule = minimal_molecule.parse_smiles(smiles)
    assert ts.parse_smiles(smiles).GetNumAtoms() == molecule.GetNumAtoms()
    assert ts.canonical_smiles(smiles) == minimal_molecule.canonical_smiles(smiles)
    assert ts.unmapped_canonical_smiles(molecule) == minimal_molecule.strip_atom_maps(molecule)
    assert Chem.MolToSmiles(ts.strip_atom_maps(molecule)) == Chem.MolToSmiles(checks.strip_atom_maps(molecule))
    assert ts.molecule_formula(smiles) == minimal_molecule.molecule_formula(smiles)
    assert ts.formal_charge(smiles) == minimal_molecule.formal_charge(smiles)
    assert ts.is_stereo_defined(smiles) == minimal_molecule.is_stereo_defined(smiles)
    assert ts.atom_count(smiles) == minimal_molecule.atom_count(smiles)
    assert ts.atom_counts(smiles) == minimal_molecule.atom_counts(smiles)
    assert ts.hill_formula(ts.atom_counts(smiles)) == checks.hill_formula(checks.atom_counts(molecule))
    assert ts.map_number_to_index(molecule) == checks.map_number_to_index(molecule)
    assert ts.canonical_molecule_identity(smiles) == artifact_reconciler.canonical_molecule_identity(smiles)


def test_convention_functions_agree_on_invalid_and_duplicate_mapped_input():
    pairs = [
        (ts.parse_smiles, minimal_molecule.parse_smiles),
        (ts.canonical_smiles, minimal_molecule.canonical_smiles),
        (ts.molecule_formula, minimal_molecule.molecule_formula),
        (ts.formal_charge, minimal_molecule.formal_charge),
        (ts.is_stereo_defined, minimal_molecule.is_stereo_defined),
        (ts.atom_count, minimal_molecule.atom_count),
        (ts.atom_counts, minimal_molecule.atom_counts),
        (ts.canonical_molecule_identity, artifact_reconciler.canonical_molecule_identity),
    ]
    for bad in ("", "   ", "C1CC", "[C"):
        for kernel, original in pairs:
            same_outcome(outcome(kernel, bad), outcome(original, bad))
    duplicate = minimal_molecule.parse_smiles("[CH3:1][OH:1]")
    same_outcome(outcome(ts.map_number_to_index, duplicate), outcome(checks.map_number_to_index, duplicate))


def test_assign_external_maps_and_align_atom_maps_are_equal():
    species = [
        minimal_molecule.build_species(name, "precursor", declared_charge=None, declared_multiplicity=None)
        for name in ("CCO", "c1ccccc1")
    ]
    assert ts.assign_external_maps(species[0]) == minimal_molecule.assign_external_maps(species[0])
    assert ts.assign_external_maps(species) == minimal_molecule.assign_external_maps(species)
    assert ts.assign_external_maps(species, start=5) == minimal_molecule.assign_external_maps(species, start=5)
    for args in ("CCO", []):
        same_outcome(outcome(ts.assign_external_maps, args), outcome(minimal_molecule.assign_external_maps, args))
    for mapped, target in (("[CH3:1][OH:2]", "CO"), ("[CH3:2][OH:1]", "CO"), ("[CH3:1]CO", "CCO"), ("[CH3:1][NH2:2]", "CO")):
        molecule = Chem.MolFromSmiles(mapped)
        same_outcome(
            outcome(ts.align_atom_maps, molecule, target),
            outcome(minimal_molecule.align_atom_maps, molecule, target),
        )


@pytest.mark.parametrize("smiles", ["CCO", "C[N+](C)=N", "C[C@H](N)C(=O)O", "[CH3:1][CH2:2][OH:3]"])
@pytest.mark.parametrize("charge, multiplicity", [(None, None), (0, 1), (1, 1)])
def test_build_species_payloads_are_equal(smiles, charge, multiplicity):
    """Equal whenever the declaration is consistent with the structure."""
    formal = minimal_molecule.formal_charge(smiles)
    if charge is not None and charge != formal:
        charge = formal
    maps = list(range(1, minimal_molecule.atom_count(smiles) + 1)) if ":" in smiles else None
    extra = {"activation_mode": "DIRECT", "precursor_ids": ["sp_a"], "source_rows": ["r1"]}
    kernel = ts.build_species(
        smiles, "precursor", charge=charge, multiplicity=multiplicity, atom_maps=maps, **extra
    )
    original = minimal_molecule.build_species(
        smiles, "precursor", declared_charge=charge, declared_multiplicity=multiplicity, atom_maps=maps, **extra
    )
    assert kernel == original                                   # whole payload, incl. species_id / atom_uids
    plain = minimal_molecule.build_species(
        smiles, "precursor", declared_charge=charge, declared_multiplicity=multiplicity, atom_maps=maps
    )
    assert kernel["species_id"] == plain["species_id"]
    assert (kernel["charge"], kernel["multiplicity"]) == (plain["charge"], plain["multiplicity"])


def test_build_species_rejections_are_shared():
    cases = [
        {"charge": 0, "multiplicity": 1},                 # charge differs from the structure
        {"charge": 1, "multiplicity": 0},                 # multiplicity < 1
        {"charge": 0, "multiplicity": 1, "atom_maps": [1]},  # wrong number of maps
    ]
    for kwargs in cases:
        original = outcome(
            minimal_molecule.build_species, "C[N+](C)=N", "precursor",
            declared_charge=kwargs.get("charge"), declared_multiplicity=kwargs.get("multiplicity"),
            atom_maps=kwargs.get("atom_maps"),
        )
        kernel = outcome(ts.build_species, "C[N+](C)=N", "precursor", **kwargs)
        assert kernel[0] == original[0] == "raises"
        assert issubclass(kernel[1], ValueError) and issubclass(original[1], ValueError)
        assert kernel[1].__name__ == original[1].__name__ == "ContractError"
    same_outcome(
        outcome(ts.build_species, "C1CC", "precursor", charge=0, multiplicity=1),
        outcome(minimal_molecule.build_species, "C1CC", "precursor", declared_charge=0, declared_multiplicity=1),
    )


def test_build_species_documented_differences():
    # (1) The kernel never infers a state: the keywords are mandatory.
    assert minimal_molecule.build_species("C", "precursor")["multiplicity"] == 1               # legacy default
    assert minimal_molecule.build_species("C[N+](C)=N", "precursor")["charge"] == 1            # legacy inference
    assert ts.infer_species_state("C[N+](C)=N") == (1, 1)                                       # explicit, same values
    assert ts.build_species("C", "precursor", charge=None, multiplicity=None)["multiplicity"] is None
    with pytest.raises(TypeError):
        ts.build_species("C", "precursor")
    # (2) The legacy "radicals + 1" rule lives only behind an explicit function there ...
    assert acp_snapshot._species_multiplicity(None, 1) == 2
    # ... and is never applied by the kernel: an odd-electron species stays unresolved.
    assert ts.build_species("C", "precursor", charge=0, multiplicity=None)["multiplicity"] is None
    # (3) A non-integral declaration is rejected instead of truncated by int().
    assert minimal_models.species_id_for("CCO", 1.5, 1) == minimal_models.species_id_for("CCO", 1, 1)
    with pytest.raises(idm.ContractError):
        idm.species_identity("CCO", charge=1.5, multiplicity=1)
    # (4) The contract-layer role vocabulary is not re-implemented in the kernel.
    assert outcome(minimal_molecule.build_species, "CCO", "wizard", declared_charge=0, declared_multiplicity=1)[0] == (
        "raises"
    )
    assert ts.build_species("CCO", "wizard", charge=0, multiplicity=1)["role"] == "wizard"


MAPPED_SMILES = ["[CH2:1]=[CH:2][CH:3]=[O:4]", "[CH3:1][CH2:2][OH:3]", "[Cl:1][C:2]([Br:3])([F:4])[I:5]", "C"]


@pytest.mark.parametrize("mapped", MAPPED_SMILES)
def test_embedding_is_byte_identical(mapped):
    kernel, original = emb.embed_species(mapped), planning_geometry.embed_species(mapped)
    assert kernel.xyz_text == original.xyz_text
    assert dict(kernel.map_to_xyz) == dict(original.map_to_xyz)
    assert (kernel.heavy_atom_count, kernel.smiles) == (original.heavy_atom_count, original.smiles)
    assert kernel.atom_count() == original.atom_count()
    molecule = ts.parse_smiles(mapped)
    assert emb.map_to_heavy_index(molecule) == planning_geometry._map_to_heavy_index(molecule)
    assert emb.DEFAULT_SEED == planning_geometry.DEFAULT_SEED


def test_ts_guess_is_byte_identical_and_errors_match():
    reactant, product = "[CH2:1]=[CH:2][CH:3]=[CH2:4]", "[CH2:1][CH:2]=[CH:3][CH2:4]"
    for t in (0.0, 0.5, 1.0):
        kernel = emb.linear_interpolation_guess(reactant, product, t=t)
        original = planning_geometry.linear_interpolation_guess(reactant, product, t=t)
        assert kernel.xyz_text == original.xyz_text
        assert dict(kernel.map_to_xyz) == dict(original.map_to_xyz)
        assert (kernel.heavy_atom_count, kernel.smiles) == (original.heavy_atom_count, original.smiles)
    for args in (("C", "CC"), ("C1CC", "CCC"), ("[CH2:1]=[CH:2]", "[CH2:1][CH3:9]")):
        same_outcome(
            outcome(emb.linear_interpolation_guess, *args),
            outcome(planning_geometry.linear_interpolation_guess, *args),
        )
    assert issubclass(emb.GeometryError, RuntimeError) and issubclass(planning_geometry.GeometryError, RuntimeError)


def test_molecule_utils_canonicalize_smiles_is_a_third_convention_and_is_not_moved():
    """``molecule_utils.canonicalize_smiles`` removes explicit hydrogens first (V4 cache keys)."""
    assert rph_molecule_utils.canonicalize_smiles("[H]C([H])([H])O") == "CO"
    assert rph_molecule_utils.canonicalize_smiles("C1CC") is None
    assert rph_molecule_utils.canonicalize_smiles("CO") == ts.canonical_smiles("CO") == "CO"
