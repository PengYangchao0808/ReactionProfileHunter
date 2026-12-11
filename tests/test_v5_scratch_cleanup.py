"""Workflow-level scratch pruning tests (no real QC binaries)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rph_core.v5.planning import scratch_cleanup


def _touch(path: Path, payload: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def test_conformer_generate_keeps_result_files_and_drops_gfnff_tree(tmp_path: Path) -> None:
    job = tmp_path / "job"
    for name in ("raw.xyz", "accepted.xyz", "stereo.jsonl", "generation_manifest.json"):
        _touch(job / name)
    _touch(job / "gfnff/conf_0000/gfnff_topo", b"t" * 1024)
    _touch(job / "gfnff/conf_0001/xtb.out", b"o" * 128)

    summary = scratch_cleanup.prune_job_scratch(job, "conformer_generate")

    assert not (job / "gfnff").exists()
    assert (job / "raw.xyz").is_file()
    assert (job / "accepted.xyz").is_file()
    assert (job / "generation_manifest.json").is_file()
    assert summary["removed_bytes"] > 0


def test_conformer_search_keeps_ensemble_and_drops_per_conformer_opt(tmp_path: Path) -> None:
    job = tmp_path / "job"
    for name in ("accepted.xyz", "conformers.xyz", "best_conformer.xyz", "energies.jsonl"):
        _touch(job / name)
    _touch(job / "opt/conf_0000/xtbopt.xyz")
    _touch(job / "opt/conf_0000/xtbtopo.mol")
    _touch(job / "opt/conf_0001/xtbopt.xyz")
    _touch(job / "scratch.gbw", b"g" * 64)
    _touch(job / "cube.densities", b"d" * 64)

    summary = scratch_cleanup.prune_job_scratch(job, "conformer_search")

    assert not (job / "opt/conf_0000").exists()
    assert not (job / "opt/conf_0001").exists()
    assert not (job / "scratch.gbw").exists()
    assert not (job / "cube.densities").exists()
    assert (job / "best_conformer.xyz").is_file()
    assert (job / "conformers.xyz").is_file()
    assert summary["removed_bytes"] > 0


def test_orca_scratch_is_dropped_but_output_and_xyz_survive(tmp_path: Path) -> None:
    job = tmp_path / "job"
    _touch(job / "input.xyz")
    _touch(job / "opt.xyz")
    _touch(job / "output.out")
    _touch(job / "best_conformer_abc.gbw", b"g" * 32)
    _touch(job / "best_conformer_abc.densities", b"d" * 32)
    _touch(job / "best_conformer_abc.densitiesinfo", b"i" * 8)

    scratch_cleanup.prune_job_scratch(job, "single_point")

    assert not (job / "best_conformer_abc.gbw").exists()
    assert not (job / "best_conformer_abc.densities").exists()
    assert (job / "best_conformer_abc.densitiesinfo").is_file()
    assert (job / "output.out").is_file()
    assert (job / "opt.xyz").is_file()


def test_prune_run_infers_search_when_accepted_xyz_is_present(tmp_path: Path) -> None:
    # The search job consumes accepted.xyz, so its job dir contains both the
    # seed bank and opt/conf_*; the inference must not classify it as
    # conformer_generate (which would leave the per-conformer tree behind).
    run = tmp_path / "run"
    search = run / "work/jobs/ob_search"
    _touch(search / "accepted.xyz")
    _touch(search / "conformers.xyz")
    _touch(search / "opt/conf_0000/xtbopt.xyz")

    summary = scratch_cleanup.prune_run_scratch(run)

    assert not (search / "opt/conf_0000").exists()
    assert (search / "conformers.xyz").is_file()
    assert summary["removed_bytes"] > 0


def test_prune_run_scratch_infers_job_types(tmp_path: Path) -> None:
    run = tmp_path / "run"
    generate = run / "work/jobs/ob_generate"
    search = run / "work/jobs/ob_search"
    orca = run / "work/jobs/ob_sp"
    _touch(generate / "raw.xyz")
    _touch(generate / "gfnff/conf_0000/gfnff_topo")
    _touch(search / "conformers.xyz")
    _touch(search / "opt/conf_0000/xtbopt.xyz")
    _touch(orca / "output.out")
    _touch(orca / "huge.gbw", b"g" * 256)

    summary = scratch_cleanup.prune_run_scratch(run)

    assert summary["count"] == 3
    assert not (generate / "gfnff").exists()
    assert not (search / "opt/conf_0000").exists()
    assert not (orca / "huge.gbw").exists()
    assert (generate / "raw.xyz").is_file()
    assert (search / "conformers.xyz").is_file()
    assert (orca / "output.out").is_file()
    assert summary["removed_bytes"] > 0


def test_cleanup_cli_reports_freed_bytes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from rph_core.v5.planning import cli

    run = tmp_path / "run"
    _touch(run / "work/jobs/ob_sp/output.out")
    _touch(run / "work/jobs/ob_sp/huge.gbw", b"g" * 128)

    assert cli.main(["cleanup", "--run", str(run)]) == 0
    out = capsys.readouterr().out
    assert "cleanup:" in out
    assert "freed=" in out
    assert not (run / "work/jobs/ob_sp/huge.gbw").exists()
