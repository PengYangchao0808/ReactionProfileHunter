"""V5 L4 AvgFlow CPU refinement job (``conformer_search``).

Pipeline (fixed order, no CREST fallback)::

    raw ensemble (GPU) -> stereo gate -> GFN2-xTB relax -> post-opt stereo
    -> symmetry-aware dedup -> 6 kcal electronic candidates
    -> HF-3c SP + xTB SPH/mRRHO -> free-energy-only ensemble

Every stage writes a resumable artifact inside the job directory.  The final
``conformers.xyz`` contains **only** frames with a complete free energy, sorted
by ``G = E_HF3c + G_RRHO``; ``candidates.xyz`` stays internal and is never
declared as an F2 conformer source.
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
    generator = {
        "inherited_from": dependency[0] if dependency else None,
        "model": str(manifest.get("model") or "avgflow_64m"),
        "checkpoint_sha256": manifest.get("checkpoint_sha256"),
        "n_seeds_raw": int(manifest.get("n_frames") or manifest.get("n_seeds") or 0),
        "n_accepted": int(manifest.get("n_accepted") or 0),
        "target_accepted": int(manifest.get("target_accepted") or 0),
        "stereo_filtered": bool(manifest.get("stereo_filtered", False)),
        "n_mirrored_rescued": int(manifest.get("n_mirrored_rescued") or 0),
        "raw_gate_stage": "gpu" if prefiltered else "cpu",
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
    if not _bool(thermo_cfg.get("enabled"), True):
        raise RefinementError(
            "thermochemistry_disabled",
            "retention_rule=free_energy_only requires thermochemistry",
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
    configured_post_opt = _bool(stereo_cfg.get("post_opt_check"), True)
    if not configured_post_opt:
        logger.warning(
            "post_opt_check=false ignored: D8 requires an unconditional "
            "post-optimization stereo re-check"
        )
    post_opt_check = True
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
    if prefiltered:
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
    stereo_evidence = {
        "checked": True,
        "kind": "isomeric",
        "target_centres": [centre.atom_indices[0] for centre in targets.tetrahedral],
        "target_ez_bonds": [list(centre.atom_indices) for centre in targets.ez_bonds],
        "excluded_centres": list(targets.excluded_nitrogen),
        "n_checked": raw_pass.checked,
        "n_accepted": len(raw_pass.accepted),
        "raw_gate_stage": "gpu" if prefiltered else "cpu",
        "n_mirrored_rescued": raw_pass.n_mirrored,
        "n_rejected": raw_pass.n_rejected,
        "rejection_fraction": (
            raw_pass.n_rejected / raw_pass.checked if raw_pass.checked else 0.0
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
        raise RefinementError(
            "low_stereo_yield",
            f"only {len(raw_pass.accepted)} raw frames passed the stereo gate "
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
    relaxation_evidence = {
        "method": "GFN2-xTB",
        "opt_level": str(_mapping(params.get("relaxation")).get("opt_level") or "normal"),
        "n_optimized": n_optimized,
        "n_failed": int(relaxation.get("n_failed") or 0),
        "failure_fraction": failure_fraction,
        "wall_s": float(relaxation.get("wall_s") or 0.0),
        "workers": _int(
            _mapping(params.get("relaxation")).get("workers"),
            _int(resources.get("total_cores"), 1),
        ),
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
            "n_accepted_stereo": len(raw_pass.accepted),
            "raw_gate_stage": "gpu" if prefiltered else "cpu",
            "n_optimized": int(relaxation_evidence["n_optimized"]),
            "n_post_opt_passed": len(optimized),
            "n_unique_basins": selection.n_unique_basins,
            "n_retained": selection.n_retained,
            "n_capped": selection.n_capped,
            "truncated": selection.truncated,
            "retention_rule": "free_energy_only",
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
    thermo_result: ThermoEnsemble,
    wall_s: float,
) -> Path:
    lines = [
        "# V5 L4 AvgFlow CPU refinement",
        f"mapped_smiles: {mapped_smiles}",
        f"raw_frames: {raw_frames}",
        f"stereo_accepted: {len(raw_pass.accepted)} "
        f"(mirrored={raw_pass.n_mirrored}, rejected={raw_pass.n_rejected})",
        f"optimized: {optimized}",
        f"unique_basins: {selection.n_unique_basins}",
        f"candidates: {selection.n_retained} "
        f"(capped={selection.n_capped}, truncated={selection.truncated})",
        f"thermo_pool: {thermo_result.n_pool} "
        f"(scope={thermo_result.scope_actual}, n_hit={thermo_result.n_hit})",
        f"thermo_valid: {thermo_result.n_valid}/{thermo_result.n_pool} "
        f"(status={thermo_result.status})",
        f"best_thermo: {thermo_result.best_thermo}",
        f"wall_s: {wall_s}",
    ]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path
