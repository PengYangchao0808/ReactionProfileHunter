"""Workflow-level pruning of disposable QC scratch.

The calculation contract keeps *results* in ``qc_asset.v1.json`` + ``assets/``;
the per-job ``work/jobs/<obligation_id>/`` tree also holds expensive scratch that
is not part of the result:

* ``gfnff/conf_NNNN/``        ETKDG per-seed GFN-FF topology/log (~8 MB/seed)
* ``opt/conf_NNNN/``          GFN2 per-conformer optimisation directory
* ``*.gbw`` / ``*.densities`` ORCA wavefunction / cube scratch

The runner calls :func:`prune_job_scratch` for a job only after its asset has
been built and flushed, so a dependent job always finds the geometries it
consumes (those live at the job top level, e.g. ``best_conformer.xyz``,
``opt.xyz``, ``ts_seed.xyz``).  Failed jobs keep their scratch for diagnosis.

``rph-c cleanup --run DIR`` exposes the same policy for runs produced before
this hook existed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["prune_job_scratch", "prune_run_scratch"]

_ORCA_SCRATCH_SUFFIXES = {".gbw", ".densities"}


def _remove_tree(path: Path) -> int:
    if not path.exists():
        return 0
    total = sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
    import shutil

    shutil.rmtree(path, ignore_errors=True)
    return total if not path.exists() else 0


def _remove_files(root: Path, suffixes: set[str]) -> int:
    total = 0
    for path in root.rglob("*"):
        if path.is_file() and path.suffix in suffixes:
            try:
                total += path.stat().st_size
                path.unlink()
            except OSError:  # pragma: no cover - best effort
                logger.debug("could not remove scratch file %s", path, exc_info=True)
    return total


def prune_job_scratch(job_dir: Path, job_type: str) -> dict[str, Any]:
    """Remove the disposable scratch of one completed job.

    Returns a small summary (``job_type``, ``removed_bytes``).  Never raises for
    an IO failure: cleanup must not turn a successful QC job into a failure.
    """

    job_dir = Path(job_dir)
    removed = 0
    try:
        if job_type == "conformer_generate":
            removed += _remove_tree(job_dir / "gfnff")
        elif job_type == "conformer_search":
            opt_dir = job_dir / "opt"
            if opt_dir.is_dir():
                for conf_dir in opt_dir.glob("conf_*"):
                    removed += _remove_tree(conf_dir)
        removed += _remove_files(job_dir, _ORCA_SCRATCH_SUFFIXES)
    except OSError:  # pragma: no cover - defensive
        logger.debug("scratch cleanup failed for %s", job_dir, exc_info=True)
    if removed:
        logger.info(
            "pruned %s scratch in %s (%.1f MiB)",
            job_type,
            job_dir,
            removed / 2**20,
        )
    return {"job_dir": str(job_dir), "job_type": job_type, "removed_bytes": removed}


def _infer_job_type(job_dir: Path) -> str:
    # Order matters: the conformer_search job also carries ``accepted.xyz``
    # (it is the seed bank it consumes), so the search markers must be checked
    # before the generation marker or its ``opt/conf_*`` tree would survive.
    if (job_dir / "opt").is_dir() or (job_dir / "conformers.xyz").is_file():
        return "conformer_search"
    if (
        (job_dir / "gfnff").is_dir()
        or (job_dir / "generation_manifest.json").is_file()
        or (job_dir / "stereo.jsonl").is_file()
    ):
        return "conformer_generate"
    if (job_dir / "gsm").is_dir() or (job_dir / "ts_seed.xyz").is_file():
        return "path_scan"
    return "orca"


def prune_run_scratch(run_dir: Path) -> dict[str, Any]:
    """Apply the job-scratch policy to every job directory of a finished run."""

    run_dir = Path(run_dir)
    jobs_dir = run_dir / "work" / "jobs"
    entries: list[dict[str, Any]] = []
    if jobs_dir.is_dir():
        for job_dir in sorted(path for path in jobs_dir.iterdir() if path.is_dir()):
            entries.append(prune_job_scratch(job_dir, _infer_job_type(job_dir)))
    total = sum(item["removed_bytes"] for item in entries)
    return {
        "run_dir": str(run_dir),
        "jobs": entries,
        "removed_bytes": total,
        "count": len(entries),
    }
