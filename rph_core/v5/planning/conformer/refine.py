"""V5 L4 CPU refinement job (``conformer_search``).

Pipeline (fixed order, no CREST fallback)::

    generation ensemble -> stereo gate -> GFN2-xTB relax -> post-opt stereo
    -> symmetry-aware dedup -> 6 kcal electronic candidates
    -> retention rule:
         free_energy_only      HF-3c SP + xTB SPH/mRRHO -> G-sorted ensemble
         electronic_energy_only  no thermo layer -> E_GFN2-sorted ensemble

The generation engine is upstream of this job (AvgFlow 64M or CREST GFN-FF);
``prefiltered=True`` means the generation job already applied the raw stereo
gate *and* the engine-level energy window.

Every stage writes a resumable artifact inside the job directory.  In
``free_energy_only`` mode ``conformers.xyz`` contains only frames with a
complete free energy, sorted by ``G = E_HF3c + G_RRHO``.  In
``electronic_energy_only`` mode it contains every retained candidate sorted by
the GFN2 electronic energy, and the lowest one is ``best_conformer.xyz`` --
the geometry the L4 r2SCAN-3c ranking single point consumes.  ``candidates.xyz``
stays internal and is never declared as an F2 conformer source.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import shutil
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from rph_core.utils import conformer_ensemble, qc_jobs
from rph_core.utils.conformer_ensemble import (
    OptimizedConformer,
    select_candidates,
    write_ensemble_frames,
    write_energy_table,
)
from rph_core.utils.json_io import write_json_atomic
from rph_core.utils.qc_models import QCJobSpec
from rph_core.utils.resource_utils import mem_to_mb, resolve_executable_config
from rph_core.utils.stereo_filter import (
    StereoError,
    StereoFrame,
    StereoPass,
    StereoTargets,
    evaluate_frame,
    extract_stereo_targets,
    filter_post_opt_frames,
    filter_raw_frames,
    read_xyz_frames,
)
from rph_core.utils.thermo_ensemble import (
    ThermoCandidate,
    ThermoEnsemble,
    ThermoOptions,
    run_thermo_ensemble,
    write_thermo_artifacts,
)
from rph_core.v5 import contracts
from rph_core.utils.qc_interface import XTBInterface

logger = logging.getLogger(__name__)

__all__ = ["RefinementError", "run_conformer_refinement"]

#: Retention calibers the CPU job can produce.  ``free_energy_only`` keeps the
#: HF-3c/mRRHO ensemble; ``electronic_energy_only`` ranks by the GFN2
#: electronic energy and skips the thermochemistry layer entirely.  The shared
#: default must match the planning side (``profiles.expected_evidence``) so a
#: spec without an explicit rule cannot mean two different ensembles.
_RETENTION_RULES: frozenset[str] = frozenset(contracts.CONFORMER_RETENTION_RULES)


class RefinementError(RuntimeError):
    """A CPU refinement failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str, *, extra: Mapping[str, Any] | None = None) -> None:
        self.code = str(code)
        self.extra = dict(extra or {})
        super().__init__(f"{self.code}: {message}")


# ---------------------------------------------------------------------------
# Option helpers
# ---------------------------------------------------------------------------


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _parameters(options: Mapping[str, Any]) -> Mapping[str, Any]:
    return _mapping(options.get("parameters"))


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _read_stereo_records(path: Path) -> tuple[dict[str, Any], ...]:
    if not path.is_file():
        return ()
    records: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, Mapping):
                records.append(dict(item))
    except (OSError, ValueError):
        return ()
    return tuple(records)


