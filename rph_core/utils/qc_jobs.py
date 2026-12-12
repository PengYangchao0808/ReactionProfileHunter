"""One-shot OPT/OPTTS/FREQ/SP jobs.

This module deliberately contains no rescue, NBO, checkpoint or stage policy
logic.  All external execution remains behind existing QC interfaces.
"""

from __future__ import annotations

from dataclasses import replace
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple

import numpy as np

from acp_qc_io import LEGACY_XTB_ENSO_PROTOCOL, parse_thermochemistry
from acp_qc_io.termination import jobs as _output_jobs
from rph_core.utils.file_io import read_xyz, write_xyz
from rph_core.utils.keyword_translator import KeywordTranslator
from rph_core.utils.launch_guard import require_launch_permit
from rph_core.utils.qc_interface import GaussianInterface, XTBInterface
from rph_core.utils.orca_interface import ORCAInterface, extract_orca_version_from_output
from rph_core.utils.resource_utils import resolve_executable_config
from rph_core.utils.qc_models import (
    GsmSearchSpec,
    IRCJobSpec,
    NEBJobSpec,
    QCJobResult,
    QCJobSpec,
    SurfaceScanSpec,
)


def _resources(config: Dict[str, Any], spec: QCJobSpec) -> tuple[int, str]:
    resources = dict(config.get("resources", {}) or {})
    return int(spec.nproc or resources.get("nproc", 1)), str(spec.memory or resources.get("mem", "1GB"))


def _orca_route_extras(spec: QCJobSpec) -> str:
    """Return normalized ORCA controls, excluding the task keyword."""

    tokens = spec.route_extras.split()
    tokens.extend(str(spec.route or "").replace("=", " ").split())
    if spec.grid:
        tokens.append(str(spec.grid).strip())
    if spec.scf:
        tokens.append(str(spec.scf).strip())
    ignored = {"opt", "optts", "ts", "tightscf"}
    normalized = []
    seen = set()
    for token in tokens:
        lowered = token.lower()
        if not token or lowered in ignored or lowered in seen:
            continue
        normalized.append(token)
        seen.add(lowered)
    return " ".join(normalized)


def _frequency_route_extras(spec: QCJobSpec) -> str:
    """Add the configured ORCA Hessian keyword to a frequency job."""

    task_name = spec.task.strip().lower()
    keyword_by_task = {"freq": "Freq", "numfreq": "NumFreq"}
    try:
        hessian_keyword = keyword_by_task[task_name]
    except KeyError as exc:
        raise ValueError(f"Unsupported ORCA frequency task: {spec.task}") from exc
    tokens = _orca_route_extras(spec).split()
    if hessian_keyword.lower() not in {token.lower() for token in tokens}:
        tokens.append(hessian_keyword)
    return " ".join(tokens)


def _orca_geom_block(spec: QCJobSpec) -> str:
    has_hessian_controls = (
        spec.initial_hessian in {"calculate", "read"}
        or spec.ts_mode is not None
        or spec.recalc_hessian is not None
        or spec.trust is not None
        or spec.max_step is not None
        or spec.step is not None
        or spec.convergence is not None
        or spec.hess_min_ev is not None
    )
    if spec.max_cycles is None and not has_hessian_controls and not spec.bond_constraints:
        return ""
    lines = ["%geom"]
    if spec.max_cycles is not None:
        lines.append(f"  MaxIter {int(spec.max_cycles)}")
    if spec.initial_hessian == "calculate":
        lines.append("  Calc_Hess true")
    elif spec.initial_hessian == "read":
        lines.append("  InHess Read")
        if spec.hessian_filename:
            lines.append(f'  InHessName "{spec.hessian_filename}"')
    if spec.ts_mode is not None:
        lines.append(f"  TS_Mode {{M {int(spec.ts_mode)}}}")
    if spec.recalc_hessian is not None:
        lines.append(f"  Recalc_Hess {int(spec.recalc_hessian)}")
    if spec.trust is not None:
        lines.append(f"  Trust {float(spec.trust)}")
    if spec.max_step is not None:
        lines.append(f"  MaxStep {float(spec.max_step)}")
    if spec.step is not None:
        lines.append(f"  Step {str(spec.step).upper()}")
    if spec.convergence is not None:
        lines.append(f"  Convergence {str(spec.convergence).lower()}")
    if spec.hess_min_ev is not None:
        lines.append(f"  HESS_MinEV {float(spec.hess_min_ev)}")
    if spec.bond_constraints:
        lines.append("  Constraints")
        for atom_i, atom_j, target in spec.bond_constraints:
            if int(atom_i) < 0 or int(atom_j) < 0 or int(atom_i) == int(atom_j):
                raise ValueError(f"Invalid ORCA bond constraint: {(atom_i, atom_j, target)!r}")
            if target is None:
                lines.append(f"    {{ B {int(atom_i)} {int(atom_j)} C }}")
            else:
                target_value = float(target)
                if target_value <= 0.0:
                    raise ValueError(f"Invalid ORCA bond-constraint distance: {target_value}")
                lines.append(
                    f"    {{ B {int(atom_i)} {int(atom_j)} {target_value:.8f} C }}"
                )
        lines.append("  end")
    lines.append("end")
    return "\n".join(lines)


def _merge_orca_route_extras(*chunks: Any) -> str:
    tokens = []
    seen = set()
    for chunk in chunks:
        for token in str(chunk or "").replace("=", " ").split():
            lowered = token.lower()
            if not token or lowered in seen:
                continue
            tokens.append(token)
            seen.add(lowered)
    return " ".join(tokens)


