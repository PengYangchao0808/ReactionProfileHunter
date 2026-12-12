"""``qc_asset.v1.json`` construction, reading and evidence validation.

The dry-run executor synthesises *deterministic* assets from the obligation's
stable cache key: the same ``job_key`` always produces the same energy, the same
frequency list, the same geometry/file hashes and the same minimal
``refinement_manifest_v1`` sidecar.  Nothing here launches a QC process; the
``files`` entries are auditable relative references, not real outputs.

Synthetic energy model
----------------------
A dry-run energy is scaled by the species atom count so that a bimolecular
reference ``E_ref = sum(nu_i * E(R_i))`` remains physically comparable to a
unimolecular TS/product::

    E = atom_count * per_atom(graph_hash) + role_offset + job_key_jitter

with ``per_atom`` approx. -37.5 hartree (derived from the graph content hash),
role offsets TS +0.050 / complex +0.020 / intermediate +0.020 /
active_species +0.010 / precursor,dipolarophile +0.005 / product -0.020 /
byproduct -0.015 hartree, and jitter < 1e-4 hartree.  Atom conservation along an
approved edge therefore cancels the per-atom term, leaving barriers/reaction
energies of a few tens of kcal/mol (well inside +/-100 kcal/mol) while the same
``job_key`` always reproduces the identical bytes.

Evidence rules enforced by :func:`validate_asset_file` follow plan section 5 /
contract section 3.2:

* a minimum must have zero imaginary frequencies, a TS exactly one target
  imaginary mode (``ts_mode_valid``);
* an IRC asset must carry both endpoints and they must be distinct chemical
  identities on the two sides of the graph step;
* energies are in hartree, file references are relative to the run directory;
* a failed higher-level attempt can never claim to supersede a usable done
  asset (``superseded`` entries must point at a done asset, never the reverse).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rph_core.v5 import contracts

# thin re-export of acp_chem_core.identity (single implementation since 2026-12-10)
from acp_chem_core.identity import asset_identity as _asset_identity

ASSET_VALIDATION_SCHEMA = "qc_asset_validation.v1"

_FILE_EXTENSIONS: dict[str, str] = {
    "input_xyz": "xyz",
    "opt_xyz": "xyz",
    "freq_out": "out",
    "sp_out": "out",
    "irc_out": "out",
    "raw_xyz": "xyz",
    "generation_manifest": "json",
    "path_xyz": "xyz",
    "path_manifest": "json",
    "log": "log",
}

_FREQUENCY_JOB_TYPES = {"frequency", "ts_opt"}
_SPECIES_BOUND_JOB_TYPES = {
    "conformer_generate",
    "conformer_search",
    "geometry_opt",
    "ts_opt",
    "frequency",
    "single_point",
    "irc",
}

#: Dry-run role offsets, in hartree, applied on top of the atom-count baseline.
ROLE_ENERGY_OFFSET: dict[str, float] = {
    "ts": 0.050,
    "complex": 0.020,
    "intermediate": 0.020,
    "active_species": 0.010,
    "precursor": 0.005,
    "dipolarophile": 0.005,
    "product": -0.020,
    "byproduct": -0.015,
    "spectator": 0.0,
}

_PER_ATOM_BASE_HARTREE = -37.5
#: Bond operations that define a *forming/breaking contact* (a TS coordinate).
#: ``change_order`` defines reaction-centre bonds but is not a forming distance.
_FORMING_EDIT_OPS = {"form", "break"}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _sequence(value: Any) -> list[Any]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        return []
    return list(value)


def _digest(job_key: str, *parts: str) -> int:
    return int(contracts.hash_json({"job_key": str(job_key), "parts": list(parts)}), 16)


def _graph_hash(obligation: Mapping[str, Any]) -> str:
    """Graph content hash as obligation provenance (never part of ``job_key``)."""

    explicit = _text(obligation.get("graph_content_hash"))
    if explicit:
        return explicit
    cache_key = _mapping(obligation.get("cache_key"))
    return _text(_mapping(cache_key.get("graph")).get("content_hash"))


def stable_energy(
    job_key: str,
    *,
    graph_hash: str = "",
    role: str = "",
    atom_count: int = 1,
    method: str | None = None,
) -> float:
    """Deterministic, molecularity-aware synthetic hartree energy."""

    per_atom_seed = int(
        contracts.hash_json({"graph": graph_hash or "unknown", "salt": "energy_per_atom"}),
        16,
    )
    per_atom = _PER_ATOM_BASE_HARTREE + (per_atom_seed % 100) / 10000.0
    offset = ROLE_ENERGY_OFFSET.get(str(role), -0.020)
    jitter = (_digest(job_key, "energy_jitter") % 100) / 1_000_000.0
    method_jitter = (
        int(
            contracts.hash_json(
                {"job_key": str(job_key), "salt": "method_jitter", "method": method or ""}
            ),
            16,
        )
        % 50
    ) / 1_000_000.0
    return round(max(1, int(atom_count)) * per_atom + offset + jitter + method_jitter, 8)


def stable_hartree(job_key: str, *, salt: str = "energy") -> float:
    """Deterministic legacy helper kept for callers/tests (atom count 1)."""

    del salt
    return stable_energy(job_key)


def stable_sha256(job_key: str, *, salt: str) -> str:
    return contracts.hash_json({"job_key": str(job_key), "salt": str(salt)})


def synthetic_frequencies(job_key: str, *, role: str, job_type: str) -> list[float]:
    """Return a deterministic frequency list with the contract's imaginary count."""

    seed = _digest(job_key, "frequencies")
    base = 80.0 + float(seed % 320)
    positives = [round(base + 37.5 * index, 2) for index in range(1, 4)]
    if str(role) == "ts" or str(job_type) == "ts_opt":
        imaginary = -round(150.0 + float(seed % 250), 2)
        return [imaginary, *positives]
    return positives


def expected_imaginary_count(role: str, job_type: str) -> int:
    if str(role) == "ts" or str(job_type) == "ts_opt":
        return 1
    return 0


def asset_id_for(job_key: str, *, attempt: int = 1) -> str:
    # thin re-export of acp_chem_core.identity (single implementation since 2026-12-10)
    return _asset_identity(job_key, attempt=attempt).asset_id


# ---------------------------------------------------------------------------
# Structural helpers
# ---------------------------------------------------------------------------


def _atom_count(obligation: Mapping[str, Any]) -> int:
    try:
        count = int(obligation.get("expected_atom_count") or 1)
    except (TypeError, ValueError):
        count = 1
    return max(1, count)


