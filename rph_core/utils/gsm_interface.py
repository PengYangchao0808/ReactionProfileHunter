"""Reverse single-ended growing-string search (pyGSM) subprocess boundary.

This module is the ONLY place that launches pyGSM.  It mirrors the experimental
``scripts/v5/reverse_gsm_pilot.py`` contract, but it is callable from the V5
executor through :func:`rph_core.utils.qc_jobs.run_gsm_search` and therefore
follows the same rules as every other QC interface:

* the executable is resolved through ``executables.gsm`` / ``GSM_PATH`` / PATH
  (never hardcoded);
* a missing product, atom-order mismatch, timeout or non-zero exit is reported
  as a typed failure and every produced file is preserved for diagnostics;
* the returned TS node is a **candidate only** -- it is never labelled as a
  validated saddle, and ``validated_ts`` stays ``False``;
* the first generation is restricted to a closed-shell singlet; callers must
  reject open-shell systems explicitly before calling this module.

The planner hands over 1-based XYZ driving coordinates (pyGSM's convention);
the graph's map-space edits are converted by the V5 executor, where the
atom-order attestation lives.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rph_core.utils.launch_guard import require_launch_permit
from rph_core.utils.qc_models import GsmSearchSpec, QCJobResult
from rph_core.utils.resource_utils import resolve_executable_config

PATH_MANIFEST_SCHEMA = "reverse_se_gsm.v1"
BACKEND = "pygsm"
DIRECTION = "product_to_reactants"

#: Minimum progress (Angstrom) every requested driving coordinate must make
#: between the first and the last path frame.  A string that "converges" while
#: a requested bond does not move is not a reaction path.
MIN_DRIVE_PROGRESS_ANGSTROM = 0.3

#: First / last path frames must agree with the input product to this tolerance.
PRODUCT_FRAME_TOLERANCE_ANGSTROM = 1.0e-3

_GRADIENT_CALL_PATTERNS = (
    re.compile(
        r"(?:total\s+)?(?:number\s+of\s+)?gradient\s+(?:calls|evaluations)\s*[:=]\s*(\d+)",
        re.IGNORECASE,
    ),
    re.compile(r"gradient\s+calls?\s*[:=]\s*(\d+)", re.IGNORECASE),
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _read_frames(path: Path) -> list[tuple[list[str], list[tuple[float, float, float]]]]:
    """Read every frame of a (possibly multi-frame) XYZ file."""

    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"cannot read XYZ {path}: {exc}") from exc
    result: list[tuple[list[str], list[tuple[float, float, float]]]] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        try:
            count = int(lines[index])
        except ValueError as exc:
            raise ValueError(f"invalid XYZ frame header in {path}: {lines[index]!r}") from exc
        if count <= 0 or index + count + 2 > len(lines):
            raise ValueError(f"truncated/invalid XYZ: {path}")
        symbols: list[str] = []
        coords: list[tuple[float, float, float]] = []
        for line in lines[index + 2 : index + 2 + count]:
            fields = line.split()
            if len(fields) < 4:
                raise ValueError(f"invalid XYZ coordinate in {path}: {line!r}")
            point = (float(fields[1]), float(fields[2]), float(fields[3]))
            if not all(math.isfinite(value) for value in point):
                raise ValueError(f"non-finite XYZ coordinate in {path}")
            symbols.append(fields[0])
            coords.append(point)
        result.append((symbols, coords))
        index += count + 2
    if not result:
        raise ValueError(f"empty XYZ: {path}")
    return result


def _distance(first: Sequence[float], second: Sequence[float]) -> float:
    return math.dist(tuple(first), tuple(second))


def _gradient_calls(log_text: str) -> int | None:
    """Best-effort parse of the real gradient-call count from the pyGSM log.

    pyGSM does not print a stable, documented counter in every version.  When
    no counter is present the caller records ``None`` rather than inventing a
    number; ``max_gsm_iters`` is explicitly not a gradient-call bound.
    """

    values: list[int] = []
    for pattern in _GRADIENT_CALL_PATTERNS:
        values.extend(int(match) for match in pattern.findall(log_text))
    return max(values) if values else None


def _convergence_status(log_text: str) -> str:
    """Classify pyGSM's own convergence reporting (never invent it)."""

    if re.search(r"\bnot\s+converged\b|\bunconverged\b", log_text, re.IGNORECASE):
        return "not_converged"
    if re.search(r"\bconverged\b", log_text, re.IGNORECASE):
        return "converged"
    return "not_reported"


