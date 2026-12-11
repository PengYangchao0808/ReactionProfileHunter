"""ETKDGv3 L4 generation contract + no-stereo-gate refinement tests.

No external QC binary is launched: the GFN-FF batch and the GFN2 relaxation are
replaced with deterministic stubs at the same boundaries the real jobs use.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from rph_core.utils import qc_jobs
from rph_core.v5.planning.conformer import etkdg_generate, refine
from rph_core.v5 import contracts

TARGET = "[CH3:1][C@H:2]([OH:3])[C@@H:4]([F:5])[CH3:6]"
SYMBOLS = tuple(
    atom.GetSymbol() for atom in Chem.AddHs(Chem.MolFromSmiles(TARGET)).GetAtoms()
)


def _species() -> dict:
    return {
        "species_id": "sp_test",
        "mapped_smiles": TARGET,
        "smiles": "C[C@H](O)[C@@H](F)C",
        "charge": 0,
        "multiplicity": 1,
    }


def _obligation() -> dict:
    return {
        "obligation_id": "ob_generate",
        "species_id": "sp_test",
        "role": "active_species",
        "charge": 0,
        "multiplicity": 1,
    }


def _fake_gfnff(frames, **_kwargs):
    results = []
    for index, frame in enumerate(frames):
        coords = np.asarray(frame["coords"], dtype=float)
        results.append(
            {
                "conf_id": frame["conf_id"],
                "status": "ok",
                "energy_hartree": -10.0 - 0.001 * index,
                "coords": coords,
                "symbols": tuple(frame["symbols"]),
                "converged": True,
                "attempts": 1,
                "error": None,
                "output_file": None,
            }
        )
    return {
        "results": results,
        "n_total": len(results),
        "n_ok": len(results),
        "n_failed": 0,
        "failure_fraction": 0.0,
        "ok": True,
        "wall_s": 0.1,
    }


def _options(num_conformers: int = 8, target_accepted: int = 0) -> dict:
    return {
        "engine": "etkdg",
        "parameters": {
            "num_conformers": num_conformers,
            "num_threads": 2,
            "target_accepted": target_accepted,
            "preselect_window_kcal": 6.0,
            "gfnff": {"workers": 2, "timeout_seconds": 60},
        },
    }


def test_etkdg_generation_writes_four_file_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(qc_jobs, "run_xtb_ensemble", _fake_gfnff)
    directory = tmp_path / "job"
    payload = etkdg_generate.generate_etkdg_ensemble(
        species=_species(),
        obligation=_obligation(),
        options=_options(),
        directory=directory,
        config={"executables": {"xtb": {"path": "/usr/bin/false"}}},
        resources={"cores_per_worker": 2, "timeout_seconds": 60},
    )
    for name in ("raw.xyz", "accepted.xyz", "stereo.jsonl", "generation_manifest.json"):
        assert (directory / name).is_file(), name
    assert payload["n_frames"] > 0
    assert payload["n_accepted"] > 0
    manifest = json.loads((directory / "generation_manifest.json").read_text())
    assert manifest["engine"] == "etkdg"
    assert manifest["stereo_filtered"] is False
    assert manifest["stereo_gate"] == "disabled"
    assert manifest["etkdg"]["num_conformers"] == 8
    assert manifest["etkdg"]["enforce_chirality"] is True
    assert manifest["raw_sha256"].startswith("sha256:")
    assert manifest["accepted_sha256"].startswith("sha256:")


def test_etkdg_generation_drops_gfnff_per_seed_work_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fake_gfnff_with_scratch(frames, **kwargs):
        directory = Path(kwargs["directory"])
        seed_dir = directory / "conf_0000"
        seed_dir.mkdir(parents=True, exist_ok=True)
        (seed_dir / "xtb.out").write_text("scratch\n")
        (seed_dir / "gfnff_topo").write_text("topology\n")
        return _fake_gfnff(frames, **kwargs)

    monkeypatch.setattr(qc_jobs, "run_xtb_ensemble", _fake_gfnff_with_scratch)
    directory = tmp_path / "job"
    payload = etkdg_generate.generate_etkdg_ensemble(
        species=_species(),
        obligation=_obligation(),
        options=_options(),
        directory=directory,
        config={},
        resources={"cores_per_worker": 2},
    )
    assert not (directory / "gfnff").exists()
    assert (directory / "raw.xyz").is_file()
    manifest = json.loads((directory / "generation_manifest.json").read_text())
    assert manifest["gfnff_work"]["retained"] is False
    assert manifest["gfnff_work"]["removed"] is True
    assert manifest["gfnff_work"]["verified"] is True
    assert manifest["gfnff_work"]["files"] == 2
    assert manifest["n_frames"] == payload["n_frames"]


def test_etkdg_generation_is_reused_without_rerunning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(qc_jobs, "run_xtb_ensemble", _fake_gfnff)
    directory = tmp_path / "job"
    first = etkdg_generate.generate_etkdg_ensemble(
        species=_species(),
        obligation=_obligation(),
        options=_options(),
        directory=directory,
        config={},
        resources={"cores_per_worker": 2},
    )
    second = etkdg_generate.generate_etkdg_ensemble(
        species=_species(),
        obligation=_obligation(),
        options=_options(),
        directory=directory,
        config={},
        resources={"cores_per_worker": 2},
    )
    assert first["reused"] is False
    assert second["reused"] is True


def test_etkdg_generation_low_yield_is_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(qc_jobs, "run_xtb_ensemble", _fake_gfnff)
    with pytest.raises(etkdg_generate.EtkdgGenerationError) as exc:
        etkdg_generate.generate_etkdg_ensemble(
            species=_species(),
            obligation=_obligation(),
            options=_options(target_accepted=9999),
            directory=tmp_path / "job",
            config={},
            resources={"cores_per_worker": 2},
        )
    assert exc.value.code == "low_yield"


def test_qc_jobs_dispatches_etkdg_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(qc_jobs, "run_xtb_ensemble", _fake_gfnff)
    result = qc_jobs.run_conformer_generate(
        species=_species(),
        obligation=_obligation(),
        options=_options(),
        directory=tmp_path / "job",
        config={},
        resources={"cores_per_worker": 2},
    )
    assert result.status == "complete"
    assert Path(str(result.extra["generation_manifest"])).is_file()


def _embed_frames(path: Path, count: int = 2) -> tuple[tuple[str, ...], list[np.ndarray]]:
    molecule = Chem.AddHs(Chem.MolFromSmiles(TARGET))
    coordinates = []
    for seed in range(count):
        if AllChem.EmbedMolecule(
            molecule, randomSeed=seed + 11, useRandomCoords=True
        ) != 0:
            raise AssertionError("RDKit failed to embed target")
        coordinates.append(molecule.GetConformer().GetPositions().copy())
    symbols = tuple(atom.GetSymbol() for atom in molecule.GetAtoms())
    lines: list[str] = []
    for index, coords in enumerate(coordinates):
        lines.append(str(len(symbols)))
        lines.append(f"stereo-gate-disabled frame={index}")
        for symbol, xyz in zip(symbols, coords):
            lines.append(
                f"{symbol:<2s} {xyz[0]:15.10f} {xyz[1]:15.10f} {xyz[2]:15.10f}"
            )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return symbols, coordinates


def test_refinement_skips_stereo_rejection_when_gate_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "raw.xyz"
    symbols, coordinates = _embed_frames(raw)
    manifest = {
        "schema_version": "l4_generation_manifest.v1",
        "engine": "etkdg",
        "engine_version": "test",
        "model": "etkdg_v3",
        "mapped_smiles": TARGET,
        "symbols": list(symbols),
        "n_frames": len(coordinates),
        "n_accepted": len(coordinates),
        "n_stereo_accepted": len(coordinates),
        "stereo_filtered": False,
        "stereo_gate": "disabled",
        "accepted_sha256": "sha256:" + contracts.sha256_file(raw),
        "raw_sha256": "sha256:" + contracts.sha256_file(raw),
    }
    (tmp_path / "generation_manifest.json").write_text(json.dumps(manifest))

    def fake_relaxation(accepted, **_kwargs):
        results = []
        for index, frame in enumerate(accepted):
            results.append(
                {
                    "conf_id": f"conf_{index:04d}",
                    "status": "ok",
                    "energy_hartree": -100.0 - 0.0001 * index,
                    "coords": np.asarray(frame.coords, dtype=float),
                    "symbols": tuple(frame.symbols),
                    "converged": True,
                    "attempts": 1,
                    "error": None,
                    "output_file": None,
                }
            )
        return {
            "results": results,
            "n_total": len(results),
            "n_ok": len(results),
            "n_failed": 0,
            "failure_fraction": 0.0,
            "ok": True,
            "wall_s": 0.1,
        }

    monkeypatch.setattr(refine, "_run_relaxation", fake_relaxation)
    options = {
        "parameters": {
            "stereo_gate": False,
            "stereo": {
                "require_explicit": True,
                "post_opt_check": False,
                "min_accepted": 1,
                "low_yield_ceiling": 10,
            },
            "relaxation": {"opt_level": "normal", "workers": 1},
            "retention": {
                "energy_window_kcal": 6.0,
                "rmsd_threshold_A": 0.5,
                "max_retained": 100,
                "min_retained": 1,
            },
            "thermochemistry": {"enabled": False},
        },
        "retention_rule": "electronic_energy_only",
    }
    payload = refine.run_conformer_refinement(
        species=_species(),
        raw_ensemble=raw,
        obligation={
            "obligation_id": "ob_search",
            "charge": 0,
            "multiplicity": 1,
            "reaction_center_bonds": [[2, 4]],
        },
        options=options,
        directory=tmp_path / "refine",
        config={},
        resources={"cores_per_worker": 1, "total_cores": 1},
        prefiltered=True,
    )
    stereo = payload["evidence"]["stereo"]
    assert stereo["checked"] is False
    assert stereo["reason"] == "stereo_gate_disabled"
    assert stereo["post_opt_check"] is False
    assert stereo["n_rejected"] == 0
    assert payload["n_conformers"] > 0


def test_etkdg_low_window_falls_back_to_lowest_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One GFN-FF artefact must not fail the whole generation.

    The fallback keeps the window frames and fills to the lowest 200 GFN-FF
    frames; the CPU GFN2 job performs the real energy windowing.
    """

    species = {
        "species_id": "sp_flexible",
        "mapped_smiles": "CCCCCCCC",
        "smiles": "CCCCCCCC",
        "charge": 0,
        "multiplicity": 1,
    }
    obligation = {
        "obligation_id": "ob_flex",
        "species_id": "sp_flexible",
        "role": "active_species",
        "charge": 0,
        "multiplicity": 1,
    }

    def fake_batch(frames, **_kwargs):
        results = []
        for index, frame in enumerate(frames):
            # One collapsed artefact far below the normal cluster.
            energy = -100.0 if index == 0 else -99.0 - 1.0e-5 * index
            results.append(
                {
                    "conf_id": frame["conf_id"],
                    "status": "ok",
                    "energy_hartree": energy,
                    "coords": np.asarray(frame["coords"], dtype=float),
                    "symbols": tuple(frame["symbols"]),
                    "converged": True,
                    "attempts": 1,
                    "error": None,
                    "output_file": None,
                }
            )
        return {
            "results": results,
            "n_total": len(results),
            "n_ok": len(results),
            "n_failed": 0,
            "failure_fraction": 0.0,
            "ok": True,
            "wall_s": 0.1,
        }

    monkeypatch.setattr(qc_jobs, "run_xtb_ensemble", fake_batch)
    payload = etkdg_generate.generate_etkdg_ensemble(
        species=species,
        obligation=obligation,
        options={
            "engine": "etkdg",
            "parameters": {
                "num_conformers": 260,
                "num_threads": 2,
                "target_accepted": 256,
                "fallback_frames": 200,
                "preselect_window_kcal": 6.0,
                "gfnff": {"workers": 2, "timeout_seconds": 60},
            },
        },
        directory=tmp_path / "job",
        config={},
        resources={"cores_per_worker": 2, "timeout_seconds": 60},
    )
    manifest = json.loads(
        (tmp_path / "job" / "generation_manifest.json").read_text()
    )
    assert payload["n_frames"] >= 200
    assert manifest["n_window_accepted"] == 1
    assert manifest["n_accepted"] == 200
    assert manifest["preselect_fallback"] == "lowest_n"
    assert manifest["fallback_frames"] == 200
