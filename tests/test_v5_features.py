"""Synthetic tests for the independent V5 feature package (Agent F).

Every fixture here is generated in ``tmp_path`` from **synthetic** data: fake
``qc_asset.v1.json`` entries, XYZ geometries, fchk/NBO fragments and
refinement manifests.  No real workbook, SMILES, yield, DOI or QC run is used.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.v5 import contracts
from rph_features import pairs, specs
from rph_features.api import (
    default_feature_specs,
    extract_features,
    read_feature_bundle,
    write_feature_bundle,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = Path(__file__).resolve().parent / "v5_fixtures" / "features"

PROFILE_ID = "v5_L2_r2scan3c_irc_v1"
L4_PROFILE_ID = "v5_L4_crest_gfn2_v1"
METHOD = "r2SCAN-3c"
TS_PAIRS = ((0, 4), (1, 4))
TOL = 1e-6


# ---------------------------------------------------------------------------
# Workspace builders
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _write_xyz(path: Path, atoms: list[tuple[str, float, float, float]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [str(len(atoms)), "synthetic reaction-center geometry"]
    for symbol, x, y, z in atoms:
        lines.append(f"{symbol} {x:.8f} {y:.8f} {z:.8f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _seal_asset_files(asset_list: list[dict], run: Path) -> None:
    """Add the rule-A2 ``files[]`` metadata the new-write contract requires.

    Round 3 validates *new* real assets strictly (sha256/size/mime/role), so the
    fixtures must look like what Agent C writes: hash every declared file
    relative to the run directory.
    """

    role_by_kind = {
        "opt_xyz": "optimized",
        "fchk": "output",
        "nbo": "output",
        "log": "log",
        "deck": "deck",
        "conformer_xyz": "ensemble",
    }
    for asset in asset_list:
        sealed: list[dict] = []
        for entry in asset.get("files") or []:
            item = dict(entry)
            raw = str(item.get("path") or "")
            path = Path(raw)
            resolved = path if path.is_absolute() else run / raw
            if resolved.is_file():
                data = resolved.read_bytes()
                item.setdefault("sha256", contracts.sha256_bytes(data))
                item.setdefault("size_bytes", len(data))
            item.setdefault("mime_type", contracts.mime_type_for(raw))
            item.setdefault("role", role_by_kind.get(str(item.get("kind") or ""), "output"))
            item.setdefault(
                "artifact_ref", f"qc_{asset.get('asset_id')}:{str(item.get('path') or '')}"
            )
            sealed.append(item)
        asset["files"] = sealed


def _center_atoms(
    d_first: float, d_second: float, angle_deg: float
) -> list[tuple[str, float, float, float]]:
    """8-atom synthetic geometry with reaction-center atoms 0,1,4.

    Atom 4 sits at the origin, atom 0 at distance ``d_first`` along +x, atom 1 at
    distance ``d_second`` rotated by ``angle_deg`` around atom 4.
    """

    angle = math.radians(angle_deg)
    return [
        ("C", d_first, 0.0, 0.0),
        ("C", d_second * math.cos(angle), d_second * math.sin(angle), 0.0),
        ("C", 0.0, 3.2, 0.2),
        ("C", 0.0, -3.2, -0.2),
        ("C", 0.0, 0.0, 0.0),
        ("O", 0.0, 0.0, 1.25),
        ("N", 0.0, 1.45, 1.05),
        ("H", 0.0, 0.0, -1.05),
    ]


def _graph(*, with_competitor: bool = True) -> dict:
    species: list[dict] = [
        {
            "species_id": "sp_diene",
            "role": "dipolarophile",
            "smiles": "C=CC=C",
            "formula": "C4H6",
            "charge": 0,
            "multiplicity": 1,
            "provenance": {
                "source_rows": ["row_001"],
                "reaction_center_atoms": [0, 1],
                "reaction_center_bonds": [[0, 1]],
            },
        },
        {
            "species_id": "sp_nitrone",
            "role": "active_species",
            "smiles": "C[N+]([O-])=C",
            "formula": "C2H5NO",
            "charge": 0,
            "multiplicity": 1,
            "provenance": {"reaction_center_atoms": [0, 1]},
        },
        {
            "species_id": "sp_complex",
            "role": "complex",
            "smiles": "C=CC=C.C[N+]([O-])=C",
            "formula": "C6H11NO",
            "charge": 0,
            "multiplicity": 1,
            "origin": {"precursor_species_ids": ["sp_diene", "sp_nitrone"]},
        },
        {
            "species_id": "sp_ts_main",
            "role": "ts",
            "smiles": "C=CC=C.C[N+]([O-])=C",
            "formula": "C6H11NO",
            "charge": 0,
            "multiplicity": 1,
        },
        {
            "species_id": "sp_product_main",
            "role": "product",
            "smiles": "C1CC1",
            "formula": "C6H11NO",
            "charge": 0,
            "multiplicity": 1,
        },
    ]
    steps: list[dict] = [
        {
            "step_id": "st_main",
            "pathway_id": "pw_main",
            "reactants": ["sp_diene", "sp_nitrone"],
            "products": ["sp_product_main"],
            "bond_edits": [
                {"op": "form", "a": 0, "b": 4, "order": 1.0, "a_xyz_idx": 0, "b_xyz_idx": 4},
                {"op": "form", "a": 1, "b": 4, "order": 1.0, "a_xyz_idx": 1, "b_xyz_idx": 4},
            ],
            "transition_state_id": "sp_ts_main",
            "template_rule": "nitrone_3_2_two_sigma_bonds",
            "review_status": "approved",
        }
    ]
    pathways: list[dict] = [
        {
            "pathway_id": "pw_main",
            "kind": "main",
            "product_species_id": "sp_product_main",
            "step_ids": ["st_main"],
            "source_rows": ["row_001"],
            "endpoint_basis": "explicit_product",
            "review_status": "approved",
        }
    ]
    if with_competitor:
        species.extend(
            [
                {
                    "species_id": "sp_ts_comp",
                    "role": "ts",
                    "smiles": "C=CC=C.C[N+]([O-])=C",
                    "formula": "C6H11NO",
                    "charge": 0,
                    "multiplicity": 1,
                },
                {
                    "species_id": "sp_product_comp",
                    "role": "product",
                    "smiles": "C1CO1",
                    "formula": "C6H11NO",
                    "charge": 0,
                    "multiplicity": 1,
                },
            ]
        )
        steps.append(
            {
                "step_id": "st_comp",
                "pathway_id": "pw_comp",
                "reactants": ["sp_diene", "sp_nitrone"],
                "products": ["sp_product_comp"],
                "bond_edits": [
                    {"op": "form", "a": 0, "b": 4, "order": 1.0, "a_xyz_idx": 0, "b_xyz_idx": 4},
                    {"op": "form", "a": 1, "b": 4, "order": 1.0, "a_xyz_idx": 1, "b_xyz_idx": 4},
                ],
                "transition_state_id": "sp_ts_comp",
                "template_rule": "nitrone_3_2_two_sigma_bonds",
                "review_status": "approved",
            }
        )
        pathways.append(
            {
                "pathway_id": "pw_comp",
                "kind": "competitive",
                "product_species_id": "sp_product_comp",
                "step_ids": ["st_comp"],
                "source_rows": ["row_002"],
                "endpoint_basis": "explicit_product",
                "review_status": "approved",
            }
        )
    graph: dict = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_0123456789ab",
        "revision": 1,
        "reaction_type": "[3+2]",
        "template": {"name": "nitrone_3_2", "steps": 1, "bond_edits_per_step": 2},
        "source": {"rows": ["row_001"]},
        "species": species,
        "steps": steps,
        "pathways": pathways,
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
    }
    graph["content_hash"] = "sha256:" + contracts.content_hash(graph)
    return graph


def _asset(
    asset_id: str,
    *,
    species_id: str,
    step_id: str | None = None,
    level: str = "L2",
    job_type: str = "single_point",
    role: str = "precursor",
    status: str = "done",
    profile_id: str = PROFILE_ID,
    hartree: float | None = None,
    method: str = METHOD,
    evidence: dict | None = None,
    files: list[dict] | None = None,
    geometry_sha256: str = "",
    conformer_id: str | None = None,
    reference: str = "gas",
    execution_mode: str = "real",
    observed_engine_version: str | None = "6.0",
    integrity_status: str = "verified",
    energy_kind: str = "electronic_energy",
    ensemble_scope: str | None = None,
    optimization_converged: bool | None = True,
    derivation: dict | None = None,
) -> dict:
    """Build one rule-A2-shaped ``qc_asset.v1`` entry for the extraction tests.

    Round 3 (rule A5, D-026): F only accepts ``real``, integrity-verified assets,
    so the fixtures model what Agent C now writes -- execution mode, energy
    five-tuple, engine-reported completion record and read-only integrity
    evidence.  A test may downgrade any of these fields to exercise a negative
    case.
    """

    evidence_payload = dict(evidence or {})
    if ensemble_scope is None:
        ensemble_scope = (
            "conformer_ensemble" if job_type == "conformer_search" else "single_conformer"
        )
    frequencies = evidence_payload.get("frequencies_cm1")
    n_imaginary = (
        sum(1 for value in frequencies if value < 0.0)
        if isinstance(frequencies, list)
        else int(evidence_payload.get("n_imag") or 0)
    )
    return {
        "asset_id": asset_id,
        "species_id": species_id,
        "step_id": step_id,
        "conformer_id": conformer_id,
        "profile_id": profile_id,
        "level": level,
        "job_type": job_type,
        "role": role,
        "status": status,
        "geometry_sha256": geometry_sha256,
        "engine": "orca",
        "execution_mode": execution_mode,
        "observed_engine_version": observed_engine_version,
        "synthetic": execution_mode != "real",
        "input_digest": "sha256:" + contracts.sha256_text(f"input:{asset_id}"),
        "output_digest": "sha256:" + contracts.sha256_text(f"output:{asset_id}"),
        "input_fingerprint": "sha256:" + contracts.sha256_text(f"fingerprint:{asset_id}"),
        "geometry_ref": contracts.sha256_text(f"geometry:{asset_id}"),
        "atom_order_ref": "sha256:" + contracts.sha256_text(f"atom-order:{asset_id}"),
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": optimization_converged,
            "n_imaginary": n_imaginary,
        },
        "integrity": {"status": integrity_status, "errors": []},
        "derivation": dict(derivation or {"research_mode": "predict"}),
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": list(files or []),
        "energy": {
            "value": hartree,
            "unit": "hartree",
            "kind": energy_kind,
            "model_profile_ref": profile_id,
            "reference": reference,
            "ensemble_scope": ensemble_scope,
            "method": method,
            "basis": None,
            "hartree": hartree,
        },
        "evidence": evidence_payload,
        "error": None,
        "created_utc": "2026-11-30T12:00:00Z",
    }


def _refinement_manifest(
    *,
    structure_id: str,
    geometry_hash: str,
    profile_id: str = PROFILE_ID,
    irc_status: str = "complete",
    endpoint_ok: bool = True,
    identity_status: str = "role_matched",
    stationary_class: str = "valid_target_ts",
    frequencies: tuple[float, ...] = (-350.0, 120.0, 150.0),
    forming_bonds: tuple[tuple[int, int], ...] = TS_PAIRS,
) -> dict:
    return {
        "schema_version": "refinement_manifest_v1",
        "stage": "S3",
        "fidelity": "low",
        "profile_id": profile_id,
        "run_id": "v5-test-run",
        "structures": [
            {
                "id": structure_id,
                "role": "ts",
                "kind": "ts",
                "geometry_hash": geometry_hash,
                "opt_energy_hartree": -499.6,
                "sp_energy_hartree": -499.6,
                "frequencies_cm1": list(frequencies),
                "canonical_frequencies_cm1": list(frequencies),
                "ts_classification": {
                    "stationary_point_class": stationary_class,
                    "mode_identity": "target",
                },
                "irc_status": irc_status,
                "irc_endpoints": {
                    "forward": "endpoints/forward.xyz",
                    "reverse": "endpoints/reverse.xyz",
                },
                "endpoint_ok": endpoint_ok,
                "identity_status": identity_status,
                "forming_bonds": [list(pair) for pair in forming_bonds],
                "status": "complete",
            }
        ],
        "summary": {"complete": 1},
    }


def build_workspace(
    root: Path,
    *,
    with_competitor: bool = True,
    structured_only: bool = False,
) -> dict:
    """Create a complete synthetic graph + asset workspace under ``root``."""

    run = root / "run"
    assets_dir = run / "assets"
    manifests_dir = run / "manifests"
    assets_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir.mkdir(parents=True, exist_ok=True)
    graph = _graph(with_competitor=with_competitor)
    graph_path = _write_json(root / "reaction_graph.v1.json", graph)

    ts_main_xyz = assets_dir / "sp_ts_main.xyz"
    ts_comp_xyz = assets_dir / "sp_ts_comp.xyz"
    fchk_path = assets_dir / "sp_diene.sp.fchk"
    nbo_path = assets_dir / "sp_diene.nbo"
    conformer_paths = [assets_dir / f"sp_complex_conf_{index}.xyz" for index in (1, 2, 3)]
    conformer_geometries = [(2.8, 2.9, 150.0), (3.0, 3.1, 120.0), (4.0, 4.2, 170.0)]

    if not structured_only:
        _write_xyz(ts_main_xyz, _center_atoms(1.9, 2.1, 120.0))
        _write_xyz(ts_comp_xyz, _center_atoms(1.8, 2.0, 130.0))
        shutil.copyfile(FIXTURE_DIR / "fchk_snippet.fchk", fchk_path)
        shutil.copyfile(FIXTURE_DIR / "nbo_snippet.nbo", nbo_path)
        for path, geometry in zip(conformer_paths, conformer_geometries):
            _write_xyz(path, _center_atoms(*geometry))

    def geometry_hash_of(path: Path) -> str:
        return contracts.sha256_file(path) if path.is_file() else "ab" * 32

    asset_list: list[dict] = []

    # F1 source for sp_diene: fchk (orbitals, CM5/Mulliken) + NBO output.
    if structured_only:
        diene_files: list[dict] = []
        diene_evidence = {
            "homo_hartree": -0.41,
            "lumo_hartree": 0.09,
            "charges": [-0.2, 0.1, 0.05, 0.15, -0.05, -0.05],
            "charge_model": "NBO",
            "bond_orders": [[0, 1, 1.88]],
            "multiplicity": 1,
        }
    else:
        diene_files = [
            {"kind": "fchk", "path": "assets/sp_diene.sp.fchk"},
            {"kind": "nbo", "path": "assets/sp_diene.nbo"},
        ]
        diene_evidence = {"multiplicity": 1}
    asset_list.append(
        _asset(
            "qc_sp_diene_sp",
            species_id="sp_diene",
            job_type="single_point",
            role="dipolarophile",
            hartree=-200.0,
            evidence=diene_evidence,
            files=diene_files,
        )
    )
    asset_list.append(
        _asset(
            "qc_sp_nitrone_sp",
            species_id="sp_nitrone",
            job_type="single_point",
            role="active_species",
            hartree=-300.0,
        )
    )

    # F2 conformer ensemble of the pre-reaction complex (L4, xTB energies).
    for index, (energy, geometry) in enumerate(
        zip((-100.0, -99.8, -100.2), conformer_geometries), start=1
    ):
        evidence: dict = {"multiplicity": 1}
        if structured_only:
            evidence.update(
                {
                    "forming_distances_angstrom": [geometry[0], geometry[1]],
                    "center_angle_degree": geometry[2],
                }
            )
        asset_list.append(
            _asset(
                f"qc_complex_c{index}",
                species_id="sp_complex",
                level="L4",
                job_type="conformer_search",
                role="complex",
                profile_id=L4_PROFILE_ID,
                hartree=energy,
                method="GFN2-xTB",
                conformer_id=f"conf_{index:04d}",
                evidence=evidence,
                files=[
                    {"kind": "opt_xyz", "path": f"assets/sp_complex_conf_{index}.xyz"}
                ],
            )
        )

    def _ts_asset(
        asset_id: str,
        species_id: str,
        step_id: str,
        xyz_path: Path,
        energy: float,
        extra_evidence: dict,
    ) -> dict:
        evidence = {
            "frequencies_cm1": [-350.0, 120.0, 150.0],
            "n_imag": 1,
            "irc_endpoints": {
                "forward": "endpoints/forward.xyz",
                "reverse": "endpoints/reverse.xyz",
            },
            "endpoint_ok": True,
            "ts_mode_valid": True,
            "multiplicity": 1,
        }
        evidence.update(extra_evidence)
        files = [] if structured_only else [{"kind": "opt_xyz", "path": str(xyz_path.relative_to(run))}]
        return _asset(
            asset_id,
            species_id=species_id,
            step_id=step_id,
            job_type="ts_opt",
            role="ts",
            hartree=energy,
            evidence=evidence,
            files=files,
            geometry_sha256=geometry_hash_of(xyz_path),
        )

    ts_main_evidence = (
        {"forming_distances_angstrom": [1.9, 2.1], "center_angle_degree": 120.0}
        if structured_only
        else {}
    )
    ts_main_evidence["refinement_manifest"] = "manifests/st_main.manifest.json"
    asset_list.append(
        _ts_asset(
            "qc_ts_main",
            "sp_ts_main",
            "st_main",
            ts_main_xyz,
            -499.6,
            ts_main_evidence,
        )
    )
    asset_list.append(
        _asset(
            "qc_product_main_sp",
            species_id="sp_product_main",
            job_type="single_point",
            role="product",
            hartree=-500.5,
        )
    )

    if with_competitor:
        ts_comp_evidence = (
            {"forming_distances_angstrom": [1.8, 2.0], "center_angle_degree": 130.0}
            if structured_only
            else {}
        )
        ts_comp_evidence["refinement_manifest"] = "manifests/st_comp.manifest.json"
        asset_list.append(
            _ts_asset(
                "qc_ts_comp",
                "sp_ts_comp",
                "st_comp",
                ts_comp_xyz,
                -499.2,
                ts_comp_evidence,
            )
        )
        asset_list.append(
            _asset(
                "qc_product_comp_sp",
                species_id="sp_product_comp",
                job_type="single_point",
                role="product",
                hartree=-500.1,
            )
        )

    if not structured_only:
        _write_json(
            manifests_dir / "st_main.manifest.json",
            _refinement_manifest(
                structure_id="sp_ts_main", geometry_hash=geometry_hash_of(ts_main_xyz)
            ),
        )
        if with_competitor:
            _write_json(
                manifests_dir / "st_comp.manifest.json",
                _refinement_manifest(
                    structure_id="sp_ts_comp", geometry_hash=geometry_hash_of(ts_comp_xyz)
                ),
            )

    _seal_asset_files(asset_list, run)
    assets_payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "v5-test-run",
        "profile_id": PROFILE_ID,
        "graph_id": graph["graph_id"],
        "assets": asset_list,
    }
    assets_path = _write_json(root / "qc_asset.v1.json", assets_payload)
    return {
        "root": root,
        "run": run,
        "graph": graph,
        "graph_path": graph_path,
        "assets": assets_payload,
        "assets_path": assets_path,
        "out_dir": root / "features_out",
        "ts_main_xyz": ts_main_xyz,
        "ts_comp_xyz": ts_comp_xyz,
        "manifests_dir": manifests_dir,
    }


@pytest.fixture()
def workspace(tmp_path: Path) -> dict:
    return build_workspace(tmp_path)


def build_step_ts_fallback_workspace(
    root: Path,
    *,
    with_ts: bool = True,
    ts_method: str = METHOD,
    ts_level: str = "L2",
    ts_reference: str = "gas",
    ts_hartree: float = -499.4,
) -> dict:
    """Graph **without TS species** + step-level TS asset (C's L2 layout).

    V5 graphs only carry endpoints (S0); the TS is generated by S2, so Agent C
    emits TS assets with ``species_id=null`` and a ``step_id``.  F3 must still
    compute the barrier from those assets.
    """

    species = [
        _identity_species(
            "sp_react_a",
            role="dipolarophile",
            canonical_smiles="C=CC=C",
            identity_hash="sha256:step_ts_a",
            formula="C4H6",
        ),
        _identity_species(
            "sp_react_b",
            role="active_species",
            canonical_smiles="C[N+]([O-])=C",
            identity_hash="sha256:step_ts_b",
            formula="C2H5NO",
        ),
        _identity_species(
            "sp_product",
            role="product",
            canonical_smiles="C1CC1",
            identity_hash="sha256:step_ts_p",
            formula="C6H11NO",
        ),
    ]
    steps = [
        {
            "step_id": "st_main",
            "pathway_id": "pw_main",
            "reactants": ["sp_react_a", "sp_react_b"],
            "products": ["sp_product"],
            "bond_edits": [
                {"op": "form", "a": 0, "b": 4, "order": 1.0},
                {"op": "form", "a": 1, "b": 4, "order": 1.0},
            ],
            "review_status": "approved",
        }
    ]
    pathways = [
        {
            "pathway_id": "pw_main",
            "kind": "main",
            "product_species_id": "sp_product",
            "step_ids": ["st_main"],
            "review_status": "approved",
        }
    ]
    graph: dict = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_no_ts_species",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": species,
        "steps": steps,
        "pathways": pathways,
        "source": {"rows": ["row_syn_010"]},
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
    }
    graph["content_hash"] = "sha256:" + contracts.content_hash(graph)

    assets = [
        _asset(
            "qc_react_a_sp",
            species_id="sp_react_a",
            job_type="single_point",
            role="dipolarophile",
            hartree=-200.0,
            level="L2",
        ),
        _asset(
            "qc_react_b_sp",
            species_id="sp_react_b",
            job_type="single_point",
            role="active_species",
            hartree=-300.0,
            level="L2",
        ),
        _asset(
            "qc_product_sp",
            species_id="sp_product",
            job_type="single_point",
            role="product",
            hartree=-500.5,
            level="L2",
        ),
    ]
    if with_ts:
        assets.append(
            _asset(
                "qc_ts_step",
                species_id=None,
                step_id="st_main",
                job_type="ts_opt",
                role="ts",
                level=ts_level,
                hartree=ts_hartree,
                method=ts_method,
                reference=ts_reference,
                evidence={
                    "frequencies_cm1": [-350.0, 120.0],
                    "n_imag": 1,
                    "ts_mode_valid": True,
                    "irc_endpoints": {
                        "forward": "endpoint_f",
                        "reverse": "endpoint_r",
                    },
                    "endpoint_ok": True,
                },
            )
        )
    return {
        "root": root,
        "graph": graph,
        "assets": {
            "schema_version": "qc_asset.v1",
            "run_id": "v5-step-ts-run",
            "profile_id": PROFILE_ID,
            "graph_id": graph["graph_id"],
            "assets": assets,
        },
        "run": root,
        "out_dir": root / "features_out",
    }


def _identity_species(
    species_id: str,
    *,
    role: str,
    canonical_smiles: str,
    identity_hash: str,
    formula: str,
) -> dict:
    return {
        "species_id": species_id,
        "role": role,
        "smiles": canonical_smiles,
        "canonical_smiles": canonical_smiles,
        "formula": formula,
        "charge": 0,
        "multiplicity": 1,
        "identity_hash": identity_hash,
    }


def build_identity_competition_workspace(
    root: Path, *, include_competitor: bool = True
) -> dict:
    """Workspace where the competitor duplicates reactant *identities* under new ids.

    This mirrors Agent P's behaviour: the same chemical reactant may appear in
    two pathways with different ``species_id`` values but identical
    ``identity_hash`` / ``canonical_smiles``.  F4 must pair such pathways.
    """

    species = [
        _identity_species(
            "sp_main_diene",
            role="dipolarophile",
            canonical_smiles="C=CC=C",
            identity_hash="sha256:dup_diene",
            formula="C4H6",
        ),
        _identity_species(
            "sp_main_nitrone",
            role="active_species",
            canonical_smiles="C[N+]([O-])=C",
            identity_hash="sha256:dup_nitrone",
            formula="C2H5NO",
        ),
        _identity_species(
            "sp_dup_diene",
            role="dipolarophile",
            canonical_smiles="C=CC=C",
            identity_hash="sha256:dup_diene",
            formula="C4H6",
        ),
        _identity_species(
            "sp_dup_nitrone",
            role="active_species",
            canonical_smiles="C[N+]([O-])=C",
            identity_hash="sha256:dup_nitrone",
            formula="C2H5NO",
        ),
        _identity_species(
            "sp_ts_main",
            role="ts",
            canonical_smiles="C=CC=C.C[N+]([O-])=C",
            identity_hash="sha256:ts_main",
            formula="C6H11NO",
        ),
        _identity_species(
            "sp_prod_main",
            role="product",
            canonical_smiles="C1CC1",
            identity_hash="sha256:prod_main",
            formula="C6H11NO",
        ),
    ]
    steps = [
        {
            "step_id": "st_main",
            "pathway_id": "pw_main",
            "reactants": ["sp_main_diene", "sp_main_nitrone"],
            "products": ["sp_prod_main"],
            "bond_edits": [
                {"op": "form", "a": 0, "b": 4, "order": 1.0},
                {"op": "form", "a": 1, "b": 4, "order": 1.0},
            ],
            "transition_state_id": "sp_ts_main",
            "review_status": "approved",
        }
    ]
    pathways = [
        {
            "pathway_id": "pw_main",
            "kind": "main",
            "product_species_id": "sp_prod_main",
            "step_ids": ["st_main"],
            "source_rows": ["row_syn_001"],
            "review_status": "approved",
        }
    ]
    assets = [
        _asset(
            "qc_main_diene_sp",
            species_id="sp_main_diene",
            job_type="single_point",
            role="dipolarophile",
            hartree=-200.0,
        ),
        _asset(
            "qc_main_nitrone_sp",
            species_id="sp_main_nitrone",
            job_type="single_point",
            role="active_species",
            hartree=-300.0,
        ),
        _asset(
            "qc_prod_main_sp",
            species_id="sp_prod_main",
            job_type="single_point",
            role="product",
            hartree=-500.5,
        ),
        _asset(
            "qc_ts_main",
            species_id="sp_ts_main",
            step_id="st_main",
            job_type="ts_opt",
            role="ts",
            hartree=-499.4,
            evidence={
                "frequencies_cm1": [-350.0, 120.0],
                "n_imag": 1,
                "ts_mode_valid": True,
                "irc_endpoints": {"forward": "endpoint_f", "reverse": "endpoint_r"},
                "endpoint_ok": True,
            },
        ),
    ]
    if include_competitor:
        species.extend(
            [
                _identity_species(
                    "sp_ts_comp",
                    role="ts",
                    canonical_smiles="C=CC=C.C[N+]([O-])=C",
                    identity_hash="sha256:ts_comp",
                    formula="C6H11NO",
                ),
                _identity_species(
                    "sp_prod_comp",
                    role="product",
                    canonical_smiles="C1CO1",
                    identity_hash="sha256:prod_comp",
                    formula="C6H11NO",
                ),
            ]
        )
        steps.append(
            {
                "step_id": "st_comp",
                "pathway_id": "pw_comp",
                "reactants": ["sp_dup_diene", "sp_dup_nitrone"],
                "products": ["sp_prod_comp"],
                "bond_edits": [
                    {"op": "form", "a": 0, "b": 4, "order": 1.0},
                    {"op": "form", "a": 1, "b": 4, "order": 1.0},
                ],
                "transition_state_id": "sp_ts_comp",
                "review_status": "approved",
            }
        )
        pathways.append(
            {
                "pathway_id": "pw_comp",
                "kind": "competitive",
                "product_species_id": "sp_prod_comp",
                "step_ids": ["st_comp"],
                "source_rows": ["row_syn_001"],
                "review_status": "approved",
            }
        )
        assets.extend(
            [
                _asset(
                    "qc_dup_diene_sp",
                    species_id="sp_dup_diene",
                    job_type="single_point",
                    role="dipolarophile",
                    hartree=-200.0,
                ),
                _asset(
                    "qc_dup_nitrone_sp",
                    species_id="sp_dup_nitrone",
                    job_type="single_point",
                    role="active_species",
                    hartree=-300.0,
                ),
                _asset(
                    "qc_prod_comp_sp",
                    species_id="sp_prod_comp",
                    job_type="single_point",
                    role="product",
                    hartree=-500.1,
                ),
                _asset(
                    "qc_ts_comp",
                    species_id="sp_ts_comp",
                    step_id="st_comp",
                    job_type="ts_opt",
                    role="ts",
                    hartree=-499.0,
                    evidence={
                        "frequencies_cm1": [-340.0, 130.0],
                        "n_imag": 1,
                        "ts_mode_valid": True,
                        "irc_endpoints": {"forward": "endpoint_f", "reverse": "endpoint_r"},
                        "endpoint_ok": True,
                    },
                ),
            ]
        )

    graph: dict = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_duplicated_identities",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": species,
        "steps": steps,
        "pathways": pathways,
        "source": {"rows": ["row_syn_001"]},
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
    }
    graph["content_hash"] = "sha256:" + contracts.content_hash(graph)
    return {
        "root": root,
        "graph": graph,
        "assets": {
            "schema_version": "qc_asset.v1",
            "run_id": "v5-identity-run",
            "profile_id": PROFILE_ID,
            "graph_id": graph["graph_id"],
            "assets": assets,
        },
        "run": root,
        "out_dir": root / "features_out",
    }


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------


def _row(bundle: dict, table: str, feature_id: str, **filters: object) -> pd.Series:
    frame = bundle["tables"][table]
    mask = frame["feature_id"] == feature_id
    for column, expected in filters.items():
        mask &= frame[column] == expected
    rows = frame[mask]
    assert len(rows) == 1, f"expected exactly one {table} row for {feature_id} {filters}, got {len(rows)}"
    return rows.iloc[0]


def _ok_value(bundle: dict, table: str, feature_id: str, **filters: object) -> float:
    row = _row(bundle, table, feature_id, **filters)
    assert row["status"] == "ok", f"{feature_id} is {row['status']}: {row['reason']}"
    return float(row["value"])


def _missing_reason(bundle: dict, table: str, feature_id: str, **filters: object) -> str:
    row = _row(bundle, table, feature_id, **filters)
    assert row["status"] == "missing", f"{feature_id} unexpectedly ok with value {row['value']}"
    assert row["reason"], f"{feature_id} missing without reason"
    return str(row["reason"])


def _normalized(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize parquet round-tripped list columns for frame comparison."""

    copy = frame.copy()
    copy["source_asset_ids"] = copy["source_asset_ids"].apply(
        lambda value: tuple(value) if value is not None else ()
    )
    return copy.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Schema / table contracts
# ---------------------------------------------------------------------------


def test_bundle_schema_and_exact_table_columns(workspace: dict) -> None:
    from rph_features import schema

    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert bundle["schema_version"] == contracts.SCHEMA_FEATURES_INDEX
    assert bundle["feature_version"] == "f1.3.0"
    assert bundle["profile_id"] == PROFILE_ID
    assert bundle["qc_calls"] == 0
    assert bundle["execution_modes"]["real"] > 0
    assert bundle["execution_modes"]["overall"] == "real"
    assert bundle["features_execution_mode"] == "real"
    assert bundle["provenance_file"] == schema.FILE_FEATURE_PROVENANCE
    assert set(bundle["tables"]) == {"species", "path", "pair"}
    for table, columns in schema.FEATURE_TABLE_COLUMNS_V2.items():
        frame = bundle["tables"][table]
        assert list(frame.columns) == list(columns)
        assert len(frame) > 0
        assert set(frame["status"]).issubset({"ok", "missing"})
        missing = frame[frame["status"] == "missing"]
        assert missing["reason"].notna().all()
        assert missing["value"].isna().all()
        assert set(frame["execution_mode"]).issubset(
            {"real", "dry_run", "skeleton", "mixed", "unknown"}
        )
    index = write_feature_bundle(bundle, workspace["out_dir"])
    contracts.validate_features_index(index)
    for filename in (
        contracts.FILE_SPECIES_FEATURES,
        contracts.FILE_PATH_FEATURES,
        contracts.FILE_PAIR_FEATURES,
        contracts.FILE_FEATURES_INDEX,
        schema.FILE_FEATURE_PROVENANCE,
    ):
        assert (workspace["out_dir"] / filename).is_file()
    reread = read_feature_bundle(workspace["out_dir"])
    for table in ("species", "path", "pair"):
        pd.testing.assert_frame_equal(
            _normalized(reread["tables"][table]),
            _normalized(bundle["tables"][table]),
            check_dtype=False,
        )
    assert reread["feature_provenance"]["schema_version"] == schema.SCHEMA_FEATURE_PROVENANCE
    summary = bundle["missing_summary"]
    assert summary["features_total"] == sum(len(frame) for frame in bundle["tables"].values())
    assert summary["ok_total"] + summary["missing_total"] == summary["features_total"]
    assert sum(summary["by_reason"].values()) == summary["missing_total"]


def test_all_three_tables_use_contract_units(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    allowed_units = set(contracts.UNITS.values())
    for frame in bundle["tables"].values():
        assert set(frame["unit"]).issubset(allowed_units)
    for definition in specs.feature_defs("species") + specs.feature_defs("path") + specs.feature_defs("pair"):
        assert definition["unit"] in allowed_units


# ---------------------------------------------------------------------------
# F1 electronic structure
# ---------------------------------------------------------------------------


def test_f1_homo_lumo_charge_and_bond_order_from_outputs(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    species_id = "sp_diene"
    homo = _ok_value(bundle, "species", "F1.homo_hartree", entity_id=species_id)
    lumo = _ok_value(bundle, "species", "F1.lumo_hartree", entity_id=species_id)
    gap = _ok_value(bundle, "species", "F1.homo_lumo_gap_hartree", entity_id=species_id)
    assert homo == pytest.approx(-0.4, abs=TOL)
    assert lumo == pytest.approx(0.1, abs=TOL)
    assert gap == pytest.approx(0.5, abs=TOL)

    charge = _ok_value(bundle, "species", "F1.center_charge_e", entity_id=species_id)
    assert charge == pytest.approx(-0.1, abs=TOL)
    bond_order = _ok_value(bundle, "species", "F1.center_bond_order", entity_id=species_id)
    assert bond_order == pytest.approx(1.90, abs=TOL)

    for feature_id, unit_key in (
        ("F1.homo_hartree", "energy_hartree"),
        ("F1.center_charge_e", "charge_elementary"),
        ("F1.center_bond_order", "bond_order"),
    ):
        row = _row(bundle, "species", feature_id, entity_id=species_id)
        assert row["unit"] == contracts.UNITS[unit_key]
        assert row["feature_family"] == "F1"
        assert row["level"] == "L2"
        assert list(row["source_asset_ids"]) == ["qc_sp_diene_sp"]
    assert bundle["provenance"]["reference_method"] == METHOD


@pytest.mark.parametrize("charge_model", ["Hirshfeld", "Mayer"])
def test_f1_missing_charge_output_for_unavailable_model(
    workspace: dict, charge_model: str
) -> None:
    specs_override = {"F1": {"charge_priority": [charge_model]}}
    bundle = extract_features(
        workspace["graph"],
        workspace["assets"],
        specs_override,
        work_dir=workspace["run"],
    )
    assert (
        _missing_reason(bundle, "species", "F1.center_charge_e", entity_id="sp_diene")
        == "missing_charge_output"
    )


@pytest.mark.parametrize(("charge_model", "expected"), [("CM5", -0.10), ("MULLIKEN", -0.10)])
def test_f1_charge_priority_uses_fchk_reader_models(
    workspace: dict, charge_model: str, expected: float
) -> None:
    bundle = extract_features(
        workspace["graph"],
        workspace["assets"],
        {"F1": {"charge_priority": [charge_model]}},
        work_dir=workspace["run"],
    )
    charge = _ok_value(bundle, "species", "F1.center_charge_e", entity_id="sp_diene")
    assert charge == pytest.approx(expected, abs=TOL)


def test_f1_no_asset_reason(workspace: dict) -> None:
    empty_payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "empty",
        "profile_id": PROFILE_ID,
        "assets": [],
    }
    bundle = extract_features(
        workspace["graph"], empty_payload, work_dir=workspace["run"]
    )
    assert (
        _missing_reason(bundle, "species", "F1.homo_hartree", entity_id="sp_diene")
        == "no_asset"
    )
    assert (
        _missing_reason(bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main")
        in {"missing_ts_asset", "no_asset"}
    )


def test_f1_center_charge_missing_without_center_definition(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert (
        _missing_reason(bundle, "species", "F1.center_charge_e", entity_id="sp_ts_main")
        == "no_reaction_center_definition"
    )


def test_f1_spin_channel_is_fixed_and_missing_orbitals_reported(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert (
        _missing_reason(bundle, "species", "F1.homo_hartree", entity_id="sp_nitrone")
        == "missing_homo_lumo"
    )
    payload = json.loads(json.dumps(workspace["assets"]))
    for asset in payload["assets"]:
        if asset["asset_id"] == "qc_sp_diene_sp":
            asset["evidence"]["multiplicity"] = 3
    mismatch_bundle = extract_features(
        workspace["graph"], payload, work_dir=workspace["run"]
    )
    for feature_id in (
        "F1.homo_hartree",
        "F1.center_charge_e",
        "F1.center_bond_order",
    ):
        assert (
            _missing_reason(
                mismatch_bundle, "species", feature_id, entity_id="sp_diene"
            )
            == "spin_channel_mismatch"
        )


# ---------------------------------------------------------------------------
# F2 conformer ensemble
# ---------------------------------------------------------------------------


def test_f2_ensemble_relative_energies_and_hit_ratio(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    entity = "sp_complex"
    assert _ok_value(bundle, "species", "F2.n_valid_conformers", entity_id=entity) == 3
    assert (
        _ok_value(bundle, "species", "F2.n_geometry_valid_conformers", entity_id=entity)
        == 3
    )
    assert _ok_value(bundle, "species", "F2.n_hit_conformers", entity_id=entity) == 2
    assert _ok_value(bundle, "species", "F2.hit_ratio", entity_id=entity) == pytest.approx(
        2 / 3, abs=TOL
    )
    assert _ok_value(
        bundle, "species", "F2.relative_energy_span_kcal", entity_id=entity
    ) == pytest.approx(0.4 * HARTREE_TO_KCAL, abs=1e-4)
    assert _ok_value(
        bundle, "species", "F2.relative_energy_mean_kcal", entity_id=entity
    ) == pytest.approx(0.2 * HARTREE_TO_KCAL, abs=1e-4)
    assert _ok_value(
        bundle, "species", "F2.preorganization_energy_kcal", entity_id=entity
    ) == pytest.approx(0.2 * HARTREE_TO_KCAL, abs=1e-4)
    assert _ok_value(
        bundle, "species", "F2.center_distance_min_angstrom", entity_id=entity
    ) == pytest.approx(2.8, abs=1e-3)
    assert _ok_value(
        bundle, "species", "F2.center_distance_mean_angstrom", entity_id=entity
    ) == pytest.approx((2.85 + 3.05 + 4.10) / 3.0, abs=1e-3)
    assert _ok_value(
        bundle, "species", "F2.center_angle_mean_degree", entity_id=entity
    ) == pytest.approx((150.0 + 120.0 + 170.0) / 3.0, abs=1e-3)
    row = _row(bundle, "species", "F2.preorganization_energy_kcal", entity_id=entity)
    assert row["unit"] == contracts.UNITS["relative_energy_kcal"]
    assert row["level"] == "L4"


def test_f2_zero_hits_gives_ratio_zero_and_preorg_missing(workspace: dict) -> None:
    specs_override = {"F2": {"geometry_rule": {"forming_distance_max_angstrom": 2.0}}}
    bundle = extract_features(
        workspace["graph"],
        workspace["assets"],
        specs_override,
        work_dir=workspace["run"],
    )
    entity = "sp_complex"
    assert _ok_value(bundle, "species", "F2.hit_ratio", entity_id=entity) == 0.0
    assert _ok_value(bundle, "species", "F2.n_hit_conformers", entity_id=entity) == 0
    assert (
        _missing_reason(bundle, "species", "F2.preorganization_energy_kcal", entity_id=entity)
        == "zero_hits"
    )


def test_f2_no_conformer_assets_and_zero_valid_conformers(workspace: dict) -> None:
    payload = json.loads(json.dumps(workspace["assets"]))
    payload["assets"] = [
        asset
        for asset in payload["assets"]
        if asset["job_type"] != "conformer_search"
    ]
    bundle = extract_features(workspace["graph"], payload, work_dir=workspace["run"])
    for feature_id in (
        "F2.hit_ratio",
        "F2.preorganization_energy_kcal",
        "F2.relative_energy_span_kcal",
        "F2.center_distance_min_angstrom",
    ):
        assert (
            _missing_reason(bundle, "species", feature_id, entity_id="sp_complex")
            == "no_conformer_asset"
        )

    failed_payload = json.loads(json.dumps(workspace["assets"]))
    for asset in failed_payload["assets"]:
        if asset["job_type"] == "conformer_search":
            asset["status"] = "failed"
    failed_bundle = extract_features(
        workspace["graph"], failed_payload, work_dir=workspace["run"]
    )
    # Rule A5: a failed asset may not back a feature value -- not even a count of
    # zero usable conformers.  Every F2 row degrades to the gate reason.
    for feature_id in (
        "F2.n_valid_conformers",
        "F2.hit_ratio",
        "F2.preorganization_energy_kcal",
    ):
        assert (
            _missing_reason(
                failed_bundle, "species", feature_id, entity_id="sp_complex"
            )
            == "asset_not_usable"
        )


# ---------------------------------------------------------------------------
# F3 path descriptors
# ---------------------------------------------------------------------------


def test_f3_barrier_reaction_energy_and_ts_geometry(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    barrier = _ok_value(
        bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main", pathway_id="pw_main"
    )
    assert barrier == pytest.approx(0.4 * HARTREE_TO_KCAL, abs=1e-4)
    reaction = _ok_value(
        bundle, "path", "F3.reaction_energy_kcal", entity_id="st_main", pathway_id="pw_main"
    )
    assert reaction == pytest.approx(-0.5 * HARTREE_TO_KCAL, abs=1e-4)
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_1_angstrom", entity_id="st_main"
    ) == pytest.approx(1.9, abs=1e-4)
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_2_angstrom", entity_id="st_main"
    ) == pytest.approx(2.1, abs=1e-4)
    assert _ok_value(
        bundle, "path", "F3.ts_asynchronicity_angstrom", entity_id="st_main"
    ) == pytest.approx(0.2, abs=1e-4)
    assert _ok_value(
        bundle, "path", "F3.ts_n_imaginary_frequencies", entity_id="st_main"
    ) == 1
    assert _ok_value(bundle, "path", "F3.ts_mode_valid", entity_id="st_main") == 1.0
    assert _ok_value(bundle, "path", "F3.irc_endpoint_ok", entity_id="st_main") == 1.0
    assert _ok_value(bundle, "path", "F3.pathway_step_index", entity_id="st_main") == 0
    row = _row(bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main")
    assert row["unit"] == contracts.UNITS["barrier_kcal"]
    assert "qc_ts_main" in list(row["source_asset_ids"])
    assert bundle["provenance"]["manifest_validation"]["st_main"]["status"] == "valid"


def test_f3_frequencies_prefer_the_accepted_attempt() -> None:
    """A failed/superseded attempt must not supply the TS frequency block.

    Regression: assets are ordered by level/job/asset_id, which knows nothing
    about lifecycle, so a failed attempt with a lower asset id could sort first
    and report four imaginary modes for a one-mode TS.
    """

    from rph_features import paths as feature_paths
    from rph_features import sources as feature_sources

    failed = _asset(
        "qc_0000failed",
        species_id=None,
        step_id="st_main",
        job_type="ts_opt",
        role="ts",
        status="failed",
        evidence={
            "n_imag": 4,
            "frequencies_cm1": [-225.3, -207.3, -88.3, -44.5],
            "imaginary_frequencies_cm1": [-225.3, -207.3, -88.3, -44.5],
        },
    )
    done = _asset(
        "qc_9999done",
        species_id=None,
        step_id="st_main",
        job_type="ts_opt",
        role="ts",
        status="done",
        evidence={"n_imag": 1, "frequencies_cm1": [-369.09], "imaginary_frequencies_cm1": [-369.09]},
    )
    # The resolver really does hand the failed attempt over first.
    asset_order = sorted([failed, done], key=feature_sources.asset_sort_key)
    assert asset_order[0]["asset_id"] == "qc_0000failed"

    frequencies, imaginary = feature_paths._collect_frequencies(asset_order, None)
    assert frequencies == [-369.09]
    assert imaginary == [-369.09]

    # If no accepted asset has frequency evidence, the fallback is unchanged.
    only_failed = [failed]
    frequencies, imaginary = feature_paths._collect_frequencies(only_failed, None)
    assert imaginary == [-225.3, -207.3, -88.3, -44.5]

    # The same lifecycle rule applies to the explicit mode-valid flag.
    failed["evidence"]["ts_mode_valid"] = False
    done["evidence"]["ts_mode_valid"] = True
    assert (
        feature_paths._mode_valid_flag([failed, done], None, 1, {}) is True
    )


@pytest.mark.parametrize(
    ("mutator", "expected_reason"),
    [
        ({"geometry_hash": "0" * 64}, "geometry_inconsistent"),
        ({"profile_id": "v5_some_other_profile"}, "theory_level_mismatch"),
        ({"irc_status": "incomplete"}, "endpoint_identity_mismatch"),
    ],
)
def test_f3_invalid_manifest_turns_step_missing(
    workspace: dict, mutator: dict, expected_reason: str
) -> None:
    manifest_path = workspace["manifests_dir"] / "st_main.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    structure = manifest["structures"][0]
    for key, value in mutator.items():
        if key == "profile_id":
            manifest["profile_id"] = value
        else:
            structure[key] = value
    _write_json(manifest_path, manifest)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert (
        _missing_reason(
            bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main"
        )
        == expected_reason
    )
    assert (
        _missing_reason(bundle, "path", "F3.ts_mode_valid", entity_id="st_main")
        == expected_reason
    )
    gate = bundle["provenance"]["manifest_validation"]["st_main"]
    assert gate["status"] == "invalid"
    assert gate["reason"] == expected_reason


def test_f3_barrier_from_step_ts_asset_when_graph_has_no_ts_species(
    tmp_path: Path,
) -> None:
    """V5 graphs carry endpoints only: F3 falls back to step-level TS assets."""

    workspace = build_step_ts_fallback_workspace(tmp_path)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    barrier = _ok_value(
        bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main"
    )
    assert barrier == pytest.approx(0.6 * HARTREE_TO_KCAL, abs=1e-4)
    reaction = _ok_value(
        bundle, "path", "F3.reaction_energy_kcal", entity_id="st_main"
    )
    assert reaction == pytest.approx(-0.5 * HARTREE_TO_KCAL, abs=1e-4)
    row = _row(bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main")
    assert row["level"] == "L2"
    assert row["unit"] == contracts.UNITS["barrier_kcal"]
    assert "qc_ts_step" in list(row["source_asset_ids"])
    assert _ok_value(bundle, "path", "F3.ts_mode_valid", entity_id="st_main") == 1.0
    assert _ok_value(bundle, "path", "F3.irc_endpoint_ok", entity_id="st_main") == 1.0

    evidence = bundle["provenance"]["f3_evidence"]["st_main"]
    assert evidence["ts_source"] == "step_ts_asset"
    assert evidence["ts_asset_ids"] == ["qc_ts_step"]
    assert evidence["evidence_ok"] is True
    assert evidence["manifest_status"] == "not_declared"
    assert (
        bundle["provenance"]["f3_aggregation"]["F3.delta_e_barrier_kcal"]
        == "sum_of_step_barriers"
    )


def test_f3_missing_ts_asset_when_step_has_no_ts_asset(tmp_path: Path) -> None:
    workspace = build_step_ts_fallback_workspace(tmp_path, with_ts=False)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert (
        _missing_reason(bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main")
        == "missing_ts_asset"
    )
    assert bundle["provenance"]["f3_evidence"]["st_main"]["ts_source"] == "none"


@pytest.mark.parametrize(
    ("overrides", "expected_reason"),
    [
        ({"ts_method": "wB97X-3c"}, "energy_reference_mismatch"),
        ({"ts_level": "L1"}, "energy_reference_mismatch"),
        ({"ts_reference": "solvent"}, "energy_reference_mismatch"),
    ],
)
def test_f3_step_ts_energy_reference_mismatch(
    tmp_path: Path, overrides: dict, expected_reason: str
) -> None:
    workspace = build_step_ts_fallback_workspace(tmp_path, **overrides)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert (
        _missing_reason(bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main")
        == expected_reason
    )


def test_f3_structured_dry_run_assets_need_no_files(tmp_path: Path) -> None:
    """Agent C dry-run assets: structured fields only, files need not exist."""

    workspace = build_workspace(tmp_path, structured_only=True)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    # F1 positive values from structured evidence.
    assert _ok_value(
        bundle, "species", "F1.homo_hartree", entity_id="sp_diene"
    ) == pytest.approx(-0.41, abs=TOL)
    assert _ok_value(
        bundle, "species", "F1.center_charge_e", entity_id="sp_diene"
    ) == pytest.approx(-0.1, abs=TOL)
    # F2 from structured distances/angle + energies.
    assert _ok_value(
        bundle, "species", "F2.hit_ratio", entity_id="sp_complex"
    ) == pytest.approx(2 / 3, abs=TOL)
    # F3 from structured energies and TS evidence, no readable files at all.
    assert _ok_value(
        bundle, "path", "F3.delta_e_barrier_kcal", entity_id="st_main"
    ) == pytest.approx(0.4 * HARTREE_TO_KCAL, abs=1e-4)
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_1_angstrom", entity_id="st_main"
    ) == pytest.approx(1.9, abs=1e-4)
    assert _ok_value(bundle, "path", "F3.ts_mode_valid", entity_id="st_main") == 1.0
    assert _ok_value(bundle, "path", "F3.irc_endpoint_ok", entity_id="st_main") == 1.0
    # F4 still positive from the structured energies.
    assert _ok_value(
        bundle,
        "pair",
        "F4.delta_delta_e_barrier_kcal",
        entity_id="pw_main|pw_comp",
    ) == pytest.approx(-0.4 * HARTREE_TO_KCAL, abs=1e-4)
    assert bundle["qc_calls"] == 0
    gate = bundle["provenance"]["manifest_validation"]["st_main"]
    assert gate["status"] == "unavailable"
    assert gate["reason"] == "manifest_unavailable"


# ---------------------------------------------------------------------------
# F4 competition
# ---------------------------------------------------------------------------


def test_f4_pair_delta_and_ab_swap_sign(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    pair_id = "pw_main|pw_comp"
    delta_barrier = _ok_value(
        bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id
    )
    delta_reaction = _ok_value(
        bundle, "pair", "F4.delta_delta_reaction_energy_kcal", entity_id=pair_id
    )
    assert delta_barrier == pytest.approx(-0.4 * HARTREE_TO_KCAL, abs=1e-4)
    assert delta_reaction == pytest.approx(-0.4 * HARTREE_TO_KCAL, abs=1e-4)
    row = _row(bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id)
    assert row["pathway_a"] == "pw_main"
    assert row["pathway_b"] == "pw_comp"
    assert row["unit"] == contracts.UNITS["barrier_kcal"]

    swapped_bundle = extract_features(
        workspace["graph"],
        workspace["assets"],
        {"F4": {"swap_ab": True}},
        work_dir=workspace["run"],
    )
    swapped = _ok_value(
        swapped_bundle,
        "pair",
        "F4.delta_delta_e_barrier_kcal",
        entity_id=pair_id,
    )
    assert swapped == pytest.approx(-delta_barrier, abs=1e-6)
    swapped_row = _row(
        swapped_bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id
    )
    assert swapped_row["pathway_a"] == "pw_comp"
    assert swapped_row["pathway_b"] == "pw_main"


def test_pair_delta_helper_is_antisymmetric() -> None:
    assert pairs.pair_delta(1.5, 0.5) == pytest.approx(1.0)
    assert pairs.pair_delta(0.5, 1.5) == pytest.approx(-1.0)


def test_f4_missing_competition_path(tmp_path: Path) -> None:
    workspace = build_workspace(tmp_path, with_competitor=False)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    pair_frame = bundle["tables"]["pair"]
    assert not pair_frame.empty
    assert set(pair_frame["status"]) == {"missing"}
    assert set(pair_frame["reason"]) == {"no_competition_path"}
    assert set(pair_frame["entity_id"]) == {"pw_main"}


def test_f4_pairs_by_reactant_identity_when_species_ids_differ(tmp_path: Path) -> None:
    """P keeps duplicate species: pairing must use identity, not species_id."""

    workspace = build_identity_competition_workspace(tmp_path)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    pair_frame = bundle["tables"]["pair"]
    assert list(pair_frame["entity_id"].unique()) == ["pw_main|pw_comp"]
    assert len(pair_frame) == 2
    assert set(pair_frame["status"]) == {"ok"}
    pair_id = "pw_main|pw_comp"
    delta = _ok_value(
        bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id
    )
    assert delta == pytest.approx(-0.4 * HARTREE_TO_KCAL, abs=1e-4)
    row = _row(bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id)
    assert row["pathway_a"] == "pw_main"
    assert row["pathway_b"] == "pw_comp"
    assert (
        bundle["provenance"]["f4_aggregation"]["F4.delta_delta_e_barrier_kcal"]
        == "sum_of_step_barriers"
    )
    assert (
        bundle["feature_specs"]["F4"]["pathway_barrier_aggregation"]
        == "sum_of_step_barriers"
    )
    for step_id in ("st_main", "st_comp"):
        assert (
            _ok_value(bundle, "path", "F3.delta_e_barrier_kcal", entity_id=step_id)
            > 0.0
        )

    swapped_bundle = extract_features(
        workspace["graph"],
        workspace["assets"],
        {"F4": {"swap_ab": True}},
        work_dir=workspace["run"],
    )
    swapped = _ok_value(
        swapped_bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id
    )
    assert swapped == pytest.approx(-delta, abs=1e-6)
    swapped_row = _row(
        swapped_bundle, "pair", "F4.delta_delta_e_barrier_kcal", entity_id=pair_id
    )
    assert swapped_row["pathway_a"] == "pw_comp"
    assert swapped_row["pathway_b"] == "pw_main"


def test_f4_missing_side_path_with_duplicate_identities(tmp_path: Path) -> None:
    workspace = build_identity_competition_workspace(tmp_path, include_competitor=False)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    pair_frame = bundle["tables"]["pair"]
    assert not pair_frame.empty
    assert set(pair_frame["status"]) == {"missing"}
    assert set(pair_frame["reason"]) == {"no_competition_path"}


def test_f4_no_pair_when_reactant_identities_differ(tmp_path: Path) -> None:
    workspace = build_identity_competition_workspace(tmp_path)
    graph = json.loads(json.dumps(workspace["graph"]))
    for species in graph["species"]:
        if species["species_id"] == "sp_dup_diene":
            species["identity_hash"] = "sha256:other_diene"
            species["canonical_smiles"] = "C=CC"
            species["smiles"] = "C=CC"
        if species["species_id"] == "sp_dup_nitrone":
            species["identity_hash"] = "sha256:other_nitrone"
            species["canonical_smiles"] = "CC=N"
            species["smiles"] = "CC=N"
    bundle = extract_features(graph, workspace["assets"], work_dir=workspace["run"])
    pair_frame = bundle["tables"]["pair"]
    assert not pair_frame.empty
    assert set(pair_frame["status"]) == {"missing"}
    assert set(pair_frame["reason"]) == {"no_competition_path"}


def test_competition_pairs_match_net_reactants_of_multistep_main() -> None:
    graph = {
        "species": [
            {"species_id": "a1", "canonical_smiles": "C=CC=C", "identity_hash": "sha256:a"},
            {"species_id": "b1", "canonical_smiles": "C[N+]([O-])=C", "identity_hash": "sha256:b"},
            {"species_id": "a2", "canonical_smiles": "C=CC=C", "identity_hash": "sha256:a"},
            {"species_id": "b2", "canonical_smiles": "C[N+]([O-])=C", "identity_hash": "sha256:b"},
            {"species_id": "intermediate", "canonical_smiles": "C1CC1", "identity_hash": "sha256:i"},
            {"species_id": "product_main", "canonical_smiles": "C1CC1O", "identity_hash": "sha256:p"},
            {"species_id": "product_comp", "canonical_smiles": "C1CO1", "identity_hash": "sha256:q"},
        ],
        "steps": [
            {
                "step_id": "st1",
                "reactants": ["a1", "b1"],
                "products": ["intermediate"],
            },
            {
                "step_id": "st2",
                "reactants": ["intermediate"],
                "products": ["product_main"],
            },
            {"step_id": "st_comp", "reactants": ["a2", "b2"], "products": ["product_comp"]},
        ],
        "pathways": [
            {
                "pathway_id": "pm",
                "kind": "main",
                "product_species_id": "product_main",
                "step_ids": ["st1", "st2"],
            },
            {
                "pathway_id": "pc",
                "kind": "competitive",
                "product_species_id": "product_comp",
                "step_ids": ["st_comp"],
            },
        ],
    }
    matched = pairs.competition_pairs(graph, default_feature_specs())
    assert len(matched) == 1
    main, competitor = matched[0]
    assert main["pathway_id"] == "pm"
    assert competitor is not None and competitor["pathway_id"] == "pc"


def test_competition_pairs_reject_same_product() -> None:
    graph = {
        "species": [
            {"species_id": "a1", "identity_hash": "sha256:a"},
            {"species_id": "b1", "identity_hash": "sha256:b"},
            {"species_id": "a2", "identity_hash": "sha256:a"},
            {"species_id": "b2", "identity_hash": "sha256:b"},
            {"species_id": "p1", "identity_hash": "sha256:same_product"},
            {"species_id": "p2", "identity_hash": "sha256:same_product"},
        ],
        "steps": [
            {"step_id": "s1", "reactants": ["a1", "b1"], "products": ["p1"]},
            {"step_id": "s2", "reactants": ["a2", "b2"], "products": ["p2"]},
        ],
        "pathways": [
            {"pathway_id": "m", "kind": "main", "product_species_id": "p1", "step_ids": ["s1"]},
            {"pathway_id": "c", "kind": "competitive", "product_species_id": "p2", "step_ids": ["s2"]},
        ],
    }
    matched = pairs.competition_pairs(graph, default_feature_specs())
    assert matched == [(graph["pathways"][0], None)]


# ---------------------------------------------------------------------------
# Zero-QC guarantee and determinism
# ---------------------------------------------------------------------------


class _QcImportBlocker:
    """Import hook that fails the test if QC execution code is imported."""

    blocked = ("rph_core.utils.qc_jobs",)

    def find_spec(self, fullname: str, path: object = None, target: object = None) -> None:
        for blocked in self.blocked:
            if fullname == blocked or fullname.startswith(f"{blocked}."):
                raise ImportError(f"feature extraction must not import {fullname}")
        return None


def test_re_extraction_uses_zero_qc_calls(workspace: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys as _sys

    for module_name in list(_sys.modules):
        if module_name == "rph_core.utils.qc_jobs" or module_name.startswith(
            "rph_core.utils.qc_jobs."
        ):
            monkeypatch.delitem(_sys.modules, module_name, raising=False)
    blocker = _QcImportBlocker()
    monkeypatch.setattr(sys, "meta_path", [blocker, *sys.meta_path])
    first = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    second = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert first["qc_calls"] == 0
    assert second["qc_calls"] == 0
    assert not any(
        name == "rph_core.utils.qc_jobs" or name.startswith("rph_core.utils.qc_jobs.")
        for name in _sys.modules
    )
    for table in ("species", "path", "pair"):
        pd.testing.assert_frame_equal(
            _normalized(first["tables"][table]),
            _normalized(second["tables"][table]),
            check_dtype=False,
        )


# ---------------------------------------------------------------------------
# CLI smoke
# ---------------------------------------------------------------------------


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    return env


def test_cli_extract_writes_bundle_and_json_summary(workspace: dict) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "rph_features.cli",
            "extract",
            "--graph",
            str(workspace["graph_path"]),
            "--assets",
            str(workspace["assets_path"]),
            "--out",
            str(workspace["out_dir"]),
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env=_cli_env(),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout.strip().splitlines()[-1])
    assert summary["status"] == "ok"
    assert summary["schema_version"] == contracts.SCHEMA_FEATURES_INDEX
    assert summary["feature_version"] == "f1.3.0"
    assert summary["qc_calls"] == 0
    index_path = workspace["out_dir"] / contracts.FILE_FEATURES_INDEX
    assert index_path.is_file()
    index = json.loads(index_path.read_text(encoding="utf-8"))
    contracts.validate_features_index(index)
    for filename in (
        contracts.FILE_SPECIES_FEATURES,
        contracts.FILE_PATH_FEATURES,
        contracts.FILE_PAIR_FEATURES,
    ):
        assert (workspace["out_dir"] / filename).is_file()
    reread = read_feature_bundle(workspace["out_dir"])
    assert set(reread["tables"]) == {"species", "path", "pair"}


def test_cli_rejects_invalid_graph(workspace: dict, tmp_path: Path) -> None:
    bad_graph = tmp_path / "bad_graph.json"
    _write_json(bad_graph, {"schema_version": "reaction_graph.v1"})
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "rph_features.cli",
            "extract",
            "--graph",
            str(bad_graph),
            "--assets",
            str(workspace["assets_path"]),
            "--out",
            str(tmp_path / "bad_out"),
        ],
        cwd=str(REPO_ROOT),
        env=_cli_env(),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 2
    assert "contract error" in result.stderr.lower()


# ---------------------------------------------------------------------------
# Scientific scope guards
# ---------------------------------------------------------------------------


def test_no_experimental_temperature_population_or_gibbs_features(workspace: dict) -> None:
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    forbidden = ("gibbs", "population", "temperature", "yield", "dr_", "percent")
    for frame in bundle["tables"].values():
        for feature_id in frame["feature_id"]:
            lowered = str(feature_id).lower()
            assert not any(token in lowered for token in forbidden)
        assert set(frame["unit"]) != {"percent"}
        assert set(frame["unit"]) != {"kelvin"}
        assert set(frame["unit"]) != {"degC"}
    provenance_text = json.dumps(bundle["provenance"]).lower()
    for token in ("gibbs", "temperature_k", "population"):
        assert token not in provenance_text
    assert "thermochemistry" not in json.dumps(bundle["feature_specs"]).lower()


def test_default_feature_specs_are_versioned_and_detached() -> None:
    first = default_feature_specs()
    second = default_feature_specs()
    assert first == second
    assert first["feature_version"] == "f1.3.0"
    assert first["schema_version"] == contracts.SCHEMA_FEATURES_INDEX
    assert first["F2"]["geometry_rule"]["rule_version"] == "geomrule.2"
    # A forming contact shorter than a covalent bond is not "forming".
    assert first["F2"]["geometry_rule"]["forming_distance_min_angstrom"] == 1.75
    assert first["F4"]["swap_ab"] is False
    first["F2"]["geometry_rule"]["forming_distance_max_angstrom"] = 99.0
    assert default_feature_specs()["F2"]["geometry_rule"]["forming_distance_max_angstrom"] == 3.2


def test_forming_pairs_never_use_atom_map_numbers_as_geometry_indices() -> None:
    from rph_features import sources

    step = {
        "bond_edits": [
            # Atom-map numbers only: the geometry index space is unresolved.
            {"op": "form", "a": 1, "b": 5, "a_xyz_idx": None, "b_xyz_idx": None},
            # Resolved edit: this is the only one that may produce a pair.
            {"op": "form", "a": 2, "b": 6, "a_xyz_idx": 3, "b_xyz_idx": 7},
        ]
    }

    assert sources.step_forming_pairs(step) == ((3, 7),)
    pairs, reason = sources.step_forming_pairs_status(step)
    assert pairs == ((3, 7),)
    assert reason is None


def test_forming_pairs_status_distinguishes_unindexed_from_undeclared() -> None:
    from rph_features import sources

    unindexed = {"bond_edits": [{"op": "form", "a": 1, "b": 5}]}
    assert sources.step_forming_pairs(unindexed) == ()
    assert sources.step_forming_pairs_status(unindexed) == ((), "forming_bonds_unindexed")

    undeclared = {"bond_edits": []}
    assert sources.step_forming_pairs_status(undeclared) == (
        (),
        "no_reaction_center_definition",
    )


def test_f3_irc_endpoint_prefers_a_usable_ts_asset(tmp_path: Path) -> None:
    """A failed attempt must not out-rank the done IRC/TS evidence (w2-irc).

    The failed asset sorts *before* the done one (same level/job type, earlier
    ``asset_id``), which used to pin ``F3.irc_endpoint_ok`` to 0.0 forever.
    """

    workspace = build_step_ts_fallback_workspace(tmp_path)
    workspace["assets"]["assets"].append(
        _asset(
            "qc_aaa_ts_failed",
            species_id=None,
            step_id="st_main",
            job_type="ts_opt",
            role="ts",
            status="failed",
            evidence={
                "endpoint_ok": False,
                "irc_endpoints": {"forward": None, "reverse": None},
                "error": "injected IRC failure",
            },
        )
    )
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    row = _row(bundle, "path", "F3.irc_endpoint_ok", entity_id="st_main")
    assert row["status"] == "ok", row["reason"]
    assert float(row["value"]) == 1.0
    # The value came from the done asset, and the feature says so.
    assert list(row["source_asset_ids"]) == ["qc_ts_step"]


def test_f3_irc_endpoint_falls_back_to_failed_evidence_when_nothing_is_usable(
    tmp_path: Path,
) -> None:
    workspace = build_step_ts_fallback_workspace(tmp_path)
    ts_asset = next(
        item for item in workspace["assets"]["assets"] if item["asset_id"] == "qc_ts_step"
    )
    ts_asset["status"] = "failed"
    ts_asset["evidence"]["endpoint_ok"] = False
    ts_asset["evidence"]["irc_endpoints"] = {"forward": None, "reverse": None}
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    # Rule A5: a failed asset's leftover endpoint evidence is NOT data.  The
    # feature is missing with the gate reason instead of being pinned to 0.0.
    assert (
        _missing_reason(bundle, "path", "F3.irc_endpoint_ok", entity_id="st_main")
        == "asset_not_usable"
    )


# ---------------------------------------------------------------------------
# Forming-bond index space: atom-map number -> XYZ index
# ---------------------------------------------------------------------------


def _forming_geometry(
    d_first: float, d_second: float
) -> list[tuple[str, float, float, float]]:
    """8 heavy/H atoms: atom 2 at the origin, atoms 0/1 at the given distances."""

    angle = math.radians(110.0)
    return [
        ("C", d_first, 0.0, 0.0),
        ("C", d_second * math.cos(angle), d_second * math.sin(angle), 0.0),
        ("O", 0.0, 0.0, 0.0),
        ("H", 0.0, 0.0, 1.0),
        ("H", 0.0, 1.0, 0.0),
        ("H", 0.0, 0.0, -1.0),
        ("H", 1.0, 0.0, 0.0),
        ("H", -1.0, 0.0, 0.0),
    ]


def _mapped_step_graph(*, mapped_smiles: str | None) -> dict:
    """One step whose ``a_xyz_idx`` are null; resolution must go through maps."""

    species = [
        {
            "species_id": "sp_react",
            "role": "active_species",
            "smiles": "CCCO",
            "formula": "C3H8O",
            "charge": 0,
            "multiplicity": 1,
        },
        {
            "species_id": "sp_prod",
            "role": "product",
            "smiles": "CCCO",
            "formula": "C3H8O",
            "charge": 0,
            "multiplicity": 1,
        },
    ]
    if mapped_smiles is not None:
        species[0]["mapped_smiles"] = mapped_smiles
    graph: dict = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_f3_mapped",
        "revision": 1,
        "reaction_type": "[3+2]",
        "template": {"name": "nitrone_3_2", "steps": 1, "bond_edits_per_step": 2},
        "source": {"rows": ["row_syn_mapped"]},
        "species": species,
        "steps": [
            {
                "step_id": "st_main",
                "pathway_id": "pw_main",
                "reactants": ["sp_react"],
                "products": ["sp_prod"],
                "bond_edits": [
                    # Atom-map numbers only: a_xyz_idx stays null, so the raw
                    # numbers (8, 2) must never be used as geometry indices.
                    {"op": "form", "a": 8, "b": 2, "order": 1.0, "a_xyz_idx": None, "b_xyz_idx": None},
                    {"op": "form", "a": 5, "b": 2, "order": 1.0, "a_xyz_idx": None, "b_xyz_idx": None},
                ],
                "review_status": "approved",
            }
        ],
        "pathways": [
            {
                "pathway_id": "pw_main",
                "kind": "main",
                "product_species_id": "sp_prod",
                "step_ids": ["st_main"],
                "endpoint_basis": "explicit_product",
                "review_status": "approved",
            }
        ],
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
    }
    graph["content_hash"] = "sha256:" + contracts.content_hash(graph)
    return graph


def _mapped_forming_workspace(
    root: Path,
    *,
    mapped_smiles: str | None = "[CH3:8][CH2:5][OH:2]",
    graph: dict | None = None,
    with_bridge_single_point: bool = False,
) -> dict:
    run = root
    graph = graph if graph is not None else _mapped_step_graph(mapped_smiles=mapped_smiles)
    ts_xyz = _write_xyz(run / "ts.xyz", _forming_geometry(3.0, 3.4))
    assets = [
        _asset(
            "qc_ts_step",
            species_id=None,
            step_id="st_main",
            job_type="ts_opt",
            role="ts",
            hartree=-100.0,
            evidence={
                "frequencies_cm1": [-350.0, 120.0, 150.0],
                "n_imag": 1,
                "ts_mode_valid": True,
                "irc_endpoints": {"forward": "f", "reverse": "r"},
                "endpoint_ok": True,
            },
            files=[{"kind": "opt_xyz", "path": ts_xyz.relative_to(run).as_posix()}],
        )
    ]
    if with_bridge_single_point:
        # Same-geometry bridge SP: its file is a *different* geometry and its
        # job type out-sorts ``ts_opt`` in the raw asset order.
        bridge_xyz = _write_xyz(run / "bridge.xyz", _forming_geometry(4.0, 4.2))
        assets.append(
            _asset(
                "qc_ts_bridge",
                species_id=None,
                step_id="st_main",
                job_type="single_point",
                role="ts",
                hartree=-100.0,
                evidence={"multiplicity": 1},
                files=[{"kind": "input_xyz", "path": bridge_xyz.relative_to(run).as_posix()}],
            )
        )
    return {
        "root": run,
        "graph": graph,
        "assets": {
            "schema_version": "qc_asset.v1",
            "run_id": "v5-mapped-run",
            "profile_id": PROFILE_ID,
            "graph_id": graph["graph_id"],
            "assets": assets,
        },
        "run": run,
    }


def test_f3_resolves_forming_distances_through_mapped_smiles(tmp_path: Path) -> None:
    """Null ``a_xyz_idx`` must resolve map 8->0 / 5->1 / 2->2, not raw numbers."""

    workspace = _mapped_forming_workspace(tmp_path)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_1_angstrom", entity_id="st_main"
    ) == pytest.approx(3.0, abs=1e-6)
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_2_angstrom", entity_id="st_main"
    ) == pytest.approx(3.4, abs=1e-6)
    assert _ok_value(
        bundle, "path", "F3.ts_asynchronicity_angstrom", entity_id="st_main"
    ) == pytest.approx(0.4, abs=1e-6)
    # The unrelated F3 rows are unaffected by the index-space resolution.
    assert _ok_value(bundle, "path", "F3.ts_mode_valid", entity_id="st_main") == 1.0


def test_f3_forming_distances_use_the_ts_structure_not_a_bridge_sp(
    tmp_path: Path,
) -> None:
    """A supporting single-point asset must not out-sort the TS structure."""

    workspace = _mapped_forming_workspace(tmp_path, with_bridge_single_point=True)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_1_angstrom", entity_id="st_main"
    ) == pytest.approx(3.0, abs=1e-6)
    assert _ok_value(
        bundle, "path", "F3.ts_forming_distance_2_angstrom", entity_id="st_main"
    ) == pytest.approx(3.4, abs=1e-6)


def test_f3_unresolvable_forming_bonds_still_report_unindexed(tmp_path: Path) -> None:
    """No mapped SMILES + null XYZ indices: the honest reason is preserved."""

    workspace = _mapped_forming_workspace(tmp_path, mapped_smiles=None)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    for feature_id in (
        "F3.ts_forming_distance_1_angstrom",
        "F3.ts_forming_distance_2_angstrom",
        "F3.ts_asynchronicity_angstrom",
    ):
        assert (
            _missing_reason(bundle, "path", feature_id, entity_id="st_main")
            == "forming_bonds_unindexed"
        )


def test_f3_change_order_edits_are_not_forming_distances(tmp_path: Path) -> None:
    """A ``change_order`` pair defines reaction-centre bonds, not a distance."""

    graph = _mapped_step_graph(mapped_smiles="[CH3:8][CH2:5][OH:2]")
    graph["steps"][0]["bond_edits"] = [
        {"op": "change_order", "a": 8, "b": 2, "order": 1.0, "a_xyz_idx": 0, "b_xyz_idx": 2}
    ]
    graph["content_hash"] = "sha256:" + contracts.content_hash(graph)
    workspace = _mapped_forming_workspace(tmp_path, graph=graph)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["run"]
    )
    assert (
        _missing_reason(
            bundle, "path", "F3.ts_forming_distance_1_angstrom", entity_id="st_main"
        )
        == "no_reaction_center_definition"
    )


def _synthetic_obligation(
    step_edits: list[dict],
    *,
    atom_count: int = 6,
    reaction_center_atoms: tuple[int, ...] = (),
    reaction_center_bonds: tuple[tuple[int, int], ...] = (),
) -> dict:
    from rph_core.v5.planning import assets as asset_module  # noqa: F401  (documented dependency)

    identity = contracts.hash_json({"edits": step_edits})
    return {
        "obligation_id": "ob_syn_" + identity[:12],
        "job_key": "job_" + identity,
        "level": "L2",
        "profile_id": PROFILE_ID,
        "job_type": "ts_opt",
        "job_spec": "ts_opt",
        "role": "ts",
        "species_id": None,
        "step_id": "st_syn",
        "pathway_id": "pw_syn",
        "reactants": ["sp_a"],
        "products": ["sp_b"],
        "expected_atom_count": atom_count,
        "reaction_center_atoms": list(reaction_center_atoms),
        "reaction_center_bonds": [list(pair) for pair in reaction_center_bonds],
        "cache_key": {
            "graph": {"content_hash": "sha256:" + "0" * 64},
            "step": {"step_id": "st_syn", "bond_edits": step_edits},
        },
        "units": {},
        "engine": "orca",
        "job_options": {},
        "expected_artifacts": [],
        "method": "r2SCAN-3c",
        "basis": None,
    }


def test_dry_run_assets_never_label_map_numbers_as_forming_bonds() -> None:
    from rph_core.v5.planning import assets as asset_module

    obligation = _synthetic_obligation(
        [{"op": "form", "a": 5, "b": 2, "order": 1.0, "a_xyz_idx": None, "b_xyz_idx": None}]
    )
    asset = asset_module.build_asset(obligation, status="done", synthetic=True)
    evidence = asset["evidence"]
    assert evidence["forming_map_pairs"] == [[5, 2]]
    assert "forming_bonds" not in evidence
    assert evidence["reaction_center_bonds_index_space"] == "map_number"


def test_dry_run_assets_emit_geometry_forming_bonds_only_when_resolved() -> None:
    from rph_core.v5.planning import assets as asset_module

    obligation = _synthetic_obligation(
        [{"op": "form", "a": 5, "b": 2, "order": 1.0, "a_xyz_idx": 1, "b_xyz_idx": 4}]
    )
    asset = asset_module.build_asset(obligation, status="done", synthetic=True)
    evidence = asset["evidence"]
    assert evidence["forming_bonds"] == [[1, 4]]
    assert "forming_map_pairs" not in evidence
    manifest = asset_module.refinement_manifest_payload(asset)
    assert manifest is not None
    assert manifest["structures"][0]["forming_bonds"] == [[1, 4]]


def test_dry_run_assets_drop_and_report_out_of_range_indices() -> None:
    from rph_core.v5.planning import assets as asset_module

    obligation = _synthetic_obligation(
        [{"op": "form", "a": 5, "b": 2, "order": 1.0, "a_xyz_idx": 1, "b_xyz_idx": 9}],
        reaction_center_atoms=(7,),
        reaction_center_bonds=((1, 9),),
    )
    evidence = asset_module.build_asset(
        obligation, status="done", synthetic=True
    )["evidence"]
    # No silent modulo wrapping: (1, 9) is dropped, not folded to (1, 3).
    assert "forming_bonds" not in evidence
    assert "forming_map_pairs" not in evidence
    assert evidence["dropped_out_of_range_bonds"] == [[1, 9]]
    assert evidence["dropped_out_of_range_atoms"] == [7]
    assert all(max(pair) < 6 for pair in evidence["reaction_center_bonds"])


def test_merged_asset_files_resolve_against_their_own_run_dir(tmp_path: Path) -> None:
    """A merged ``--assets`` payload keeps each asset's own file base.

    Regression: ``find_asset_file`` resolved declared ``files[].path`` against
    the context work dir only, so a merged payload silently looked for every
    asset under the caller's cwd.  F2 resolved through its own helper and hid
    the bug; F3's TS distances reported ``geometry_unavailable`` instead.
    """

    from rph_features import sources as sources_module
    from rph_features.extract import merge_asset_payloads

    run_a = tmp_path / "run_a"
    run_b = tmp_path / "run_b"
    _write_xyz(
        run_a / "assets" / "qc_a" / "opt.xyz",
        [("O", 0.0, 0.0, 0.0), ("H", 0.96, 0.0, 0.0)],
    )
    _write_xyz(
        run_b / "assets" / "qc_b" / "opt.xyz",
        [("O", 0.0, 0.0, 0.0), ("H", 1.02, 0.0, 0.0)],
    )

    def _payload(asset_id: str) -> dict:
        return {
            "schema_version": "qc_asset.v1",
            "assets": [
                {
                    "asset_id": asset_id,
                    "job_type": "geometry_opt",
                    "status": "done",
                    "files": [
                        {
                            "kind": "opt_xyz",
                            "path": f"assets/{asset_id}/opt.xyz",
                            "role": "optimized",
                        }
                    ],
                }
            ],
        }

    merged = merge_asset_payloads(
        [_payload("qc_a"), _payload("qc_b")], source_dirs=[run_a, run_b]
    )
    ctx = sources_module.normalize_asset_index(merged, work_dir=tmp_path / "cwd")
    by_id = {asset["asset_id"]: asset for asset in ctx.assets}

    geometry_b, path_b = sources_module.asset_geometry(ctx, by_id["qc_b"])
    assert Path(path_b) == run_b / "assets" / "qc_b" / "opt.xyz"
    assert geometry_b is not None
    assert geometry_b.atoms[1][1] == pytest.approx(1.02, abs=1e-9)

    resolved = sources_module.find_asset_file(
        ctx, by_id["qc_a"], kinds=("opt_xyz",)
    )
    assert resolved == run_a / "assets" / "qc_a" / "opt.xyz"

    # The declared-path fallback (must_exist=False) still reports the asset's
    # own base instead of the caller's cwd.
    unreachable = {
        "asset_id": "qc_b",
        "files": [{"kind": "opt_xyz", "path": "assets/qc_b/missing.xyz"}],
    }
    declared = sources_module.find_asset_file(
        ctx, unreachable, kinds=("opt_xyz",), must_exist=False
    )
    assert declared == run_b / "assets" / "qc_b" / "missing.xyz"


def test_asset_geometry_prefers_the_optimized_geometry_over_the_input(tmp_path: Path) -> None:
    """The seed an optimization started from must never win over its result.

    The V5 real executor declares ``input_xyz`` before ``opt_xyz``, and a
    first-match rule used to return the seed, so F3's TS forming distances
    measured the scan frame (asynchronicity ~0) instead of the optimized
    saddle.
    """

    from rph_features import sources as sources_module

    run_dir = tmp_path / "run"
    asset_dir = run_dir / "assets" / "qc_ts"
    asset_dir.mkdir(parents=True)
    (asset_dir / "input.xyz").write_text(
        "2\nseed\nC 0.0 0.0 0.0\nH 2.275 0.0 0.0\n", encoding="utf-8"
    )
    (asset_dir / "opt.xyz").write_text(
        "2\noptimized\nC 0.0 0.0 0.0\nH 2.329 0.0 0.0\n", encoding="utf-8"
    )
    payload = {
        "schema_version": "qc_asset.v1",
        "assets": [
            {
                "asset_id": "qc_ts",
                "status": "done",
                "files": [
                    {"kind": "input_xyz", "path": "assets/qc_ts/input.xyz"},
                    {"kind": "opt_xyz", "path": "assets/qc_ts/opt.xyz"},
                ],
            }
        ],
        "asset_work_dirs": {"qc_ts": str(run_dir)},
    }
    ctx = sources_module.normalize_asset_index(payload, work_dir=tmp_path / "cwd")
    geometry, path = sources_module.asset_geometry(ctx, ctx.assets[0])

    assert Path(path) == asset_dir / "opt.xyz"
    assert geometry is not None
    assert geometry.atoms[1][1] == pytest.approx(2.329, abs=1e-9)

    # A geometry-only asset (no optimized result declared) still resolves its
    # input.  A *declared but missing* opt_xyz keeps returning missing instead
    # of silently falling back to the seed: that fallback is what hid the bug.
    geometry_only = {
        "asset_id": "qc_seed",
        "status": "done",
        "files": [{"kind": "input_xyz", "path": "assets/qc_ts/input.xyz"}],
    }
    payload["assets"].append(geometry_only)
    payload["asset_work_dirs"]["qc_seed"] = str(run_dir)
    ctx = sources_module.normalize_asset_index(payload, work_dir=tmp_path / "cwd")
    by_id = {asset["asset_id"]: asset for asset in ctx.assets}
    geometry, path = sources_module.asset_geometry(ctx, by_id["qc_seed"])
    assert Path(path) == asset_dir / "input.xyz"
    assert geometry is not None
    assert geometry.atoms[1][1] == pytest.approx(2.275, abs=1e-9)

    (asset_dir / "opt.xyz").unlink()
    ctx = sources_module.normalize_asset_index(payload, work_dir=tmp_path / "cwd")
    by_id = {asset["asset_id"]: asset for asset in ctx.assets}
    missing_geometry, missing_path = sources_module.asset_geometry(ctx, by_id["qc_ts"])
    assert missing_geometry is None
    assert Path(missing_path) == asset_dir / "opt.xyz"


def test_resolve_asset_path_prefers_existing_candidate_over_cwd(tmp_path: Path) -> None:
    from rph_features import sources as sources_module

    run_dir = tmp_path / "run"
    (run_dir / "sub").mkdir(parents=True)
    (run_dir / "sub" / "f.xyz").write_text("1\nx\nH 0 0 0\n", encoding="utf-8")
    payload = {
        "schema_version": "qc_asset.v1",
        "assets": [{"asset_id": "qc_x", "files": []}],
        "asset_work_dirs": {"qc_x": str(run_dir)},
    }
    ctx = sources_module.normalize_asset_index(payload, work_dir=tmp_path / "cwd")
    asset = ctx.assets[0]
    assert sources_module.resolve_asset_path(ctx, asset, "sub/f.xyz") == run_dir / "sub" / "f.xyz"
    assert sources_module.resolve_asset_path(ctx, asset, "sub/f.xyz", must_exist=True) == run_dir / "sub" / "f.xyz"
    assert sources_module.resolve_asset_path(ctx, asset, "sub/nope.xyz", must_exist=True) is None