def _resolve_executable(
    spec: GsmSearchSpec,
    config: Mapping[str, Any],
) -> tuple[str | None, str]:
    """Resolve the pyGSM executable and its private LD_LIBRARY_PATH.

    ``resolve_executable_config`` sets ``ld_library_path`` process-wide; a
    pyGSM/conda library path leaking into later ORCA/xTB children is a classic
    batch-wide breakage.  The search is therefore done on a sanitized config
    copy and the library path is applied only to the pyGSM child environment.
    """

    if spec.executable:
        candidate = Path(spec.executable)
        if candidate.is_file():
            # Resolve relative to the caller, not to the job's cwd: Popen runs
            # with cwd=<attempt directory>, where a relative path would break.
            return str(candidate.resolve()), ""
        found = shutil.which(spec.executable)
        return found, ""
    executables = dict(config.get("executables") or {}) if isinstance(config, Mapping) else {}
    gsm_cfg = dict(executables.get("gsm") or {})
    ld_library_path = str(gsm_cfg.pop("ld_library_path", "") or "")
    executables["gsm"] = gsm_cfg
    sanitized = dict(config) if isinstance(config, Mapping) else {}
    sanitized["executables"] = executables
    try:
        resolved = resolve_executable_config(
            sanitized,
            "gsm",
            env_vars=["GSM_PATH"],
            fail_on_invalid=False,
        )
    except Exception:  # noqa: BLE001 - a broken config entry must not mask "not found"
        return None, ld_library_path
    path = resolved.get("path")
    return (str(path) if path else None), ld_library_path


def resolve_gsm_executable(config: Mapping[str, Any]) -> tuple[str | None, str]:
    """Public, side-effect-free pyGSM resolution for plan-time preflight."""

    return _resolve_executable(GsmSearchSpec(), config)


def _command(
    executable: str,
    spec: GsmSearchSpec,
) -> list[str]:
    if not str(spec.method).strip().lower().startswith("gfn"):
        raise ValueError(
            f"pyGSM xTB_lot requires a GFN Hamiltonian, got {spec.method!r}"
        )
    command = [
        executable,
        "-xyzfile",
        "product.xyz",
        "-isomers",
        "isomers.txt",
        "-mode",
        "SE_GSM",
        "-package",
        "xTB_lot",
        "-xTB_Hamiltonian",
        str(spec.method),
        "-coordinate_type",
        str(spec.coordinate_type),
        "-charge",
        str(int(spec.charge)),
        "-multiplicity",
        str(int(spec.multiplicity)),
        "-ID",
        "0",
        "-num_nodes",
        str(int(spec.num_nodes)),
        "-max_gsm_iters",
        str(int(spec.max_gsm_iters)),
        "-max_opt_steps",
        str(int(spec.max_opt_steps)),
        "-nproc",
        str(int(spec.threads)),
        "-mp_cores",
        str(int(spec.mp_cores)),
        "-reactant_geom_fixed",
        # pyGSM defaults the path writer to Molden even for ``*.xyz``; ask for
        # the standard multi-frame XYZ that every downstream parser expects.
        "-xyz_output_format",
        "multixyz",
    ]
    if spec.only_climb:
        command.append("-only_climb")
    return command