def _write_jsonl_atomic(path: Path, records: Sequence[Mapping[str, Any]]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    lines = [json.dumps(dict(record), sort_keys=True) for record in records]
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    tmp.replace(path)
    return path


def _sha256_symbols(symbols: Sequence[str]) -> str:
    payload = ",".join(str(item) for item in symbols).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _relative_to_run_root(path: Path) -> str:
    """Render a job artifact relative to the run root (``<out>``) when possible."""

    path = Path(path)
    # ``<out>/work/jobs/<obligation_id>/<name>``
    try:
        run_root = path.parents[3]
        return path.relative_to(run_root).as_posix()
    except (IndexError, ValueError):
        return str(path)


# ---------------------------------------------------------------------------
# Stage helpers
# ---------------------------------------------------------------------------


def _load_upstream_manifest(
    raw_ensemble: Path,
    obligation: Mapping[str, Any],
    *,
    prefiltered: bool = False,
) -> dict[str, Any]:
    manifest_path = raw_ensemble.parent / "generation_manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(payload, Mapping):
                manifest = dict(payload)
        except (OSError, ValueError):
            manifest = {}
    hash_key = "accepted_sha256" if prefiltered else "raw_sha256"
    expected = str(manifest.get(hash_key) or "")
    if expected:
        actual = contracts.sha256_file(raw_ensemble)
        if actual.lower() != str(expected).split(":", 1)[-1].lower():
            raise RefinementError(
                "raw_hash_mismatch",
                f"{hash_key} {actual} != manifest {expected}; the GPU seed "
                "bank was replaced after generation completed",
            )
    dependency = [str(item) for item in obligation.get("depends_on") or []]
    engine = str(manifest.get("engine") or "")
    # Legacy AvgFlow manifests predate the device/engine fields; a prefiltered
    # asset without them is still a GPU-gated seed bank.
    device = str(
        manifest.get("device") or ("gpu" if engine in {"", "avgflow"} else "cpu")
    )
    generator = {
        "inherited_from": dependency[0] if dependency else None,
        "engine": engine,
        "engine_version": manifest.get("engine_version"),
        "model": str(manifest.get("model") or engine or "avgflow_64m"),
        "method": manifest.get("method"),
        "device": device,
        "checkpoint_sha256": manifest.get("checkpoint_sha256"),
        "n_seeds_raw": int(manifest.get("n_frames") or manifest.get("n_seeds") or 0),
        # ``n_stereo_accepted`` and ``n_accepted`` are distinct steps for CREST
        # (stereo gate, then the engine-level energy window); older AvgFlow
        # manifests only carry ``n_accepted`` (already stereo-gated).
        "n_stereo_accepted": int(
            manifest.get("n_stereo_accepted") or manifest.get("n_accepted") or 0
        ),
        "n_accepted": int(manifest.get("n_accepted") or 0),
        "target_accepted": int(manifest.get("target_accepted") or 0),
        "stereo_filtered": bool(manifest.get("stereo_filtered", False)),
        "n_mirrored_rescued": int(manifest.get("n_mirrored_rescued") or 0),
        "preselect_window_kcal": manifest.get("preselect_window_kcal"),
        "selection_reference_kcal": manifest.get("selection_reference_kcal"),
        "raw_gate_stage": device,
        "raw_sha256": manifest.get("raw_sha256"),
        "accepted_sha256": manifest.get("accepted_sha256"),
        "rounds": list(manifest.get("rounds") or ()),
        "preflight": {
            "natoms": int(manifest.get("natoms") or 0),
            "symbols_sha256": _sha256_symbols(manifest.get("symbols") or ()),
            "raw_sha256": manifest.get("raw_sha256"),
        },
    }
    return generator


def _yield_tier(
    accepted: int, *, min_accepted: int, low_yield_ceiling: int
) -> str:
    if accepted < int(min_accepted):
        return "failed"
    if accepted < int(low_yield_ceiling):
        return "low_yield"
    return "normal"


def _reaction_pairs(
    obligation: Mapping[str, Any], targets: StereoTargets
) -> tuple[list[tuple[int, int]], list[list[int]]]:
    """Translate the obligation's map-number forming pairs to XYZ indices."""

    pairs: list[tuple[int, int]] = []
    unmapped: list[list[int]] = []
    for raw in obligation.get("reaction_center_bonds") or ():
        try:
            left_map, right_map = int(raw[0]), int(raw[1])
        except (TypeError, ValueError, IndexError):
            continue
        left = targets.map_number_to_index.get(left_map)
        right = targets.map_number_to_index.get(right_map)
        if left is None or right is None or left == right:
            unmapped.append([left_map, right_map])
            continue
        pair = (int(left), int(right))
        if pair not in pairs and (pair[1], pair[0]) not in pairs:
            pairs.append(pair)
    return pairs, unmapped


def _run_relaxation(
    accepted: Sequence[Any],
    *,
    directory: Path,
    options: Mapping[str, Any],
    config: Mapping[str, Any],
    resources: Mapping[str, Any],
    charge: int,
    multiplicity: int,
) -> dict[str, Any]:
    params = _mapping(_parameters(options).get("relaxation"))
    specs = [
        {
            "conf_id": f"conf_{index:04d}",
            "symbols": tuple(action.symbols),
            "coords": np.asarray(action.coords, dtype=float),
            "source_frame_index": int(action.frame_index),
        }
        for index, action in enumerate(accepted)
    ]
    workers = _int(params.get("workers"), _int(resources.get("total_cores"), 1))
    solvent = str(options.get("solvent") or "").strip() or None
    engine = str(params.get("engine") or "xtb").strip().lower()
    if engine in {"crest", "crest_mdopt", "mdopt"}:
        # CREST -mdopt optimises the whole ensemble in one process, using
        # per-frame OpenMP threads.  Use the job's core allocation, not the
        # number of independent workers.
        threads = _int(params.get("threads"), 0)
        if threads <= 0:
            threads = _int(resources.get("cores_per_worker"), _int(resources.get("total_cores"), 1))
        per_frame = _float(params.get("per_conformer_timeout_seconds"), 600.0)
        resource_cap = _float(resources.get("timeout_seconds"), 0.0)
        batch_timeout = min(resource_cap, max(600.0, per_frame * max(1, len(specs)))) if resource_cap > 0 else max(600.0, per_frame * max(1, len(specs)))
        return qc_jobs.run_crest_ensemble(
            specs,
            directory=Path(directory),
            config=dict(config),
            charge=int(charge),
            multiplicity=int(multiplicity),
            solvent=solvent,
            threads=max(1, threads),
            opt_level=str(params.get("opt_level") or "tight"),
            timeout=batch_timeout,
            max_failure_fraction=_float(params.get("max_failure_fraction"), 0.05),
        )
    batch = qc_jobs.run_xtb_ensemble(
        specs,
        directory=Path(directory),
        config=dict(config),
        charge=int(charge),
        multiplicity=int(multiplicity),
        solvent=solvent,
        workers=max(1, workers),
        opt_level=str(params.get("opt_level") or "normal"),
        retry_cycles=_int(params.get("retry_cycles"), 500),
        timeout=_float(params.get("per_conformer_timeout_seconds"), 600.0),
        max_failure_fraction=_float(params.get("max_failure_fraction"), 0.05),
        gfn_level=2,
    )
    return batch


# ---------------------------------------------------------------------------
# Thermo runners (the only place that launches ORCA / xTB for this job)
# ---------------------------------------------------------------------------


def _write_probe_xyz(path: Path, candidate: ThermoCandidate) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_ensemble_frames(
        path,
        [
            conformer_ensemble.XyzEnsembleFrame(
                symbols=tuple(candidate.symbols),
                coords=np.asarray(candidate.coords, dtype=float),
                comment=str(candidate.conf_id),
            )
        ],
    )
    return path


def _hf3c_runner(
    candidate: ThermoCandidate,
    out_dir: Path,
    *,
    config: Mapping[str, Any],
    charge: int,
    multiplicity: int,
    options: ThermoOptions,
) -> dict[str, Any]:
    input_xyz = _write_probe_xyz(Path(out_dir) / "in.xyz", candidate)
    spec = QCJobSpec(
        engine=str(options.electronic_engine or "orca"),
        task="sp",
        method=str(options.electronic_method or "HF-3c"),
        basis="",
        aux_basis="",
        solvent=None,
        charge=int(charge),
        multiplicity=int(multiplicity),
        nproc=int(options.cores_per_job or 1),
        max_cycles=None,
        timeout=900,
    )
    # ``maxcore`` is MB per core.  A pool of 20 one-core ORCA jobs must not
    # each claim the whole node budget (the default derivation only knows
    # ``nproc=1``), so divide the configured memory by the pool width.
    resources = dict(_mapping(config.get("resources")))
    total_mb = mem_to_mb(str(resources.get("mem") or "60GB"))
    safety = float(resources.get("orca_maxcore_safety", 0.65))
    parallel = max(1, int(options.hf3c_parallel_jobs))
    maxcore = max(200, int(total_mb * safety / parallel))
    spec = replace(spec, maxcore=maxcore)
    result = qc_jobs.run_single_point(spec, input_xyz, Path(out_dir), dict(config))
    ok = result.status == "complete" and result.energy_hartree is not None
    return {
        "status": "ok" if ok else "failed",
        "energy_hartree": (
            float(result.energy_hartree) if result.energy_hartree is not None else None
        ),
        "error": None if ok else (result.error or "HF-3c did not return an energy"),
        "output": str(result.output_file) if result.output_file is not None else None,
    }


def _mrrho_runner(
    candidate: ThermoCandidate,
    out_dir: Path,
    *,
    config: Mapping[str, Any],
    charge: int,
    multiplicity: int,
    options: ThermoOptions,
    mrrho_options: Mapping[str, Any],
) -> dict[str, Any]:
    input_xyz = _write_probe_xyz(Path(out_dir) / "in.xyz", candidate)
    resolved = resolve_executable_config(
        dict(config), "xtb", env_vars=["XTB_PATH", "XTB_BIN"]
    )
    xtb_bin = Path(str(resolved.get("path") or "xtb"))
    # ``run_xtb_enso`` wants a .coord file.  Reuse the existing conversion in
    # XTBInterface.enso_thermo so the subprocess environment (thread limits,
    # OMP stack size) stays identical to CENSO-lite.
    merged = dict(config)
    step1 = dict(_mapping(merged.get("step1")))
    censo = dict(_mapping(step1.get("censo_lite")))
    xtb_thermo = dict(_mapping(censo.get("xtb_thermo")))
    xtb_thermo.update(
        {
            "bhess_level": mrrho_options.get("bhess_level", "normal"),
            "omp_stacksize": mrrho_options.get("omp_stacksize"),
            "omp_max_active_levels": mrrho_options.get("omp_max_active_levels", 1),
            "ledger_tolerance_hartree": mrrho_options.get(
                "ledger_tolerance_hartree", 1.0e-7
            ),
        }
    )
    censo["xtb_thermo"] = xtb_thermo
    step1["censo_lite"] = censo
    merged["step1"] = step1
    interface = XTBInterface(
        gfn_level=_int(mrrho_options.get("gfn_level"), 2),
        solvent=None,
        nproc=int(options.cores_per_job or 1),
        config=merged,
    )
    result = interface.enso_thermo(
        input_xyz,
        Path(out_dir),
        charge=int(charge),
        spin=int(multiplicity),
        temperature_k=float(options.temperature_k),
        sthr=_float(mrrho_options.get("sthr"), 50.0),
        imagthr=_float(mrrho_options.get("imagthr"), -100.0),
        solvent=None,
        timeout=_int(mrrho_options.get("timeout_seconds"), 900),
        max_scc_iterations=mrrho_options.get("max_scc_iterations"),
    )
    n_imag = None
    enso_path = Path(out_dir) / "xtb_enso.json"
    if enso_path.is_file():
        try:
            payload = json.loads(enso_path.read_text(encoding="utf-8"))
            n_imag = int(payload.get("number of imags", 0))
        except (OSError, ValueError, TypeError):
            n_imag = None
    return {
        "status": "ok" if result.success else "failed",
        "g_rrho_hartree": (
            float(result.g_rrho_correction_hartree)
            if result.g_rrho_correction_hartree is not None
            else None
        ),
        "n_imag": n_imag,
        "error": result.error,
        "output": str(enso_path) if enso_path.is_file() else None,
        "xtb_bin": str(xtb_bin),
    }


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------


def run_conformer_refinement(
    *,
    species: Mapping[str, Any],
    raw_ensemble: Path,
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Mapping[str, Any],
    resources: Mapping[str, Any],
    prefiltered: bool = False,
) -> dict[str, Any]:
    """Run the full CPU refinement for one species; returns the asset payload.

    ``prefiltered=True`` means the GPU job already ran the raw stereo gate and
    ``raw_ensemble`` is its ``accepted.xyz``; the CPU job consumes it directly
    and only re-checks stereo after GFN2 optimization.
    """

    started = time.monotonic()
    raw_ensemble = Path(raw_ensemble)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if not raw_ensemble.is_file():
        raise RefinementError(
            "missing_raw_ensemble", f"upstream raw ensemble not found: {raw_ensemble}"
        )

    mapped_smiles = str(species.get("mapped_smiles") or "").strip()
    if not mapped_smiles:
        raise RefinementError(
            "missing_mapped_smiles",
            "species has no mapped_smiles; C2 refinement cannot run",
        )

    params = _parameters(options)
    stereo_cfg = _mapping(params.get("stereo"))
    retention_cfg = _mapping(params.get("retention"))
    thermo_cfg = _mapping(params.get("thermochemistry"))
    raw_retention_rule = (
        options.get("retention_rule")
        or params.get("retention_rule")
        or contracts.DEFAULT_CONFORMER_RETENTION_RULE
    )
    retention_rule = str(raw_retention_rule).strip().lower()
    if retention_rule not in _RETENTION_RULES:
        raise RefinementError(
            "unsupported_retention_rule",
            f"unknown retention_rule {retention_rule!r}; expected one of "
            f"{sorted(_RETENTION_RULES)}",
        )
    thermo_enabled = _bool(thermo_cfg.get("enabled"), True)
    if retention_rule == "free_energy_only" and not thermo_enabled:
        raise RefinementError(
            "thermochemistry_disabled",
            "retention_rule=free_energy_only requires thermochemistry",
        )
    if retention_rule == "electronic_energy_only" and thermo_enabled:
        logger.warning(
            "retention_rule=electronic_energy_only ignores "
            "thermochemistry.enabled=true; the ensemble stays electronic"
        )

    energy_window = _float(
        retention_cfg.get(
            "energy_window_kcal",
            options.get("energy_window_kcal", 6.0),
        ),
        6.0,
    )
    rmsd_threshold = _float(retention_cfg.get("rmsd_threshold_A"), 0.5)
    max_retained = _int(retention_cfg.get("max_retained"), 1000)
    min_retained = _int(retention_cfg.get("min_retained"), 20)
    min_accepted = _int(stereo_cfg.get("min_accepted"), 256)
    low_yield_ceiling = _int(stereo_cfg.get("low_yield_ceiling"), 512)
    stereo_gate = _bool(
        params.get("stereo_gate"),
        _bool(stereo_cfg.get("stereo_gate"), True),
    )
    configured_post_opt = _bool(stereo_cfg.get("post_opt_check"), True)
    if stereo_gate and not configured_post_opt:
        logger.warning(
            "post_opt_check=false ignored: D8 requires an unconditional "
            "post-optimization stereo re-check"
        )
    post_opt_check = bool(stereo_gate)
    require_explicit = _bool(stereo_cfg.get("require_explicit"), True)
    exclude_nitrogen = _bool(stereo_cfg.get("exclude_nitrogen_centres"), True)
    rescue_mirror = _bool(stereo_cfg.get("rescue_global_mirror"), True)

    charge = int(obligation.get("charge") or species.get("charge") or 0)
    multiplicity = int(
        obligation.get("multiplicity") or species.get("multiplicity") or 1
    )

    if prefiltered and not (raw_ensemble.parent / "generation_manifest.json").is_file():
        raise RefinementError(
            "missing_generation_manifest",
            "prefiltered accepted.xyz has no sibling generation_manifest.json; "
            "cannot verify the GPU stereo gate",
        )
    generator = _load_upstream_manifest(
        raw_ensemble, obligation, prefiltered=prefiltered
    )
    try:
        targets = extract_stereo_targets(
            mapped_smiles,
            require_explicit=require_explicit,
            exclude_nitrogen_centres=exclude_nitrogen,
        )
    except StereoError as exc:
        raise RefinementError(exc.code, str(exc)) from exc

    raw_frames = read_xyz_frames(raw_ensemble)
    for frame in raw_frames:
        if tuple(frame.symbols) != tuple(targets.symbols):
            raise RefinementError(
                "atom_order_mismatch",
                f"raw frame {frame.index} symbols do not match AddHs(mapped_smiles); "
                "refusing to guess a permutation",
            )

    accepted_path = directory / "accepted.xyz"
    stereo_path = directory / "stereo.jsonl"
    if not stereo_gate:
        # The ETKDGv3 generation engine enforces the requested stereochemistry
        # at embed time.  The profile deliberately runs without a raw gate and
        # without a post-opt rejection; the accepted frames are passed through
        # unchanged and the audit trail records the disabled gate.
        accepted_frames = tuple(
            StereoFrame(
                frame_index=int(frame.index),
                ok=True,
                mirrored=False,
                reason=None,
                n_centres=len(targets.centres),
                n_inverted=0,
                ez_ok=True,
                symbols=tuple(frame.symbols),
                coords=np.asarray(frame.coords, dtype=float),
            )
            for frame in raw_frames
        )
        raw_pass = StereoPass(
            stage="stereo_gate_disabled",
            checked=len(raw_frames),
            accepted=accepted_frames,
            records=(),
            n_mirrored=0,
            n_rejected=0,
        )
        shutil.copyfile(raw_ensemble, accepted_path)
        raw_frames_checked = len(raw_frames)
    elif prefiltered:
        # The GPU job already applied the raw stereo gate and wrote the
        # mirrored coordinates.  Re-wrap them as an accepted pass so the rest
        # of the pipeline keeps one representation; only the post-opt gate
        # below is re-run on the CPU.
        n_checked = int(generator.get("n_seeds_raw") or len(raw_frames))
        n_mirrored = int(generator.get("n_mirrored_rescued") or 0)
        upstream_records = _read_stereo_records(raw_ensemble.parent / "stereo.jsonl")
        def _accepted_frame(frame: Any) -> StereoFrame:
            comment = str(frame.comment or "")
            raw_index = int(frame.index)
            marker = "raw_frame="
            if marker in comment:
                try:
                    raw_index = int(comment.split(marker, 1)[1].split()[0])
                except (IndexError, ValueError):
                    raw_index = int(frame.index)
            return StereoFrame(
                frame_index=raw_index,
                ok=True,
                mirrored=("mirrored=1" in comment),
                reason=None,
                n_centres=len(targets.centres),
                n_inverted=0,
                ez_ok=True,
                symbols=tuple(frame.symbols),
                coords=np.asarray(frame.coords, dtype=float),
            )

        accepted_frames = tuple(_accepted_frame(frame) for frame in raw_frames)
        raw_pass = StereoPass(
            stage="raw_gpu",
            checked=n_checked,
            accepted=accepted_frames,
            records=upstream_records,
            n_mirrored=n_mirrored,
            n_rejected=max(0, n_checked - len(accepted_frames)),
        )
        shutil.copyfile(raw_ensemble, accepted_path)
        raw_frames_checked = n_checked
    else:
        raw_pass = filter_raw_frames(
            raw_frames,
            targets,
            rescue_global_mirror=rescue_mirror,
            accepted_path=accepted_path,
            records_path=None,
        )
        raw_frames_checked = len(raw_frames)
    yield_tier = _yield_tier(
        len(raw_pass.accepted),
        min_accepted=min_accepted,
        low_yield_ceiling=low_yield_ceiling,
    )
    # For a prefiltered generation asset, ``accepted.xyz`` is already
    # stereo-gated *and* window-filtered: the stereo counts come from the
    # generator manifest, and ``len(raw_pass.accepted)`` is the window count.
    # Reporting the window count as "stereo accepted" would be a provenance
    # lie (a rejected frame would look like a stereo rejection).
    if not stereo_gate:
        n_stereo_checked = len(raw_frames)
        n_stereo_accepted = len(raw_frames)
        n_stereo_rejected = 0
        stereo_source = "disabled"
        raw_gate_stage = "disabled"
    elif prefiltered:
        n_stereo_checked = int(generator.get("n_seeds_raw") or raw_pass.checked)
        n_stereo_accepted = int(
            generator.get("n_stereo_accepted") or len(raw_pass.accepted)
        )
        n_stereo_rejected = max(0, n_stereo_checked - n_stereo_accepted)
        stereo_source = "generation_manifest"
        raw_gate_stage = str(generator.get("device") or "gpu")
        # ``raw_pass`` was rebuilt from the window-filtered accepted.xyz, so its
        # rejected count is "window rejected"; restore the stereo-gate counts
        # before anything (log included) reports them.
        raw_pass = replace(
            raw_pass, checked=n_stereo_checked, n_rejected=n_stereo_rejected
        )
    else:
        n_stereo_checked = raw_pass.checked
        n_stereo_accepted = len(raw_pass.accepted)
        n_stereo_rejected = raw_pass.n_rejected
        stereo_source = "refine_raw_gate"
        raw_gate_stage = "cpu"
    stereo_evidence = {
        "checked": bool(stereo_gate),
        "reason": None if stereo_gate else "stereo_gate_disabled",
        "kind": "isomeric",
        "target_centres": [centre.atom_indices[0] for centre in targets.tetrahedral],
        "target_ez_bonds": [list(centre.atom_indices) for centre in targets.ez_bonds],
        "excluded_centres": list(targets.excluded_nitrogen),
        "n_checked": n_stereo_checked,
        "n_accepted": n_stereo_accepted,
        "n_window_accepted": len(raw_pass.accepted) if prefiltered else None,
        "stereo_source": stereo_source,
        "raw_gate_stage": raw_gate_stage,
        "n_mirrored_rescued": raw_pass.n_mirrored,
        "n_rejected": n_stereo_rejected,
        "rejection_fraction": (
            n_stereo_rejected / n_stereo_checked if n_stereo_checked else 0.0
        ),
        "post_opt_check": post_opt_check,
        "post_opt_checked": None,
        "post_opt_rejected": None,
        "post_opt_pass_rate": None,
        "mirror_coords": True,
        "min_accepted": min_accepted,
        "low_yield_ceiling": low_yield_ceiling,
        "pass": len(raw_pass.accepted) >= min_accepted,
    }
    if len(raw_pass.accepted) < min_accepted:
        _write_jsonl_atomic(stereo_path, raw_pass.records)
        detail = (
            "passed the stereo gate"
            if stereo_gate
            else "inside the generation energy window (stereo gate disabled)"
        )
        raise RefinementError(
            "low_stereo_yield",
            f"only {len(raw_pass.accepted)} raw frames {detail} "
            f"(< {min_accepted}); yield_tier={yield_tier}",
            extra={"stereo": stereo_evidence, "yield_tier": yield_tier},
        )

    relaxation = _run_relaxation(
        raw_pass.accepted,
        directory=directory / "opt",
        options=options,
        config=config,
        resources=resources,
        charge=charge,
        multiplicity=multiplicity,
    )
    results = list(relaxation.get("results") or ())
    _write_jsonl_atomic(
        directory / "energies.jsonl",
        [
            {
                "conf_id": item.get("conf_id"),
                "status": item.get("status"),
                "energy_hartree": item.get("energy_hartree"),
                "attempts": item.get("attempts"),
                "error": item.get("error"),
            }
            for item in results
        ],
    )
    n_optimized = int(relaxation.get("n_ok") or 0)
    failure_fraction = float(relaxation.get("failure_fraction") or 0.0)
    relaxation_cfg = _mapping(params.get("relaxation"))
    relax_engine = str(relaxation.get("engine") or relaxation_cfg.get("engine") or "xtb")
    relaxation_evidence = {
        "engine": relax_engine,
        "method": "GFN2-xTB (CREST -mdopt)" if relax_engine.startswith("crest") else "GFN2-xTB",
        "opt_level": str(relaxation_cfg.get("opt_level") or "normal"),
        "n_optimized": n_optimized,
        "n_failed": int(relaxation.get("n_failed") or 0),
        "failure_fraction": failure_fraction,
        "wall_s": float(relaxation.get("wall_s") or 0.0),
        "workers": _int(
            relaxation_cfg.get("workers"),
            _int(resources.get("total_cores"), 1),
        ),
        "threads": int(relaxation.get("threads") or 0) if relax_engine.startswith("crest") else None,
    }
    if not relaxation.get("ok"):
        raise RefinementError(
            "relaxation_failed",
            f"GFN2 relaxation failed: n_ok={n_optimized}, "
            f"failure_fraction={failure_fraction:.3f}",
            extra={"relaxation": relaxation_evidence},
        )

    optimized: list[OptimizedConformer] = []
    opt_rows: dict[str, Mapping[str, Any]] = {
        str(item.get("conf_id")): item for item in results
    }
    # The specs are built in accepted order, so ``conf_%04d`` is the index.
    for index, action in enumerate(raw_pass.accepted):
        conf_id = f"conf_{index:04d}"
        row = opt_rows.get(conf_id)
        if row is None or row.get("status") != "ok":
            continue
        coords = row.get("coords")
        energy = row.get("energy_hartree")
        if coords is None or energy is None:
            continue
        optimized.append(
            OptimizedConformer(
                conf_id=conf_id,
                symbols=tuple(action.symbols),
                coords=np.asarray(coords, dtype=float),
                energy_hartree=float(energy),
                source_frame_index=int(action.frame_index),
            )
        )

    if post_opt_check and optimized:
        post_pass = filter_post_opt_frames(
            [(item.conf_id, item.symbols, item.coords) for item in optimized],
            targets,
            records_path=None,
        )
        post_checked = post_pass.checked
        post_rejected = post_pass.n_rejected
        post_rate = post_pass.pass_rate
        stereo_evidence.update(
            {
                "post_opt_checked": post_checked,
                "post_opt_rejected": post_rejected,
                "post_opt_pass_rate": post_rate,
            }
        )
        if post_rate < 0.95:
            _write_jsonl_atomic(
                stereo_path, tuple(raw_pass.records) + tuple(post_pass.records)
            )
            raise RefinementError(
                "post_opt_stereo_failure",
                f"post-opt stereo pass rate {post_rate:.4f} < 0.95",
                extra={"stereo": stereo_evidence},
            )
        if post_rate < 0.99:
            logger.warning(
                "post-opt stereo pass rate %.4f < 0.99 (continuing)", post_rate
            )
        # ``StereoFrame`` records carry the conf id; map by the record's
        # committed order instead of trusting the frame-index round trip.
        passed_conf_ids = {
            str(record.get("conf_id")) for record in post_pass.records if record.get("ok")
        }
        optimized = [item for item in optimized if item.conf_id in passed_conf_ids]
        post_records = tuple(post_pass.records)
    else:
        post_records = ()
    _write_jsonl_atomic(stereo_path, tuple(raw_pass.records) + post_records)

    if not optimized:
        raise RefinementError(
            "no_optimized_conformers", "no conformer survived optimization"
        )

    selection = select_candidates(
        optimized,
        mapped_smiles=mapped_smiles,
        energy_window_kcal=energy_window,
        rmsd_threshold_angstrom=rmsd_threshold,
        max_retained=max_retained,
        min_retained=min_retained,
    )
    basins_path = directory / "basins.json"
    candidates_xyz = directory / "candidates.xyz"
    candidates_energies = directory / "candidates.energies"
    write_json_atomic(
        basins_path,
        {
            "schema_version": "l4_basins.v1",
            "n_unique_basins": selection.n_unique_basins,
            "n_retained": selection.n_retained,
            "n_capped": selection.n_capped,
            "truncated": selection.truncated,
            "energy_window_kcal": energy_window,
            "rmsd_threshold_A": rmsd_threshold,
            "basins": [
                {
                    "basin_id": basin.basin_id,
                    "conf_id": basin.representative.conf_id,
                    "energy_hartree": basin.energy_hartree,
                    "relative_energy_kcal": basin.relative_energy_kcal,
                    "n_members": basin.n_members,
                    "member_ids": list(basin.member_ids),
                }
                for basin in selection.basins
            ],
        },
        indent=2,
    )
    candidate_frames = [
        conformer_ensemble.XyzEnsembleFrame(
            symbols=tuple(item.symbols),
            coords=np.asarray(item.coords, dtype=float),
            comment="",
        )
        for item in selection.candidates
    ]
    write_ensemble_frames(
        candidates_xyz,
        candidate_frames,
        comments=[
            f"E={item.energy_hartree:.10f} "
            f"rel={rel:.6f} conf={item.conf_id}"
            for item, rel in zip(
                selection.candidates, selection.relative_energies_kcal
            )
        ],
    )
    write_energy_table(candidates_energies, selection.relative_energies_kcal)
    if not selection.ok:
        raise RefinementError(
            "insufficient_candidates",
            f"only {selection.n_retained} candidate basins survive the "
            f"{energy_window:.1f} kcal window (< {min_retained})",
            extra={"selection": {"n_retained": selection.n_retained}},
        )

    reaction_pairs, unmapped_pairs = _reaction_pairs(obligation, targets)

    if retention_rule == "electronic_energy_only":
        # Electronic-only caliber: no HF-3c/mRRHO layer.  ``select_candidates``
        # already ranked by the GFN2 electronic energy and applied the window +
        # symmetry-aware dedup, so ``candidates[0]`` is the minimum; the
        # ensemble keeps every retained candidate (not just the best) so F2
        # still sees the full pre-organisation manifold.
        conformers_xyz = directory / "conformers.xyz"
        conformers_energies = directory / "conformers.energies"
        frames = [
            conformer_ensemble.XyzEnsembleFrame(
                symbols=tuple(item.symbols),
                coords=np.asarray(item.coords, dtype=float),
                comment="",
            )
            for item in selection.candidates
        ]
        comments = [
            f"E={item.energy_hartree:.10f} rel={rel:.6f} conf={item.conf_id}"
            for item, rel in zip(selection.candidates, selection.relative_energies_kcal)
        ]
        write_ensemble_frames(conformers_xyz, frames, comments=comments)
        write_energy_table(conformers_energies, selection.relative_energies_kcal)

        # Hard closure (D8) on the *written* frames, mirroring the free-energy
        # path: the electronic ensemble must also be 100 % target stereo.
        for item in selection.candidates:
            decision = evaluate_frame(
                targets,
                item.coords,
                symbols=item.symbols,
                rescue_global_mirror=False,
            )
            if not decision.ok:
                raise RefinementError(
                    "final_stereo_violation",
                    f"final conformer {item.conf_id} fails the target stereo "
                    f"gate: {decision.reason}",
                )

        best_item = selection.candidates[0]
        best_path = directory / "best_conformer.xyz"
        write_ensemble_frames(
            best_path,
            [
                conformer_ensemble.XyzEnsembleFrame(
                    symbols=tuple(best_item.symbols),
                    coords=np.asarray(best_item.coords, dtype=float),
                    comment="",
                )
            ],
            comments=[
                f"E={best_item.energy_hartree:.10f} rel=0.000000 "
                f"conf={best_item.conf_id}"
            ],
        )
        selection_cfg = _mapping(params.get("selection"))
        evidence = {
            "engine_actual": "xtb",
            "conformer_source": _relative_to_run_root(conformers_xyz),
            "generator": generator,
            "relaxation": relaxation_evidence,
            "stereo": stereo_evidence,
            "thermochemistry": {
                "enabled": False,
                "status": "skipped",
                "reason": "retention_rule=electronic_energy_only",
            },
            "conformer_ensemble": {
                "geometry_file": _relative_to_run_root(conformers_xyz),
                "energy_file": _relative_to_run_root(conformers_energies),
                "energy_method": "GFN2-xTB",
                "energy_basis": "gfn2_electronic",
                "selection_basis": str(
                    selection_cfg.get("basis") or "E_GFN2_electronic"
                ),
                "n_conformers": len(selection.candidates),
                "n_seeds_raw": int(raw_frames_checked),
                "n_accepted_stereo": n_stereo_accepted,
                "n_window_accepted": len(raw_pass.accepted) if prefiltered else None,
                "raw_gate_stage": raw_gate_stage,
                "n_optimized": int(relaxation_evidence["n_optimized"]),
                "n_post_opt_passed": len(optimized),
                "n_unique_basins": selection.n_unique_basins,
                "n_retained": selection.n_retained,
                "n_capped": selection.n_capped,
                "truncated": selection.truncated,
                "retention_rule": retention_rule,
                "energy_window_kcal": energy_window,
                "deduplicate": True,
                "retention_policy": (
                    "electronic_energy_only; window="
                    f"{energy_window:.1f} kcal/mol; rmsd={rmsd_threshold:.2f} A; "
                    f"sorted_by=E_GFN2; n_candidates={len(selection.candidates)}"
                ),
                "thermo_scope_requested": None,
                "thermo_scope_actual": None,
                "n_hit": None,
                "atom_order": "identity",
            },
            "yield_tier": yield_tier,
            "thermo_status": "skipped",
            "energy_source": "GFN2-xTB optimized electronic energy",
            "requested_engine": "xtb",
            "fallback_reason": None,
            "reaction_center_pairs": [list(pair) for pair in reaction_pairs],
            "unmapped_reaction_center_pairs": unmapped_pairs,
        }
        log_path = directory / "refine.log"
        _write_refine_log(
            log_path,
            mapped_smiles=mapped_smiles,
            raw_frames=raw_frames_checked,
            raw_pass=raw_pass,
            optimized=len(optimized),
            selection=selection,
            thermo_result=None,
            wall_s=round(time.monotonic() - started, 1),
            retention_rule=retention_rule,
            stereo_accepted=n_stereo_accepted,
            window_accepted=len(raw_pass.accepted) if prefiltered else None,
        )
        return {
            "best_conformer": str(best_path),
            "log": str(log_path),
            "conformers_xyz": str(conformers_xyz),
            "conformers_energies": str(conformers_energies),
            "thermo_json": None,
            "candidates_xyz": str(candidates_xyz),
            "candidates_energies": str(candidates_energies),
            "basins": str(basins_path),
            "accepted_xyz": str(accepted_path),
            "stereo_jsonl": str(stereo_path),
            "energies_jsonl": str(directory / "energies.jsonl"),
            "n_conformers": len(selection.candidates),
            "evidence": evidence,
        }

    if reaction_pairs:
        logger.info("thermo hit rule uses %d forming pairs (%d unmapped)", len(reaction_pairs), len(unmapped_pairs))
    thermo_options = replace(
        ThermoOptions.from_mapping(thermo_cfg),
        min_retained=min_retained,
    )
    thermo_candidates = [
        ThermoCandidate.from_optimized(item) for item in selection.candidates
    ]
    mrrho_options = _mapping(thermo_cfg.get("mrrho"))

    def hf3c_runner(candidate: ThermoCandidate, out_dir: Path) -> Mapping[str, Any]:
        return _hf3c_runner(
            candidate,
            out_dir,
            config=config,
            charge=charge,
            multiplicity=multiplicity,
            options=thermo_options,
        )

    def mrrho_runner(candidate: ThermoCandidate, out_dir: Path) -> Mapping[str, Any]:
        return _mrrho_runner(
            candidate,
            out_dir,
            config=config,
            charge=charge,
            multiplicity=multiplicity,
            options=thermo_options,
            mrrho_options=mrrho_options,
        )

    thermo_result = run_thermo_ensemble(
        thermo_candidates,
        options=thermo_options,
        hf3c_runner=hf3c_runner,
        mrrho_runner=mrrho_runner,
        directory=directory,
        reaction_pairs=reaction_pairs,
    )
    artifacts = write_thermo_artifacts(directory, thermo_result)
    if not thermo_result.ok:
        raise RefinementError(
            thermo_result.reason or "thermo_failed",
            f"thermo ensemble failed: {thermo_result.reason}",
            extra={
                "thermochemistry": _thermo_evidence(thermo_result),
                "thermo_json": artifacts["thermo_json"],
            },
        )

    # Hard closure (D8): the final ensemble must be 100 % target stereo, not a
    # spot check.  A thermo frame is geometrically unchanged from the post-opt
    # candidate, but asserting it here catches any future stage that rewrites
    # coordinates without re-running the gate.
    for frame in thermo_result.frames:
        decision = evaluate_frame(
            targets,
            frame.coords,
            symbols=frame.symbols,
            rescue_global_mirror=False,
        )
        if not decision.ok:
            raise RefinementError(
                "final_stereo_violation",
                f"final conformer {frame.conf_id} fails the target stereo gate: "
                f"{decision.reason}",
            )

    n_conformers = thermo_result.n_conformers
    thermo_label = str(thermo_result.thermo_method).replace("SPH+", "")
    evidence = {
        "engine_actual": "xtb+orca",
        # F2 reads the declared ensemble, but keep the historical hint as well;
        # it must never name candidates.xyz.
        "conformer_source": _relative_to_run_root(
            Path(artifacts["conformers_xyz"])
        ),
        "generator": generator,
        "relaxation": relaxation_evidence,
        "stereo": stereo_evidence,
        "thermochemistry": _thermo_evidence(thermo_result),
        "conformer_ensemble": {
            "geometry_file": _relative_to_run_root(
                Path(artifacts["conformers_xyz"])
            ),
            "energy_file": _relative_to_run_root(
                Path(artifacts["conformers_energies"])
            ),
            "energy_method": f"{thermo_result.electronic_method} + {thermo_label}",
            "energy_basis": "hf3c_plus_mrrho",
            "n_conformers": n_conformers,
            "n_seeds_raw": int(raw_frames_checked),
            "n_accepted_stereo": n_stereo_accepted,
            "n_window_accepted": len(raw_pass.accepted) if prefiltered else None,
            "raw_gate_stage": raw_gate_stage,
            "n_optimized": int(relaxation_evidence["n_optimized"]),
            "n_post_opt_passed": len(optimized),
            "n_unique_basins": selection.n_unique_basins,
            "n_retained": selection.n_retained,
            "n_capped": selection.n_capped,
            "truncated": selection.truncated,
            "retention_rule": retention_rule,
            "energy_window_kcal": energy_window,
            "deduplicate": True,
            "retention_policy": (
                "free_energy_only; window="
                f"{energy_window:.1f} kcal/mol; rmsd={rmsd_threshold:.2f} A; "
                f"thermo_pool={thermo_result.scope_requested}(+hit_count_guard)"
            ),
            "thermo_scope_requested": thermo_result.scope_requested,
            "thermo_scope_actual": thermo_result.scope_actual,
            "n_hit": thermo_result.n_hit,
            "atom_order": "identity",
        },
        "yield_tier": yield_tier,
        "thermo_status": thermo_result.thermo_status,
        "energy_source": (
            "GFN2-xTB optimized conformers + HF-3c/mRRHO free energy"
        ),
        "requested_engine": "xtb",
        "fallback_reason": None,
        "reaction_center_pairs": [list(pair) for pair in reaction_pairs],
        "unmapped_reaction_center_pairs": unmapped_pairs,
    }
    if post_opt_check:
        evidence["stereo"]["post_opt_check"] = True

    log_path = directory / "refine.log"
    _write_refine_log(
        log_path,
        mapped_smiles=mapped_smiles,
        raw_frames=raw_frames_checked,
        raw_pass=raw_pass,
        optimized=len(optimized),
        selection=selection,
        thermo_result=thermo_result,
        wall_s=round(time.monotonic() - started, 1),
        retention_rule=retention_rule,
        stereo_accepted=n_stereo_accepted,
        window_accepted=len(raw_pass.accepted) if prefiltered else None,
    )
    best = artifacts["best_conformer"]
    if not Path(best).is_file():
        raise RefinementError(
            "missing_best_conformer", "thermo ensemble produced no best geometry"
        )
    return {
        "best_conformer": best,
        "log": str(log_path),
        "conformers_xyz": artifacts["conformers_xyz"],
        "conformers_energies": artifacts["conformers_energies"],
        "thermo_json": artifacts["thermo_json"],
        "candidates_xyz": str(candidates_xyz),
        "candidates_energies": str(candidates_energies),
        "basins": str(basins_path),
        "accepted_xyz": str(accepted_path),
        "stereo_jsonl": str(stereo_path),
        "energies_jsonl": str(directory / "energies.jsonl"),
        "n_conformers": n_conformers,
        "evidence": evidence,
    }


def _thermo_evidence(result: ThermoEnsemble) -> dict[str, Any]:
    return {
        "enabled": True,
        "scope": result.scope_requested,
        "thermo_scope_requested": result.scope_requested,
        "thermo_scope_actual": result.scope_actual,
        "n_hit": result.n_hit,
        "n_valid": result.n_valid,
        "status": result.status,
        "electronic_method": result.electronic_method,
        "thermo_method": result.thermo_method,
        "ranking_formula": "E_HF3c + G_RRHO",
        "temperature_k": result.temperature_k,
        "n_pool": result.n_pool,
        "n_hf3c_ok": result.n_hf3c_ok,
        "n_mrrho_ok": result.n_mrrho_ok,
        "n_rejected": result.n_rejected,
        "best_thermo": result.best_thermo,
        "best_electronic": result.best_electronic,
        "best_geometry_source": "thermo",
        "hit_rule_applied": result.hit_rule_applied,
        "ensemble": dict(result.ensemble),
    }


def _write_refine_log(
    path: Path,
    *,
    mapped_smiles: str,
    raw_frames: int,
    raw_pass: Any,
    optimized: int,
    selection: Any,
    thermo_result: ThermoEnsemble | None,
    wall_s: float,
    retention_rule: str = "free_energy_only",
    stereo_accepted: int | None = None,
    window_accepted: int | None = None,
) -> Path:
    n_stereo = len(raw_pass.accepted) if stereo_accepted is None else int(stereo_accepted)
    lines = [
        "# V5 L4 CPU conformer refinement",
        f"mapped_smiles: {mapped_smiles}",
        f"retention_rule: {retention_rule}",
        f"raw_frames: {raw_frames}",
        f"stereo_accepted: {n_stereo} "
        f"(mirrored={raw_pass.n_mirrored}, rejected={raw_pass.n_rejected})",
    ]
    if window_accepted is not None:
        lines.append(f"stereo_window_accepted: {int(window_accepted)}")
    lines.extend(
        [
            f"optimized: {optimized}",
            f"unique_basins: {selection.n_unique_basins}",
            f"candidates: {selection.n_retained} "
            f"(capped={selection.n_capped}, truncated={selection.truncated})",
        ]
    )
    if thermo_result is None:
        lines.extend(
            [
                f"conformers: {len(selection.candidates)} (E_GFN2; "
                "best_conformer = candidates[0])",
                "thermo: skipped",
            ]
        )
    else:
        lines.extend(
            [
                f"thermo_pool: {thermo_result.n_pool} "
                f"(scope={thermo_result.scope_actual}, n_hit={thermo_result.n_hit})",
                f"thermo_valid: {thermo_result.n_valid}/{thermo_result.n_pool} "
                f"(status={thermo_result.status})",
                f"best_thermo: {thermo_result.best_thermo}",
            ]
        )
    lines.append(f"wall_s: {wall_s}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path
