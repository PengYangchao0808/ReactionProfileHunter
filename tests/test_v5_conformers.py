"""Synthetic tests for F2 conformer-ensemble handling (CREST product rescue).

The real row_039 run only exists under ``.v5_local`` and must never be read by
the test suite, so every fixture here is generated in ``tmp_path``: synthetic
graph species, synthetic QC assets and synthetic multi-frame XYZ ensembles.
No QC binary is executed and no ``--real`` path is touched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.v5 import contracts
from rph_features import conformal, specs
from rph_features.api import extract_features
from rph_features.cli import main as cli_main

TOL = 1e-6

L2_PROFILE = "v5_L2_test_profile"
L4_PROFILE = "v5_L4_test_profile"
L2_RUN = "run-l2"
L4_RUN = "run-l4"
GRAPH_ID = "rg_w3f2synthetic"


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _write_xyz_frames(
    path: Path,
    frames: list[tuple[list[tuple[str, float, float, float]], str]],
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for atoms, comment in frames:
        lines.append(str(len(atoms)))
        lines.append(comment)
        for symbol, x, y, z in atoms:
            lines.append(f"{symbol} {x:.8f} {y:.8f} {z:.8f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _atoms(*coordinates: tuple[float, float, float]) -> list[tuple[str, float, float, float]]:
    return [("C", x, y, z) for x, y, z in coordinates]


def _species(
    species_id: str,
    *,
    role: str,
    mapped_smiles: str | None = None,
    smiles: str = "CCCC",
) -> dict:
    payload = {
        "species_id": species_id,
        "role": role,
        "smiles": smiles,
        "formula": "C4H10",
        "charge": 0,
        "multiplicity": 1,
        "origin": {"precursor_species_ids": []},
    }
    if mapped_smiles:
        payload["mapped_smiles"] = mapped_smiles
    return payload


def _step(reactant_id: str, product_id: str) -> dict:
    return {
        "step_id": "st_test",
        "pathway_id": "pw_test",
        "reactants": [reactant_id],
        "products": [product_id],
        "bond_edits": [
            {
                "op": "form",
                "a": 1,
                "b": 3,
                "order": 1.0,
                "a_xyz_idx": None,
                "b_xyz_idx": None,
            },
            {
                "op": "form",
                "a": 2,
                "b": 4,
                "order": 1.0,
                "a_xyz_idx": None,
                "b_xyz_idx": None,
            },
        ],
    }


def _graph(species: list[dict], steps: list[dict]) -> dict:
    return {
        "schema_version": "reaction_graph.v1",
        "graph_id": GRAPH_ID,
        "revision": 1,
        "reaction_type": "[3+2]",
        "source": {"rows": ["row_synthetic"]},
        "species": species,
        "steps": steps,
        "pathways": [
            {
                "pathway_id": "pw_test",
                "kind": "main",
                "product_species_id": steps[0]["products"][0],
                "step_ids": [steps[0]["step_id"]],
                "review_status": "approved",
            }
        ],
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
    }


def _asset(
    asset_id: str,
    *,
    species_id: str,
    job_type: str,
    level: str,
    profile_id: str,
    run_id: str,
    role: str = "active_species",
    status: str = "done",
    hartree: float | None = None,
    method: str | None = None,
    evidence: dict | None = None,
    conformer_id: str | None = None,
    obligation_id: str | None = None,
    execution_mode: str = "real",
) -> dict:
    """One rule-A2-shaped real asset (round 3: F only reads real assets)."""

    ensemble_scope = (
        "conformer_ensemble" if job_type == "conformer_search" else "single_conformer"
    )
    return {
        "asset_id": asset_id,
        "job_key": "jobkey-" + asset_id,
        "obligation_id": obligation_id,
        "run_id": run_id,
        "species_id": species_id,
        "step_id": None,
        "pathway_id": None,
        "conformer_id": conformer_id,
        "profile_id": profile_id,
        "level": level,
        "job_type": job_type,
        "job_spec": job_type,
        "job_spec_options": {"method": method} if method else {},
        "role": role,
        "status": status,
        "geometry_sha256": "",
        "engine": "crest" if job_type == "conformer_search" else "orca",
        "execution_mode": execution_mode,
        "observed_engine_version": "6.1.1",
        "synthetic": execution_mode != "real",
        "input_digest": "sha256:" + contracts.sha256_text(f"input:{asset_id}"),
        "output_digest": "sha256:" + contracts.sha256_text(f"output:{asset_id}"),
        "input_fingerprint": "sha256:" + contracts.sha256_text(f"fingerprint:{asset_id}"),
        "geometry_ref": contracts.sha256_text(f"geometry:{asset_id}"),
        "atom_order_ref": "sha256:" + contracts.sha256_text(f"atom-order:{asset_id}"),
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "integrity": {"status": "verified", "errors": []},
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": [],
        "energy": {
            "value": hartree,
            "unit": "hartree",
            "kind": "electronic_energy",
            "model_profile_ref": profile_id,
            "reference": "gas",
            "ensemble_scope": ensemble_scope,
            "method": method,
            "basis": None,
            "hartree": hartree,
        },
        "evidence": dict(evidence or {}),
        "error": None,
    }


def _payload(profile_id: str, run_id: str, assets: list[dict], level: str) -> dict:
    return {
        "schema_version": "qc_asset.v1",
        "graph_id": GRAPH_ID,
        "run_id": run_id,
        "profile_id": profile_id,
        "level": level,
        "units": {"energy": "hartree", "distance": "angstrom"},
        "created_utc": "2026-12-03T00:00:00Z",
        "assets": assets,
    }


def _row(bundle: dict, feature_id: str, entity_id: str):
    frame = bundle["tables"]["species"]
    rows = frame[(frame["feature_id"] == feature_id) & (frame["entity_id"] == entity_id)]
    assert len(rows) == 1, f"expected exactly one row for {feature_id}/{entity_id}"
    return rows.iloc[0]


def _ok(bundle: dict, feature_id: str, entity_id: str) -> float:
    row = _row(bundle, feature_id, entity_id)
    assert row["status"] == "ok", f"{feature_id} is {row['status']}: {row['reason']}"
    return float(row["value"])


def _reason(bundle: dict, feature_id: str, entity_id: str) -> str:
    row = _row(bundle, feature_id, entity_id)
    assert row["status"] == "missing", f"{feature_id} unexpectedly ok ({row['value']})"
    return str(row["reason"])


# ---------------------------------------------------------------------------
# Multi-frame XYZ parsing
# ---------------------------------------------------------------------------


def test_read_xyz_ensemble_parses_comments_and_counts_skipped_frames(tmp_path: Path) -> None:
    path = _write_xyz_frames(
        tmp_path / "ens" / "crest_conformers.xyz",
        [
            (_atoms((0.0, 0.0, 0.0), (1.5, 0.0, 0.0)), "  -10.00000000"),
            # Wrong atom count: must be skipped and counted, never merged.
            (_atoms((0.0, 0.0, 0.0), (1.5, 0.0, 0.0), (3.0, 0.0, 0.0)), "-9.50000000"),
            (_atoms((0.0, 0.0, 0.0), (1.6, 0.0, 0.0)), "E = -9.90000000 Hartree"),
            (_atoms((0.0, 0.0, 0.0), (1.4, 0.0, 0.0)), "frame 4"),
        ],
    )

    ensemble = conformal.read_xyz_ensemble(path, expected_natoms=2)

    assert len(ensemble.frames) == 3
    assert ensemble.n_frames_total == 4
    assert ensemble.n_frames_skipped == 1
    assert ensemble.truncated is False
    assert ensemble.frames[0].geometry.natoms == 2
    assert ensemble.frames[0].energy_hartree == pytest.approx(-10.0, abs=TOL)
    assert ensemble.frames[1].energy_hartree == pytest.approx(-9.9, abs=TOL)
    # A comment with no decimal float carries no energy rather than a guess.
    assert ensemble.frames[2].energy_hartree is None
    assert conformal._energy_from_comment("frame 4") is None
    assert conformal._energy_from_comment("") is None


def test_read_xyz_ensemble_caps_frames_and_records_truncation(tmp_path: Path) -> None:
    path = _write_xyz_frames(
        tmp_path / "crest_conformers.xyz",
        [
            (_atoms((0.0, 0.0, 0.0), (2.0, 0.0, 0.0)), f"{-10.0 - 0.001 * index:.8f}")
            for index in range(5)
        ],
    )

    ensemble = conformal.read_xyz_ensemble(path, expected_natoms=2, cap=3)

    assert len(ensemble.frames) == 3
    assert ensemble.n_frames_total == 5
    assert ensemble.truncated is True


# ---------------------------------------------------------------------------
# Reaction-centre index space
# ---------------------------------------------------------------------------


def _index_space_graph() -> tuple[dict, dict, dict]:
    """Reactant/product share one reaction; the product reorders atom maps.

    Reactant mapped order: map 1,2,3,4 -> XYZ 0,1,2,3.
    Product mapped order:  map 2,1,3,4 -> XYZ 0,1,2,3.
    Forming edits 1-3 and 2-4 therefore resolve to
    reactant ((0, 2), (1, 3)) but product ((1, 2), (0, 3)).
    """

    reactant = _species(
        "sp_reactant",
        role="active_species",
        mapped_smiles="[CH3:1][CH2:2][CH2:3][CH3:4]",
        smiles="CCCC",
    )
    product = _species(
        "sp_product",
        role="product",
        mapped_smiles="[CH3:2][CH2:1][CH2:3][CH3:4]",
        smiles="CCCC",
    )
    graph = _graph([reactant, product], [_step("sp_reactant", "sp_product")])
    return graph, reactant, product


def test_center_pairs_resolved_in_each_species_own_index_space() -> None:
    graph, reactant, product = _index_space_graph()

    assert conformal.resolve_species_center_pairs(
        graph, reactant, natoms=4
    ) == ((0, 2), (1, 3))
    assert conformal.resolve_species_center_pairs(
        graph, product, natoms=4
    ) == ((1, 2), (0, 3))


# ---------------------------------------------------------------------------
# Declared ensemble: product measured in the product's index space
# ---------------------------------------------------------------------------


def _product_ensemble_workspace(tmp_path: Path) -> dict:
    graph, reactant, _product = _index_space_graph()
    run = tmp_path / "run_l4"
    # Frame geometry: atom1=(0,0,0) atom2=(d,0,0) and atom0=(0,4,0)
    # atom3=(d,4,0), i.e. the two forming contacts are parallel and point the
    # same way (a face-to-face approach, as in the real [3+2] ensemble, where
    # the approach angle comes out ~160-180 deg under geomrule.2).  Product
    # pairs (1,2) and (0,3) are both d; the reactant-space pairs (0,2)/(1,3)
    # are sqrt(16+d^2) ~ 4.2 A and never satisfy the 3.2 A rule, so a wrong
    # index space cannot pass this fixture.
    frames: list[tuple[list[tuple[str, float, float, float]], str]] = []
    for distance, energy in ((1.5, -100.2), (1.6, -99.8), (1.4, -100.0)):
        frames.append(
            (
                _atoms(
                    (0.0, 4.0, 0.0),
                    (0.0, 0.0, 0.0),
                    (distance, 0.0, 0.0),
                    (distance, 4.0, 0.0),
                ),
                f"{energy:.8f}",
            )
        )
    _write_xyz_frames(run / "ens" / "product.xyz", frames)
    (run / "ens" / "product.energies").write_text(
        "1 0.000\n2 0.251\n3 0.125\n", encoding="utf-8"
    )
    asset = _asset(
        "qc_product_conformers",
        species_id="sp_product",
        job_type="conformer_search",
        level="L4",
        profile_id=L4_PROFILE,
        run_id=L4_RUN,
        role="product",
        conformer_id="conf_0001",
        evidence={
            "natoms": 4,
            "energy_basis": "hf3c_plus_mrrho",
            "yield_tier": "normal",
            "conformer_ensemble": {
                "geometry_file": "ens/product.xyz",
                "energy_file": "ens/product.energies",
                "energy_method": "GFN2-xTB",
                "energy_basis": "hf3c_plus_mrrho",
                "thermo_scope_actual": "top100",
                "n_conformers": 3,
            },
        },
    )
    payload = _payload(L4_PROFILE, L4_RUN, [asset], "L4")
    return {"graph": graph, "reactant": reactant, "run": run, "payload": payload}


def test_declared_product_ensemble_is_measured_in_product_index_space(
    tmp_path: Path,
) -> None:
    workspace = _product_ensemble_workspace(tmp_path)
    bundle = extract_features(
        workspace["graph"], workspace["payload"], work_dir=workspace["run"]
    )

    entity = "sp_product"
    assert _ok(bundle, "F2.n_valid_conformers", entity) == 3
    assert _ok(bundle, "F2.n_geometry_valid_conformers", entity) == 3
    # geomrule.2: the product's reaction-centre contacts are *existing* bonds
    # (1.4-1.6 A), i.e. below the 1.75 A bond-length floor, so they are not
    # "forming" contacts and the product cannot claim pre-organisation.  This is
    # the correct chemistry, not a missing data source.
    assert _ok(bundle, "F2.n_hit_conformers", entity) == 0
    assert _ok(bundle, "F2.hit_ratio", entity) == pytest.approx(0.0, abs=TOL)
    assert _reason(bundle, "F2.preorganization_energy_kcal", entity) == "zero_hits"
    assert _ok(bundle, "F2.relative_energy_span_kcal", entity) == pytest.approx(
        0.4 * HARTREE_TO_KCAL, abs=1e-4
    )
    assert _ok(bundle, "F2.relative_energy_mean_kcal", entity) == pytest.approx(
        0.2 * HARTREE_TO_KCAL, abs=1e-4
    )
    assert _ok(bundle, "F2.center_distance_min_angstrom", entity) == pytest.approx(
        1.4, abs=1e-4
    )
    assert _ok(bundle, "F2.center_distance_mean_angstrom", entity) == pytest.approx(
        1.5, abs=1e-4
    )
    assert _ok(bundle, "F2.center_angle_mean_degree", entity) == pytest.approx(
        180.0, abs=1e-4
    )
    row = _row(bundle, "F2.n_valid_conformers", entity)
    assert row["level"] == "L4"
    assert list(row["source_asset_ids"]) == ["qc_product_conformers"]

    provenance = bundle["provenance"]["f2_conformer_ensembles"]["sp_product"]
    assert provenance["center_pairs"] == [[1, 2], [0, 3]]
    assert provenance["center_pairs_source"] == "mapped_smiles"
    source = provenance["ensemble_sources"][0]
    assert source["energy_basis"] == "hf3c_plus_mrrho"
    assert source["thermo_scope_actual"] == "top100"
    assert source["yield_tier"] == "normal"
    assert source["origin"] == "evidence"
    assert source["energy_method"] == "GFN2-xTB"
    assert source["n_frames"] == 3
    assert source["truncated"] is False
    assert source["energy_crosscheck"] == "first_frame_is_minimum"

    # The reactant has no conformer asset at all: it must stay honestly missing.
    assert _reason(bundle, "F2.n_valid_conformers", "sp_reactant") == (
        "no_conformer_asset"
    )
    assert "sp_reactant" not in bundle["provenance"]["f2_conformer_ensembles"]


# ---------------------------------------------------------------------------
# Repeatable --assets + conventional CREST job directory
# ---------------------------------------------------------------------------


def _merged_cli_workspace(tmp_path: Path) -> dict:
    graph, _reactant, _product = _index_space_graph()
    l2_dir = tmp_path / "run_l2"
    l4_dir = tmp_path / "run_l4"
    l2_dir.mkdir(parents=True, exist_ok=True)
    l4_dir.mkdir(parents=True, exist_ok=True)

    l2_asset = _asset(
        "qc_l2_reactant_sp",
        species_id="sp_reactant",
        job_type="single_point",
        level="L2",
        profile_id=L2_PROFILE,
        run_id=L2_RUN,
        hartree=-200.0,
        method="r2SCAN-3c",
        evidence={"natoms": 4},
    )
    l4_asset = _asset(
        "qc_l4_reactant_conformers",
        species_id="sp_reactant",
        job_type="conformer_search",
        level="L4",
        profile_id=L4_PROFILE,
        run_id=L4_RUN,
        hartree=-50.0,
        method="GFN2-xTB",
        conformer_id="conf_0001",
        obligation_id="ob_conv_test",
        evidence={"natoms": 4},
    )
    # Declared conformer ensemble (rule A5 / J-1): the CREST files are
    # first-class artifacts of the asset, never inferred from a job directory.
    ensemble_dir = l4_dir / "ens"
    # Reactant-space forming pairs are (0,2) and (1,3); both frames keep them
    # at 2.0 / 2.2 A so center_distance_min must be 2.0 A.
    _write_xyz_frames(
        ensemble_dir / "reactant.xyz",
        [
            (
                _atoms(
                    (0.0, 0.0, 0.0),
                    (0.0, 5.0, 0.0),
                    (2.0, 0.0, 0.0),
                    (0.0, 7.0, 0.0),
                ),
                "-50.00000000",
            ),
            (
                _atoms(
                    (0.0, 0.0, 0.0),
                    (0.0, 5.0, 0.0),
                    (2.2, 0.0, 0.0),
                    (0.0, 7.2, 0.0),
                ),
                "-49.50000000",
            ),
        ],
    )
    (ensemble_dir / "reactant.energies").write_text("1 0.000\n2 0.314\n", encoding="utf-8")
    l4_asset["files"] = [
        {"kind": "conformer_xyz", "path": "ens/reactant.xyz", "role": "ensemble"},
        {
            "kind": "conformer_energies",
            "path": "ens/reactant.energies",
            "role": "ensemble_energies",
        },
    ]
    for entry in l4_asset["files"]:
        resolved = l4_dir / entry["path"]
        data = resolved.read_bytes()
        entry.update(
            {
                "artifact_ref": f"qc_l4_reactant_conformers:{entry['path']}",
                "sha256": contracts.sha256_bytes(data),
                "size_bytes": len(data),
                "mime_type": contracts.mime_type_for(entry["path"]),
            }
        )

    l2_payload = _payload(L2_PROFILE, L2_RUN, [l2_asset], "L2")
    l4_payload = _payload(L4_PROFILE, L4_RUN, [l4_asset], "L4")
    graph_path = tmp_path / "reaction_graph.v1.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    l2_path = l2_dir / "qc_asset.v1.json"
    l4_path = l4_dir / "qc_asset.v1.json"
    l2_path.write_text(json.dumps(l2_payload), encoding="utf-8")
    l4_path.write_text(json.dumps(l4_payload), encoding="utf-8")
    return {
        "graph_path": graph_path,
        "l2_path": l2_path,
        "l4_path": l4_path,
        "out_dir": tmp_path / "out",
        "l4_dir": l4_dir,
    }


def test_cli_repeatable_assets_finds_declared_ensemble(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = _merged_cli_workspace(tmp_path)

    exit_code = cli_main(
        [
            "extract",
            "--graph",
            str(workspace["graph_path"]),
            "--assets",
            str(workspace["l2_path"]),
            "--assets",
            str(workspace["l4_path"]),
            "--out",
            str(workspace["out_dir"]),
            "--json",
        ]
    )
    assert exit_code == 0
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary["status"] == "ok"
    assert summary["qc_calls"] == 0

    index = json.loads(
        (workspace["out_dir"] / "features.v1.json").read_text(encoding="utf-8")
    )
    assert index["provenance"]["profile_ids"] == [L2_PROFILE, L4_PROFILE]
    assert index["provenance"]["run_id"] == L2_RUN
    source = index["provenance"]["f2_conformer_ensembles"]["sp_reactant"][
        "ensemble_sources"
    ][0]
    # Rule A5 / J-1: the ensemble is read from the asset's declared files[],
    # never from a conventional work/jobs layout.
    assert source["origin"] == "declared_files"
    assert source["geometry_file"] == "ens/reactant.xyz"
    assert source["energy_file"] == "ens/reactant.energies"
    assert source["energy_method"] == "GFN2-xTB"

    bundle = {
        "tables": {
            "species": pd.read_parquet(
                workspace["out_dir"] / "species_features.parquet"
            )
        }
    }
    entity = "sp_reactant"
    assert _ok(bundle, "F2.n_valid_conformers", entity) == 2
    assert _ok(bundle, "F2.relative_energy_span_kcal", entity) == pytest.approx(
        0.5 * HARTREE_TO_KCAL, abs=1e-4
    )
    assert _ok(bundle, "F2.center_distance_min_angstrom", entity) == pytest.approx(
        2.0, abs=1e-4
    )


def test_ensemble_truncation_and_skipped_frames_reach_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph, _reactant, _product = _index_space_graph()
    run = tmp_path / "run_l4"
    frames = [
        (
            _atoms(
                (10.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                (1.5, 0.0, 0.0),
                (8.5, 0.0, 0.0),
            ),
            f"{-100.0 - 0.1 * index:.8f}",
        )
        for index in range(3)
    ]
    frames.insert(
        1,
        (
            _atoms((0.0, 0.0, 0.0), (1.5, 0.0, 0.0), (3.0, 0.0, 0.0)),
            "-99.0",
        ),
    )
    _write_xyz_frames(run / "ens" / "active.xyz", frames)
    asset = _asset(
        "qc_active_conformers",
        species_id="sp_reactant",
        job_type="conformer_search",
        level="L4",
        profile_id=L4_PROFILE,
        run_id=L4_RUN,
        conformer_id="conf_0001",
        evidence={
            "natoms": 4,
            "conformer_ensemble": {"geometry_file": "ens/active.xyz"},
        },
    )
    payload = _payload(L4_PROFILE, L4_RUN, [asset], "L4")

    monkeypatch.setattr(conformal, "ENSEMBLE_CONFORMER_CAP", 2)
    bundle = extract_features(graph, payload, work_dir=run)

    assert _ok(bundle, "F2.n_valid_conformers", "sp_reactant") == 2
    source = bundle["provenance"]["f2_conformer_ensembles"]["sp_reactant"][
        "ensemble_sources"
    ][0]
    assert source["truncated"] is True
    assert source["n_frames"] == 2
    assert source["n_frames_total"] == 4
    assert source["n_frames_skipped"] == 1


# ---------------------------------------------------------------------------
# Missing / unreadable ensembles
# ---------------------------------------------------------------------------


def test_product_without_ensemble_stays_missing_without_a_fake_member(
    tmp_path: Path,
) -> None:
    graph, _reactant, _product = _index_space_graph()
    run = tmp_path / "run_l2"
    assets = [
        _asset(
            "qc_l2_reactant_sp",
            species_id="sp_reactant",
            job_type="single_point",
            level="L2",
            profile_id=L2_PROFILE,
            run_id=L2_RUN,
            hartree=-200.0,
            method="r2SCAN-3c",
            evidence={"natoms": 4},
        ),
        _asset(
            "qc_l2_product_sp",
            species_id="sp_product",
            job_type="single_point",
            level="L2",
            profile_id=L2_PROFILE,
            run_id=L2_RUN,
            role="product",
            hartree=-199.0,
            method="r2SCAN-3c",
            evidence={"natoms": 4},
        ),
    ]
    payload = _payload(L2_PROFILE, L2_RUN, assets, "L2")

    bundle = extract_features(graph, payload, work_dir=run)

    for feature_id in (
        "F2.n_valid_conformers",
        "F2.n_hit_conformers",
        "F2.relative_energy_span_kcal",
        "F2.center_distance_min_angstrom",
    ):
        # A fabricated one-member ensemble would report ok=0 and a 0 kcal span,
        # falsely claiming "no conformational flexibility".
        assert _reason(bundle, feature_id, "sp_product") == "no_conformer_asset"
    assert bundle["provenance"]["f2_conformer_ensembles"] == {}


def test_unreadable_declared_ensemble_reports_its_own_reason(tmp_path: Path) -> None:
    graph, _reactant, _product = _index_space_graph()
    run = tmp_path / "run_l4"
    asset = _asset(
        "qc_broken_conformers",
        species_id="sp_reactant",
        job_type="conformer_search",
        level="L4",
        profile_id=L4_PROFILE,
        run_id=L4_RUN,
        conformer_id="conf_0001",
        evidence={
            "natoms": 4,
            "conformer_ensemble": {"geometry_file": "ens/does_not_exist.xyz"},
        },
    )
    payload = _payload(L4_PROFILE, L4_RUN, [asset], "L4")

    bundle = extract_features(graph, payload, work_dir=run)

    assert "conformer_ensemble_unreadable" in specs.MISSING_REASONS
    assert (
        _reason(bundle, "F2.hit_ratio", "sp_reactant")
        == "conformer_ensemble_unreadable"
    )
    # Rule A5: the declared-but-unreadable ensemble is not silently turned into
    # a "zero conformers" value.
    assert _reason(bundle, "F2.n_valid_conformers", "sp_reactant") == (
        "conformer_ensemble_unreadable"
    )


def test_energy_file_crosscheck_flags_an_unsorted_first_frame(tmp_path: Path) -> None:
    graph, _reactant, _product = _index_space_graph()
    run = tmp_path / "run_l4"
    frames = [
        (
            _atoms(
                (10.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                (1.5, 0.0, 0.0),
                (8.5, 0.0, 0.0),
            ),
            "-100.00000000",
        ),
        (
            _atoms(
                (10.0, 0.0, 0.0),
                (0.0, 0.0, 0.0),
                (1.6, 0.0, 0.0),
                (8.4, 0.0, 0.0),
            ),
            "-100.20000000",
        ),
    ]
    _write_xyz_frames(run / "ens" / "product.xyz", frames)
    (run / "ens" / "product.energies").write_text("1 0.000\n2 0.125\n", encoding="utf-8")
    asset = _asset(
        "qc_unsorted_conformers",
        species_id="sp_reactant",
        job_type="conformer_search",
        level="L4",
        profile_id=L4_PROFILE,
        run_id=L4_RUN,
        conformer_id="conf_0001",
        evidence={
            "natoms": 4,
            "conformer_ensemble": {
                "geometry_file": "ens/product.xyz",
                "energy_file": "ens/product.energies",
                "energy_method": "GFN2-xTB",
            },
        },
    )
    payload = _payload(L4_PROFILE, L4_RUN, [asset], "L4")

    bundle = extract_features(graph, payload, work_dir=run)

    source = bundle["provenance"]["f2_conformer_ensembles"]["sp_reactant"][
        "ensemble_sources"
    ][0]
    assert source["energy_crosscheck"] == "first_frame_not_minimum"
    # Frame comments stay authoritative: energies are still read per frame.
    assert _ok(bundle, "F2.relative_energy_span_kcal", "sp_reactant") == pytest.approx(
        0.2 * HARTREE_TO_KCAL, abs=1e-4
    )