def _s3_optimization_config(config: Mapping[str, Any]) -> Mapping[str, Any]:
    theory = config.get("theory", {}) if isinstance(config, Mapping) else {}
    if not isinstance(theory, Mapping):
        return {}
    s3_low_level = theory.get("s3_low_level", {})
    if not isinstance(s3_low_level, Mapping):
        return {}
    optimization = s3_low_level.get("optimization", {})
    return optimization if isinstance(optimization, Mapping) else {}


def _resolve_irc_method(config: Mapping[str, Any]) -> str:
    method = str(_s3_optimization_config(config).get("method", "") or "").strip()
    return method or "B97-3c"


def _resolve_orca_interface_for_irc(
    config: Mapping[str, Any],
    *,
    method: str,
    basis: str,
    solvent: Optional[str] = None,
    solvent_model: Optional[str] = None,
) -> ORCAInterface:
    """Build the ORCA interface for an IRC job.

    ``solvent=None`` inherits the project-wide low-level solvent; an explicit
    value (including the empty string, meaning gas phase) wins.  A caller that
    deliberately runs without solvation must not silently inherit it.
    """

    optimization = _s3_optimization_config(config)
    resources = dict(config.get("resources", {}) or {}) if isinstance(config, Mapping) else {}
    route_extras = _merge_orca_route_extras(
        optimization.get("route_extras", ""),
        optimization.get("grid", ""),
        optimization.get("scf", ""),
    )
    if solvent is None:
        resolved_solvent = str(optimization.get("solvent", "") or "")
    else:
        resolved_solvent = str(solvent or "")
    if solvent_model is None:
        resolved_model = str(optimization.get("solvent_model", "") or "").strip()
    else:
        resolved_model = str(solvent_model or "").strip()
    return ORCAInterface(
        method=method,
        basis=basis,
        aux_basis=str(optimization.get("aux_basis", "") or ""),
        nprocs=int(resources.get("nproc", 1)),
        solvent=resolved_solvent,
        solvent_model=(resolved_model or None),
        route_extras=route_extras,
        scf_maxiter=(
            int(optimization["scf_maxiter"])
            if str(optimization.get("scf_maxiter", "")).strip()
            else None
        ),
        config=dict(config),
    )


def _gaussian_route(spec: QCJobSpec, require_frequency: bool = False) -> str:
    basis = KeywordTranslator.to_gaussian_basis(spec.basis) if spec.basis else ""
    route = f"{spec.method}/{basis} {spec.route}".strip() if basis else f"{spec.method} {spec.route}".strip()
    if require_frequency and "freq" not in route.lower():
        route += " Freq"
    if spec.grid and "int=" not in route.lower():
        route += f" Int={spec.grid}"
    if spec.scf and "scf=" not in route.lower():
        route += f" SCF={spec.scf}"
    if spec.max_cycles is not None and "maxcycle" not in route.lower():
        route += f" MaxCycle={int(spec.max_cycles)}"
    if spec.route_extras:
        route += f" {spec.route_extras.strip()}"
    if spec.solvent and "scrf=" not in route.lower():
        solvent_model = str(spec.solvent_model or "").strip()
        if solvent_model:
            route += f" SCRF=({solvent_model},Solvent={spec.solvent})"
        else:
            route += f" SCRF=(Solvent={spec.solvent})"
    return route


def _write_coordinates(input_xyz: Path, coordinates: Any, output_xyz: Path) -> Optional[Path]:
    if coordinates is None:
        return None
    try:
        _, symbols = read_xyz(input_xyz)
        output_xyz.parent.mkdir(parents=True, exist_ok=True)
        write_xyz(output_xyz, coordinates, symbols, title="optimized")
        return output_xyz
    except (OSError, TypeError, ValueError, IndexError):
        return None


def _frequencies_cm1(result: Any) -> Optional[Tuple[float, ...]]:
    """Normalize interface-native frequency arrays for manifest serialization."""

    values = getattr(result, "frequencies", None)
    if values is None:
        return None
    try:
        return tuple(float(value) for value in values)
    except (TypeError, ValueError):
        return None


#: Result keys of :func:`_orca_thermochemistry` (legacy order).
_THERMOCHEMISTRY_FIELDS = (
    "zero_point_energy_hartree",
    "thermal_energy_hartree",
    "enthalpy_hartree",
    "gibbs_free_energy_hartree",
    "gibbs_correction_hartree",
)


def _orca_thermochemistry(output_file: Optional[Path]) -> Dict[str, Optional[float]]:
    """Extract the final ORCA thermochemistry summary from a FREQ output."""
    # thin adapter over acp_qc_io (single implementation since 2026-12-10).
    # The text is decoded exactly as before (``errors="ignore"``) and parsed
    # once per job of the output; per field the last non-None value in file
    # order wins, which is the legacy "last match in the file" rule even for
    # concatenated output.  The dict of ``None``\ s is kept for every
    # "nothing found" case, as before.
    values: Dict[str, Optional[float]] = {key: None for key in _THERMOCHEMISTRY_FIELDS}
    if output_file is None:
        return values
    try:
        content = Path(output_file).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return values
    for job in _output_jobs(content).value or ():
        parsed = parse_thermochemistry(
            content[job.start_offset:job.end_offset], LEGACY_XTB_ENSO_PROTOCOL
        )
        if parsed.value is None:
            continue
        for key in _THERMOCHEMISTRY_FIELDS:
            found = getattr(parsed.value, key)
            if found is not None:
                values[key] = found
    return values