def _run_process(
    command: Sequence[str],
    *,
    directory: Path,
    log_path: Path,
    timeout: int | None,
    threads: int,
    ld_library_path: str = "",
) -> tuple[int | None, bool, str]:
    """Run pyGSM in its own session; return ``(returncode, timed_out, error)``."""

    require_launch_permit("utils.gsm_interface._run_process", "qc")
    env = dict(os.environ)
    env.update(
        {
            "OMP_NUM_THREADS": str(threads),
            "MKL_NUM_THREADS": str(threads),
            "OPENBLAS_NUM_THREADS": "1",
        }
    )
    if ld_library_path:
        inherited = str(env.get("LD_LIBRARY_PATH") or "")
        env["LD_LIBRARY_PATH"] = (
            f"{ld_library_path}:{inherited}" if inherited else ld_library_path
        )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        try:
            process = subprocess.Popen(
                list(command),
                cwd=directory,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            return None, False, f"{type(exc).__name__}: {exc}"
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Kill the whole session: pyGSM's xTB children must not outlive the
            # budget and keep writing into the preserved attempt directory.
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                pass
            return None, True, f"pyGSM exceeded its {timeout}s budget"
    return returncode, False, ""


def _write_manifest(path: Path, payload: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_frame(
    path: Path,
    symbols: Sequence[str],
    coords: Sequence[Sequence[float]],
    comment: str,
) -> None:
    lines = [str(len(symbols)), comment]
    lines.extend(
        f"{symbol} {point[0]:.8f} {point[1]:.8f} {point[2]:.8f}"
        for symbol, point in zip(symbols, coords)
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _progress_evidence(
    *,
    start: Sequence[Sequence[float]],
    end: Sequence[Sequence[float]],
    driving_coordinates: Sequence[tuple[str, int, int]],
) -> tuple[list[dict[str, Any]], str | None]:
    distances: list[dict[str, Any]] = []
    for op, first, second in driving_coordinates:
        start_distance = _distance(start[first - 1], start[second - 1])
        end_distance = _distance(end[first - 1], end[second - 1])
        if op == "BREAK":
            progress = end_distance - start_distance
        else:
            progress = start_distance - end_distance
        distances.append(
            {
                "op": op,
                "indices_1based": [int(first), int(second)],
                "start_angstrom": round(start_distance, 6),
                "end_angstrom": round(end_distance, 6),
                "progress_angstrom": round(progress, 6),
            }
        )
    bad = [
        item
        for item in distances
        if float(item["progress_angstrom"]) < MIN_DRIVE_PROGRESS_ANGSTROM
    ]
    if bad:
        return distances, "path_did_not_progress_in_every_driving_coordinate"
    return distances, None


def run_reverse_se_gsm(
    *,
    product_xyz: Path,
    driving_coordinates: Sequence[tuple[str, int, int]],
    expected_symbols: Sequence[str],
    directory: Path,
    spec: GsmSearchSpec,
    config: Mapping[str, Any],
    step_id: str = "",
) -> QCJobResult:
    """Run one product-driven reverse SE-GSM and return its TS candidate.

    ``driving_coordinates`` use pyGSM's 1-based XYZ indices and the *reverse*
    operation: a forward ``form`` edit becomes ``BREAK``, a forward ``break``
    edit becomes ``ADD``.  Bond-order-only edits are not geometric operations
    and must already have been filtered out by the caller.
    """

    product_source = Path(product_xyz).resolve()
    if not product_source.is_file():
        return QCJobResult(
            status="failed",
            input_xyz=product_source,
            error=f"gsm_product_missing: {product_source}",
            failure_type="gsm_input_invalid",
        )
    if not driving_coordinates:
        return QCJobResult(
            status="failed",
            input_xyz=product_source,
            error="gsm_no_driving_coordinates",
            failure_type="gsm_input_invalid",
        )
    symbols_expected = [str(item) for item in expected_symbols]
    try:
        product_frames = _read_frames(product_source)
    except ValueError as exc:
        return QCJobResult(
            status="failed",
            input_xyz=product_source,
            error=f"gsm_product_invalid: {exc}",
            failure_type="gsm_input_invalid",
        )
    if len(product_frames) != 1:
        return QCJobResult(
            status="failed",
            input_xyz=product_source,
            error=f"gsm_product_must_be_one_frame: got {len(product_frames)}",
            failure_type="gsm_input_invalid",
        )
    product_symbols, product_coords = product_frames[0]
    if product_symbols != symbols_expected:
        return QCJobResult(
            status="failed",
            input_xyz=product_source,
            error="gsm_atom_order_mismatch: product XYZ does not follow the mapped AddHs order",
            failure_type="gsm_input_invalid",
        )

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    product_copy = directory / "product.xyz"
    if product_source != product_copy.resolve():
        shutil.copyfile(product_source, product_copy)
    (directory / "isomers.txt").write_text(
        "".join(f"{op} {int(first)} {int(second)}\n" for op, first, second in driving_coordinates),
        encoding="utf-8",
    )

    executable, ld_library_path = _resolve_executable(spec, config)
    log_path = directory / "gsm.log"
    manifest_path = directory / "path_manifest.json"
    timeout = int(spec.timeout) if spec.timeout is not None else None
    manifest: dict[str, Any] = {
        "schema_version": PATH_MANIFEST_SCHEMA,
        "status": "prepared",
        "backend": BACKEND,
        "mode": "reverse_single_ended",
        "direction": DIRECTION,
        "step_id": str(step_id),
        "atom_order": "RPH RDKit AddHs order (caller-attested)",
        "method": str(spec.method),
        "coordinate_type": str(spec.coordinate_type),
        "charge": int(spec.charge),
        "multiplicity": int(spec.multiplicity),
        "num_nodes": int(spec.num_nodes),
        "max_gsm_iters": int(spec.max_gsm_iters),
        "max_opt_steps": int(spec.max_opt_steps),
        "only_climb": bool(spec.only_climb),
        "max_gradient_calls": spec.max_gradient_calls,
        "threads": int(spec.threads),
        "mp_cores": int(spec.mp_cores),
        "timeout_seconds": timeout,
        "driving_coordinates": [
            {"op": op, "indices_1based": [int(first), int(second)]}
            for op, first, second in driving_coordinates
        ],
        "product_sha256": _sha256(product_source),
        "validated_ts": False,
    }
    if executable is None:
        message = (
            "gsm_unavailable: no pyGSM executable. Set executables.gsm.path, "
            "GSM_PATH, or put 'gsm' on PATH."
        )
        manifest.update(status="unavailable", error=message)
        _write_manifest(manifest_path, manifest)
        return QCJobResult(
            status="failed",
            input_xyz=product_copy,
            error=message,
            failure_type="gsm_unavailable",
            extra={
                "path_manifest": str(manifest_path),
                "backend": BACKEND,
                "gradient_calls": None,
                "gradient_calls_source": "not_run",
                "validated_ts": False,
            },
        )

    try:
        command = _command(executable, spec)
    except ValueError as exc:
        manifest.update(status="failed", error=str(exc))
        _write_manifest(manifest_path, manifest)
        return QCJobResult(
            status="failed",
            input_xyz=product_copy,
            error=str(exc),
            failure_type="gsm_unsupported_method",
            extra={"path_manifest": str(manifest_path), "validated_ts": False},
        )
    manifest["command"] = command
    manifest["executable"] = executable
    try:
        manifest["executable_sha256"] = _sha256(Path(executable))
    except OSError:
        manifest["executable_sha256"] = None
    manifest["ld_library_path_configured"] = bool(ld_library_path)
    _write_manifest(manifest_path, manifest)

    started = time.monotonic()
    returncode, timed_out, process_error = _run_process(
        command,
        directory=directory,
        log_path=log_path,
        timeout=timeout,
        threads=int(spec.threads),
        ld_library_path=ld_library_path,
    )
    wall_seconds = round(time.monotonic() - started, 3)
    manifest["wall_seconds"] = wall_seconds
    log_text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.is_file() else ""
    gradient_calls = _gradient_calls(log_text)
    convergence_status = _convergence_status(log_text)
    manifest["gradient_calls"] = gradient_calls
    manifest["gradient_calls_source"] = (
        "parsed_from_gsm_log" if gradient_calls is not None else "not_reported_by_backend"
    )
    manifest["convergence_status"] = convergence_status
    extra_base: dict[str, Any] = {
        "backend": BACKEND,
        "direction": DIRECTION,
        "path_manifest": str(manifest_path),
        "gsm_log": str(log_path),
        "wall_seconds": wall_seconds,
        "gradient_calls": gradient_calls,
        "gradient_calls_source": manifest["gradient_calls_source"],
        "convergence_status": convergence_status,
        "executable": executable,
        "executable_sha256": manifest.get("executable_sha256"),
        "validated_ts": False,
        "candidate_only": True,
    }

    def _fail(message: str, failure_type: str) -> QCJobResult:
        manifest.update(status="failed", error=message, failure_type=failure_type)
        _write_manifest(manifest_path, manifest)
        return QCJobResult(
            status="failed",
            input_xyz=product_copy,
            output_file=log_path if log_path.is_file() else None,
            error=message,
            failure_type=failure_type,
            extra=dict(extra_base),
        )

    if timed_out:
        manifest.update(returncode=None)
        return _fail(process_error or "pyGSM timed out", "gsm_timeout")
    if process_error:
        return _fail(process_error, "gsm_process_error")
    manifest["returncode"] = returncode
    if returncode:
        return _fail(f"pyGSM exited {returncode}", "gsm_nonzero_exit")

    ts_path = directory / "TSnode_0.xyz"
    path_path = directory / "opt_converged_000.xyz"
    if not ts_path.is_file() or not path_path.is_file():
        return _fail("gsm_output_missing: TSnode_0.xyz or opt_converged_000.xyz", "gsm_output_missing")
    try:
        ts_frames = _read_frames(ts_path)
        path_frames = _read_frames(path_path)
    except ValueError as exc:
        return _fail(f"gsm_output_invalid: {exc}", "gsm_output_invalid")
    if len(ts_frames) != 1 or len(path_frames) < 3:
        return _fail(
            "gsm_output_invalid: expected one TS frame and at least three path frames",
            "gsm_output_invalid",
        )
    if any(frame[0] != symbols_expected for frame in ts_frames + path_frames):
        return _fail("gsm_output_atom_order_changed", "gsm_output_invalid")
    start_coords = path_frames[0][1]
    end_coords = path_frames[-1][1]
    if any(
        _distance(first, second) > PRODUCT_FRAME_TOLERANCE_ANGSTROM
        for first, second in zip(start_coords, product_coords)
    ):
        return _fail("gsm_path_start_is_not_the_input_product", "gsm_output_invalid")

    distances, progress_error = _progress_evidence(
        start=start_coords,
        end=end_coords,
        driving_coordinates=driving_coordinates,
    )
    manifest["drive_distances"] = distances
    if progress_error:
        return _fail(progress_error, "gsm_path_incomplete")
    manifest.update(
        status="candidate_only",
        convergence_status=convergence_status,
        validation_status="candidate_only",
        ts_seed=ts_path.name,
        path=path_path.name,
        path_nodes=len(path_frames),
        ts_seed_sha256=_sha256(ts_path),
        path_sha256=_sha256(path_path),
    )
    # Split the multi-frame path file into one XYZ per node so the executor's
    # OptTS fallback can address individual string nodes without re-parsing
    # pyGSM's file layout.
    node_dir = directory / "path_nodes"
    node_dir.mkdir(parents=True, exist_ok=True)
    node_files: list[str] = []
    for node_index, (node_symbols, node_coords) in enumerate(path_frames):
        node_path = node_dir / f"node_{node_index:04d}.xyz"
        _write_frame(node_path, node_symbols, node_coords, f"path node {node_index}")
        node_files.append(str(node_path))
    manifest["path_node_files"] = node_files
    _write_manifest(manifest_path, manifest)
    extra_base.update(
        {
            "ts_seed": str(ts_path),
            "path_xyz": str(path_path),
            "path_frames": node_files,
            "path_nodes": len(path_frames),
            "drive_distances": distances,
            "convergence_status": convergence_status,
            "validation_status": "candidate_only",
            "product_sha256": manifest["product_sha256"],
        }
    )
    return QCJobResult(
        status="complete",
        input_xyz=product_copy,
        output_xyz=ts_path,
        output_file=log_path,
        energy_hartree=None,
        error=None,
        extra=extra_base,
    )


__all__ = [
    "BACKEND",
    "DIRECTION",
    "MIN_DRIVE_PROGRESS_ANGSTROM",
    "PATH_MANIFEST_SCHEMA",
    "resolve_gsm_executable",
    "run_reverse_se_gsm",
]
