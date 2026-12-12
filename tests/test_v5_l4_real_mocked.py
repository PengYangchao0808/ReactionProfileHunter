"""End-to-end (mocked QC) tests for the V5 L4 CPU job and asset builder.

No GPU, ORCA or xTB binary is launched: the refinement's low-level runners are
replaced with deterministic stubs, which is exactly the boundary the real
executor uses.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from rph_core.utils import qc_jobs
from rph_core.utils.data_types import QCResult
from rph_core.utils.launch_guard import mint_qc_permit
from rph_core.v5 import contracts
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning.conformer import refine
from rph_core.v5.planning.executor import JobOutcome, RealExecutor, build_real_asset


TARGET = "[CH3:1][C@H:2]([OH:3])[C@@H:4]([F:5])[CH3:6]"

#: Launch site of the CREST ``-mdopt`` ensemble boundary exercised directly
#: here; the real executor mints the same ``qc`` permit while dispatching.
_CREST_ENSEMBLE_SITE = "utils.qc_jobs.run_crest_ensemble"


def _crest_ensemble_permit():
    return mint_qc_permit(
        site=_CREST_ENSEMBLE_SITE,
        run_id="run-test",
        obligation_id="ob-test",
        job_key="job-test",
        attempt=1,
        execution_mode="real",
    )


def _embed(seed: int) -> tuple[tuple[str, ...], np.ndarray]:
    molecule = Chem.AddHs(Chem.MolFromSmiles(TARGET))
    if AllChem.EmbedMolecule(molecule, randomSeed=int(seed), useRandomCoords=True) != 0:
        raise AssertionError("RDKit failed to embed target")
    return (
        tuple(atom.GetSymbol() for atom in molecule.GetAtoms()),
        molecule.GetConformer().GetPositions().copy(),
    )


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
    (path.parent / "generation_manifest.json").write_text(
        json.dumps(
            {
                "model": "avgflow_64m",
                "symbols": list(symbols),
                "natoms": len(symbols),
                "n_frames": len(frames),
                "raw_sha256": "sha256:" + contracts.sha256_file(path),
                "rounds": [{"round": 0, "n_raw": len(frames)}],
            }
        ),
        encoding="utf-8",
    )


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


def _patch_runners(monkeypatch: pytest.MonkeyPatch, frames: list[np.ndarray]) -> None:
    def fake_relaxation(accepted, **_kwargs):
        results = [
            {
                "conf_id": f"conf_{index:04d}",
                "status": "ok",
                "energy_hartree": -100.0 + index * 1.0e-5,
                "coords": np.asarray(frames[index % len(frames)], dtype=float),
                "symbols": tuple(accepted[index].symbols),
                "converged": True,
                "attempts": 1,
                "error": None,
                "output_file": None,
            }
            for index in range(len(accepted))
        ]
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


def _raw_workspace(tmp_path: Path) -> Path:
    symbols, coords = _embed(7)
    mirrored = coords.copy()
    mirrored[:, 0] *= -1.0
    raw = tmp_path / "gpu" / "raw.xyz"
    raw.parent.mkdir(parents=True, exist_ok=True)
    _write_raw(raw, symbols, [coords, mirrored])
    return raw


def test_qc_jobs_boundary_returns_complete_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols, coords = _embed(7)
    raw = _raw_workspace(tmp_path)
    _patch_runners(monkeypatch, [coords])
    result = qc_jobs.run_conformer_search(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        raw_ensemble=raw,
        obligation={
            "obligation_id": "ob_cpu",
            "depends_on": ["ob_gpu"],
            "charge": 0,
            "multiplicity": 1,
            "reaction_center_bonds": [[2, 4]],
        },
        options=_options(),
        directory=tmp_path / "cpu",
        config={"resources": {"nproc": 1}, "executables": {}},
        resources={"total_cores": 1},
    )
    assert result.status == "complete", result.error
    payload = result.extra
    assert payload["n_conformers"] == 1
    for key in (
        "conformers_xyz",
        "conformers_energies",
        "thermo_json",
        "best_conformer",
        "candidates_xyz",
        "basins",
        "stereo_jsonl",
    ):
        assert Path(payload[key]).is_file(), key
    evidence = payload["evidence"]
    assert evidence["conformer_ensemble"]["n_conformers"] == 1
    assert evidence["stereo"]["post_opt_pass_rate"] == pytest.approx(1.0)
    assert evidence["thermochemistry"]["n_valid"] == 1
    assert evidence["yield_tier"] == "low_yield"


def test_executor_builds_a_readable_cpu_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols, coords = _embed(7)
    raw = _raw_workspace(tmp_path)
    _patch_runners(monkeypatch, [coords])

    graph = {
        "graph_id": "graph_cpu_test",
        "content_hash": "sha256:test",
        "species": [{"species_id": "sp_x", "mapped_smiles": TARGET}],
        "steps": [],
        "pathways": [],
    }
    config = {"resources": {"nproc": 1}, "executables": {}}
    executor = RealExecutor(graph=graph, config=config, run_dir=tmp_path / "run")
    executor.outputs_by_obligation["ob_gpu"] = raw

    obligation = {
        "obligation_id": "ob_cpu",
        "job_key": "k" * 64,
        "job_type": "conformer_search",
        "job_spec": "conformer_search",
        "level": "L4",
        "profile_id": "v5_L4_avgflow64m_gfn2_hf3c_v1",
        "species_id": "sp_x",
        "role": "active_species",
        "engine": "xtb",
        "engine_version": "6.7.1",
        "job_options": {"engine": "xtb", **_options()},
        "depends_on": ["ob_gpu"],
        "charge": 0,
        "multiplicity": 1,
        "reaction_center_bonds": [[2, 4]],
    }
    # Dispatch through ``execute`` so the branch's A2 post-fill captures the
    # declared input deck: without it the asset builder refuses to claim done
    # (``input_deck_unavailable``) and the readable-asset contract below fails.
    outcome = executor.execute(obligation)
    assert outcome.status == "done"
    assert outcome.result_geometry is not None and outcome.result_geometry.is_file()
    assert "conformers.xyz" in outcome.extra_files
    assert "thermo.json" in outcome.extra_files
    assert outcome.evidence["engine_actual"] == "xtb+orca"

    asset = build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="run_cpu_test",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path / "run",
        asset_id="qc_cpu0001",
    )
    assert asset["status"] == "done"
    assert asset["engine"] == "xtb"
    assert asset["engine_version"] == "6.7.1"
    kinds = {entry["kind"] for entry in asset["files"]}
    assert {"opt_xyz", "log", "conformers", "thermo"} <= kinds
    ensemble = asset["evidence"]["conformer_ensemble"]
    assert ensemble["energy_basis"] == "hf3c_plus_mrrho"
    assert ensemble["retention_rule"] == "free_energy_only"
    assert ensemble["n_conformers"] == asset["evidence"]["thermochemistry"]["n_valid"]
    assert asset["evidence"]["stereo"]["post_opt_check"] is True
    assert asset["evidence"]["yield_tier"] == "low_yield"

    asset_file = asset_module.build_asset_file(
        run_id="run_cpu_test",
        profile_id=str(obligation["profile_id"]),
        graph_id=graph["graph_id"],
        assets=[asset],
        level="L4",
        units={
            "energy": contracts.UNITS["energy_hartree"],
            "distance": contracts.UNITS["distance_angstrom"],
        },
    )
    contracts.validate_qc_asset(asset_file)


def test_refinement_error_is_mapped_to_a_failed_qc_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _raw_workspace(tmp_path)

    def boom(**_kwargs):
        raise refine.RefinementError("low_stereo_yield", "only 0 frames passed")

    monkeypatch.setattr(refine, "run_conformer_refinement", boom)
    result = qc_jobs.run_conformer_search(
        species={"mapped_smiles": TARGET},
        raw_ensemble=raw,
        obligation={"obligation_id": "ob_cpu"},
        options=_options(),
        directory=tmp_path / "cpu",
        config={},
        resources={},
    )
    assert result.status == "failed"
    assert result.failure_type == "low_stereo_yield"
    assert "only 0 frames" in (result.error or "")


def test_run_xtb_ensemble_uses_one_work_dir_per_frame_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, bool]] = []

    class FakeInterface:
        def __init__(self, **_kwargs):
            pass

        def optimize(self, input_xyz, output_dir, **kwargs):
            calls.append((Path(input_xyz).parent.name, bool(kwargs.get("cycles"))))
            index = int(Path(input_xyz).parent.name.rsplit("_", 1)[-1])
            if index == 1 and not kwargs.get("cycles"):
                return QCResult(
                    success=False,
                    error_message="first attempt failed",
                    output_file=None,
                )
            coords = np.asarray(
                [[float(index), 0.0, 0.0], [0.0, 0.0, 0.0]], dtype=float
            )
            out = Path(output_dir) / "xtbopt.xyz"
            out.write_text("2\nenergy: -10.0\nC 0 0 0\nC 1 0 0\n", encoding="utf-8")
            return QCResult(
                success=True,
                energy=-10.0 - 0.001 * index,
                coordinates=coords,
                converged=True,
                output_file=out,
            )

    monkeypatch.setattr(qc_jobs, "XTBInterface", FakeInterface)
    batch = qc_jobs.run_xtb_ensemble(
        [
            {
                "conf_id": "conf_0000",
                "symbols": ("C", "C"),
                "coords": np.zeros((2, 3)),
            },
            {
                "conf_id": "conf_0001",
                "symbols": ("C", "C"),
                "coords": np.ones((2, 3)),
            },
        ],
        directory=tmp_path / "opt",
        config={"resources": {"nproc": 1}},
        workers=1,
        timeout=10,
        retry_cycles=500,
        max_failure_fraction=0.0,
    )
    assert batch["ok"]
    assert batch["n_ok"] == 2
    assert {call[0] for call in calls} == {"conf_0000", "conf_0001"}
    assert any(attempt_retry for _conf, attempt_retry in calls)
    assert (tmp_path / "opt" / "conf_0000" / "in.xyz").is_file()
    assert (tmp_path / "opt" / "conf_0001" / "in.xyz").is_file()


def test_run_crest_ensemble_maps_optimized_frames_back_to_conf_ids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    specs = [
        {"conf_id": "conf_0000", "symbols": ("C", "H"), "coords": np.zeros((2, 3))},
        {"conf_id": "conf_0001", "symbols": ("C", "H"), "coords": np.ones((2, 3))},
    ]

    def fake_exec(config, name, **kwargs):
        return {"path": f"/fake/{name}"}

    def fake_run(cmd, cwd, **kwargs):
        out = Path(cwd) / "crest_ensemble.xyz"
        out.write_text(
            "2\n-10.000100\nC 0 0 0\nH 1 0 0\n"
            "2\n-9.999900\nC 0 0 1\nH 1 0 1\n",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(qc_jobs, "resolve_executable_config", fake_exec)
    monkeypatch.setattr(qc_jobs.subprocess, "run", fake_run)
    with _crest_ensemble_permit():
        batch = qc_jobs.run_crest_ensemble(
            specs, directory=tmp_path, config={}, charge=0, multiplicity=1, threads=4
        )

    assert batch["engine"] == "crest_mdopt"
    assert batch["n_ok"] == 2 and batch["n_failed"] == 0 and batch["ok"] is True
    assert [row["conf_id"] for row in batch["results"]] == ["conf_0000", "conf_0001"]
    assert batch["results"][0]["energy_hartree"] == pytest.approx(-10.0001)
    assert batch["results"][1]["energy_hartree"] == pytest.approx(-9.9999)


def test_refine_relaxation_dispatches_to_crest_with_job_threads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    captured: dict[str, object] = {}

    def fake_crest(specs, **kwargs):
        captured.update(kwargs)
        return {"results": [], "n_ok": 0, "n_failed": 0, "failure_fraction": 0.0, "ok": False,
                "wall_s": 0.0, "engine": "crest_mdopt", "threads": kwargs.get("threads")}

    monkeypatch.setattr(qc_jobs, "run_crest_ensemble", fake_crest)
    accepted = [SimpleNamespace(symbols=("C",), coords=np.zeros((1, 3)), frame_index=0)]
    refine._run_relaxation(
        accepted,
        directory=tmp_path,
        options={"parameters": {"relaxation": {"engine": "crest", "opt_level": "tight"}}},
        config={},
        resources={"cores_per_worker": 10, "timeout_seconds": 86400},
        charge=0,
        multiplicity=1,
    )
    assert captured["threads"] == 10
    assert captured["opt_level"] == "tight"