def run_optimization(
    spec: QCJobSpec,
    input_xyz: Path,
    output_dir: Path,
    config: Dict[str, Any],
    subprocess_callback: Callable[[subprocess.Popen[Any]], None] | None = None,
) -> QCJobResult:
    input_xyz = Path(input_xyz).resolve()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    nproc, memory = _resources(config, spec)
    try:
        if spec.engine.lower() == "orca":
            interface = ORCAInterface(
                method=spec.method,
                basis=spec.basis,
                aux_basis=spec.aux_basis,
                nprocs=nproc,
                maxcore=spec.maxcore,
                solvent=spec.solvent or "",
                solvent_model=spec.solvent_model,
                route_extras=_orca_route_extras(spec),
                scf_maxiter=spec.scf_maxiter,
                config=config,
            )
            task_name = spec.task.lower()
            task_type = "ts_freq" if task_name in {"ts_freq", "opt_ts_freq", "ts-freq"} else (
                "ts" if task_name in {"opt_ts", "ts", "opt-ts"} else "opt"
            )
            result = interface.optimize_with_task(
                input_xyz,
                output_dir,
                task_type=task_type,
                charge=spec.charge,
                spin=spec.multiplicity,
                geom_block=_orca_geom_block(spec),
                max_cycles_opt=spec.max_cycles,
                timeout=spec.timeout,
                subprocess_callback=subprocess_callback,
            )
        elif spec.engine.lower() == "gaussian":
            route = _gaussian_route(spec)
            interface = GaussianInterface(charge=spec.charge, multiplicity=spec.multiplicity, nprocshared=nproc, mem=memory, config=config)
            result = interface.optimize(input_xyz, output_dir, route=route, timeout=spec.timeout, charge=spec.charge, spin=spec.multiplicity)
        else:
            raise ValueError(f"Unsupported optimization engine: {spec.engine}")
        output_file = getattr(result, "output_file", None)
        run_metadata = getattr(interface, "_last_orca_run_metadata", None) if spec.engine.lower() == "orca" else None
        converged = bool(getattr(result, "converged", False))
        may_export_geometry = converged or bool(spec.allow_unconverged_geometry)
        output_xyz = (
            _write_coordinates(
                input_xyz,
                getattr(result, "coordinates", None),
                output_dir / "opt.xyz",
            )
            if may_export_geometry
            else None
        )
        status = "complete" if converged else ("partial" if output_xyz is not None else "failed")
        return QCJobResult(
            status,
            input_xyz,
            output_xyz,
            output_file,
            getattr(result, "energy", None),
            getattr(result, "error_message", None),
            frequencies_cm1=_frequencies_cm1(result),
            failure_type=getattr(result, "failure_type", None),
            failure_evidence_lines=getattr(result, "failure_evidence_lines", None),
            optimization_converged=getattr(result, "optimization_converged", None),
            stop_reason=getattr(result, "stop_reason", None),
            returncode=getattr(run_metadata, "returncode", None),
            stderr_text=getattr(run_metadata, "stderr_text", None),
            timed_out=bool(getattr(run_metadata, "timed_out", False)),
            orca_version=extract_orca_version_from_output(output_file) if output_file else None,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return QCJobResult("failed", input_xyz, error=str(exc))


def run_single_point(
    spec: QCJobSpec,
    input_xyz: Path,
    output_dir: Path,
    config: Dict[str, Any],
    subprocess_callback: Callable[[subprocess.Popen[Any]], None] | None = None,
) -> QCJobResult:
    input_xyz = Path(input_xyz).resolve()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    nproc, _ = _resources(config, spec)
    try:
        if spec.engine.lower() != "orca":
            raise ValueError("V4 single-point jobs currently require ORCA")
        interface = ORCAInterface(
            method=spec.method,
            basis=spec.basis,
            aux_basis=spec.aux_basis,
            nprocs=nproc,
            maxcore=spec.maxcore,
            solvent=spec.solvent or "",
            solvent_model=spec.solvent_model,
            route_extras=spec.route_extras,
            scf_maxiter=spec.scf_maxiter,
            config=config,
        )
        result = interface.single_point(
            input_xyz,
            output_dir,
            timeout=spec.timeout,
            charge=spec.charge,
            spin=spec.multiplicity,
            subprocess_callback=subprocess_callback,
        )
        run_metadata = getattr(interface, "_last_orca_run_metadata", None)
        return QCJobResult(
            "complete" if getattr(result, "converged", False) else "failed",
            input_xyz,
            output_file=getattr(result, "output_file", None),
            energy_hartree=getattr(result, "energy", None),
            error=getattr(result, "error_message", None),
            failure_type=getattr(result, "failure_type", None),
            failure_evidence_lines=getattr(result, "failure_evidence_lines", None),
            returncode=getattr(run_metadata, "returncode", None),
            stderr_text=getattr(run_metadata, "stderr_text", None),
            timed_out=bool(getattr(run_metadata, "timed_out", False)),
            orca_version=extract_orca_version_from_output(getattr(result, "output_file", None)),
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return QCJobResult("failed", input_xyz, error=str(exc))


def run_conformer_generate(
    *,
    species: Mapping[str, Any],
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Dict[str, Any],
    resources: Mapping[str, Any] | None = None,
) -> QCJobResult:
    """V5 L4 generation job, dispatched by the configured engine.

    ``engine: avgflow`` reaches the GPU through
    :mod:`rph_core.utils.avgflow_interface`; ``engine: crest`` runs a GFN-FF
    CREST search on the CPU through
    :mod:`rph_core.v5.planning.conformer.crest_generate`.  Both engines write
    the same four-file exchange contract and this wrapper keeps the V5 executor
    routed through the same ``qc_jobs`` boundary as every other external
    computation.
    """

    directory = Path(directory)
    engine = str(options.get("engine") or obligation.get("engine") or "avgflow").strip().lower()

    if engine == "crest":
        from rph_core.v5.planning.conformer.crest_generate import (
            CrestGenerationError,
            generate_crest_ensemble,
        )

        try:
            payload = generate_crest_ensemble(
                species=species,
                obligation=obligation,
                options=options,
                directory=directory,
                config=config,
                resources=resources,
            )
        except CrestGenerationError as exc:
            return QCJobResult(
                "failed",
                directory / "raw.xyz",
                error=str(exc),
                failure_type=exc.code,
                extra=dict(exc.extra or {}),
            )
        except (OSError, ValueError) as exc:
            # Disk/config failures at the boundary still become a failed job
            # instead of an exception that loses the job-directory diagnostics.
            return QCJobResult(
                "failed",
                directory / "raw.xyz",
                error=str(exc),
                failure_type="crest_generation_failed",
            )
        return QCJobResult(
            "complete",
            Path(payload["raw_xyz"]),
            output_xyz=Path(payload["raw_xyz"]),
            output_file=Path(payload["generation_manifest"]),
            extra=dict(payload),
        )

    if engine in {"etkdg", "rdkit"}:
        from rph_core.v5.planning.conformer.etkdg_generate import (
            EtkdgGenerationError,
            generate_etkdg_ensemble,
        )

        try:
            payload = generate_etkdg_ensemble(
                species=species,
                obligation=obligation,
                options=options,
                directory=directory,
                config=config,
                resources=resources,
            )
        except EtkdgGenerationError as exc:
            return QCJobResult(
                "failed",
                directory / "raw.xyz",
                error=str(exc),
                failure_type=exc.code,
                extra=dict(exc.extra or {}),
            )
        except (OSError, ValueError) as exc:
            return QCJobResult(
                "failed",
                directory / "raw.xyz",
                error=str(exc),
                failure_type="etkdg_generation_failed",
            )
        return QCJobResult(
            "complete",
            Path(payload["raw_xyz"]),
            output_xyz=Path(payload["raw_xyz"]),
            output_file=Path(payload["generation_manifest"]),
            extra=dict(payload),
        )

    if engine != "avgflow":
        return QCJobResult(
            "failed",
            directory / "raw.xyz",
            error=f"unsupported conformer_generate engine {engine!r}",
            failure_type="unsupported_engine",
        )

    from rph_core.utils.avgflow_interface import AvgFlowError, generate_raw_ensemble

    try:
        payload = generate_raw_ensemble(
            species=species,
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
        )
    except AvgFlowError as exc:
        return QCJobResult(
            "failed",
            directory / "raw.xyz",
            error=str(exc),
            failure_type=(
                "low_stereo_yield"
                if int(exc.code) == 14
                else f"avgflow_{exc.code}"
            ),
            extra={"avgflow_code": exc.code, "avgflow_reason": exc.reason},
        )
    return QCJobResult(
        "complete",
        Path(payload["raw_xyz"]),
        output_xyz=Path(payload["raw_xyz"]),
        output_file=Path(payload["generation_manifest"]),
        extra=dict(payload),
    )


def run_xtb_ensemble(
    conformers: Sequence[Mapping[str, Any]],
    *,
    directory: Path,
    config: Dict[str, Any],
    charge: int = 0,
    multiplicity: int = 1,
    solvent: Optional[str] = None,
    workers: int = 1,
    opt_level: str = "normal",
    retry_cycles: int = 500,
    timeout: Optional[float] = None,
    max_failure_fraction: float = 0.05,
    gfn_level: int = 2,
    method: str = "gfn2",
) -> Dict[str, Any]:
    """Relax a batch of conformers, one work dir per frame.

    ``xtbopt.xyz`` has a fixed name, so every frame *must* own its directory.
    A failed frame is retried once with the configured ``--cycles`` cap; a
    failure fraction above ``max_failure_fraction`` makes the whole batch fail.

    ``method`` is passed to :meth:`XTBInterface.optimize`; ``gfnff`` selects
    the cheap GFN-FF relaxation used by the ETKDG L4 generation path, while
    the default ``gfn2`` keeps the historical CPU refinement.
    """

    base = Path(directory)
    base.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def _run_one(item: Mapping[str, Any]) -> Dict[str, Any]:
        conf_id = str(item.get("conf_id") or "")
        symbols = tuple(str(symbol) for symbol in item.get("symbols") or ())
        coords = np.asarray(item.get("coords"), dtype=float)
        frame_dir = base / conf_id
        frame_dir.mkdir(parents=True, exist_ok=True)
        input_xyz = frame_dir / "in.xyz"
        write_xyz(input_xyz, coords, list(symbols), title=conf_id)
        interface = XTBInterface(
            gfn_level=int(gfn_level),
            solvent=(None if str(method).strip().lower().replace("-", "") in {"gfnff", "gff"} else solvent),
            nproc=1,
            config=config,
        )
        attempts = 0
        result = interface.optimize(
            input_xyz,
            frame_dir,
            charge=int(charge),
            spin=int(multiplicity),
            timeout=timeout,
            opt_level=opt_level,
            method=method,
        )
        attempts += 1
        if (not result.success) and retry_cycles:
            result = interface.optimize(
                input_xyz,
                frame_dir,
                charge=int(charge),
                spin=int(multiplicity),
                timeout=timeout,
                cycles=int(retry_cycles),
                opt_level=opt_level,
                method=method,
            )
            attempts += 1
        optimized = None
        if result.success:
            coordinates = result.coordinates
            if isinstance(coordinates, np.ndarray):
                optimized = np.asarray(coordinates, dtype=float)
            elif result.output_file is not None and Path(result.output_file).is_file():
                try:
                    optimized, _symbols = read_xyz(Path(result.output_file))
                    optimized = np.asarray(optimized, dtype=float)
                except Exception:  # noqa: BLE001 - a bad output is a failed frame
                    optimized = None
        return {
            "conf_id": conf_id,
            "status": "ok" if (result.success and optimized is not None) else "failed",
            "energy_hartree": (
                float(result.energy) if result.energy is not None else None
            ),
            "coords": optimized,
            "symbols": symbols,
            "converged": bool(result.success),
            "attempts": attempts,
            "error": result.error_message,
            "output_file": (
                str(result.output_file) if result.output_file is not None else None
            ),
        }

    worker_count = max(1, int(workers))
    if worker_count == 1:
        results = [_run_one(item) for item in conformers]
    else:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            results = list(executor.map(_run_one, conformers))
    n_ok = sum(1 for item in results if item["status"] == "ok")
    n_failed = len(results) - n_ok
    failure_fraction = (n_failed / len(results)) if results else 0.0
    ok = bool(results) and n_ok > 0 and failure_fraction <= float(max_failure_fraction)
    return {
        "results": results,
        "n_total": len(results),
        "n_ok": n_ok,
        "n_failed": n_failed,
        "failure_fraction": failure_fraction,
        "ok": ok,
        "wall_s": round(time.monotonic() - started, 1),
    }


def _read_multixyz_frames(path: Path) -> list[dict[str, Any]]:
    """Read a multi-frame XYZ and keep the comment line (CREST stores E there)."""
    frames: list[dict[str, Any]] = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return frames
    index = 0
    while index < len(lines):
        raw = lines[index].strip()
        if not raw:
            index += 1
            continue
        try:
            natoms = int(raw)
        except ValueError:
            index += 1
            continue
        comment = lines[index + 1] if index + 1 < len(lines) else ""
        coords = lines[index + 2: index + 2 + natoms]
        if len(coords) != natoms:
            break
        symbols: list[str] = []
        xyz: list[list[float]] = []
        ok = True
        for row in coords:
            parts = row.split()
            if len(parts) < 4:
                ok = False
                break
            symbols.append(parts[0])
            try:
                xyz.append([float(parts[1]), float(parts[2]), float(parts[3])])
            except ValueError:
                ok = False
                break
        if ok:
            frames.append({"symbols": tuple(symbols), "coords": np.asarray(xyz, dtype=float), "comment": comment})
        index += natoms + 2
    return frames


def _crest_comment_energy(comment: str) -> float | None:
    matches = re.findall(r"[-+]?\d+\.\d+", str(comment))
    return float(matches[-1]) if matches else None


def run_crest_ensemble(
    conformers: Sequence[Mapping[str, Any]],
    *,
    directory: Path,
    config: Mapping[str, Any],
    charge: int = 0,
    multiplicity: int = 1,
    solvent: Optional[str] = None,
    threads: int = 1,
    opt_level: str = "tight",
    timeout: float | None = None,
    max_failure_fraction: float = 0.05,
) -> Dict[str, Any]:
    """Optimize an existing conformer ensemble with CREST ``-mdopt``.

    CREST writes the optimized frames in input order to ``crest_ensemble.xyz``
    (the energies in ``ensemble_energies.log`` are sorted, so the xyz comments
    are the authoritative per-frame value).  The output is mapped back onto the
    caller's ``conf_%04d`` ids; the downstream dedup/stereo/ranking stages are
    unchanged.
    """
    base = Path(directory)
    base.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    specs = list(conformers)
    if not specs:
        return {"results": [], "n_total": 0, "n_ok": 0, "n_failed": 0,
                "failure_fraction": 0.0, "ok": False, "wall_s": 0.0,
                "engine": "crest_mdopt"}

    input_xyz = base / "input.xyz"
    with input_xyz.open("w", encoding="utf-8") as handle:
        for index, spec in enumerate(specs):
            symbols = [str(item) for item in spec.get("symbols") or ()]
            coords = np.asarray(spec.get("coords"), dtype=float)
            handle.write(f"{len(symbols)}\n")
            handle.write(f"conf_{index:04d}\n")
            for symbol, xyz in zip(symbols, coords):
                handle.write(f"{symbol:2s} {xyz[0]: .8f} {xyz[1]: .8f} {xyz[2]: .8f}\n")

    crest_cfg = resolve_executable_config(dict(config), "crest", env_vars=["CREST_PATH", "CREST_BIN"])
    crest_bin = crest_cfg.get("path")
    if not crest_bin:
        raise RuntimeError("CREST executable not found (set executables.crest.path / CREST_PATH)")
    env = os.environ.copy()
    xtb_cfg = resolve_executable_config(dict(config), "xtb", env_vars=["XTB_PATH", "XTB_BIN"])
    xtb_path = xtb_cfg.get("path")
    if xtb_path:
        xtb_bin = str(Path(xtb_path).parent)
        env["PATH"] = xtb_bin + os.pathsep + env.get("PATH", "")
    nthreads = max(1, int(threads or 1))
    env["OMP_NUM_THREADS"] = str(nthreads)
    env["MKL_NUM_THREADS"] = str(nthreads)
    env["OPENBLAS_NUM_THREADS"] = str(nthreads)

    cmd = [str(crest_bin), "-mdopt", "input.xyz", "-gfn2", "-opt", str(opt_level or "tight"),
           "-T", str(nthreads), "-chrg", str(int(charge))]
    if int(multiplicity) > 1:
        cmd.extend(["-uhf", str(int(multiplicity) - 1)])
    if solvent:
        cmd.extend(["-alpb", str(solvent)])
    run_timeout = timeout if timeout is not None else 86400.0
    require_launch_permit("utils.qc_jobs.run_crest_ensemble", "qc")
    try:
        process = subprocess.run(
            cmd, cwd=base, capture_output=True, text=True, env=env,
            timeout=run_timeout,
        )
        stdout, stderr, returncode = process.stdout, process.stderr, process.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = str(exc.stdout or "")
        stderr = str(exc.stderr or "")
        returncode = -9
    (base / "crest.out").write_text(stdout + "\n---STDERR---\n" + stderr, encoding="utf-8")

    output_xyz = base / "crest_ensemble.xyz"
    frames = _read_multixyz_frames(output_xyz)
    results: list[dict[str, Any]] = []
    for index, spec in enumerate(specs):
        conf_id = str(spec.get("conf_id") or f"conf_{index:04d}")
        symbols = tuple(str(item) for item in spec.get("symbols") or ())
        if index < len(frames):
            frame = frames[index]
            energy = _crest_comment_energy(frame.get("comment") or "")
            ok = energy is not None and abs(float(energy) - 1.0) > 1e-6
            results.append({
                "conf_id": conf_id,
                "status": "ok" if ok else "failed",
                "energy_hartree": float(energy) if energy is not None else None,
                "coords": np.asarray(frame["coords"], dtype=float) if ok else None,
                "symbols": tuple(frame.get("symbols") or symbols),
                "converged": bool(ok),
                "attempts": 1,
                "error": None if ok else "crest_frame_failed",
                "output_file": str(output_xyz),
            })
        else:
            results.append({
                "conf_id": conf_id, "status": "failed", "energy_hartree": None,
                "coords": None, "symbols": symbols, "converged": False,
                "attempts": 1, "error": "crest_output_missing", "output_file": None,
            })
    n_ok = sum(1 for item in results if item["status"] == "ok")
    n_failed = len(results) - n_ok
    fraction = (n_failed / len(results)) if results else 0.0
    ok = bool(results) and n_ok > 0 and fraction <= float(max_failure_fraction)
    if returncode != 0 and n_ok == 0:
        ok = False
    return {
        "results": results,
        "n_total": len(results),
        "n_ok": n_ok,
        "n_failed": n_failed,
        "failure_fraction": fraction,
        "ok": ok,
        "wall_s": round(time.monotonic() - started, 1),
        "engine": "crest_mdopt",
        "threads": nthreads,
        "returncode": returncode,
    }


def run_conformer_search(
    *,
    species: Mapping[str, Any],
    raw_ensemble: Path,
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Dict[str, Any],
    resources: Mapping[str, Any],
    prefiltered: bool = False,
) -> QCJobResult:
    """V5 L4 CPU job: stereo -> GFN2 -> dedup -> 6 kcal -> retention rule.

    The stage pipeline lives in
    :mod:`rph_core.v5.planning.conformer.refine`; this wrapper keeps the V5
    executor routed through the same ``qc_jobs`` boundary as every other QC
    job.  The retention rule comes from the job spec (``free_energy_only`` or
    ``electronic_energy_only``).  There is deliberately **no CREST fallback**:
    a profile that loses its CPU implementation must fail loudly instead of
    silently producing an ensemble with different provenance.
    """

    from rph_core.v5.planning.conformer.refine import (
        RefinementError,
        run_conformer_refinement,
    )

    directory = Path(directory)
    try:
        payload = run_conformer_refinement(
            species=species,
            raw_ensemble=Path(raw_ensemble),
            obligation=obligation,
            options=options,
            directory=directory,
            config=config,
            resources=resources,
            prefiltered=prefiltered,
        )
    except RefinementError as exc:
        return QCJobResult(
            "failed",
            Path(raw_ensemble),
            error=str(exc),
            failure_type=exc.code,
            extra=dict(exc.extra or {}),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        return QCJobResult("failed", Path(raw_ensemble), error=str(exc))
    best = payload.get("best_conformer")
    if not best:
        return QCJobResult("failed", Path(raw_ensemble), error="conformer search produced no best geometry")
    return QCJobResult(
        "complete",
        Path(best),
        output_xyz=Path(best),
        output_file=Path(str(payload.get("log"))) if payload.get("log") else None,
        extra=dict(payload),
    )


def run_frequency(
    spec: QCJobSpec,
    input_xyz: Path,
    output_dir: Path,
    config: Dict[str, Any],
    subprocess_callback: Callable[[subprocess.Popen[Any]], None] | None = None,
) -> QCJobResult:
    """Run an ORCA or Gaussian frequency calculation on one geometry."""

    input_xyz = Path(input_xyz).resolve()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    nproc, _ = _resources(config, spec)
    try:
        engine = spec.engine.lower()
        if engine == "orca":
            interface = ORCAInterface(
                method=spec.method,
                basis=spec.basis,
                aux_basis=spec.aux_basis,
                nprocs=nproc,
                maxcore=spec.maxcore,
                solvent=spec.solvent or "",
                solvent_model=spec.solvent_model,
                route_extras=_frequency_route_extras(spec),
                scf_maxiter=spec.scf_maxiter,
                config=config,
            )
            result = interface.single_point(
                input_xyz,
                output_dir,
                timeout=spec.timeout,
                charge=spec.charge,
                spin=spec.multiplicity,
                subprocess_callback=subprocess_callback,
            )
            if getattr(result, "frequencies", None) is None:
                output_file = getattr(result, "output_file", None)
                parser = getattr(interface, "extract_frequencies_from_output", None)
                if output_file is not None and callable(parser):
                    result.frequencies = parser(Path(output_file))
        elif engine == "gaussian":
            _, memory = _resources(config, spec)
            interface = GaussianInterface(
                charge=spec.charge,
                multiplicity=spec.multiplicity,
                nprocshared=nproc,
                mem=memory,
                config=config,
            )
            result = interface.optimize(
                input_xyz,
                output_dir,
                route=_gaussian_route(spec, require_frequency=True),
                timeout=spec.timeout,
                charge=spec.charge,
                spin=spec.multiplicity,
            )
        else:
            raise ValueError(f"Unsupported V4 frequency engine: {spec.engine}")
        frequencies_cm1 = _frequencies_cm1(result)
        output_file = getattr(result, "output_file", None)
        run_metadata = getattr(interface, "_last_orca_run_metadata", None) if engine == "orca" else None
        thermochemistry = (
            _orca_thermochemistry(Path(output_file) if output_file else None)
            if engine == "orca"
            else {}
        )
        if getattr(result, "converged", False) and frequencies_cm1:
            return QCJobResult(
                status="complete",
                input_xyz=input_xyz,
                output_file=output_file,
                energy_hartree=getattr(result, "energy", None),
                frequencies_cm1=frequencies_cm1,
                zero_point_energy_hartree=thermochemistry.get("zero_point_energy_hartree"),
                thermal_energy_hartree=thermochemistry.get("thermal_energy_hartree"),
                enthalpy_hartree=thermochemistry.get("enthalpy_hartree"),
                gibbs_free_energy_hartree=thermochemistry.get("gibbs_free_energy_hartree"),
                gibbs_correction_hartree=thermochemistry.get("gibbs_correction_hartree"),
                returncode=getattr(run_metadata, "returncode", None),
                stderr_text=getattr(run_metadata, "stderr_text", None),
                timed_out=bool(getattr(run_metadata, "timed_out", False)),
                orca_version=extract_orca_version_from_output(output_file) if output_file else None,
            )
        return QCJobResult(
            status="failed",
            input_xyz=input_xyz,
            output_file=output_file,
            energy_hartree=getattr(result, "energy", None),
            frequencies_cm1=frequencies_cm1,
            error=getattr(result, "error_message", None) or "Frequency output contains no parsed frequencies",
            failure_type=getattr(result, "failure_type", None),
            failure_evidence_lines=getattr(result, "failure_evidence_lines", None),
            zero_point_energy_hartree=thermochemistry.get("zero_point_energy_hartree"),
            thermal_energy_hartree=thermochemistry.get("thermal_energy_hartree"),
            enthalpy_hartree=thermochemistry.get("enthalpy_hartree"),
            gibbs_free_energy_hartree=thermochemistry.get("gibbs_free_energy_hartree"),
            gibbs_correction_hartree=thermochemistry.get("gibbs_correction_hartree"),
            returncode=getattr(run_metadata, "returncode", None),
            stderr_text=getattr(run_metadata, "stderr_text", None),
            timed_out=bool(getattr(run_metadata, "timed_out", False)),
            orca_version=extract_orca_version_from_output(output_file) if output_file else None,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return QCJobResult("failed", input_xyz, error=str(exc))


def run_irc(
    spec: IRCJobSpec,
    input_xyz: Path,
    output_dir: Path,
    config: Mapping[str, Any],
    subprocess_callback: Optional[Callable[[Any], None]] = None,
    charge: int = 0,
    spin: int = 1,
    solvent: Optional[str] = None,
    solvent_model: Optional[str] = None,
) -> QCJobResult:
    """Execute an ORCA IRC calculation for TS endpoint discovery.

    ``solvent=None`` inherits the project-wide low-level solvent; pass ``""``
    for gas phase (see :func:`_resolve_orca_interface_for_irc`).
    """

    input_xyz = Path(input_xyz).resolve()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    optimization = _s3_optimization_config(config)
    engine = str(optimization.get("engine", getattr(spec, "engine", "orca")) or "orca").strip().lower()
    if engine != "orca":
        return QCJobResult(
            status="failed",
            input_xyz=input_xyz,
            error=f"Unsupported IRC engine: {engine}",
        )

    resolved_method = str(spec.method or "").strip() or _resolve_irc_method(config)
    resolved_basis = str(spec.basis or "").strip() or str(optimization.get("basis", "") or "").strip()
    resolved_spec = replace(spec, method=resolved_method, basis=resolved_basis)
    interface = _resolve_orca_interface_for_irc(
        config,
        method=resolved_method,
        basis=resolved_basis,
        solvent=solvent,
        solvent_model=solvent_model,
    )
    return interface.run_irc(
        spec=resolved_spec,
        input_xyz=input_xyz,
        output_dir=output_dir,
        charge=int(charge),
        spin=int(spin),
        timeout=getattr(spec, "timeout", None),
        subprocess_callback=subprocess_callback,
    )


def run_neb_ts(
    spec: QCJobSpec,
    input_xyz: Path,
    output_dir: Path,
    config: Mapping[str, Any],
    subprocess_callback: Optional[Callable[[Any], None]] = None,
) -> QCJobResult:
    """Execute an ORCA double-ended NEB-TS calculation."""
    input_xyz = Path(input_xyz).resolve()
    optimization = _s3_optimization_config(config)
    if str(optimization.get("engine", "orca") or "orca").strip().lower() != "orca":
        return QCJobResult(status="failed", input_xyz=input_xyz, error="NEB-TS requires ORCA")
    method = str(spec.method or _resolve_irc_method(config)).strip()
    basis = str(spec.basis or optimization.get("basis", "") or "").strip()
    interface = _resolve_orca_interface_for_irc(config, method=method, basis=basis)
    return interface.run_neb_ts(spec, input_xyz, output_dir, subprocess_callback=subprocess_callback)


def run_surface_scan(
    spec: SurfaceScanSpec,
    input_xyz: Path,
    output_dir: Path,
    config: Mapping[str, Any],
    subprocess_callback: Optional[Callable[[Any], None]] = None,
) -> QCJobResult:
    """Execute an ORCA relaxed surface scan through the shared QC boundary."""

    spec = resolve_surface_scan_spec(spec, config)
    input_xyz = Path(input_xyz).resolve()
    output_dir = Path(output_dir)
    if not spec.coordinates:
        return QCJobResult(status="failed", input_xyz=input_xyz, error="Surface scan requires coordinates")
    if len(spec.coordinates) > 3:
        return QCJobResult(status="failed", input_xyz=input_xyz, error="ORCA supports at most three scan coordinates")
    if spec.scan_ts and len(spec.coordinates) != 1:
        return QCJobResult(
            status="failed",
            input_xyz=input_xyz,
            error="ScanTS is restricted to one local scan coordinate",
        )
    optimization = _s3_optimization_config(config)
    if str(optimization.get("engine", "orca") or "orca").strip().lower() != "orca":
        return QCJobResult(status="failed", input_xyz=input_xyz, error="Relaxed surface scans require ORCA")
    nproc, _memory = _resources(dict(config), QCJobSpec(
        engine="orca", task="scan", method=spec.method, nproc=spec.nproc,
    ))
    interface = ORCAInterface(
        method=spec.method,
        basis=spec.basis,
        aux_basis=spec.aux_basis,
        nprocs=nproc,
        maxcore=spec.maxcore,
        solvent=spec.solvent or "",
        solvent_model=spec.solvent_model,
        route_extras=spec.route_extras,
        config=dict(config),
    )
    return interface.run_surface_scan(
        spec,
        input_xyz,
        output_dir,
        subprocess_callback=subprocess_callback,
    )


def resolve_surface_scan_spec(
    spec: SurfaceScanSpec,
    config: Mapping[str, Any],
) -> SurfaceScanSpec:
    """Fill an ORCA scan spec from the shared low-level ORCA profile.

    Surface scans and NEB are QC capabilities, not S2-specific engines.  A
    caller may provide a deliberate per-job override, but leaving a field
    empty must consistently inherit the project-wide B97-3c/solvation,
    resource and timeout settings.  This keeps S2 limited to reaction
    coordinates and selection policy.
    """

    optimization = _s3_optimization_config(config)
    resources = dict(config.get("resources", {}) or {}) if isinstance(config, Mapping) else {}
    method = str(spec.method or optimization.get("method", "") or "").strip()
    basis = str(spec.basis or optimization.get("basis", "") or "").strip()
    aux_basis = str(spec.aux_basis or optimization.get("aux_basis", "") or "").strip()
    # ``None`` inherits the project-wide low-level solvent; an explicit value
    # (including the empty string, i.e. gas phase) wins.  A V5 batch that turns
    # solvation off must not be re-solvated by this inherit rule.
    if spec.solvent is None:
        solvent = str(optimization.get("solvent", "") or "").strip() or None
    else:
        solvent = str(spec.solvent).strip() or None
    if spec.solvent_model is None:
        solvent_model = (
            str(optimization.get("solvent_model", "") or "").strip() or None
        )
    else:
        solvent_model = str(spec.solvent_model).strip() or None
    route_extras = _merge_orca_route_extras(
        optimization.get("route_extras", ""),
        spec.route_extras,
    )
    nproc = spec.nproc if spec.nproc is not None else resources.get("nproc", 1)
    max_cycles = (
        spec.max_cycles
        if spec.max_cycles is not None
        else optimization.get("max_cycles")
    )
    timeout = (
        spec.timeout
        if spec.timeout is not None
        else optimization.get("timeout")
    )
    return replace(
        spec,
        method=method,
        basis=basis,
        aux_basis=aux_basis,
        solvent=solvent,
        solvent_model=solvent_model,
        route_extras=route_extras,
        nproc=max(1, int(nproc or 1)),
        max_cycles=(None if max_cycles is None else max(1, int(max_cycles))),
        timeout=(None if timeout is None else max(1, int(timeout))),
    )


def run_gsm_search(
    spec: GsmSearchSpec,
    product_xyz: Path,
    driving_coordinates: Sequence[tuple[str, int, int]],
    expected_symbols: Sequence[str],
    output_dir: Path,
    config: Mapping[str, Any],
    *,
    step_id: str = "",
) -> QCJobResult:
    """Run one product-driven reverse SE-GSM through the shared QC boundary.

    The executable/backend lives in :mod:`rph_core.utils.gsm_interface`; this
    wrapper exists so V5 planning never imports a process launcher directly and
    every external QC job has the same entry point family as ORCA/xTB/CREST.
    """

    from rph_core.utils.gsm_interface import run_reverse_se_gsm

    return run_reverse_se_gsm(
        product_xyz=Path(product_xyz),
        driving_coordinates=driving_coordinates,
        expected_symbols=expected_symbols,
        directory=Path(output_dir),
        spec=spec,
        config=config,
        step_id=step_id,
    )
