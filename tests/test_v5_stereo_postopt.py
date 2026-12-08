"""Post-optimization stereo closure for the V5 L4 CPU job.

The raw gate may rescue a global mirror; the GFN2 step is then re-checked
unconditionally and a frame that flipped (local inversion or otherwise) must be
discarded before it reaches ``conformers.xyz``.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from rph_core.utils import stereo_filter as stereo
from rph_core.v5.planning.conformer import refine


TARGET = "[CH3:1][C@H:2]([OH:3])[C@@H:4]([F:5])[CH3:6]"
LOCAL_INVERTED = "[CH3:1][C@H:2]([OH:3])[C@H:4]([F:5])[CH3:6]"


def _embed(smiles: str, seed: int) -> tuple[Chem.Mol, np.ndarray]:
    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    if AllChem.EmbedMolecule(molecule, randomSeed=int(seed), useRandomCoords=True) != 0:
        raise AssertionError(f"RDKit failed to embed {smiles}")
    return molecule, molecule.GetConformer().GetPositions().copy()


def _write_raw(path: Path, symbols: tuple[str, ...], frames: list[np.ndarray]) -> None:
    lines: list[str] = []
    for index, coords in enumerate(frames):
        lines.append(str(len(symbols)))
        lines.append(f"avgflow frame={index}")
        for symbol, xyz in zip(symbols, coords):
            lines.append(
                f"{symbol:<2s} {xyz[0]:15.10f} {xyz[1]:15.10f} {xyz[2]:15.10f}"
            )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _options() -> dict:
    return {
        "parameters": {
            "stereo": {
                "require_explicit": True,
                "rescue_global_mirror": True,
                "exclude_nitrogen_centres": True,
                "post_opt_check": True,
                "min_accepted": 1,
                "low_yield_ceiling": 10,
            },
            "relaxation": {
                "opt_level": "normal",
                "retry_cycles": 500,
                "per_conformer_timeout_seconds": 60,
                "max_failure_fraction": 0.5,
                "workers": 1,
            },
            "retention": {
                "energy_window_kcal": 6.0,
                "rmsd_threshold_A": 0.5,
                "max_retained": 1000,
                "min_retained": 1,
            },
            "thermochemistry": {
                "enabled": True,
                "scope": "top100",
                "max_pool": 1000,
                "hit_count_guard": {"enabled": False, "min_hit": 5},
                "temperature_k": 298.15,
                "electronic": {
                    "engine": "orca",
                    "method": "HF-3c",
                    "parallel_jobs": 1,
                    "cores_per_job": 1,
                },
                "mrrho": {
                    "engine": "xtb",
                    "gfn2": 2,
                    "parallel_jobs": 1,
                    "cores_per_job": 1,
                    "failure_policy": "defer",
                },
            },
        },
        "energy_window_kcal": 6.0,
        "retention_rule": "free_energy_only",
        "deduplicate": True,
    }


def _obligation() -> dict:
    return {
        "obligation_id": "ob_cpu",
        "depends_on": ["ob_gpu"],
        "charge": 0,
        "multiplicity": 1,
        "reaction_center_bonds": [[2, 4]],
    }


def _fake_runners(monkeypatch: pytest.MonkeyPatch, optimized_coords: list[np.ndarray]) -> None:
    def fake_relaxation(accepted, **_kwargs):
        results = []
        for index, coords in enumerate(optimized_coords):
            results.append(
                {
                    "conf_id": f"conf_{index:04d}",
                    "status": "ok",
                    "energy_hartree": -100.0 + index * 1.0e-5,
                    "coords": np.asarray(coords, dtype=float),
                    "symbols": tuple(accepted[index].symbols),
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

    def fake_hf3c(candidate, out_dir, **_kwargs):
        return {
            "status": "ok",
            "energy_hartree": -200.0 + int(candidate.conf_id[-4:]) * 1.0e-4,
            "error": None,
            "output": str(Path(out_dir) / "hf3c.out"),
        }

    def fake_mrrho(candidate, out_dir, **_kwargs):
        return {
            "status": "ok",
            "g_rrho_hartree": 0.5 + int(candidate.conf_id[-4:]) * 1.0e-5,
            "n_imag": 0,
            "error": None,
            "output": str(Path(out_dir) / "xtb_enso.json"),
        }

    monkeypatch.setattr(refine, "_run_relaxation", fake_relaxation)
    monkeypatch.setattr(refine, "_hf3c_runner", fake_hf3c)
    monkeypatch.setattr(refine, "_mrrho_runner", fake_mrrho)


def test_post_opt_check_discards_locally_inverted_frame(tmp_path: Path) -> None:
    molecule, correct = _embed(TARGET, seed=7)
    _local_mol, inverted = _embed(LOCAL_INVERTED, seed=9)
    symbols = tuple(atom.GetSymbol() for atom in molecule.GetAtoms())
    raw = tmp_path / "raw.xyz"
    _write_raw(raw, symbols, [correct, correct.copy()])
    (tmp_path / "generation_manifest.json").write_text(
        json.dumps({"symbols": list(symbols), "n_frames": 2}), encoding="utf-8"
    )

    # The two raw frames are both target stereochemistry; the second optimized
    # frame is locally inverted, so it must be rejected after relaxation.
    with pytest.MonkeyPatch.context() as patcher:
        _fake_runners(patcher, [correct, inverted])
        with pytest.raises(refine.RefinementError) as exc:
            refine.run_conformer_refinement(
                species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
                raw_ensemble=raw,
                obligation=_obligation(),
                options=_options(),
                directory=tmp_path / "job",
                config={"resources": {"nproc": 1, "total_cores": 1}, "executables": {}},
                resources={"total_cores": 1},
            )
    assert exc.value.code == "post_opt_stereo_failure"
    records = [
        json.loads(line)
        for line in (tmp_path / "job" / "stereo.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    post = [record for record in records if record.get("stage") == "post_opt"]
    assert len(post) == 2
    assert sum(1 for record in post if record["ok"]) == 1
    assert sum(1 for record in post if not record["ok"]) == 1


def test_final_ensemble_is_100_percent_target_stereo_and_mirror_coords_are_written(
    tmp_path: Path,
) -> None:
    molecule, correct = _embed(TARGET, seed=7)
    _molecule_b, correct_b = _embed(TARGET, seed=11)
    _molecule_c, correct_c = _embed(TARGET, seed=13)
    symbols = tuple(atom.GetSymbol() for atom in molecule.GetAtoms())
    mirrored_raw = correct.copy()
    mirrored_raw[:, 0] *= -1.0
    raw = tmp_path / "raw.xyz"
    # One correct frame, one global mirror (must be rescued with x -> -x), and
    # a third distinct target-stereo frame.
    _write_raw(raw, symbols, [correct, mirrored_raw, correct_b])
    (tmp_path / "generation_manifest.json").write_text(
        json.dumps({"symbols": list(symbols), "n_frames": 3}), encoding="utf-8"
    )

    with pytest.MonkeyPatch.context() as patcher:
        _fake_runners(patcher, [correct, correct_b, correct_c])
        payload = refine.run_conformer_refinement(
            species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
            raw_ensemble=raw,
            obligation=_obligation(),
            options=_options(),
            directory=tmp_path / "job",
            config={"resources": {"nproc": 1, "total_cores": 1}, "executables": {}},
            resources={"total_cores": 1},
        )

    assert payload["n_conformers"] >= 1
    accepted = stereo.read_xyz_frames(tmp_path / "job" / "accepted.xyz")
    assert len(accepted) == 3
    # The mirrored raw frame is stored with x -> -x (the rescue coordinate).
    np.testing.assert_allclose(accepted[1].coords[:, 0], correct[:, 0])

    targets = stereo.extract_stereo_targets(TARGET)
    for frame in stereo.read_xyz_frames(payload["conformers_xyz"]):
        decision = stereo.evaluate_frame(
            targets, frame.coords, symbols=frame.symbols
        )
        assert decision.ok, decision.reason

    evidence = payload["evidence"]
    assert evidence["stereo"]["post_opt_pass_rate"] == pytest.approx(1.0)
    assert evidence["conformer_ensemble"]["retention_rule"] == "free_energy_only"
    assert evidence["thermo_status"] == "complete"
    assert evidence["yield_tier"] == "low_yield"


def test_post_opt_check_cannot_be_disabled_by_configuration(
    tmp_path: Path,
) -> None:
    """D8 makes the post-opt re-check unconditional, not a config switch."""

    molecule, correct = _embed(TARGET, seed=7)
    _local_mol, inverted = _embed(LOCAL_INVERTED, seed=9)
    symbols = tuple(atom.GetSymbol() for atom in molecule.GetAtoms())
    raw = tmp_path / "raw.xyz"
    _write_raw(raw, symbols, [correct, correct.copy()])
    (tmp_path / "generation_manifest.json").write_text(
        json.dumps({"symbols": list(symbols), "n_frames": 2}), encoding="utf-8"
    )
    options = _options()
    options["parameters"]["stereo"]["post_opt_check"] = False
    with pytest.MonkeyPatch.context() as patcher:
        _fake_runners(patcher, [correct, inverted])
        with pytest.raises(refine.RefinementError) as exc:
            refine.run_conformer_refinement(
                species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
                raw_ensemble=raw,
                obligation=_obligation(),
                options=options,
                directory=tmp_path / "job",
                config={"resources": {"nproc": 1, "total_cores": 1}, "executables": {}},
                resources={"total_cores": 1},
            )
    assert exc.value.code == "post_opt_stereo_failure"


def test_prefiltered_gpu_accepted_skips_the_raw_gate(tmp_path: Path) -> None:
    """The CPU job consumes accepted.xyz directly and only re-checks post-opt."""

    molecule, correct = _embed(TARGET, seed=11)
    _other, correct_b = _embed(TARGET, seed=12)
    symbols = tuple(atom.GetSymbol() for atom in molecule.GetAtoms())
    accepted = tmp_path / "accepted.xyz"
    _write_raw(accepted, symbols, [correct, correct_b])
    manifest = {
        "symbols": list(symbols),
        "n_frames": 6,
        "n_accepted": 2,
        "target_accepted": 2,
        "stereo_filtered": True,
        "n_mirrored_rescued": 1,
        "accepted_sha256": "sha256:" + __import__("hashlib").sha256(
            accepted.read_bytes()
        ).hexdigest(),
    }
    (tmp_path / "generation_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (tmp_path / "stereo.jsonl").write_text(
        json.dumps({"stage": "raw", "frame_index": 0, "ok": True}) + "\n",
        encoding="utf-8",
    )

    with pytest.MonkeyPatch.context() as patcher:
        _fake_runners(patcher, [correct, correct_b])
        payload = refine.run_conformer_refinement(
            species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
            raw_ensemble=accepted,
            obligation=_obligation(),
            options=_options(),
            directory=tmp_path / "job",
            config={"resources": {"nproc": 1, "total_cores": 1}, "executables": {}},
            resources={"total_cores": 1},
            prefiltered=True,
        )

    evidence = payload["evidence"]
    assert evidence["stereo"]["raw_gate_stage"] == "gpu"
    assert evidence["stereo"]["n_checked"] == 6
    assert evidence["stereo"]["n_mirrored_rescued"] == 1
    assert evidence["conformer_ensemble"]["n_seeds_raw"] == 6
    assert evidence["conformer_ensemble"]["n_accepted_stereo"] == 2
    assert len(stereo.read_xyz_frames(tmp_path / "job" / "accepted.xyz")) == 2