def _bond_pair(raw: Any) -> tuple[int, int] | None:
    """Parse one ``(a, b)`` pair, rejecting malformed or degenerate entries."""

    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or len(raw) < 2:
        return None
    try:
        atom_a, atom_b = int(raw[0]), int(raw[1])
    except (TypeError, ValueError):
        return None
    if atom_a == atom_b:
        return None
    return (atom_a, atom_b)


def _step_bond_edits(obligation: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    cache_key = _mapping(obligation.get("cache_key"))
    step = _mapping(cache_key.get("step"))
    return [_mapping(raw) for raw in _sequence(step.get("bond_edits"))]


def _forming_pairs(
    obligation: Mapping[str, Any],
) -> tuple[list[tuple[int, int]], str | None]:
    """Return the forming/breaking pairs and the index space they are in.

    ``"xyz"`` means every selected edit carried ``a_xyz_idx``/``b_xyz_idx`` (a
    genuinely resolved geometry pair).  ``"map_number"`` means only the 1-based
    atom-map numbers (``a``/``b``) were available: they are a **different index
    space** and must never be written under a geometry key such as
    ``forming_bonds``.  The obligation's map-space ``reaction_center_bonds`` is
    the fallback for species/edge jobs that have no per-edit declaration.
    """

    pairs: list[tuple[int, int]] = []
    all_edits = _step_bond_edits(obligation)
    edit_payloads = [
        edit for edit in all_edits if str(edit.get("op")) in _FORMING_EDIT_OPS
    ]
    if all_edits and not edit_payloads:
        # The step declares edits, but none is a forming/breaking contact (for
        # example only ``change_order``): that is not a forming distance and
        # must not fall back to the reaction-centre list.
        return [], None
    if edit_payloads:
        explicit: list[tuple[int, int]] = []
        for edit in edit_payloads:
            pair = _bond_pair((edit.get("a_xyz_idx"), edit.get("b_xyz_idx")))
            if pair is None:
                explicit = []
                break
            explicit.append(pair)
        if explicit:
            for pair in explicit:
                if pair not in pairs and (pair[1], pair[0]) not in pairs:
                    pairs.append(pair)
            return pairs, "xyz"
        for edit in edit_payloads:
            pair = _bond_pair((edit.get("a"), edit.get("b")))
            if pair is None:
                continue
            if pair not in pairs and (pair[1], pair[0]) not in pairs:
                pairs.append(pair)
        if pairs:
            return pairs, "map_number"
    for raw in _sequence(obligation.get("reaction_center_bonds")):
        pair = _bond_pair(raw)
        if pair is None:
            continue
        if pair not in pairs and (pair[1], pair[0]) not in pairs:
            pairs.append(pair)
    return pairs, ("map_number" if pairs else None)


def _reaction_center_atoms(
    obligation: Mapping[str, Any],
) -> tuple[list[int], list[int]]:
    """Bounds-check declared reaction-centre atoms; never wrap an index.

    Returns ``(atoms, dropped)``.  An atom index outside ``[0, atom_count)`` is
    dropped and reported by the caller instead of being folded back into range
    with a modulo -- a wrapped index silently points at an unrelated atom.
    """

    count = _atom_count(obligation)
    atoms: list[int] = []
    dropped: list[int] = []
    for raw in _sequence(obligation.get("reaction_center_atoms")):
        try:
            atom = int(raw)
        except (TypeError, ValueError):
            continue
        if not 0 <= atom < count:
            dropped.append(atom)
            continue
        if atom not in atoms:
            atoms.append(atom)
    if not atoms and count >= 2:
        atoms = [0, 1]
    return sorted(atoms), dropped


def _geometry_bonds(
    obligation: Mapping[str, Any], pairs: Sequence[tuple[int, int]]
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Bounds-check declared bond pairs; never wrap an index.

    Returns ``(bonds, dropped)``.  A pair with an index outside
    ``[0, atom_count)`` (or a degenerate pair) is dropped and reported by the
    caller; the old implementation silently folded it back with ``% count``.
    """

    count = _atom_count(obligation)
    bonds: list[tuple[int, int]] = []
    dropped: list[tuple[int, int]] = []
    for pair in pairs:
        atom_a, atom_b = int(pair[0]), int(pair[1])
        if not (0 <= atom_a < count and 0 <= atom_b < count) or atom_a == atom_b:
            dropped.append((atom_a, atom_b))
            continue
        # Preserve the declared direction: downstream manifest validation
        # compares the step's forming-bond pairs as ordered tuples.
        candidate = (atom_a, atom_b)
        if candidate not in bonds and (candidate[1], candidate[0]) not in bonds:
            bonds.append(candidate)
    return bonds, dropped


def _forming_evidence(
    pairs: Sequence[tuple[int, int]],
    bonds: Sequence[tuple[int, int]],
    space: str | None,
) -> dict[str, Any]:
    """Evidence keys for forming contacts, in the space they actually occupy.

    ``forming_bonds`` is a **geometry-index** key and only ever receives resolved
    XYZ pairs.  Unresolved atom-map numbers are published under
    ``forming_map_pairs`` so a reader can never mistake them for geometry
    indices.  A resolved pair that fails the atom-count bounds check is simply
    absent here (and reported separately) -- it is never translated into the
    map-number key.
    """

    if space == "xyz":
        return {"forming_bonds": [list(pair) for pair in bonds]} if bonds else {}
    if space == "map_number" and pairs:
        return {"forming_map_pairs": [list(pair) for pair in pairs]}
    return {}


def _energy_payload(obligation: Mapping[str, Any], *, status: str) -> dict[str, Any] | None:
    if status != "done":
        return None
    if _text(obligation.get("job_type")) == "conformer_generate":
        # Generation produces coordinates only.  Writing a synthetic hartree
        # here used to leak a fabricated energy into the downstream candidate
        # method set; keep the asset energy-free instead.
        return None
    options = _mapping(obligation.get("job_options"))
    method = _text(obligation.get("method")) or _text(options.get("method")) or "unspecified"
    basis = obligation.get("basis") or options.get("basis") or None
    return {
        "method": method,
        "basis": str(basis) if basis else None,
        "hartree": stable_energy(
            str(obligation["job_key"]),
            graph_hash=_graph_hash(obligation),
            role=_text(obligation.get("role")),
            atom_count=_atom_count(obligation),
            method=method,
        ),
        "reference": _text(obligation.get("reference_phase"), "gas") or "gas",
    }


def _charges(obligation: Mapping[str, Any]) -> list[float]:
    job_key = str(obligation["job_key"])
    count = _atom_count(obligation)
    seed = _digest(job_key, "charges")
    charges = [round(((seed >> (index % 32)) & 0xFF) / 255.0 - 0.5, 6) for index in range(count)]
    return charges


def _bond_orders(
    obligation: Mapping[str, Any], bonds: Sequence[tuple[int, int]]
) -> dict[str, float]:
    job_key = str(obligation["job_key"])
    orders: dict[str, float] = {}
    for index, (atom_a, atom_b) in enumerate(bonds):
        value = 0.55 + ((_digest(job_key, "bond_order", str(index)) % 90) / 100.0)
        orders[f"{atom_a}-{atom_b}"] = round(value, 4)
    return orders


def _orbitals(obligation: Mapping[str, Any]) -> dict[str, float]:
    job_key = str(obligation["job_key"])
    homo_seed = _digest(job_key, "homo")
    lumo_seed = _digest(job_key, "lumo")
    homo = -0.300 - (homo_seed % 200) / 10000.0
    gap = 0.16 + (lumo_seed % 200) / 10000.0
    lumo = homo + gap
    return {
        "homo_hartree": round(homo, 6),
        "lumo_hartree": round(lumo, 6),
        "homo_lumo_gap_hartree": round(gap, 6),
    }


def _irc_endpoints(obligation: Mapping[str, Any]) -> dict[str, Any]:
    reactants = [str(item) for item in _sequence(obligation.get("reactants"))]
    products = [str(item) for item in _sequence(obligation.get("products"))]
    return {
        "forward": products[0] if products else None,
        "reverse": reactants[0] if reactants else None,
    }


def _evidence_payload(obligation: Mapping[str, Any]) -> dict[str, Any]:
    job_type = _text(obligation.get("job_type"))
    role = _text(obligation.get("role"))
    job_key = str(obligation["job_key"])
    options = _mapping(obligation.get("job_options"))
    atom_count = _atom_count(obligation)
    pairs, pairs_space = _forming_pairs(obligation)
    geometry_pairs, dropped_bonds = _geometry_bonds(obligation, pairs)
    atoms, dropped_atoms = _reaction_center_atoms(obligation)
    bonds = list(geometry_pairs)
    if not bonds and len(atoms) >= 2:
        # Keep the synthetic reaction-centre description non-empty when every
        # declared pair was out of range; the dropped pairs are reported below.
        bonds = [(atoms[0], atoms[1])]
    forming_evidence = _forming_evidence(pairs, geometry_pairs, pairs_space)
    base_evidence: dict[str, Any] = {
        "natoms": atom_count,
        "atom_count": atom_count,
        "charges": _charges(obligation),
        "charge_model": "mulliken",
        "bond_orders": _bond_orders(obligation, bonds),
        "reaction_center_atoms": atoms,
        "reaction_center_bonds": [list(pair) for pair in bonds],
    }
    if dropped_bonds:
        # Drop-and-report: an out-of-range index is never folded back into
        # range, so it is published instead of silently aliasing another atom.
        base_evidence["dropped_out_of_range_bonds"] = [
            list(pair) for pair in dropped_bonds
        ]
    if dropped_atoms:
        base_evidence["dropped_out_of_range_atoms"] = list(dropped_atoms)
    if pairs and pairs_space:
        # Audit which index space the reaction-centre pair list is in: a
        # dry-run asset has no geometry, so ``map_number`` pairs are expected
        # and must not be mistaken for resolved XYZ indices.
        base_evidence["reaction_center_bonds_index_space"] = (
            "xyz" if pairs_space == "xyz" else "map_number"
        )
    if role == "ts" and pairs:
        # Every asset of an edge-bound TS chain records the two IRC endpoints
        # and the forming contacts, so any of them can anchor the F3 endpoint
        # evidence and carry a refinement manifest.  ``forming_bonds`` is a
        # geometry-index key; unresolved atom-map pairs live in
        # ``forming_map_pairs`` instead.
        base_evidence.update(forming_evidence)
        base_evidence["irc_endpoints"] = _irc_endpoints(obligation)
        base_evidence["endpoint_ok"] = True
        base_evidence["identity_ok"] = True
    if job_type == "conformer_generate":
        # GPU generation is geometry-only: no energy, no convergence claim.
        # ``not_executed`` keeps a dry-run generation asset from ever looking
        # like a finished real run (F2 must not read it either way).
        parameters = _mapping(options.get("parameters"))
        return {
            **base_evidence,
            "generator": {
                "engine": _text(options.get("engine")) or "avgflow",
                "model": _text(parameters.get("model")) or None,
                "target_accepted": parameters.get("target_accepted"),
                "max_raw_conformers": parameters.get("max_raw_conformers"),
                "n_accepted": 0,
                "stereo_filtered": True,
                "complete": False,
            },
            "not_executed": True,
        }
    if job_type == "frequency":
        frequencies = synthetic_frequencies(job_key, role=role, job_type=job_type)
        n_imag = sum(1 for value in frequencies if value < 0)
        evidence = {
            **base_evidence,
            "frequencies_cm1": frequencies,
            "n_imag": n_imag,
        }
        if expected_imaginary_count(role, job_type) == 1:
            evidence["ts_mode_valid"] = True
            evidence["imaginary_frequencies_cm1"] = [
                value for value in frequencies if value < 0
            ]
        return evidence
    if job_type == "irc":
        reactants = [str(item) for item in _sequence(obligation.get("reactants"))]
        products = [str(item) for item in _sequence(obligation.get("products"))]
        forward = products[0] if products else None
        reverse = reactants[0] if reactants else None
        return {
            **base_evidence,
            "irc_endpoints": {"forward": forward, "reverse": reverse},
            "endpoint_ok": True,
            "identity_ok": True,
            "directions": _text(options.get("directions"), "both") or "both",
            "max_iter": options.get("max_iter"),
        }
    if job_type == "conformer_search":
        seed = _digest(job_key, "conformers")
        n_conformers = 3 + seed % 6
        n_retained = max(1, n_conformers - seed % 3)
        # L4 keeps a 6 kcal electronic candidate window; 10 kcal was the CREST
        # era default and must not leak back in through a dry-run asset.
        window = float(options.get("energy_window_kcal") or 6.0)
        relative = [
            round(window * index / max(1, n_retained), 3) for index in range(n_retained)
        ]
        return {
            **base_evidence,
            "n_conformers": n_conformers,
            "n_retained": n_retained,
            "relative_energies_kcal": relative,
            "retention_rule": _text(
                options.get("retention_rule"),
                contracts.DEFAULT_CONFORMER_RETENTION_RULE,
            ),
            "energy_window_kcal": window,
            "deduplicate": bool(options.get("deduplicate", True)),
        }
    if job_type == "single_point":
        evidence = {
            **base_evidence,
            "converged": True,
            **_orbitals(obligation),
        }
        if obligation.get("conformer_scope"):
            evidence["conformer_scope"] = _text(obligation.get("conformer_scope"))
            evidence["per_conformer"] = True
            evidence["ranked"] = True
        return evidence
    if job_type == "ts_opt":
        frequencies = synthetic_frequencies(job_key, role=role, job_type=job_type)
        evidence = {
            **base_evidence,
            **forming_evidence,
            "optimization_converged": True,
            "ts_mode_valid": True,
            "frequencies_cm1": frequencies,
            "imaginary_frequencies_cm1": [value for value in frequencies if value < 0],
            "n_imag": sum(1 for value in frequencies if value < 0),
            "gradient_norm_hartree_per_bohr": round(
                1.0e-4 + (_digest(job_key, "gradient") % 1000) / 1.0e6, 6
            ),
            "forming_distances_angstrom": [
                round(1.70 + ((_digest(job_key, "distance", str(index)) % 500) / 1000.0), 4)
                for index in range(len(bonds))
            ],
            "center_angle_degree": round(100.0 + (_digest(job_key, "angle") % 500) / 10.0, 3),
        }
        return evidence
    if job_type == "geometry_opt":
        return {
            **base_evidence,
            **forming_evidence,
            "optimization_converged": True,
            "gradient_norm_hartree_per_bohr": round(
                1.0e-4 + (_digest(job_key, "gradient") % 1000) / 1.0e6, 6
            ),
        }
    if job_type == "peb_scan":
        return {
            **base_evidence,
            "scan_kind": job_type,
            "initial_guess_only": True,
            "points": options.get("points"),
            "stretch_end_angstrom": options.get("stretch_end_angstrom"),
        }
    if job_type == "path_scan":
        # A dry run plans the path search but never executes it; the evidence
        # keeps the same vocabulary as the real asset and the profile's
        # expected_evidence block, and the synthetic flag marks it as fabricated.
        return {
            **base_evidence,
            "scan_kind": "reverse_single_ended_gsm",
            "path_search_engine": "reverse_se_gsm",
            "path_direction": "product_to_reactants",
            "initial_guess_only": True,
            "candidate_only": True,
            "validated_ts": False,
        }
    return {**base_evidence, "converged": True}


def _files_for(obligation: Mapping[str, Any], asset_id: str) -> list[dict[str, Any]]:
    job_key = str(obligation["job_key"])
    files: list[dict[str, Any]] = []
    for artifact in _sequence(obligation.get("expected_artifacts")):
        kind = _text(_mapping(artifact).get("kind"))
        if not kind:
            continue
        extension = _FILE_EXTENSIONS.get(kind, "dat")
        name = {
            "input_xyz": "input.xyz",
            "opt_xyz": "opt.xyz",
            "freq_out": "freq.out",
            "sp_out": "sp.out",
            "irc_out": "irc.out",
            "raw_xyz": "raw.xyz",
            "generation_manifest": "generation_manifest.json",
            "path_xyz": "path.xyz",
            "path_manifest": "path_manifest.json",
            "log": "job.log",
        }.get(kind, f"{kind}.{extension}")
        relative = f"assets/{asset_id}/{name}"
        files.append(
            {
                "kind": kind,
                "path": contracts.ensure_relative_path(relative, label=f"{kind} path"),
                "sha256": stable_sha256(job_key, salt=f"file:{kind}"),
                "role": _text(_mapping(artifact).get("role")) or None,
            }
        )
    return files


# ---------------------------------------------------------------------------
# Asset construction
# ---------------------------------------------------------------------------


def build_asset(
    obligation: Mapping[str, Any],
    *,
    graph: Mapping[str, Any] | None = None,
    run_id: str | None = None,
    attempt: int = 1,
    status: str = "done",
    error: str | None = None,
    created_utc: str | None = None,
    synthetic: bool = True,
    execution_mode: str | None = None,
) -> dict[str, Any]:
    """Build one ``qc_asset.v1`` entry for ``obligation``.

    ``status`` is ``done``/``failed``/``skipped``; failed or skipped entries keep
    the failure text and never carry an energy (nothing was computed).

    ``execution_mode`` is the authoritative real-data marker (decision D-015):
    this builder only produces non-real entries -- ``dry_run`` for the synthetic
    executor and ``skeleton`` for the executable-validation path.  ``synthetic``
    stays as the derived legacy flag: ``real`` assets are built by
    :func:`rph_core.v5.planning.executor.build_real_asset`, never here.
    """

    del graph  # species/step identity is already embedded in the obligation
    job_key = str(obligation["job_key"])
    asset_id = asset_id_for(job_key, attempt=attempt)
    mode = execution_mode or ("dry_run" if synthetic else "skeleton")
    if mode == "real":
        raise contracts.ContractError(
            "build_asset() builds dry-run/skeleton entries only; real assets come "
            "from rph_core.v5.planning.executor.build_real_asset()"
        )
    if mode not in contracts.EXECUTION_MODES:
        raise contracts.ContractError(
            f"unknown execution_mode {mode!r}; expected one of "
            f"{[item for item in contracts.EXECUTION_MODES if item != 'real']}"
        )
    synthetic = mode != "real"
    units = dict(_mapping(obligation.get("units")))
    if not units:
        units = {
            "energy": contracts.UNITS["energy_hartree"],
            "distance": contracts.UNITS["distance_angstrom"],
        }
    engine = _text(obligation.get("engine")) or "unknown"
    evidence = _evidence_payload(obligation) if status == "done" else {}
    if status == "failed":
        evidence = {"error": error or "dry-run induced failure"}
    elif status == "skipped":
        evidence = {"skipped": True, "reason": error or "executor skeleton did not run"}
        if _text(obligation.get("job_type")) == "conformer_generate":
            # A skipped GPU generation has no frames and no energy; say so
            # explicitly so a reader cannot mistake it for a finished job.
            evidence["not_executed"] = True
            evidence["generator"] = {"engine": engine, "complete": False}
    asset: dict[str, Any] = {
        "asset_id": asset_id,
        "job_key": job_key,
        "obligation_id": obligation.get("obligation_id"),
        "run_id": run_id,
        "species_id": obligation.get("species_id"),
        "step_id": obligation.get("step_id"),
        "conformer_id": obligation.get("conformer_id"),
        "profile_id": obligation.get("profile_id"),
        "level": obligation.get("level"),
        "job_type": obligation.get("job_type"),
        "job_spec": obligation.get("job_spec"),
        "job_spec_options": dict(_mapping(obligation.get("job_options"))),
        "role": obligation.get("role") or "complex",
        "status": status,
        "geometry_sha256": stable_sha256(job_key, salt="geometry"),
        "engine": engine,
        "engine_version": obligation.get("engine_version"),
        "units": units,
        "files": _files_for(obligation, asset_id) if status == "done" else [],
        "energy": _energy_payload(obligation, status=status),
        "evidence": evidence,
        "execution_mode": mode,
        "synthetic": bool(synthetic),
        "error": error,
        "created_utc": created_utc or contracts.utc_now_iso(),
        "attempt": int(attempt),
        "optional": bool(obligation.get("optional", False)),
        "method_label": obligation.get("label"),
        "conformer_scope": obligation.get("conformer_scope"),
        # Identity null semantics (design section 6.5): the dry-run asset mirrors
        # the obligation, including an unresolved (null) charge/spin.  A
        # synthetic asset must not invent an electronic state.
        "charge": obligation.get("charge"),
        "multiplicity": obligation.get("multiplicity"),
    }
    return asset


_FREQUENCY_EVIDENCE_KEYS = (
    "frequencies_cm1",
    "imaginary_frequencies_cm1",
    "n_imag",
    "ts_mode_valid",
)


def _has_frequency_evidence(evidence: Mapping[str, Any]) -> bool:
    """True when the evidence carries a measured frequency block."""

    return any(key in evidence for key in _FREQUENCY_EVIDENCE_KEYS)


def select_ts_frequency_evidence(
    asset: Mapping[str, Any], sibling_assets: Sequence[Mapping[str, Any]] = ()
) -> Mapping[str, Any] | None:
    """Pick the frequency block that belongs to ``asset``'s step.

    The IRC asset is the one that carries ``irc_endpoints`` (and therefore the
    one a refinement manifest is written for), but the Hessian does not live
    there: it lives on the sibling ``ts_opt`` / ``frequency`` asset of the same
    step.  Classifying the saddle from the IRC evidence alone would report a
    ``minimum`` with zero imaginary modes for every real run.
    """

    step_id = _text(asset.get("step_id"))
    if not step_id:
        return None
    best: Mapping[str, Any] | None = None
    best_score = -1
    for candidate in sibling_assets or ():
        if _text(candidate.get("status")) != "done":
            continue
        if _text(candidate.get("role")) != "ts":
            continue
        if _text(candidate.get("step_id")) != step_id:
            continue
        evidence = _mapping(candidate.get("evidence"))
        if not _has_frequency_evidence(evidence):
            continue
        score = (
            2 * len(_sequence(evidence.get("imaginary_frequencies_cm1")))
            + len(_sequence(evidence.get("frequencies_cm1")))
            + (1 if "n_imag" in evidence else 0)
            + (1 if "ts_mode_valid" in evidence else 0)
        )
        if score > best_score:
            best, best_score = evidence, score
    return best


def _ts_classification(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """Classify the saddle from measured evidence, never by assumption.

    When no frequency block was measured at all the honest answer is
    ``unclassifiable``: calling that a ``minimum`` is a claim the evidence does
    not support, and downstream F3 validation would silently reject every such
    reaction.
    """

    imaginary = _sequence(evidence.get("imaginary_frequencies_cm1"))
    raw_count = evidence.get("n_imag")
    if raw_count is None and "imaginary_frequencies_cm1" not in evidence:
        return {"stationary_point_class": "unclassifiable", "imaginary_mode_count": None}
    try:
        count = int(raw_count) if raw_count is not None else len(imaginary)
    except (TypeError, ValueError):
        count = len(imaginary)
    mode_valid = evidence.get("ts_mode_valid")
    if count == 1 and mode_valid is not False:
        label = "valid_target_ts"
    elif count == 0:
        label = "minimum"
    else:
        label = "not_valid_target_ts"
    return {"stationary_point_class": label, "imaginary_mode_count": count}


def refinement_manifest_payload(
    asset: Mapping[str, Any],
    *,
    run_id: str | None = None,
    frequency_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build the minimal ``refinement_manifest_v1`` sidecar for a TS asset.

    The manifest is written next to the asset so downstream feature extraction
    can validate the geometry hash, theory profile and two-endpoint identity
    exactly as it would for a real S3/S4 refinement manifest.

    ``frequency_evidence`` supplies the measured Hessian when ``asset`` itself
    does not carry one -- the normal case, because the manifest rides on the
    IRC asset while the frequencies live on the sibling TS job.  Without it the
    saddle is recorded as ``unclassifiable`` instead of a fabricated minimum.

    A synthetic (dry-run) asset keeps the deterministic fabricated evidence and
    no run id, so re-running the dry-run executor stays byte-identical.  A real
    asset mirrors what the executor actually measured: the fidelity label says
    so, the run id is recorded, and the stationary-point class is derived from
    the frequency evidence instead of being asserted unconditionally.
    """

    if _text(asset.get("status")) != "done":
        return None
    if _text(asset.get("role")) != "ts":
        return None
    step_id = _text(asset.get("step_id"))
    if not step_id:
        return None
    evidence = _mapping(asset.get("evidence"))
    endpoints = _mapping(evidence.get("irc_endpoints"))
    forward = endpoints.get("forward")
    reverse = endpoints.get("reverse")
    if not forward or not reverse:
        return None
    geometry_sha256 = _text(asset.get("geometry_sha256"))
    profile_id = _text(asset.get("profile_id"))
    level = _text(asset.get("level"))
    # The Hessian is normally not on this asset (the manifest rides on the IRC
    # job); use the sibling TS job's measured block when supplied.
    mode_evidence = evidence
    if not _has_frequency_evidence(evidence) and frequency_evidence:
        fallback = _mapping(frequency_evidence)
        if _has_frequency_evidence(fallback):
            mode_evidence = fallback
    frequencies = mode_evidence.get("frequencies_cm1")
    imaginary = mode_evidence.get("imaginary_frequencies_cm1")
    synthetic = bool(asset.get("synthetic"))
    if synthetic:
        endpoint_ok, identity_ok = True, True
        irc_status = "complete"
        classification = {
            "stationary_point_class": "valid_target_ts",
            "imaginary_mode_count": len(_sequence(imaginary)),
        }
    else:
        endpoint_ok = evidence.get("endpoint_ok")
        identity_ok = evidence.get("identity_ok")
        irc_status = "complete" if (forward and reverse) else "unverified"
        if endpoint_ok is False:
            irc_status = "endpoint_mismatch"
        classification = _ts_classification(mode_evidence)
    structure = {
        "id": _text(asset.get("species_id")) or f"{step_id}_ts",
        "role": "ts",
        "kind": "ts",
        "profile_id": profile_id,
        "geometry_hash": geometry_sha256,
        "canonical_geometry_hash": geometry_sha256,
        "irc_status": irc_status,
        "irc_endpoints": {
            "forward": forward,
            "reverse": reverse,
            "endpoint_ok": endpoint_ok,
            "identity_ok": identity_ok,
        },
        "endpoint_ok": endpoint_ok,
        "identity_status": (
            "ok" if identity_ok else ("unknown" if identity_ok is None else "mismatch")
        ),
        "ts_classification": classification,
        "level": level,
        "method": _text(_mapping(asset.get("energy")).get("method")),
    }
    # An empty frequency list is a statement of "not measured"; omit both keys
    # rather than writing ``[]`` next to a class label.
    measured_frequencies = list(_sequence(frequencies))
    if measured_frequencies:
        structure["frequencies_cm1"] = measured_frequencies
        structure["canonical_frequencies_cm1"] = measured_frequencies
    measured_imaginary = list(_sequence(imaginary))
    if measured_imaginary:
        structure["imaginary_frequencies_cm1"] = measured_imaginary
    # A manifest's ``forming_bonds`` is a geometry-index key too: only write it
    # when the evidence genuinely resolved XYZ pairs, never atom-map numbers.
    forming_bonds = [
        [int(pair[0]), int(pair[1])]
        for pair in _sequence(evidence.get("forming_bonds"))
        if isinstance(pair, Sequence)
        and not isinstance(pair, (str, bytes))
        and len(pair) >= 2
    ]
    if forming_bonds:
        structure["forming_bonds"] = forming_bonds
    return {
        "schema_version": "refinement_manifest_v1",
        "stage": level,
        "fidelity": "v5_stage1_dry_run" if synthetic else "v5_stage1_real",
        "profile_id": profile_id,
        "run_id": None if synthetic else (run_id or asset.get("run_id")),
        "structures": [structure],
    }


def attach_refinement_manifest(
    asset: dict[str, Any],
    *,
    out_dir: Path,
    run_id: str | None = None,
    sibling_assets: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Write the asset's minimal refinement manifest and record its relative path.

    ``sibling_assets`` lets the writer bridge the measured Hessian from the
    same step's ``ts_opt`` / ``frequency`` asset onto the IRC asset that owns
    the endpoints; without it the saddle would be classified from evidence that
    never carried a frequency block.
    """

    payload = refinement_manifest_payload(
        asset,
        run_id=run_id,
        frequency_evidence=select_ts_frequency_evidence(asset, sibling_assets),
    )
    if payload is None:
        return None
    asset_id = _text(asset.get("asset_id"))
    relative = f"assets/{asset_id}/refinement_manifest.v1.json"
    path = Path(out_dir) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    contracts.write_json(path, payload)
    evidence = dict(_mapping(asset.get("evidence")))
    evidence["refinement_manifest"] = relative
    asset["evidence"] = evidence
    files = [dict(_mapping(item)) for item in _sequence(asset.get("files"))]
    entry: dict[str, Any] = {
        "kind": "refinement_manifest",
        "path": contracts.ensure_relative_path(relative, label="refinement manifest path"),
        "sha256": contracts.sha256_file(path),
    }
    if contracts.execution_mode_of(asset) == "real":
        # Rule A2: every file of a real asset declares the full artifact record.
        entry.update(
            {
                "artifact_ref": f"{asset_id}:{Path(relative).name}",
                "size_bytes": int(path.stat().st_size),
                "mime_type": contracts.mime_type_for(relative),
                "role": "manifest",
            }
        )
    files.append(entry)
    asset["files"] = files
    return relative


def build_asset_file(
    *,
    run_id: str,
    profile_id: str,
    graph_id: str | None,
    assets: Sequence[Mapping[str, Any]],
    level: str | None = None,
    units: Mapping[str, Any] | None = None,
    created_utc: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": contracts.SCHEMA_QC_ASSET,
        "run_id": run_id,
        "profile_id": profile_id,
        "graph_id": graph_id,
        "level": level,
        "units": dict(units or {}),
        "created_utc": created_utc or contracts.utc_now_iso(),
        "assets": [dict(asset) for asset in assets],
    }


def read_asset_file(path: Path) -> dict[str, Any]:
    """Read + structurally validate ``qc_asset.v1.json``."""

    payload = contracts.read_json_mapping(Path(path))
    contracts.validate_qc_asset(payload)
    return payload


# ---------------------------------------------------------------------------
# Evidence validation
# ---------------------------------------------------------------------------


def _error(errors: list[dict[str, Any]], code: str, asset_id: Any, message: str) -> None:
    errors.append({"code": code, "asset_id": asset_id, "message": message})


def _warning(warnings: list[dict[str, Any]], code: str, asset_id: Any, message: str) -> None:
    warnings.append({"code": code, "asset_id": asset_id, "message": message})


def _graph_index(graph: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(graph, Mapping):
        return {}
    return {
        "species": {
            _text(_mapping(item).get("species_id"))
            for item in _sequence(graph.get("species"))
        },
        "steps": {
            _text(_mapping(item).get("step_id")): dict(_mapping(item))
            for item in _sequence(graph.get("steps"))
        },
        "pathways": {
            _text(_mapping(item).get("pathway_id"))
            for item in _sequence(graph.get("pathways"))
        },
    }


def _numbers(values: Any) -> list[float] | None:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return None
    numbers: list[float] = []
    for value in values:
        if isinstance(value, bool):
            return None
        try:
            numbers.append(float(value))
        except (TypeError, ValueError):
            return None
    return numbers


def _validate_irc(
    asset: Mapping[str, Any],
    *,
    index: Mapping[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    asset_id = asset.get("asset_id")
    evidence = _mapping(asset.get("evidence"))
    endpoints = _mapping(evidence.get("irc_endpoints"))
    forward = _text(endpoints.get("forward"))
    reverse = _text(endpoints.get("reverse"))
    if not forward or not reverse:
        _error(errors, "irc_endpoints_missing", asset_id, "IRC asset must record forward and reverse endpoints")
        return
    if forward == reverse:
        _error(errors, "irc_endpoints_identical", asset_id, "IRC endpoints must be distinct chemical identities")
        return
    if evidence.get("endpoint_ok") is not True:
        _error(errors, "irc_endpoint_not_ok", asset_id, "IRC evidence.endpoint_ok must be true")
    if evidence.get("identity_ok") is not True:
        _error(errors, "irc_identity_not_ok", asset_id, "IRC evidence.identity_ok must be true")
    steps = index.get("steps") or {}
    step = steps.get(str(asset.get("step_id")))
    if not isinstance(step, Mapping):
        return
    reactants = {str(item) for item in _sequence(step.get("reactants"))}
    products = {str(item) for item in _sequence(step.get("products"))}

    forward_side = _endpoint_side(forward, products, label="products") or _endpoint_side(
        forward, reactants, label="reactants"
    )
    reverse_side = _endpoint_side(reverse, products, label="products") or _endpoint_side(
        reverse, reactants, label="reactants"
    )
    if forward_side is None or reverse_side is None or forward_side == reverse_side:
        _error(
            errors,
            "irc_endpoint_identity_mismatch",
            asset_id,
            f"IRC endpoints {forward!r}/{reverse!r} do not connect the step's reactants "
            f"{sorted(reactants)} and products {sorted(products)}",
        )


def _endpoint_side(value: str, side: set[str], *, label: str) -> str | None:
    """Side label for an IRC endpoint id.

    A single species id counts when it belongs to the side (the historical
    behaviour); a multi-reactant step may additionally record the whole side as
    a combined ``a+b`` id, which also has to be a subset of that side.
    """

    parts = {part for part in str(value).split("+") if part}
    return label if parts and parts <= side else None


def _validate_frequencies(
    asset: Mapping[str, Any],
    *,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    if str(asset.get("status")) != "done":
        return
    job_type = str(asset.get("job_type"))
    if job_type not in _FREQUENCY_JOB_TYPES:
        return
    asset_id = asset.get("asset_id")
    evidence = _mapping(asset.get("evidence"))
    frequencies = _numbers(evidence.get("frequencies_cm1"))
    if frequencies is None or not frequencies:
        _error(errors, "missing_frequencies", asset_id, "frequency/ts_opt asset has no frequencies_cm1")
        return
    n_imag = sum(1 for value in frequencies if value < 0.0)
    expected = expected_imaginary_count(str(asset.get("role")), job_type)
    if n_imag != expected:
        _error(
            errors,
            "imaginary_mode_mismatch",
            asset_id,
            f"expected {expected} imaginary frequency for {asset.get('role')!r}/{job_type}, found {n_imag}",
        )
    if expected == 1 and evidence.get("ts_mode_valid") is not True:
        _error(errors, "ts_mode_invalid", asset_id, "TS asset must record evidence.ts_mode_valid=true")
    recorded = evidence.get("n_imag")
    if isinstance(recorded, (int, float)) and not isinstance(recorded, bool) and int(recorded) != n_imag:
        _warning(
            warnings,
            "evidence_n_imag_inconsistent",
            asset_id,
            f"evidence.n_imag={recorded} but {n_imag} negative frequencies were listed",
        )


def _validate_energy(
    asset: Mapping[str, Any],
    *,
    errors: list[dict[str, Any]],
) -> None:
    asset_id = asset.get("asset_id")
    units = _mapping(asset.get("units"))
    if _text(units.get("energy")) != contracts.UNITS["energy_hartree"]:
        _error(
            errors,
            "units_not_hartree",
            asset_id,
            f"asset units.energy must be {contracts.UNITS['energy_hartree']!r}, got {units.get('energy')!r}",
        )
    if _text(units.get("distance")) and _text(units.get("distance")) != contracts.UNITS["distance_angstrom"]:
        _error(
            errors,
            "units_not_angstrom",
            asset_id,
            f"asset units.distance must be {contracts.UNITS['distance_angstrom']!r}, got {units.get('distance')!r}",
        )
    energy = asset.get("energy")
    if energy is None:
        return
    if not isinstance(energy, Mapping):
        _error(errors, "energy_invalid", asset_id, "asset energy must be an object or null")
        return
    if not _text(energy.get("method")):
        _error(errors, "energy_method_missing", asset_id, "asset energy.method must be a non-empty string")
    hartree = energy.get("hartree")
    if hartree is None and str(asset.get("status")) == "done":
        _error(errors, "energy_value_missing", asset_id, "done asset must record energy.hartree")
    elif hartree is not None:
        if isinstance(hartree, bool) or not isinstance(hartree, (int, float)):
            _error(errors, "energy_value_invalid", asset_id, "energy.hartree must be a number")
        elif not math.isfinite(float(hartree)):
            _error(errors, "energy_value_invalid", asset_id, "energy.hartree must be finite")
    reference = _text(energy.get("reference"))
    if not reference:
        _error(errors, "energy_reference_missing", asset_id, "asset energy.reference must be a non-empty string")


_TS_DEPENDENT_JOB_TYPES = {"single_point", "frequency"}


def _warn_stale_ts_dependents(
    assets: Sequence[Mapping[str, Any]], warnings: list[dict[str, Any]]
) -> None:
    """Warn when a TS dependent still sits on a superseded TS geometry.

    Re-seeding a TS re-uses the chemistry job key, so the accepted ``ts_opt``
    geometry can change while the already-done ``single_point`` / ``frequency``
    assets stay ``done`` on the discarded geometry.  Their energies would
    otherwise be read as the canonical ones (2026-12 L2 batch, rows 013/052).
    """

    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        if _text(asset.get("role")) != "ts":
            continue
        step_id = _text(asset.get("step_id"))
        if not step_id:
            continue
        groups.setdefault((_text(asset.get("level")), step_id), []).append(asset)
    for (level, step_id), group in groups.items():
        accepted_candidates = [
            asset
            for asset in group
            if _text(asset.get("job_type")) == "ts_opt"
            and _text(asset.get("status")) == "done"
            and asset.get("synthetic") is False
        ]
        if not accepted_candidates:
            continue
        accepted = max(
            accepted_candidates, key=lambda item: int(item.get("attempt") or 0)
        )
        accepted_geometry = _text(accepted.get("geometry_sha256"))
        if not accepted_geometry:
            continue
        for asset in group:
            if _text(asset.get("status")) != "done":
                continue
            # Only assets explicitly marked as real take part; an old
            # synthetic asset without the marker must not raise this.
            if asset.get("synthetic") is not False:
                continue
            job_type = _text(asset.get("job_type"))
            if job_type not in _TS_DEPENDENT_JOB_TYPES:
                continue
            geometry = _text(asset.get("geometry_sha256"))
            if geometry == accepted_geometry:
                continue
            warnings.append(
                {
                    "code": "stale_ts_dependent_geometry",
                    "asset_id": _text(asset.get("asset_id")),
                    "message": (
                        f"{job_type} asset geometry {geometry[:12]} does not match the accepted "
                        f"ts_opt {_text(accepted.get('asset_id'))!r} geometry {accepted_geometry[:12]} "
                        f"for level {level} step {step_id!r}; its energy must not back a canonical label"
                    ),
                }
            )


def validate_asset_file(
    asset_file: Mapping[str, Any],
    graph: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a parsed ``qc_asset.v1`` payload and return a detailed report."""

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if not isinstance(asset_file, Mapping):
        return {
            "schema_version": ASSET_VALIDATION_SCHEMA,
            "ok": False,
            "checked": 0,
            "errors": [{"code": "not_a_mapping", "asset_id": None, "message": "asset file must be an object"}],
            "warnings": [],
            "summary": {},
        }
    try:
        contracts.validate_qc_asset(asset_file)
    except contracts.ContractError as exc:
        _error(errors, "contract", None, str(exc))
    assets = _sequence(asset_file.get("assets"))
    index = _graph_index(graph)
    assets_by_id: dict[str, Mapping[str, Any]] = {}
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        asset_id = _text(asset.get("asset_id"))
        if asset_id:
            assets_by_id[asset_id] = asset
    seen_targets: set[tuple[str, ...]] = set()
    summary: dict[str, int] = {"total": len(assets), "done": 0, "failed": 0, "missing": 0, "superseded": 0, "skipped": 0}
    for asset in assets:
        if not isinstance(asset, Mapping):
            _error(errors, "asset_not_mapping", None, "asset entry must be an object")
            continue
        status = _text(asset.get("status"))
        if status in summary:
            summary[status] += 1
        asset_id = asset.get("asset_id")
        job_type = _text(asset.get("job_type"))
        evidence = _mapping(asset.get("evidence"))

        # Units / energy.
        _validate_energy(asset, errors=errors)

        # Relative file references.
        for entry in _sequence(asset.get("files")):
            if not isinstance(entry, Mapping):
                _error(errors, "file_entry_invalid", asset_id, "files entries must be objects")
                continue
            try:
                contracts.ensure_relative_path(
                    _mapping(entry).get("path"),
                    label=f"asset[{asset_id}].files.path",
                )
            except contracts.ContractError as exc:
                _error(errors, "file_path_invalid", asset_id, str(exc))

        # Frequency / TS evidence.
        _validate_frequencies(asset, errors=errors, warnings=warnings)

        # IRC endpoints.
        if job_type == "irc" and status == "done":
            _validate_irc(asset, index=index, errors=errors)

        # Species/step/pathway references against the graph.
        if index:
            species_id = _text(asset.get("species_id"))
            step_id = _text(asset.get("step_id"))
            if species_id:
                if species_id not in index.get("species", set()):
                    _error(errors, "unknown_species", asset_id, f"species_id {species_id!r} is not in the graph")
            elif job_type in _SPECIES_BOUND_JOB_TYPES and not step_id:
                # Step-bound TS jobs legitimately have no graph species; only an
                # unbound job must name its species.
                _error(errors, "missing_species_id", asset_id, f"{job_type} asset must record species_id")
            if step_id and step_id not in index.get("steps", {}):
                _error(errors, "unknown_step", asset_id, f"step_id {step_id!r} is not in the graph")
            pathway_id = _text(asset.get("pathway_id"))
            if pathway_id and pathway_id not in index.get("pathways", set()):
                _error(errors, "unknown_pathway", asset_id, f"pathway_id {pathway_id!r} is not in the graph")

        # Superseded bookkeeping: a superseded asset must name a usable done asset.
        if status == "superseded":
            target = _text(evidence.get("superseded_by") or asset.get("superseded_by"))
            target_asset = assets_by_id.get(target)
            if target_asset is None:
                _error(
                    errors,
                    "superseded_target_missing",
                    asset_id,
                    "superseded asset must reference an existing done asset via evidence.superseded_by",
                )
            elif _text(target_asset.get("status")) != "done":
                _error(
                    errors,
                    "superseded_target_not_usable",
                    asset_id,
                    f"superseded_by target {target!r} is {target_asset.get('status')!r}, expected 'done'",
                )

        # A failed higher-level attempt must not claim to replace usable output.
        if status == "failed":
            for reference_key in ("supersedes", "replaces_asset_id", "superseded_by"):
                target = _text(evidence.get(reference_key) or asset.get(reference_key))
                if not target:
                    continue
                target_asset = assets_by_id.get(target)
                if target_asset is not None and _text(target_asset.get("status")) == "done":
                    _error(
                        errors,
                        "failed_asset_would_override_usable",
                        asset_id,
                        f"failed asset may not replace usable done asset {target!r}",
                    )

        # One usable result per (level, species, step, job type, job spec).
        if status == "done":
            target_key = (
                _text(asset.get("level")),
                _text(asset.get("species_id")),
                _text(asset.get("step_id")),
                job_type,
                _text(asset.get("job_spec")),
            )
            if target_key in seen_targets:
                _error(
                    errors,
                    "duplicate_done_asset",
                    asset_id,
                    f"duplicate done asset for level/species/step/job_type/job_spec {target_key!r}",
                )
            seen_targets.add(target_key)

    _warn_stale_ts_dependents(assets, warnings)

    return {
        "schema_version": ASSET_VALIDATION_SCHEMA,
        "ok": not errors,
        "checked": len(assets),
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }


__all__ = [
    "ASSET_VALIDATION_SCHEMA",
    "ROLE_ENERGY_OFFSET",
    "asset_id_for",
    "attach_refinement_manifest",
    "build_asset",
    "build_asset_file",
    "expected_imaginary_count",
    "read_asset_file",
    "refinement_manifest_payload",
    "stable_energy",
    "stable_hartree",
    "stable_sha256",
    "synthetic_frequencies",
    "validate_asset_file",
]
