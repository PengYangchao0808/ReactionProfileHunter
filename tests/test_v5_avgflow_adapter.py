"""Contract tests for the AvgFlow subprocess adapter and GPU job boundary.

No GPU/JAX here: ``subprocess.run`` is replaced and the launcher's outputs are
written by the fake, exactly as the real launcher would.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from rph_core.utils import avgflow_interface, qc_jobs
from rph_core.utils.launch_guard import mint_qc_permit
from rph_core.v5 import contracts

#: The launch site guarded for a direct call in these unit tests; the real
#: executor mints the same ``qc`` permit while it dispatches the obligation.
_AVGFLOW_GENERATE_SITE = "utils.avgflow_interface.generate_raw_ensemble"


def _generate_raw_ensemble(**kwargs):
    """Call the AvgFlow launch boundary under a scoped qc permit (D-5)."""

    with mint_qc_permit(
        site=_AVGFLOW_GENERATE_SITE,
        run_id="run-test",
        obligation_id="ob-test",
        job_key="job-test",
        attempt=1,
        execution_mode="real",
    ):
        return avgflow_interface.generate_raw_ensemble(**kwargs)


def _config(tmp_path: Path, *, enabled: bool = True, generation_config: Path | None = None) -> dict:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n", encoding="utf-8")
    checkpoint = tmp_path / "avgflow_64m.pkl"
    checkpoint.write_bytes(b"fake-checkpoint")
    payload = {
        "v5": {
            "avgflow": {
                "enabled": enabled,
                "repo": str(repo),
                "python": str(python),
                "checkpoint": str(checkpoint),
                "generation_config": str(generation_config) if generation_config else "",
                "n_steps": 100,
                "solver": "euler",
                "t_schedule": "uniform",
                "timeout_seconds": 60,
            }
        }
    }
    return payload


def _fake_completed(command, *, returncode=0, stdout="", stderr="") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(command, returncode, stdout, stderr)


def _write_outputs(
    out_dir: Path,
    *,
    symbols: tuple[str, ...],
    n_frames: int,
    smiles: str,
    checkpoint_sha: str,
    raw_sha: str | None = None,
    generation_config_sha256: str | None = None,
    target_accepted: int = 0,
    n_accepted: int | None = None,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for index in range(n_frames):
        lines.append(str(len(symbols)))
        lines.append(f"avgflow frame={index}")
        for symbol in symbols:
            lines.append(f"{symbol} 0.0 0.0 0.0")
    raw = out_dir / "raw.xyz"
    raw.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if target_accepted > 0:
        accepted_n = int(n_accepted if n_accepted is not None else target_accepted)
        accepted_lines: list[str] = []
        for index in range(accepted_n):
            accepted_lines.append(str(len(symbols)))
            accepted_lines.append(f"avgflow frame={index} mirrored=0")
            for symbol in symbols:
                accepted_lines.append(f"{symbol} 0.0 0.0 0.0")
        (out_dir / "accepted.xyz").write_text(
            "\n".join(accepted_lines) + "\n", encoding="utf-8"
        )
        (out_dir / "stereo.jsonl").write_text(
            "".join(
                json.dumps({"stage": "raw", "frame_index": index, "ok": True})
                + "\n"
                for index in range(accepted_n)
            ),
            encoding="utf-8",
        )
    manifest = {
        "schema_version": "avgflow_generation.v1",
        "model": "avgflow_64m",
        "checkpoint_sha256": checkpoint_sha,
        "smiles": smiles,
        "symbols": list(symbols),
        "natoms": len(symbols),
        "n_seeds": n_frames,
        "n_frames": n_frames,
        "target_accepted": target_accepted,
        "max_raw_conformers": n_frames,
        "n_accepted": int(n_accepted if n_accepted is not None else (target_accepted if target_accepted else 0)),
        "stereo_filtered": bool(target_accepted),
        "n_mirrored_rescued": 0,
        "stereo": {"stage": "raw", "n_checked": n_frames, "n_accepted": int(n_accepted if n_accepted is not None else (target_accepted if target_accepted else 0))},
        "n_steps": 100,
        "solver": "euler",
        "t_schedule": "uniform",
        "batch_size": 2,
        "device": "gpu",
        "jax_version": "0.5.0",
        "job_seed": 123,
        "np_seed": 456,
        "rounds": [{"round": 0, "n_raw": n_frames}],
        "generation_config_sha256": generation_config_sha256,
        "raw_sha256": raw_sha or ("sha256:" + contracts.sha256_file(raw)),
        "accepted_sha256": (
            "sha256:" + contracts.sha256_file(out_dir / "accepted.xyz")
            if target_accepted
            else None
        ),
        "complete": True,
    }
    (out_dir / "generation_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )


def test_generate_raw_ensemble_builds_the_full_request(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 4, "round_raw_size": 2}}
    directory = tmp_path / "job"
    captured: list[list[str]] = []

    def fake_run(command, **kwargs):
        captured.append(list(command))
        checks = avgflow_interface.preflight(species, config)
        _write_outputs(
            directory,
            symbols=tuple(checks["symbols"]),
            n_frames=4,
            smiles="CCO",
            checkpoint_sha=checks["checkpoint_sha256"],
        )
        return _fake_completed(command, stdout="ok\n")

    with patch.object(avgflow_interface.subprocess, "run", side_effect=fake_run):
        payload = _generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )

    assert payload["n_frames"] == 4
    assert payload["reused"] is False
    assert payload["evidence"]["model"] == "avgflow_64m"
    assert payload["evidence"]["n_seeds_raw"] == 4
    assert (directory / "avgflow.log").is_file()
    assert (directory / ".avgflow_gpu.lock").is_file()
    command = captured[0]
    assert "--n-seeds" in command and command[command.index("--n-seeds") + 1] == "4"
    assert "--round-size" in command and command[command.index("--round-size") + 1] == "2"
    assert "--np-seed" in command


def test_completed_generation_is_reused_without_a_subprocess(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 2, "round_raw_size": 2}}
    directory = tmp_path / "job"
    checks = avgflow_interface.preflight(species, config)
    _write_outputs(
        directory,
        symbols=tuple(checks["symbols"]),
        n_frames=2,
        smiles="CCO",
        checkpoint_sha=checks["checkpoint_sha256"],
    )

    with patch.object(
        avgflow_interface.subprocess,
        "run",
        side_effect=AssertionError("completed generation must not relaunch"),
    ):
        payload = avgflow_interface.generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )
    assert payload["reused"] is True
    assert payload["n_frames"] == 2


def test_raw_hash_mismatch_forces_regeneration(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 2, "round_raw_size": 2}}
    directory = tmp_path / "job"
    checks = avgflow_interface.preflight(species, config)
    _write_outputs(
        directory,
        symbols=tuple(checks["symbols"]),
        n_frames=2,
        smiles="CCO",
        checkpoint_sha=checks["checkpoint_sha256"],
    )
    (directory / "raw.xyz").write_text("tampered\n", encoding="utf-8")
    calls: list[int] = []

    def fake_run(command, **kwargs):
        calls.append(1)
        _write_outputs(
            directory,
            symbols=tuple(checks["symbols"]),
            n_frames=2,
            smiles="CCO",
            checkpoint_sha=checks["checkpoint_sha256"],
        )
        return _fake_completed(command)

    with patch.object(avgflow_interface.subprocess, "run", side_effect=fake_run):
        payload = _generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )
    assert len(calls) == 1
    assert payload["reused"] is False


@pytest.mark.parametrize("returncode,expected", [(10, 10), (11, 11), (12, 12), (13, 13)])
def test_launcher_exit_codes_are_preserved(tmp_path: Path, returncode: int, expected: int) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 2, "round_raw_size": 2}}
    with patch.object(
        avgflow_interface.subprocess,
        "run",
        return_value=_fake_completed(["launcher"], returncode=returncode, stderr="boom"),
    ):
        with pytest.raises(avgflow_interface.AvgFlowError) as exc:
            _generate_raw_ensemble(
                species=species,
                obligation=obligation,
                options=options,
                directory=tmp_path / "job",
                config=config,
            )
    assert exc.value.code == expected
    assert "boom" in exc.value.detail


def test_symbol_mismatch_fails_loud(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 2, "round_raw_size": 2}}
    directory = tmp_path / "job"

    def fake_run(command, **kwargs):
        _write_outputs(
            directory,
            symbols=("C", "C", "O", "H", "H", "H", "H", "H", "N"),
            n_frames=2,
            smiles="CCO",
            checkpoint_sha="sha256:whatever",
        )
        return _fake_completed(command)

    with patch.object(avgflow_interface.subprocess, "run", side_effect=fake_run):
        with pytest.raises(avgflow_interface.AvgFlowError) as exc:
            _generate_raw_ensemble(
                species=species,
                obligation=obligation,
                options=options,
                directory=directory,
                config=config,
            )
    assert exc.value.code == avgflow_interface.EXIT_ATOM_LIMIT
    assert exc.value.reason == "atom_order_mismatch"


def test_incomplete_generation_fails_loud(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 4, "round_raw_size": 2}}
    directory = tmp_path / "job"

    def fake_run(command, **kwargs):
        checks = avgflow_interface.preflight(species, config)
        _write_outputs(
            directory,
            symbols=tuple(checks["symbols"]),
            n_frames=2,
            smiles="CCO",
            checkpoint_sha=checks["checkpoint_sha256"],
        )
        return _fake_completed(command)

    with patch.object(avgflow_interface.subprocess, "run", side_effect=fake_run):
        with pytest.raises(avgflow_interface.AvgFlowError) as exc:
            _generate_raw_ensemble(
                species=species,
                obligation=obligation,
                options=options,
                directory=directory,
                config=config,
            )
    assert exc.value.code == avgflow_interface.EXIT_OOM
    assert exc.value.reason == "incomplete_generation"


def test_preflight_rejects_nitrogen_stereocentre_before_gpu_generation(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    smiles = "[N@+:1]([O-:2])([CH3:3])([CH2:4][CH3:5])[CH2:6][CH2:7][CH3:8]"
    with pytest.raises(avgflow_interface.AvgFlowError) as exc:
        avgflow_interface.preflight({"mapped_smiles": smiles}, config)
    assert exc.value.code == avgflow_interface.EXIT_ATOM_LIMIT
    assert exc.value.reason == "stereo_nitrogen_stereocentre"


def test_missing_generation_config_fails_preflight(tmp_path: Path) -> None:
    config = _config(tmp_path, generation_config=tmp_path / "does-not-exist.yaml")
    with pytest.raises(avgflow_interface.AvgFlowError) as exc:
        avgflow_interface.preflight({"mapped_smiles": "CCO"}, config)
    assert exc.value.code == avgflow_interface.EXIT_CHECKPOINT
    assert exc.value.reason == "generation_config_missing"


def test_gpu_job_boundary_maps_success_and_failure(tmp_path: Path) -> None:
    config = _config(tmp_path)
    checks = avgflow_interface.preflight({"mapped_smiles": "CCO"}, config)
    directory = tmp_path / "job"
    _write_outputs(
        directory,
        symbols=tuple(checks["symbols"]),
        n_frames=2,
        smiles="CCO",
        checkpoint_sha=checks["checkpoint_sha256"],
    )
    result = qc_jobs.run_conformer_generate(
        species={"species_id": "sp_x", "mapped_smiles": "CCO"},
        obligation={"run_id": "run", "obligation_id": "ob_gpu"},
        options={"parameters": {"n_seeds_raw": 2, "round_raw_size": 2}},
        directory=directory,
        config=config,
    )
    assert result.status == "complete"
    assert result.extra["reused"] is True
    assert Path(result.extra["raw_xyz"]).is_file()


def test_changed_generation_config_invalidates_reuse(tmp_path: Path) -> None:
    config_path = tmp_path / "gen.yaml"
    config_path.write_text("n_steps: 10\n", encoding="utf-8")
    config = _config(tmp_path, generation_config=config_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {"parameters": {"n_seeds_raw": 2, "round_raw_size": 2}}
    directory = tmp_path / "job"
    checks = avgflow_interface.preflight(species, config)
    first_sha = "sha256:" + contracts.sha256_file(config_path)

    def first_run(command, **kwargs):
        _write_outputs(
            directory,
            symbols=tuple(checks["symbols"]),
            n_frames=2,
            smiles="CCO",
            checkpoint_sha=checks["checkpoint_sha256"],
            generation_config_sha256=first_sha,
        )
        return _fake_completed(command)

    with patch.object(avgflow_interface.subprocess, "run", side_effect=first_run):
        first = _generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )
    assert first["reused"] is False

    config_path.write_text("n_steps: 20\n", encoding="utf-8")
    relaunched: list[int] = []

    def second_run(command, **kwargs):
        relaunched.append(1)
        checks_now = avgflow_interface.preflight(species, config)
        _write_outputs(
            directory,
            symbols=tuple(checks_now["symbols"]),
            n_frames=2,
            smiles="CCO",
            checkpoint_sha=checks_now["checkpoint_sha256"],
            generation_config_sha256="sha256:" + contracts.sha256_file(config_path),
        )
        return _fake_completed(command)

    with patch.object(avgflow_interface.subprocess, "run", side_effect=second_run):
        second = _generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )
    assert relaunched == [1]
    assert second["reused"] is False


def test_adaptive_target_mode_passes_target_and_exposes_accepted(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {
        "parameters": {
            "target_accepted": 2,
            "max_raw_conformers": 4,
            "round_raw_size": 2,
        }
    }
    directory = tmp_path / "job"
    captured: list[list[str]] = []

    def fake_run(command, **kwargs):
        captured.append(list(command))
        checks = avgflow_interface.preflight(species, config)
        _write_outputs(
            directory,
            symbols=tuple(checks["symbols"]),
            n_frames=4,
            smiles="CCO",
            checkpoint_sha=checks["checkpoint_sha256"],
            target_accepted=2,
            n_accepted=2,
        )
        return _fake_completed(command, stdout="ok\n")

    with patch.object(avgflow_interface.subprocess, "run", side_effect=fake_run):
        payload = _generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )
    assert payload["n_accepted"] == 2
    assert payload["target_accepted"] == 2
    assert Path(payload["accepted_xyz"]).is_file()
    assert payload["evidence"]["stereo_filtered"] is True
    command = captured[0]
    assert command[command.index("--target-accepted") + 1] == "2"
    assert command[command.index("--n-seeds") + 1] == "4"


def test_adaptive_low_yield_fails_with_exit_14(tmp_path: Path) -> None:
    config = _config(tmp_path)
    species = {"species_id": "sp_x", "mapped_smiles": "CCO"}
    obligation = {"run_id": "run", "obligation_id": "ob_gpu"}
    options = {
        "parameters": {
            "target_accepted": 2,
            "max_raw_conformers": 4,
            "round_raw_size": 2,
        }
    }
    directory = tmp_path / "job"

    def fake_run(command, **kwargs):
        checks = avgflow_interface.preflight(species, config)
        _write_outputs(
            directory,
            symbols=tuple(checks["symbols"]),
            n_frames=4,
            smiles="CCO",
            checkpoint_sha=checks["checkpoint_sha256"],
            target_accepted=2,
            n_accepted=1,
        )
        return _fake_completed(command)

    with patch.object(avgflow_interface.subprocess, "run", side_effect=fake_run):
        with pytest.raises(avgflow_interface.AvgFlowError) as exc:
            _generate_raw_ensemble(
                species=species,
                obligation=obligation,
                options=options,
                directory=directory,
                config=config,
            )
    assert exc.value.code == avgflow_interface.EXIT_LOW_YIELD
    assert exc.value.reason == "low_stereo_yield"
