"""OptTS scan-frame fallback tests for the V5 real executor.

When the scan-seeded OptTS fails (row_013: the 2.66 A peak was a flat shoulder
and 200 cycles opened the forming bonds to ~6 A), the executor retries from the
next scan frames after the peak.  These tests pin the frame ordering and the
retry/selection behaviour with mocked QC jobs -- no binary is required.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rph_core.utils.config_loader import load_config
from rph_core.v5.planning.executor import RealExecutor

_FRAME = "6\nframe\n" + "C 0 0 0\n" + "C 1 0 0\n" + "H 0 1 0\n" + "H 0 0 1\n" + "H 1 1 1\n"


def _write(path: Path, text: str = _FRAME) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _graph() -> dict[str, Any]:
    return {
        "species": [{"species_id": "sp_x", "mapped_smiles": "[CH4:1]"}],
        "steps": [{"step_id": "st_x", "reactants": ["sp_x"], "products": []}],
        "pathways": [],
    }


def _obligation() -> dict[str, Any]:
    return {
        "obligation_id": "ob_ts",
        "job_type": "ts_opt",
        "level": "L3",
        "step_id": "st_x",
        "depends_on": ["ob_scan"],
        "job_options": {"engine": "orca", "task": "opt_ts", "method": "XTB2", "max_cycles": 200},
        "charge": 0,
        "multiplicity": 1,
    }


def _fake_result(tmp_path: Path, *, tag: str, converged: bool, imaginary: float | None) -> SimpleNamespace:
    output_xyz = _write(tmp_path / f"{tag}.xyz")
    output_file = tmp_path / f"{tag}.out"
    output_file.write_text("FINAL SINGLE POINT ENERGY      -70.000000000000\n", encoding="utf-8")
    frequencies = (0.0, 0.0, 0.0, 30.0) + ((imaginary,) if imaginary is not None else ())
    return SimpleNamespace(
        status="complete",
        optimization_converged=converged,
        frequencies_cm1=frequencies,
        output_file=output_file,
        output_xyz=output_xyz,
        orca_version="6.1.1",
        error=None,
    )


def _scan_dir(tmp_path: Path) -> tuple[Path, list[Path]]:
    job = tmp_path / "work" / "jobs" / "ob_scan"
    frames = [_write(job / f"best_conformer_surface_scan_abc.{index:03d}.xyz") for index in range(1, 6)]
    _write(job / "best_conformer_surface_scan_abc_start.xyz")
    _write(job / "best_conformer_surface_scan_abc_trj.xyz")
    _write(job / "ts_seed.xyz")
    return job, frames


def _executor(tmp_path: Path, config: dict[str, Any] | None = None) -> RealExecutor:
    return RealExecutor(graph=_graph(), config=config or load_config(), run_dir=tmp_path)


def test_fallback_frames_follow_the_peak(tmp_path: Path) -> None:
    _, frames = _scan_dir(tmp_path)
    executor = _executor(tmp_path)
    executor.scan_frames["st_x"] = frames
    executor.scan_evidence["st_x"] = {"ts_seed_frame_index": 1}

    selected = executor._ts_fallback_frames(_obligation())
    assert [path.name for path in selected] == [
        "best_conformer_surface_scan_abc.003.xyz",
        "best_conformer_surface_scan_abc.004.xyz",
    ]


def test_fallback_frames_are_discovered_from_disk(tmp_path: Path) -> None:
    _, frames = _scan_dir(tmp_path)
    executor = _executor(tmp_path)
    executor.scan_evidence["st_x"] = {"ts_seed_frame_index": 0}

    selected = executor._ts_fallback_frames(_obligation())
    assert [path.name for path in selected] == [
        "best_conformer_surface_scan_abc.002.xyz",
        "best_conformer_surface_scan_abc.003.xyz",
    ]
    assert len(frames) == 5


def test_scan_success_does_not_trigger_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, frames = _scan_dir(tmp_path)
    executor = _executor(tmp_path)
    executor.outputs_by_obligation["ob_scan"] = frames[1]
    executor.scan_frames["st_x"] = frames
    executor.scan_evidence["st_x"] = {"ts_seed_frame_index": 1}

    calls: list[str] = []

    def _fake_run(*_args: Any, **kwargs: Any) -> SimpleNamespace:
        calls.append(str(kwargs.get("directory") or _args[2]))
        return _fake_result(tmp_path, tag="primary", converged=True, imaginary=-120.0)

    monkeypatch.setattr("rph_core.v5.planning.executor.qc_jobs.run_optimization", _fake_run)
    outcome = executor._run_ts_opt(_obligation())
    assert outcome.status == "done"
    assert len(calls) == 1
    assert "ts_seed_fallback" not in outcome.evidence
    assert executor.frequencies_by_key[("ts", "st_x")] == (0.0, 0.0, 0.0, 30.0, -120.0)


def test_failed_primary_retries_the_next_peak_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, frames = _scan_dir(tmp_path)
    executor = _executor(tmp_path)
    executor.outputs_by_obligation["ob_scan"] = frames[1]
    executor.scan_frames["st_x"] = frames
    executor.scan_evidence["st_x"] = {"ts_seed_frame_index": 1}

    calls: list[Path] = []

    def _fake_run(
        _spec: Any, _base: Path, directory: Path, _config: Any, **_kwargs: Any
    ) -> SimpleNamespace:
        calls.append(Path(directory))
        if len(calls) == 1:
            return _fake_result(tmp_path, tag="primary", converged=False, imaginary=None)
        return _fake_result(tmp_path, tag="second", converged=True, imaginary=-120.0)

    monkeypatch.setattr("rph_core.v5.planning.executor.qc_jobs.run_optimization", _fake_run)
    outcome = executor._run_ts_opt(_obligation())

    assert outcome.status == "done"
    assert len(calls) == 2
    assert calls[1].name == "frame_01"
    assert calls[1].parent.name == "seed_sweep"
    fallback = outcome.evidence["ts_seed_fallback"]
    # The policy names the whole fallback chain, not the branch that succeeded:
    # the frame sweep is followed by the prior-level TS, so a sweep win still
    # records ``+prior_ts``.
    assert fallback["policy"] == "scan_frame_sweep+prior_ts"
    assert fallback["selected"] == "best_conformer_surface_scan_abc.003.xyz"
    assert len(fallback["attempts"]) == 1
    assert fallback["attempts"][0]["frame"] == "best_conformer_surface_scan_abc.003.xyz"
    assert fallback["primary"]["converged"] is False
    assert fallback["attempts"][0]["converged"] is True


def test_all_fallback_frames_failing_keeps_the_primary_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, frames = _scan_dir(tmp_path)
    executor = _executor(tmp_path)
    executor.outputs_by_obligation["ob_scan"] = frames[1]
    executor.scan_frames["st_x"] = frames
    executor.scan_evidence["st_x"] = {"ts_seed_frame_index": 1}

    calls = {"n": 0}

    def _fake_run(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        calls["n"] += 1
        return _fake_result(tmp_path, tag=f"try{calls['n']}", converged=False, imaginary=None)

    monkeypatch.setattr("rph_core.v5.planning.executor.qc_jobs.run_optimization", _fake_run)
    outcome = executor._run_ts_opt(_obligation())

    assert outcome.status == "failed"
    assert calls["n"] == 3  # primary + two fallback frames
    fallback = outcome.evidence["ts_seed_fallback"]
    assert fallback["selected"] is None
    assert len(fallback["attempts"]) == 2


def test_default_fallback_frame_count_is_configured() -> None:
    config = load_config()
    assert config["v5"]["planning"]["select"]["ts_seed_fallback_frames"] == 2
