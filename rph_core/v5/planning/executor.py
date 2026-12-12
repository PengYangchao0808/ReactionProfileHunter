"""Real execution backend for V5 ``run_pending`` (C workstream, M1 wiring).

The dry-run executor fabricates deterministic evidence.  This module replaces it
with real QC jobs routed through the existing V4 boundary
(:mod:`rph_core.utils.qc_jobs`), which is the only supported way to launch ORCA,
CREST or xTB from this repository.

Design (aligned with the V4 ``[4+3]`` chain):

* **Input geometry** comes from :mod:`rph_core.v5.planning.geometry`: mapped
  species are embedded with RDKit and keep the mapped heavy-atom order, so a
  bond-edit map number resolves to an XYZ index by lookup.  TS jobs reuse the
  previous level's TS geometry when available (L3 -> L2 -> L1 refinement), fall
  back to a PEB-style constrained pre-optimisation, and finally to a
  linear-interpolation guess.
* **Job routing**: every job type maps onto one ``qc_jobs`` entry point:
  ``geometry_opt``/``ts_opt`` -> :func:`qc_jobs.run_optimization`,
  ``frequency`` -> :func:`qc_jobs.run_frequency`,
  ``single_point``/``single_point_bridge`` -> :func:`qc_jobs.run_single_point`,
  ``irc`` -> :func:`qc_jobs.run_irc`, ``peb_scan`` -> a constrained
  pre-optimisation that produces the TS starting geometry, ``path_scan`` ->
  the product-driven reverse SE-GSM runner (:func:`qc_jobs.run_gsm_search`)
  with the PEB scan as its configured fallback,
  ``conformer_search`` -> the CREST runner from :mod:`rph_core.utils.qc_interface`.
* **Energy**: optimisation jobs record the **last** ``FINAL SINGLE POINT
  ENERGY`` of the output.  ``qc_jobs.run_optimization`` returns the *first* one
  (the input geometry of cycle 1), which is fine for a status flag but wrong for
  a thermodynamic value -- see the note in ``docs/v5_audit``.
* **Assets**: a real asset is built with ``synthetic: false``, real file hashes
  and real evidence.  A failed job never claims usable output.
"""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import rdDetermineBonds

from rph_core.utils import qc_jobs
from rph_core.utils.launch_guard import QC_LAUNCH_SITES, mint_qc_permit
from rph_core.utils.qc_models import (
    GsmSearchSpec,
    IRCJobSpec,
    QCJobSpec,
    SurfaceScanCoordinate,
    SurfaceScanSpec,
)
from rph_core.v5 import contracts
from rph_core.v5.planning import geometry as geometry_module
from rph_core.v5.planning import integrity as integrity_module
from rph_core.v5.planning import scan_direction as scan_direction_module
from rph_core.v5.planning import ts_seed as ts_seed_module

logger = logging.getLogger(__name__)

#: ORCA method aliases for the V5 job-option vocabulary.
_METHOD_ALIASES = {
    "gfn2-xtb": "XTB2",
    "gfn1-xtb": "XTB1",
    "gfn2": "XTB2",
    "gfn1": "XTB1",
}

_FINAL_ENERGY_RE = re.compile(r"FINAL SINGLE POINT ENERGY\s+([-+]?\d+\.\d+(?:[Ee][-+]?\d+)?)")


class ExecutionError(RuntimeError):
    """Raised when a real job cannot be dispatched at all."""


class PathSearchError(ExecutionError):
    """A path search cannot run for this chemistry.

    ``reason`` is a machine-readable label recorded on the failed/fallback
    evidence (e.g. ``gsm_unsupported_spin``); it must never be collapsed into a
    generic "GSM failed" message.
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


#: Error code of the rule-A4 dispatch gate (design section 2 A4).
IDENTITY_UNRESOLVED = "identity_unresolved"


class IdentityUnresolved(ExecutionError):
    """Raised when a real dispatch has no explicit charge/multiplicity (rule A4).

    This is a *planning-layer* error (D-019), deliberately distinct from the
    contract-level :class:`rph_core.v5.contracts.IdentityConflict`: it fires
    before any ``QCJobSpec`` is built, before a job directory is created and
    before the launch permits of a real execution are minted.
    """

    code = IDENTITY_UNRESOLVED


def _declared_identity_value(value: Any) -> int | None:
    """Return an obligation's declared charge/spin, or ``None`` if unresolved."""

    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _outcome_identity(obligation: Mapping[str, Any]) -> dict[str, int]:
    """Resolved ``charge``/``multiplicity`` as keyword arguments (rule A4)."""

    charge, multiplicity = _resolved_identity(obligation)
    return {"charge": charge, "multiplicity": multiplicity}


def _resolved_identity(obligation: Mapping[str, Any]) -> tuple[int, int]:
    """Return ``(charge, multiplicity)`` or raise :class:`IdentityUnresolved`.

    Rule A4: ``charge`` and ``multiplicity`` must be explicit on the obligation.
    A missing or ``null`` value means the species identity is unresolved, so a
    real QC dispatch must be refused instead of silently defaulting to 0/1.
    """

    charge = _declared_identity_value(obligation.get("charge"))
    multiplicity = _declared_identity_value(obligation.get("multiplicity"))
    unresolved = [
        name
        for name, value in (("charge", charge), ("multiplicity", multiplicity))
        if value is None
    ]
    if unresolved:
        raise IdentityUnresolved(
            f"{IDENTITY_UNRESOLVED}: obligation {obligation.get('obligation_id')!r} "
            f"has no explicit {'/'.join(unresolved)} (job_key "
            f"{obligation.get('job_key')!r}); rule A4 refuses a real dispatch "
            "without a resolved electronic state"
        )
    if multiplicity < 1:
        raise IdentityUnresolved(
            f"{IDENTITY_UNRESOLVED}: obligation {obligation.get('obligation_id')!r} "
            f"declares multiplicity {multiplicity}; it must be >= 1"
        )
    return charge, multiplicity


#: Input-deck file suffixes the QC layer renders inside a job directory.  The
#: newest rendered file wins; when an engine takes no input file at all (CREST
#: and xTB are driven by command-line arguments) the handler's declared deck
#: (``input_deck.json``) is the recorded input artifact.
_RENDERED_DECK_SUFFIXES = (".inp", ".gjf", ".com")
#: Artifact role per extra-file kind copied into a real asset.
_EXTRA_FILE_ROLES = {
    "endpoint_forward": "endpoint",
    "endpoint_reverse": "endpoint",
    "conformer_ensemble": "ensemble",
    "conformer_energies": "ensemble_energies",
}


def terminated_normally(result: Any, output_file: Path | None = None) -> bool:
    """Return whether the engine finished the calculation normally.

    This is *execution* semantics (rule A2 ``engine_reported.terminated_normally``
    / rule A7 ``not_terminated``), never a scientific judgement (G-1): a
    partially converged optimisation that terminated normally is still a normal
    termination (negative case A-1).
    """

    if bool(getattr(result, "timed_out", False)):
        return False
    returncode = getattr(result, "returncode", None)
    if returncode is not None:
        try:
            if int(returncode) != 0:
                return False
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return False
    if output_file is not None and Path(output_file).is_file():
        try:
            text = Path(output_file).read_text(encoding="utf-8", errors="ignore")
        except OSError:  # pragma: no cover - unreadable output
            text = ""
        if "TERMINATED NORMALLY" in text or "Normal termination" in text:
            return True
    return str(getattr(result, "status", "")) in {"complete", "partial"}


def _distance(first: Sequence[float], second: Sequence[float]) -> float:
    return math.dist(tuple(first), tuple(second))


def _as_int(value: Any, default: int) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default



@dataclass
class JobOutcome:
    """One executed obligation, in a form the asset builder can consume."""

    status: str
    job_type: str
    level: str
    obligation_id: str
    input_geometry: Path | None = None
    result_geometry: Path | None = None
    output_file: Path | None = None
    extra_files: dict[str, Path] = field(default_factory=dict)
    energy_hartree: float | None = None
    frequencies_cm1: tuple[float, ...] = ()
    converged: bool | None = None
    orca_version: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    wall_time_s: float = 0.0
    #: Identity null semantics (design section 6.5): an outcome defaults to an
    #: unresolved electronic state instead of silently claiming neutral/singlet.
    charge: int | None = None
    multiplicity: int | None = None
    #: Rule-A2 provenance captured by the handler: the exact rendered input deck
    #: (decision D-017), the attempt directory and the engine's normal-termination
    #: record.  ``input_deck`` is what makes an asset verifiably reproducible.
    input_deck: Path | None = None
    job_directory: Path | None = None
    terminated_normally: bool | None = None
    #: Raw engine status string (``complete``/``partial``/``failed``) as returned
    #: by the qc layer; kept for audit, never used as a scientific verdict.
    engine_status: str | None = None

    @property
    def imaginary_frequencies(self) -> list[float]:
        return [value for value in self.frequencies_cm1 if value < 0.0]


def last_scf_energy(path: Path | None) -> float | None:
    """Return the LAST ``FINAL SINGLE POINT ENERGY`` of an ORCA output."""

    if path is None:
        return None
    try:
        content = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    matches = _FINAL_ENERGY_RE.findall(content)
    return float(matches[-1]) if matches else None


def _count_xyz_frames(path: Path) -> int:
    """Count complete XYZ frames in a (possibly multi-frame) XYZ file."""

    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return 0
    frames = 0
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            index += 1
            continue
        try:
            natoms = int(stripped)
        except ValueError:
            break
        if natoms <= 0:
            break
        frame_end = index + 2 + natoms
        if frame_end > len(lines):
            break
        frames += 1
        index = frame_end
    return frames


def _run_relative(run_dir: Path, path: Path) -> str:
    """Render *path* relative to the run directory when it lives inside it."""

    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(Path(run_dir).resolve()).as_posix()
    except ValueError:  # pragma: no cover - a job outside the run dir is a bug
        return str(resolved)


def _normalize_method(method: str) -> str:
    text = str(method or "").strip()
    return _METHOD_ALIASES.get(text.lower(), text)


#: Scan frame files written by ``qc_jobs.run_surface_scan`` (``prefix.001.xyz``).
_SCAN_FRAME_RE = re.compile(r"\.\d{3}\.xyz$")

#: Default number of post-peak frames tried when the scan-seeded OptTS fails.
_TS_SEED_FALLBACK_FRAMES_DEFAULT = 2


def _ts_seed_fallback_frames(config: Mapping[str, Any]) -> int:
    """How many post-peak scan frames the OptTS fallback may try (0 disables)."""

    v5_cfg = config.get("v5") if isinstance(config, Mapping) else None
    planning = v5_cfg.get("planning") if isinstance(v5_cfg, Mapping) else None
    select_cfg = planning.get("select") if isinstance(planning, Mapping) else None
    raw = select_cfg.get("ts_seed_fallback_frames") if isinstance(select_cfg, Mapping) else None
    try:
        value = int(raw) if raw is not None else _TS_SEED_FALLBACK_FRAMES_DEFAULT
    except (TypeError, ValueError):
        value = _TS_SEED_FALLBACK_FRAMES_DEFAULT
    return max(0, value)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _job_options(obligation: Mapping[str, Any]) -> dict[str, Any]:
    options = obligation.get("job_options")
    return dict(options) if isinstance(options, Mapping) else {}


_XTB_METHODS = {"XTB1", "XTB2", "XTB", "GFN2-XTB", "GFN1-XTB"}

#: Job types whose real asset carries the geometry the next job should start
#: from.  A resumed run reuses these assets without executing them, so their
#: geometry has to be re-adopted into the executor's dependency cache.
#: ``conformer_generate`` is deliberately absent: its ``raw.xyz`` is a
#: multi-frame seed bank, not "the species geometry", and publishing it under
#: the species key would hand every later job a 4096-frame file as its start.
_GEOMETRY_PRODUCING_JOB_TYPES = frozenset(
    {"geometry_opt", "ts_opt", "conformer_search", "peb_scan", "path_scan"}
)


def _gsm_threads(parameters: Mapping[str, Any], resources: Mapping[str, Any]) -> int:
    """Resolve pyGSM node threads from the job's requested core count.

    ``v5.pathway.gsm.threads: 0`` means "use the cores the job asked for"
    (``resources.cores_per_worker``, i.e. the LSF ``-n`` value).  A positive
    value is honoured but capped at the requested cores so a stale plan cannot
    oversubscribe the node.  The value is the OMP/xTB thread count for each
    serial node calculation; pyGSM's coordinate pool is ``mp_cores``.
    """

    cores = max(1, _as_int(resources.get("cores_per_worker"), 1))
    configured = _as_int(parameters.get("threads"), 0)
    if configured <= 0:
        return cores
    return max(1, min(configured, cores))


def _solvent_options(
    obligation: Mapping[str, Any],
) -> tuple[str | None, str | None]:
    """Return ``(solvent, solvent_model)`` for a V5 job, gas phase by default.

    V5 never inherits the V4 low-level solvation profile: the obligation's own
    job spec is authoritative, and an absent or empty ``solvent`` means gas
    phase.  The empty string (not ``None``) is passed downstream so the QC
    layer can tell "deliberately no solvent" from "caller did not say".
    """

    options = _job_options(obligation)
    solvent = str(options.get("solvent") or "").strip()
    solvent_model = str(options.get("solvent_model") or "").strip() or None
    return solvent, solvent_model


def _qc_spec(
    obligation: Mapping[str, Any],
    *,
    resources: Mapping[str, Any] | None = None,
    task: str | None = None,
    bond_constraints: Sequence[tuple[int, int, float | None]] = (),
    max_cycles: int | None = None,
    timeout: int | None = None,
    allow_unconverged: bool = False,
) -> QCJobSpec:
    options = _job_options(obligation)
    # Resources are a V5 concern: without this the ORCA ``%pal``/``%maxcore``
    # came from the V4 ``resources`` block while CREST used ``v5.resources``,
    # so ``--resources`` changed the batch width but not the jobs themselves.
    resource_cfg = dict(resources or {})
    try:
        nproc = int(resource_cfg.get("cores_per_worker") or 0)
    except (TypeError, ValueError):
        nproc = 0
    try:
        memory_gb = int(resource_cfg.get("memory_gb_per_worker") or 0)
    except (TypeError, ValueError):
        memory_gb = 0
    try:
        safety = float(resource_cfg.get("orca_maxcore_safety", 0.65))
    except (TypeError, ValueError):
        safety = 0.65
    maxcore = (
        max(1, int(memory_gb * 1024 * safety // nproc)) if nproc and memory_gb else None
    )
    method = _normalize_method(options.get("method") or obligation.get("method") or "")
    solvent, solvent_model = _solvent_options(obligation)
    if method.upper() in _XTB_METHODS and solvent_model and str(solvent_model).upper() != "ALPB":
        # ORCA refuses CPCM/PCM with the XTB Hamiltonians; ALPB is the
        # documented semi-empirical solvent model.
        solvent_model = "ALPB"
    route_extras = str(options.get("route_extras") or obligation.get("route_extras") or "")
    grid = options.get("grid")
    resolved_task = task or str(options.get("task") or obligation.get("task") or "sp")
    # TS optimizations have always run with a calculated starting Hessian in
    # this executor.  Keep that as the fallback for configs that predate the
    # explicit ``initial_hessian`` key, while letting a run config override it.
    ts_task_default = "calculate" if str(resolved_task).lower() in {
        "opt_ts", "ts", "opt-ts", "ts_freq", "opt_ts_freq", "ts-freq"
    } else "model"
    initial_hessian = str(
        options.get("initial_hessian") or obligation.get("initial_hessian") or ts_task_default
    ).strip().lower()
    trust = options.get("trust") or obligation.get("trust")
    max_step = options.get("max_step") or obligation.get("max_step")
    step = str(options.get("step") or obligation.get("step") or "").strip().lower() or None
    if step is not None and step not in {"qn", "rfo", "prfo"}:
        raise ExecutionError(f"unknown ORCA step {step!r}; expected qn/rfo/prfo")
    convergence = (
        str(options.get("convergence") or obligation.get("convergence") or "").strip().lower()
        or None
    )
    if convergence is not None and convergence not in {"normal", "loose", "tight", "verytight"}:
        raise ExecutionError(
            f"unknown ORCA convergence {convergence!r}; expected normal/loose/tight/verytight"
        )
    hess_min_ev = options.get("hess_min_ev") or obligation.get("hess_min_ev")
    if initial_hessian not in {"model", "calculate", "read", "hybrid"}:
        raise ExecutionError(
            f"unknown initial_hessian {initial_hessian!r}; expected "
            "one of model/calculate/read/hybrid"
        )
    if str(resolved_task).lower() == "sp" and grid:
        # ``qc_jobs.run_single_point`` passes only ``spec.route_extras`` to the
        # interface, so a configured SP grid would be silently dropped.  Fold it
        # into the extras here instead of leaving the config unenforced.
        if str(grid).lower() not in route_extras.lower().split():
            route_extras = " ".join(part for part in (route_extras, str(grid)) if part)
        grid = None
    # Rule A4: no ``or 0`` / ``or 1`` fallback.  An unresolved identity raises
    # here too, so no QCJobSpec can ever be built with a defaulted state.
    charge, multiplicity = _resolved_identity(obligation)
    return QCJobSpec(
        engine=str(options.get("engine") or obligation.get("engine") or "orca"),
        task=resolved_task,
        method=method,
        basis=str(options.get("basis") or obligation.get("basis") or ""),
        aux_basis=str(options.get("aux_basis") or obligation.get("aux_basis") or ""),
        solvent=solvent,
        solvent_model=solvent_model,
        route=str(options.get("route") or obligation.get("route") or ""),
        route_extras=route_extras,
        grid=grid,
        scf=options.get("scf"),
        max_cycles=max_cycles if max_cycles is not None else options.get("max_cycles"),
        initial_hessian=initial_hessian,
        trust=float(trust) if trust is not None else None,
        max_step=float(max_step) if max_step is not None else None,
        step=step,
        convergence=convergence,
        hess_min_ev=float(hess_min_ev) if hess_min_ev is not None else None,
        charge=charge,
        multiplicity=multiplicity,
        timeout=timeout if timeout is not None else options.get("timeout"),
        nproc=nproc or None,
        memory=f"{memory_gb}GB" if memory_gb else None,
        maxcore=maxcore,
        allow_unconverged_geometry=bool(allow_unconverged),
        bond_constraints=tuple((int(a), int(b), (None if c is None else float(c))) for a, b, c in bond_constraints),
    )


def _parse_normal_modes(path: Path, n_atoms: int) -> dict[int, list[float]]:
    """Parse ORCA ``NORMAL MODES`` into ``{mode: [dx,dy,dz,...]}`` (mass-weighted)."""

    lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    try:
        start = next(index for index, line in enumerate(lines) if line.strip() == "NORMAL MODES")
    except StopIteration:
        return {}
    n_coords = 3 * n_atoms
    modes: dict[int, list[float]] = {}
    cursor = start + 1
    while cursor < len(lines):
        header = lines[cursor].split()
        if len(header) == 6 and all(token.isdigit() for token in header):
            indices = [int(token) for token in header]
            rows: list[list[float]] = []
            probe = cursor + 1
            while probe < len(lines) and len(rows) < n_coords:
                parts = lines[probe].split()
                if len(parts) != 7 or not parts[0].isdigit():
                    break
                rows.append([float(value) for value in parts[1:]])
                probe += 1
            if len(rows) == n_coords:
                for column, mode_index in enumerate(indices):
                    modes[mode_index] = [rows[coordinate][column] for coordinate in range(n_coords)]
                cursor = probe
                continue
        cursor += 1
    return modes


def _select_ts_config(config: Mapping[str, Any]) -> Mapping[str, Any]:
    v5_cfg = config.get("v5") if isinstance(config, Mapping) else None
    planning = v5_cfg.get("planning") if isinstance(v5_cfg, Mapping) else None
    select_cfg = planning.get("select") if isinstance(planning, Mapping) else None
    return select_cfg if isinstance(select_cfg, Mapping) else {}


def _ts_soft_mode_cm1(config: Mapping[str, Any]) -> float:
    """Imaginary-mode magnitude below which a saddle is treated as numerical."""

    try:
        return float(_select_ts_config(config).get("ts_soft_mode_cm1") or 100.0)
    except (TypeError, ValueError):
        return 100.0


def _ts_min_barrier_kcal(config: Mapping[str, Any]) -> float:
    """Minimum TS-above-reactant margin (kcal/mol) accepted as a saddle."""

    try:
        return float(_select_ts_config(config).get("ts_min_barrier_kcal") or 1.0)
    except (TypeError, ValueError):
        return 1.0


def _read_xyz(path: Path) -> tuple[list[str], list[tuple[float, float, float]]]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    count = int(lines[0])
    symbols: list[str] = []
    coords: list[tuple[float, float, float]] = []
    for line in lines[2 : 2 + count]:
        parts = line.split()
        symbols.append(parts[0])
        coords.append((float(parts[1]), float(parts[2]), float(parts[3])))
    return symbols, coords


def _write_xyz(symbols: Sequence[str], coords: Sequence[tuple[float, float, float]], path: Path, comment: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [str(len(symbols)), comment]
    lines += [f"{symbol:<3s} {x:14.8f} {y:14.8f} {z:14.8f}" for symbol, (x, y, z) in zip(symbols, coords)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class RealExecutor:
    """Dispatch V5 obligations to real QC jobs."""

    def __init__(
        self,
        *,
        graph: Mapping[str, Any],
        config: Mapping[str, Any],
        run_dir: Path,
        prior_dirs: Sequence[Path] = (),
        seed: int = geometry_module.DEFAULT_SEED,
        resources: Mapping[str, Any] | None = None,
        run_id: str | None = None,
    ) -> None:
        self.graph = graph
        self.config = config
        self.run_dir = Path(run_dir)
        self.work_dir = self.run_dir / "work"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.seed = seed
        self.species = {
            str(item.get("species_id")): item for item in graph.get("species") or [] if isinstance(item, Mapping)
        }
        # Both names existed in the handlers; keep one mapping, two spellings
        # are a bug waiting to happen.
        self.species_by_id = self.species
        self.steps = {
            str(item.get("step_id")): item for item in graph.get("steps") or [] if isinstance(item, Mapping)
        }
        self.map_tables: dict[str, dict[int, int]] = {}
        self.complex_map_tables: dict[str, dict[int, int]] = {}
        self.outputs_by_obligation: dict[str, Path] = {}
        # obligation id -> job type of the executed obligation.  The TS retry
        # needs to know whether its dependency seed came from the reverse
        # SE-GSM (path_scan) or from the PEB scan (peb_scan).
        self.job_types_by_obligation: dict[str, str] = {}
        # step_id -> what the edge seed actually was ("pygsm" | "peb").  A
        # path_scan obligation that already fell back to PEB must not trigger
        # a second PEB scan in the TS retry chain.
        self.path_search_actual: dict[str, str] = {}
        # Energies produced in this level, keyed by (level, job_type, id).
        # The TS barrier gate needs the reactant energy of the *same* level.
        self.level_energies: dict[tuple[str, str, str], float] = {}
        # GPU job -> stereo-accepted seed bank; CPU consumes this instead of
        # re-running the raw stereo gate.
        self.accepted_by_obligation: dict[str, Path] = {}
        self.outputs_by_key: dict[tuple[str, str], Path] = {}
        self.ts_output_files: dict[str, Path] = {}
        self.frequencies_by_key: dict[tuple[str, str], tuple[float, ...]] = {}
        self.ts_geometries: dict[str, Path] = {}
        self.scan_frames: dict[str, list[Path]] = {}
        self.scan_evidence: dict[str, dict[str, Any]] = {}
        self.prior: dict[tuple[str, str], Path] = {}
        #: done single-point energies from prior levels, keyed by species_id.
        #: L3 drops its duplicate minimum SP jobs and falls back to these for the
        #: TS barrier gate (same geometry and same r2SCAN-3c protocol).
        self.prior_energies: dict[str, float] = {}
        if (self.run_dir / "geometry_index.json").is_file():
            self._load_prior(self.run_dir)
        for prior in prior_dirs:
            self._load_prior(Path(prior))
        self.resources = dict((config.get("v5", {}) or {}).get("resources", {}) or {})
        if resources:
            # An explicit run-time resource plan wins over the config defaults:
            # otherwise ``--resources`` only changed the batch width.
            self.resources.update(
                {key: value for key, value in dict(resources).items() if value is not None}
            )
        self.default_timeout = int(self.resources.get("timeout_seconds") or 864000)
        # Launch permits (plan §11.1): RealExecutor.execute is the only qc-permit
        # signing site in the repository.
        self._run_id = str(run_id) if run_id else None
        self._fallback_run_id = contracts.new_run_id("v5")
        #: Attempt number of the obligation currently being dispatched.  Every
        #: job directory is ``work/jobs/<obligation_id>/attempt-<n>/`` so a retry
        #: can never overwrite the artefacts of a previous attempt (rule C2).
        self._current_attempt = 1

    # -- prior-level geometry cache --------------------------------------
    def _load_prior(self, directory: Path) -> None:
        index_path = directory / "geometry_index.json"
        if not index_path.is_file():
            logger.warning("no geometry_index.json in prior run %s", directory)
            return
        try:
            payload = contracts.read_json_mapping(index_path)
        except Exception as exc:  # pragma: no cover - corrupt index
            logger.warning("could not read %s: %s", index_path, exc)
            return
        for entry in payload.get("entries") or []:
            if not isinstance(entry, Mapping):
                continue
            key = (str(entry.get("key_type")), str(entry.get("key_id")))
            path = Path(str(entry.get("path")))
            if not path.is_absolute():
                path = index_path.parent / path
            if path.is_file():
                self.prior[key] = path
        asset_path = directory / "qc_asset.v1.json"
        if asset_path.is_file():
            try:
                payload = contracts.read_json_mapping(asset_path)
            except Exception as exc:  # pragma: no cover - corrupt asset
                logger.warning("could not read prior asset %s: %s", asset_path, exc)
            else:
                for asset in payload.get("assets") or []:
                    if not isinstance(asset, Mapping):
                        continue
                    if asset.get("job_type") != "single_point" or asset.get("status") != "done":
                        continue
                    species_id = str(asset.get("species_id") or "")
                    energy = (asset.get("energy") or {}).get("hartree") if isinstance(asset.get("energy"), Mapping) else None
                    if species_id and energy is not None:
                        self.prior_energies[species_id] = float(energy)

    def write_geometry_index(self) -> Path:
        entries = []
        for (key_type, key_id), path in sorted(self.outputs_by_key.items()):
            entries.append(
                {
                    "key_type": key_type,
                    "key_id": key_id,
                    "path": str(Path(path).resolve()),
                }
            )
        index = {
            "schema_version": "v5_geometry_index.v1",
            "created_utc": contracts.utc_now_iso(),
            "entries": entries,
        }
        path = self.run_dir / "geometry_index.json"
        contracts.write_json(path, index)
        return path

    def adopt_reused_asset(
        self,
        obligation: Mapping[str, Any],
        asset: Mapping[str, Any],
        *,
        run_dir: Path | None = None,
    ) -> bool:
        """Register the geometry carried by an already-``done`` asset.

        A resumed run reuses done obligations without executing them, but a
        dependent job resolves its starting geometry through
        ``outputs_by_obligation`` first.  Without re-adoption the dependent
        silently falls back to the prior level's geometry (or an RDKit embed),
        i.e. it runs on a different structure than a fresh run would use.
        Returns ``True`` when a usable geometry was registered.
        """

        if not isinstance(asset, Mapping):
            return False
        files = [entry for entry in asset.get("files") or [] if isinstance(entry, Mapping)]
        job_type_hint = str(obligation.get("job_type") or asset.get("job_type") or "")
        if job_type_hint == "conformer_generate":
            # A reused GPU asset only publishes its raw seed bank to the
            # dependency cache -- never to the species geometry key, which must
            # stay a single structure for every downstream job.
            raw_entry = next(
                (
                    entry
                    for entry in files
                    if str(entry.get("kind")) == "raw_xyz" and entry.get("path")
                ),
                None,
            )
            if raw_entry is None:
                return False
            raw_path = Path(str(raw_entry["path"]))
            if not raw_path.is_absolute():
                raw_path = (
                    Path(run_dir if run_dir is not None else self.run_dir) / raw_path
                )
            if not raw_path.is_file():
                logger.warning(
                    "reused conformer_generate asset %s declares a missing raw file: %s",
                    asset.get("asset_id"),
                    raw_path,
                )
                return False
            obligation_id = str(
                obligation.get("obligation_id") or asset.get("obligation_id") or ""
            )
            accepted_path: Path | None = None
            accepted_entry = next(
                (
                    entry
                    for entry in files
                    if str(entry.get("kind")) == "accepted_xyz" and entry.get("path")
                ),
                None,
            )
            if accepted_entry is not None:
                accepted_path = Path(str(accepted_entry["path"]))
                if not accepted_path.is_absolute():
                    accepted_path = (
                        Path(run_dir if run_dir is not None else self.run_dir)
                        / accepted_path
                    )
                if accepted_path.is_file():
                    if obligation_id:
                        self.accepted_by_obligation[obligation_id] = accepted_path
                else:
                    logger.warning(
                        "reused conformer_generate asset %s declares a missing "
                        "accepted file: %s",
                        asset.get("asset_id"),
                        accepted_path,
                    )
                    accepted_path = None
            if obligation_id:
                self.outputs_by_obligation[obligation_id] = raw_path
            return True
        chosen: Mapping[str, Any] | None = None
        for kind in ("opt_xyz", "input_xyz"):
            chosen = next(
                (
                    entry
                    for entry in files
                    if str(entry.get("kind")) == kind and entry.get("path")
                ),
                None,
            )
            if chosen is not None:
                break
        if chosen is None:
            return False
        path = Path(str(chosen["path"]))
        if not path.is_absolute():
            path = Path(run_dir if run_dir is not None else self.run_dir) / path
        if not path.is_file():
            logger.warning(
                "reused asset %s declares a missing geometry file: %s",
                asset.get("asset_id"),
                path,
            )
            return False
        obligation_id = str(
            obligation.get("obligation_id") or asset.get("obligation_id") or ""
        )
        if obligation_id:
            self.outputs_by_obligation[obligation_id] = path
        job_type = str(obligation.get("job_type") or asset.get("job_type") or "")
        species_id = str(obligation.get("species_id") or asset.get("species_id") or "")
        step_id = str(obligation.get("step_id") or asset.get("step_id") or "")
        # A resumed run reuses the level's reactant energy; the TS barrier gate
        # needs it without re-running the optimisation.
        if job_type in {"geometry_opt", "single_point"}:
            energy_field = asset.get("energy")
            if isinstance(energy_field, Mapping) and energy_field.get("hartree") is not None:
                ident = step_id or species_id
                level_id = str(obligation.get("level") or asset.get("level") or "")
                if ident:
                    self.level_energies[(level_id, job_type, ident)] = float(
                        energy_field["hartree"]
                    )
        if job_type in {"peb_scan", "path_scan"} and step_id:
            # A resumed level reuses the path-search asset; its frame list and
            # peak index are what the multi-frame OptTS fallback needs.
            evidence = dict(asset.get("evidence") or {})
            if evidence:
                self.scan_evidence[step_id] = evidence
        if job_type in _GEOMETRY_PRODUCING_JOB_TYPES:
            if species_id and job_type not in {"peb_scan", "path_scan"}:
                self.outputs_by_key[("species", species_id)] = path
            if step_id and job_type in {"ts_opt", "peb_scan", "path_scan"}:
                self.outputs_by_key[("ts", step_id)] = path
        elif species_id and not step_id and job_type in {"single_point", "frequency", "irc"}:
            # A reused SP/FREQ asset carries the optimized (or prior-level)
            # geometry it ran on; publish it as the species key when no
            # geometry-producing job has done so already.
            self.outputs_by_key.setdefault(("species", species_id), path)
        if job_type == "ts_opt" and step_id:
            # A resumed run reuses the done ts_opt asset; its analytic
            # frequencies must satisfy the standalone frequency obligation.
            evidence = asset.get("evidence") or {}
            cached = tuple(
                float(value)
                for value in evidence.get("frequencies_cm1") or ()
                if isinstance(value, (int, float))
            )
            if cached:
                self.frequencies_by_key[("ts", step_id)] = cached
            if job_type == "ts_opt":
                self.ts_geometries[step_id] = path
            log_entry = next(
                (entry for entry in files if str(entry.get("kind")) == "log"),
                None,
            )
            if log_entry is not None and log_entry.get("path"):
                log_path = Path(str(log_entry["path"]))
                if not log_path.is_absolute():
                    log_path = Path(run_dir if run_dir is not None else self.run_dir) / log_path
                if log_path.is_file():
                    self.ts_output_files.setdefault(step_id, log_path)
        return True

    # -- geometry resolution ---------------------------------------------
    def _map_table(self, species_id: str) -> dict[int, int]:
        """Map-number -> XYZ index for a species (independent of its geometry)."""

        if species_id in self.map_tables:
            return dict(self.map_tables[species_id])
        species = self.species.get(species_id)
        if species is None:
            raise ExecutionError(f"unknown species {species_id!r}")
        mapped = str(species.get("mapped_smiles") or "")
        embedded = geometry_module.embed_species(mapped, seed=self.seed)
        self.map_tables[species_id] = dict(embedded.map_to_xyz)
        directory = self.work_dir / "geometry" / "species" / species_id
        geometry_module.write_xyz(embedded.xyz_text, directory / "start.xyz")
        return dict(embedded.map_to_xyz)

    def _species_geometry(self, species_id: str) -> tuple[Path, dict[int, int]]:
        species = self.species.get(species_id)
        if species is None:
            raise ExecutionError(f"unknown species {species_id!r}")
        map_table = self._map_table(species_id)
        # A geometry refined in *this* level (geometry_opt/conformer_search)
        # wins over the prior level; the prior is only a seed for the first
        # job.  ``setdefault`` keeps the current-level output if present.
        cached = self.outputs_by_key.get(("species", species_id)) or self.prior.get(
            ("species", species_id)
        )
        if cached is not None:
            self.outputs_by_key.setdefault(("species", species_id), cached)
            return cached, map_table
        directory = self.work_dir / "geometry" / "species" / species_id
        path = directory / "start.xyz"
        self.outputs_by_key.setdefault(("species", species_id), path)
        return path, map_table

    def _step_complex_geometry(self, step_id: str) -> tuple[Path, dict[int, int]]:
        """Starting geometry for a step's *complex*, plus its map table.

        A one-reactant step uses that species' geometry.  A multi-reactant
        (bimolecular) step is embedded as ``reactant_a.reactant_b`` in declared
        order -- the same index space the TS guess and the PEB scan must share,
        and the reason the partner molecule cannot simply be dropped.
        """

        step = self.steps.get(step_id) or {}
        reactant_ids = [str(item) for item in step.get("reactants") or []]
        if not reactant_ids:
            raise ExecutionError(f"step {step_id!r} has no reactants")
        if len(reactant_ids) == 1:
            return self._species_geometry(reactant_ids[0])
        if step_id in self.complex_map_tables:
            cached = self.outputs_by_key.get(("complex", step_id))
            if cached is not None and Path(cached).is_file():
                return Path(cached), dict(self.complex_map_tables[step_id])
        smiles = [str(self.species[item].get("mapped_smiles") or "") for item in reactant_ids]
        # Place the partners with the forming bonds as a ladder.  A plain
        # dot-embed leaves the disconnected fragments wherever ETKDG lands --
        # on row_036 that was a 0.47 A heavy-atom clash, which no relaxed scan
        # can start from.
        forming_pairs: list[tuple[int, int]] = []
        step = self.steps.get(step_id) or {}
        for edit in step.get("bond_edits") or []:
            if not isinstance(edit, Mapping) or str(edit.get("op")) != "form":
                continue
            try:
                forming_pairs.append((int(edit.get("a")), int(edit.get("b"))))
            except (TypeError, ValueError):
                continue
        if forming_pairs:
            combined = geometry_module.embed_multi_species(
                smiles, forming_pairs, seed=self.seed
            )
        else:
            combined = geometry_module.embed_species(".".join(smiles), seed=self.seed)
        directory = self.work_dir / "geometry" / "complex" / step_id
        path = geometry_module.write_xyz(combined.xyz_text, directory / "start.xyz")
        # Components are ordered exactly as declared, so the combined map table
        # is valid for every later job on this step.
        map_table = dict(combined.map_to_xyz)
        self.complex_map_tables[step_id] = map_table
        self.outputs_by_key[("complex", step_id)] = path
        return path, map_table

    def _step_geometry(self, step_id: str) -> Path | None:
        return self.outputs_by_key.get(("ts", step_id)) or self.prior.get(("ts", step_id))

    def _ts_guess(self, obligation: Mapping[str, Any]) -> Path:
        """Return a TS starting geometry, running a constrained pre-opt if needed."""

        step_id = str(obligation.get("step_id") or "")
        cached = self._step_geometry(step_id)
        if cached is not None:
            return cached

        step = self.steps.get(step_id) or {}
        if not (step.get("reactants") or []):
            raise ExecutionError(f"step {step_id!r} has no reactants; cannot build a TS guess")
        base, map_table = self._step_complex_geometry(step_id)

        bonds = obligation.get("reaction_center_bonds") or []
        constraints: list[tuple[int, int, float]] = []
        for pair in bonds:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            left, right = int(pair[0]), int(pair[1])
            if left not in map_table or right not in map_table:
                continue
            constraints.append((map_table[left], map_table[right], 2.20))
        if not constraints:
            raise ExecutionError(f"step {step_id!r} has no resolvable forming bonds for the TS guess")

        directory = self.work_dir / "geometry" / "ts_guess" / step_id
        spec = _qc_spec(
            obligation,
            resources=self.resources,
            task="opt",
            bond_constraints=constraints,
            max_cycles=200,
            timeout=self.default_timeout,
            allow_unconverged=True,
        )
        result = qc_jobs.run_optimization(spec, base, directory, self.config)
        if result.status not in {"complete", "partial"} or result.output_xyz is None:
            raise ExecutionError(f"constrained TS pre-optimisation failed: {result.error}")
        guessed = Path(result.output_xyz)
        self.outputs_by_key[("ts", step_id)] = guessed
        return guessed

    # -- input fingerprint / attempt directory (rules A3, C2) --------------
    def expected_engine_version(self, obligation: Mapping[str, Any]) -> str | None:
        """Return the *configured expected* engine version label of a job.

        Rule A3 (decision D-017): the fingerprint uses the engine label plus the
        configured expected version; the run-time observed version is recorded
        separately on the asset and never enters the fingerprint.
        """

        options = _job_options(obligation)
        value = str(
            obligation.get("engine_version")
            or options.get("engine_version")
            or ""
        ).strip()
        return value or None

    def preview_input_geometry(self, obligation: Mapping[str, Any]) -> Path | None:
        """Resolve the input geometry a dispatch would use, without launching.

        The runner calls this before dispatch to recompute the rule-A3
        fingerprint.  ``None`` means the geometry cannot be known before the job
        runs (a TS guess needs a constrained pre-optimisation), so reuse is
        refused and the obligation is dispatched normally.
        """

        try:
            return self._input_for(obligation, allow_guess=False)
        except Exception:  # noqa: BLE001 - unknown input means "not reusable"
            logger.debug(
                "could not resolve the pre-dispatch input geometry for %r",
                obligation.get("obligation_id"),
                exc_info=True,
            )
            return None

    def _attempt_directory(self, obligation: Mapping[str, Any]) -> Path:
        """Return ``work/jobs/<obligation_id>/attempt-<n>/`` for this attempt."""

        return (
            self.work_dir
            / "jobs"
            / str(obligation.get("obligation_id") or "")
            / f"attempt-{int(self._current_attempt)}"
        )

    def _prepare_declared_deck(
        self,
        obligation: Mapping[str, Any],
        directory: Path,
        input_geometry: Path | None,
    ) -> Path:
        """Write the deterministic declared input deck of one attempt.

        For engines that render a real input file (ORCA/Gaussian) this document
        is only a fallback: the handler prefers the byte-exact rendered file once
        the qc layer has written it.  For engines driven purely by command-line
        arguments (CREST, xTB scan) this declared document *is* the input
        artifact, so the asset still records exactly what was requested.
        """

        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        options = _job_options(obligation)
        payload: dict[str, Any] = {
            "schema_version": "input_deck.v1",
            "obligation_id": str(obligation.get("obligation_id") or ""),
            "job_key": str(obligation.get("job_key") or ""),
            "job_type": str(obligation.get("job_type") or ""),
            "job_spec": str(obligation.get("job_spec") or ""),
            "level": str(obligation.get("level") or ""),
            "profile_id": str(obligation.get("profile_id") or ""),
            "engine": str(obligation.get("engine") or options.get("engine") or ""),
            "task": str(options.get("task") or obligation.get("task") or ""),
            "charge": obligation.get("charge"),
            "multiplicity": obligation.get("multiplicity"),
            "job_options": dict(options),
            "input_geometry_sha256": (
                contracts.sha256_file(input_geometry)
                if input_geometry is not None and Path(input_geometry).is_file()
                else None
            ),
        }
        path = directory / "input_deck.json"
        contracts.write_json(path, payload)
        return path

    def _resolve_input_deck(
        self, directory: Path, declared: Path | None
    ) -> tuple[Path | None, str]:
        """Return ``(deck_path, source)`` for the attempted job.

        ``source`` is ``rendered`` for the byte-exact QC input file, ``declared``
        for the deterministic fallback document, ``missing`` when neither exists.
        """

        directory = Path(directory)
        if directory.is_dir():
            rendered = [
                path
                for suffix in _RENDERED_DECK_SUFFIXES
                for path in directory.glob(f"*{suffix}")
                if path.is_file()
            ]
            if rendered:
                rendered.sort(key=lambda path: (path.stat().st_mtime, path.name))
                return rendered[-1], "rendered"
        if declared is not None and Path(declared).is_file():
            return Path(declared), "declared"
        return None, "missing"

    # -- launch permits (design section 11.1) ------------------------------
    def _permit_run_id(self) -> str:
        """Run identity recorded on launch permits.

        ``runner.run_pending`` owns the authoritative ``run_id`` but does not
        pass it to the executor (the runner module is outside this change's
        write scope), so read it back from the run directory once the runner has
        flushed its first asset and fall back to a per-executor identity before
        that.
        """

        if self._run_id:
            return self._run_id
        for file_name in (contracts.FILE_RUN_MANIFEST, contracts.FILE_QC_ASSET):
            path = self.run_dir / file_name
            if not path.is_file():
                continue
            try:
                payload = contracts.read_json_mapping(path)
            except Exception:  # pragma: no cover - corrupt/partial run metadata
                continue
            candidate = str(payload.get("run_id") or "").strip()
            if candidate:
                return candidate
        return self._fallback_run_id

    @contextmanager
    def _launch_permits(
        self, obligation: Mapping[str, Any], *, attempt: int
    ) -> Iterator[None]:
        """Mint the qc launch permits for one real obligation attempt.

        A single obligation can fan out to several lower-level launch sites
        (e.g. a constrained TS pre-optimisation, then the optimised TS job, then
        a frequency job), so every registered QC site gets a permit scoped to
        exactly this obligation attempt.  Nothing is minted on dry-run,
        skeleton or reuse paths: those never reach ``RealExecutor.execute``.
        """

        permit_fields = {
            "run_id": self._permit_run_id(),
            "obligation_id": str(obligation.get("obligation_id") or ""),
            "job_key": str(obligation.get("job_key") or ""),
            "attempt": int(attempt),
            "execution_mode": "real",
        }
        with ExitStack() as stack:
            for site in QC_LAUNCH_SITES:
                stack.enter_context(mint_qc_permit(site=site, **permit_fields))
            yield

    # -- dispatch ---------------------------------------------------------
    def execute(
        self,
        obligation: Mapping[str, Any],
        *,
        run_id: str | None = None,
        attempt: int = 1,
    ) -> JobOutcome:
        job_type = str(obligation.get("job_type") or "")
        level = str(obligation.get("level") or "")
        obligation_id = str(obligation.get("obligation_id") or "")
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise ValueError("attempt must be a positive integer")
        if run_id is not None:
            self._run_id = str(run_id)
        # Rule A4 dispatch gate (design section 2 A4).  It sits at the *entry*
        # point so it covers every handler (IRC does not build a QCJobSpec at
        # all), and it runs before the launch permits are minted: an unresolved
        # identity creates no job directory, builds no QCJobSpec, touches no qc
        # layer and takes no permit.
        _resolved_identity(obligation)
        # Attempt directory (rule C2): every handler writes into
        # ``work/jobs/<obligation_id>/attempt-<n>/`` so a retry never overwrites
        # the artefacts that an earlier attempt left behind.
        self._current_attempt = int(attempt)
        handler = {
            "conformer_generate": self._run_conformer_generate,
            "geometry_opt": self._run_geometry_opt,
            "ts_opt": self._run_ts_opt,
            "frequency": self._run_frequency,
            "single_point": self._run_single_point,
            "single_point_bridge": self._run_single_point,
            "irc": self._run_irc,
            "peb_scan": self._run_peb_scan,
            "path_scan": self._run_path_scan,
            "conformer_search": self._run_conformer_search,
        }.get(job_type)
        if handler is None:
            return JobOutcome(
                status="failed",
                job_type=job_type,
                level=level,
                obligation_id=obligation_id,
                error=f"unsupported job_type {job_type!r}",
            )
        self.job_types_by_obligation[obligation_id] = job_type
        started = time.monotonic()
        try:
            with self._launch_permits(obligation, attempt=attempt):
                outcome = handler(obligation)
        except Exception as exc:  # noqa: BLE001 - one failure must not abort the batch
            logger.exception("real execution failed for %s", obligation_id)
            outcome = JobOutcome(
                status="failed",
                job_type=job_type,
                level=level,
                obligation_id=obligation_id,
                error=f"{type(exc).__name__}: {exc}",
            )
        outcome.wall_time_s = round(time.monotonic() - started, 1)
        # Rule A2/C2 post-fill: every real attempt records its attempt directory
        # and the declared input deck.  Writing the deck here -- instead of a
        # copy in every handler -- keeps one code path, and the resolved deck
        # prefers the byte-exact rendered QC input file when the engine wrote
        # one.  Bookkeeping failures never fail the job itself.
        try:
            attempt_directory = self._attempt_directory(obligation)
            if outcome.job_directory is None:
                outcome.job_directory = attempt_directory
            if outcome.input_geometry is None and job_type == "conformer_generate":
                # The generation engine embeds the mapped species with a fixed
                # seed, so that embedding is the job's real input.  Recording it
                # lets rule A3 fingerprint the generation asset exactly the way
                # the runner previews it (same resolution path); otherwise the
                # fingerprint would be unknowable and the asset could never be
                # reused.
                outcome.input_geometry = self._input_for(obligation)
            declared = outcome.input_deck
            if declared is None:
                declared = self._prepare_declared_deck(
                    obligation, attempt_directory, outcome.input_geometry
                )
            deck, deck_source = self._resolve_input_deck(attempt_directory, declared)
            outcome.input_deck = deck
            outcome.evidence.setdefault("input_deck_source", deck_source)
        except Exception:  # pragma: no cover - bookkeeping must not fail a job
            logger.debug("could not record the attempt input deck", exc_info=True)
        if outcome.status == "done" and outcome.energy_hartree is not None:
            ident = str(obligation.get("step_id") or obligation.get("species_id") or "")
            if ident:
                key = (level, job_type, ident)
                self.level_energies[key] = float(outcome.energy_hartree)
        if outcome.status == "done" or job_type == "ts_opt":
            try:
                self.write_geometry_index()
            except OSError:  # pragma: no cover - best-effort cache
                logger.debug("could not update geometry_index.json")
        return outcome

    # -- individual job types --------------------------------------------
    def _input_for(self, obligation: Mapping[str, Any], *, allow_guess: bool = True) -> Path:
        for dependency in obligation.get("depends_on") or []:
            path = self.outputs_by_obligation.get(str(dependency))
            if path is not None and Path(path).is_file():
                return Path(path)
        job_type = str(obligation.get("job_type") or "")
        step_id = str(obligation.get("step_id") or "")
        species_id = str(obligation.get("species_id") or "")
        if job_type == "peb_scan" and step_id:
            path, _map_table = self._step_complex_geometry(step_id)
            return path
        if job_type in {"ts_opt", "irc"} and step_id:
            cached = self._step_geometry(step_id)
            if cached is not None:
                return cached
            if not allow_guess:
                raise ExecutionError(
                    f"TS geometry for step {step_id!r} is not available before dispatch"
                )
            return self._ts_guess(obligation)
        if species_id:
            path, _map = self._species_geometry(species_id)
            return path
        if step_id:
            cached = self._step_geometry(step_id)
            if cached is not None:
                return cached
            if not allow_guess:
                raise ExecutionError(
                    f"TS geometry for step {step_id!r} is not available before dispatch"
                )
            return self._ts_guess(obligation)
        raise ExecutionError(f"cannot resolve input geometry for {obligation.get('obligation_id')!r}")

    def _run_geometry_opt(self, obligation: Mapping[str, Any]) -> JobOutcome:
        base = self._input_for(obligation)
        directory = self._attempt_directory(obligation)
        # Rule A-1: normal termination with complete files is ``done`` even when
        # the geometry did not converge; ``engine_reported.optimization_converged``
        # carries that fact and F decides whether the numbers are usable (R3-5).
        spec = _qc_spec(
            obligation,
            resources=self.resources,
            task="opt",
            timeout=self.default_timeout,
            allow_unconverged=True,
        )
        result = qc_jobs.run_optimization(spec, base, directory, self.config)
        energy = last_scf_energy(result.output_file)
        terminated = terminated_normally(result, result.output_file)
        completed = result.status in {"complete", "partial"}
        ok = completed and terminated and result.output_xyz is not None
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type=str(obligation.get("job_type")),
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=Path(result.output_xyz) if result.output_xyz else base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=energy,
            converged=(
                False
                if result.optimization_converged is None
                else bool(result.optimization_converged)
            ),
            orca_version=result.orca_version,
            error=result.error,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        if not ok and result.error is None:
            outcome.error = (
                "optimisation did not produce a usable record "
                f"(status={result.status!r}, terminated_normally={terminated})"
            )
        outcome.evidence["optimization_converged"] = outcome.converged
        if outcome.status == "done":
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
            species_id = str(obligation.get("species_id") or "")
            if species_id:
                self.outputs_by_key[("species", species_id)] = outcome.result_geometry
            step_id = str(obligation.get("step_id") or "")
            if step_id:
                self.outputs_by_key[("ts", step_id)] = outcome.result_geometry
        return outcome

    def _run_ts_opt(self, obligation: Mapping[str, Any]) -> JobOutcome:
        base = self._input_for(obligation)
        step_id = str(obligation.get("step_id") or "")
        # A level that runs its own PEB scan uses that scan's selected frame
        # (dependency seed).  Only a level without a scan (L1) falls back to the
        # previous level's refined TS.  This is the historical refinement rule:
        # the raw scan frame is the primary seed, the prior saddle a fallback.
        has_dependency_seed = any(
            self.outputs_by_obligation.get(str(dependency)) is not None
            for dependency in obligation.get("depends_on") or []
        )
        seed_job_type: str | None = None
        for dependency in obligation.get("depends_on") or []:
            if self.outputs_by_obligation.get(str(dependency)) is not None:
                seed_job_type = self.job_types_by_obligation.get(str(dependency))
                break
        if has_dependency_seed:
            seed_source = "scan_seed"
        elif step_id and self.prior.get(("ts", step_id)) is not None:
            seed_source = "prior_level_ts"
        else:
            seed_source = "generated_seed"
        directory = self._attempt_directory(obligation)
        outcome = self._execute_ts_opt(obligation, base, directory, seed_source=seed_source)
        if outcome.status == "done" or not has_dependency_seed:
            return self._publish_ts_outcome(obligation, outcome)

        # The scan maximum is not the saddle: it can sit in a flat region where
        # the formation mode is not the lowest one, so OptTS follows a
        # dissociation/rotation mode instead (row_013: 200 cycles, forming bonds
        # opened to ~6 A).  Sweep the frames just after the peak -- toward the
        # product, where the bonds are shorter -- and keep the first converged
        # one-imaginary-mode saddle.  Only a failed scan-seeded attempt pays for
        # this; the successful path is unchanged.
        fallback_frames = self._ts_fallback_frames(obligation)
        primary_summary = {
            "status": outcome.status,
            "converged": outcome.converged,
            "n_imag": (outcome.evidence or {}).get("n_imag"),
            "energy_hartree": outcome.energy_hartree,
            "error": outcome.error,
        }
        attempts: list[dict[str, Any]] = []
        # The reverse SE-GSM seed can pass its own checks and still land the
        # OptTS in the wrong basin (row_052: 2 imaginary modes at the start,
        # collapsing to a minimum).  Retry once from a PEB scan maximum with a
        # calc_all OptTS before falling back to the frame sweep / prior TS.
        retry_policy = "scan_frame_sweep+prior_ts"
        path_seed_from_gsm = (
            seed_job_type == "path_scan"
            and self.path_search_actual.get(step_id) != "peb"
        )
        if path_seed_from_gsm:
            retry = self._peb_calcall_retry(obligation, directory, primary_summary)
            if retry is not None:
                attempts.append(
                    {
                        "frame": "peb_scan_calcall",
                        "status": retry.status,
                        "converged": retry.converged,
                        "n_imag": (retry.evidence or {}).get("n_imag"),
                        "energy_hartree": retry.energy_hartree,
                        "error": retry.error,
                        "hessian": (retry.evidence or {}).get("ts_initial_hessian"),
                    }
                )
                if retry.status == "done":
                    retry.evidence["ts_seed_fallback"] = {
                        "policy": "gsm_invalid_peb_calcall",
                        "primary": primary_summary,
                        "attempts": attempts,
                        "selected": "peb_scan_calcall",
                    }
                    return self._publish_ts_outcome(obligation, retry)
                retry_policy = "gsm_invalid_peb_calcall+scan_frame_sweep+prior_ts"
        for index, frame in enumerate(fallback_frames, start=1):
            trial = self._execute_ts_opt(
                obligation,
                frame,
                directory / "seed_sweep" / f"frame_{index:02d}",
                seed_source=f"scan_frame_sweep:{frame.name}",
            )
            attempts.append(
                {
                    "frame": frame.name,
                    "status": trial.status,
                    "converged": trial.converged,
                    "n_imag": (trial.evidence or {}).get("n_imag"),
                    "energy_hartree": trial.energy_hartree,
                    "error": trial.error,
                }
            )
            if trial.status == "done":
                trial.evidence["ts_seed_fallback"] = {
                    "policy": retry_policy,
                    "primary": primary_summary,
                    "attempts": attempts,
                    "selected": frame.name,
                }
                return self._publish_ts_outcome(obligation, trial)
        # Last seed source: the previous level's refined saddle.  The scan
        # frame can pass every profile gate and still converge to a wrong
        # structure (row_052: 3.8/5.2 A fragments, -28.95 cm^-1, below the
        # substrate); a prior-level TS is a chemically anchored guess.
        if step_id:
            prior_ts = self.prior.get(("ts", step_id))
            if prior_ts is not None and Path(prior_ts).is_file():
                trial = self._execute_ts_opt(
                    obligation,
                    Path(prior_ts),
                    directory / "seed_prior_ts",
                    seed_source="prior_level_ts_fallback",
                )
                attempts.append(
                    {
                        "frame": "prior_level_ts",
                        "status": trial.status,
                        "converged": trial.converged,
                        "n_imag": (trial.evidence or {}).get("n_imag"),
                        "energy_hartree": trial.energy_hartree,
                        "error": trial.error,
                    }
                )
                if trial.status == "done":
                    trial.evidence["ts_seed_fallback"] = {
                        "policy": retry_policy,
                        "primary": primary_summary,
                        "attempts": attempts,
                        "selected": "prior_level_ts",
                    }
                    return self._publish_ts_outcome(obligation, trial)
        outcome.evidence["ts_seed_fallback"] = {
            "policy": retry_policy,
            "primary": primary_summary,
            "attempts": attempts,
            "selected": None,
        }
        return self._publish_ts_outcome(obligation, outcome)

    def _peb_calcall_retry(
        self,
        obligation: Mapping[str, Any],
        directory: Path,
        primary_summary: Mapping[str, Any],
    ) -> JobOutcome | None:
        """Retry an invalid reverse-SE-GSM-seeded OptTS from a PEB maximum.

        The shipped L3 plan only carries ``path_scan``, so the PEB scan is run
        on demand from the level's ``jobs.peb_scan`` spec.  The OptTS is then
        seeded by that scan's energy maximum and run with a full-Hessian
        (calc_all) optimisation.  Returns ``None`` when the retry is disabled
        or the PEB scan cannot produce a usable seed.
        """

        v5_cfg = _mapping(self.config.get("v5"))
        retry_cfg = _mapping(_mapping(v5_cfg.get("planning")).get("ts_retry"))
        if not bool(retry_cfg.get("on_invalid_path_seed", False)):
            return None
        calcall = _mapping(retry_cfg.get("calcall"))
        level = str(obligation.get("level") or "")
        peb_spec = _mapping(
            _mapping(_mapping(v5_cfg.get("levels")).get(level)).get("jobs")
        ).get("peb_scan")
        if not isinstance(peb_spec, Mapping) or not peb_spec:
            logger.warning("ts_retry: level %s has no peb_scan spec", level)
            return None

        synthetic = dict(obligation)
        synthetic["job_type"] = "peb_scan"
        synthetic["obligation_id"] = f"{obligation.get('obligation_id')}:peb_calcall"
        synthetic["job_options"] = dict(peb_spec)
        step_id = str(obligation.get("step_id") or "")
        if step_id:
            charge, multiplicity = self._step_state(step_id)
            synthetic["charge"] = charge
            synthetic["multiplicity"] = multiplicity
        try:
            scan = self._run_peb_scan(
                synthetic, job_type="peb_scan", options_override=dict(peb_spec)
            )
        except ExecutionError as exc:
            logger.warning("ts_retry: PEB scan failed: %s", exc)
            return None
        seed = Path(scan.result_geometry) if scan.result_geometry is not None else None
        if scan.status != "done" or seed is None or not seed.is_file():
            logger.info("ts_retry: PEB scan produced no seed (status=%s)", scan.status)
            return None

        retry = self._execute_ts_opt(
            obligation,
            seed,
            Path(directory) / "peb_calcall",
            seed_source="peb_scan_calcall",
            initial_hessian=str(calcall.get("initial_hessian") or "calculate"),
            recalc_hessian=int(calcall.get("recalc_hessian") or 1),
            max_cycles=int(calcall.get("max_cycles") or 100),
            trust=(float(calcall["trust"]) if calcall.get("trust") is not None else None),
            max_step=(
                float(calcall["max_step"]) if calcall.get("max_step") is not None else None
            ),
            step=(str(calcall["step"]) if calcall.get("step") is not None else None),
            convergence=(
                str(calcall["convergence"]) if calcall.get("convergence") is not None else None
            ),
            hess_min_ev=(
                float(calcall["hess_min_ev"]) if calcall.get("hess_min_ev") is not None else None
            ),
        )
        retry.evidence["peb_retry_scan"] = {
            "engine": "peb_scan",
            "status": scan.status,
            "seed": str(seed),
            "energy_hartree": scan.energy_hartree,
        }
        retry.evidence["peb_retry_primary"] = dict(primary_summary)
        return retry

    def _execute_ts_opt(
        self,
        obligation: Mapping[str, Any],
        base: Path,
        directory: Path,
        *,
        seed_source: str,
        initial_hessian: str | None = None,
        recalc_hessian: int | None = None,
        max_cycles: int | None = None,
        trust: float | None = None,
        max_step: float | None = None,
        step: str | None = None,
        convergence: str | None = None,
        hess_min_ev: float | None = None,
    ) -> JobOutcome:
        """Run one OptTS+Freq attempt from ``base`` and classify the saddle."""

        # OptTS + Freq: the frequency evidence is part of the TS asset contract.
        # A calculated initial Hessian is what makes OptTS follow the *right*
        # mode; with the default model Hessian a 26-atom floppy substrate just
        # slides downhill (observed on row_039 at XTB2).
        options_max_cycles = _job_options(obligation).get("max_cycles") or 200
        spec = _qc_spec(obligation, resources=self.resources, task="ts_freq", timeout=self.default_timeout)
        spec = replace(
            spec,
            max_cycles=(
                int(max_cycles)
                if max_cycles is not None
                else max(int(options_max_cycles), 200)
            ),
        )
        # A calc_all retry recomputes the Hessian at every step and keeps the
        # configured initial Hessian; both are explicit overrides so the
        # normal (non-retry) OptTS path is unchanged.
        if initial_hessian is not None:
            spec = replace(spec, initial_hessian=str(initial_hessian))
        if recalc_hessian is not None:
            spec = replace(spec, recalc_hessian=int(recalc_hessian))
        if trust is not None:
            spec = replace(spec, trust=float(trust))
        if max_step is not None:
            spec = replace(spec, max_step=float(max_step))
        if step is not None:
            spec = replace(spec, step=str(step))
        if convergence is not None:
            spec = replace(spec, convergence=str(convergence))
        if hess_min_ev is not None:
            spec = replace(spec, hess_min_ev=float(hess_min_ev))
        result = qc_jobs.run_optimization(spec, base, directory, self.config)
        frequencies = tuple(float(value) for value in (result.frequencies_cm1 or ()))
        energy = last_scf_energy(result.output_file)
        imaginary = [value for value in frequencies if value < 0.0]
        converged = bool(result.optimization_converged)
        soft_cm1 = _ts_soft_mode_cm1(self.config)
        soft_saddle = len(imaginary) == 1 and abs(imaginary[0]) < soft_cm1
        barrier_ok, barrier_note = self._ts_barrier_ok(obligation, energy)
        ok = (
            result.status == "complete"
            and converged
            and len(imaginary) == 1
            and not soft_saddle
            and barrier_ok
        )
        if ok:
            failure_reason = None
        elif result.status != "complete" or not converged:
            failure_reason = result.error or "OptTS did not converge"
        elif len(imaginary) != 1:
            failure_reason = f"expected exactly one imaginary mode, got {len(imaginary)}"
        elif soft_saddle:
            failure_reason = f"soft_saddle: |imag|={abs(imaginary[0]):.2f} cm^-1 < {soft_cm1:.1f}"
        else:
            failure_reason = barrier_note
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type="ts_opt",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=Path(result.output_xyz) if result.output_xyz else base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=energy,
            frequencies_cm1=frequencies,
            converged=converged,
            orca_version=result.orca_version,
            error=failure_reason,
            **_outcome_identity(obligation),
        )
        outcome.evidence.update(
            {
                "n_imag": len(imaginary),
                "ts_mode_valid": len(imaginary) == 1,
                "soft_saddle": soft_saddle,
                "ts_soft_mode_cm1": soft_cm1,
                "ts_barrier_ok": barrier_ok,
                "ts_barrier_note": barrier_note,
                "ts_start_geometry": seed_source,
                "ts_start_file": str(base),
                "ts_initial_hessian": spec.initial_hessian,
                "ts_recalc_hessian": spec.recalc_hessian,
                "imaginary_frequencies_cm1": list(imaginary),
            }
        )
        return outcome

    def _ts_barrier_ok(self, obligation: Mapping[str, Any], ts_energy: float | None) -> tuple[bool, str]:
        """Reject a saddle whose energy sits below the level's reactant(s).

        The frequency gate only checks the *mode count*; a structure with one
        soft imaginary mode that is really a lower-energy complex passes it
        (row_035 -15.98 cm^-1 at -1.25 kcal, row_052 -28.95 cm^-1 at -8.9 kcal).
        The reference is the highest-energy reactant refined in this level.
        """

        if ts_energy is None:
            return True, "no_ts_energy"
        step_id = str(obligation.get("step_id") or "")
        level = str(obligation.get("level") or "")
        step = self.steps.get(step_id) or {}
        reactant_ids = [str(item) for item in step.get("reactants") or []]
        if not reactant_ids:
            return True, "no_reactants"
        references: list[float] = []
        for reactant_id in reactant_ids:
            for job_type in ("geometry_opt", "single_point"):
                value = self.level_energies.get((level, job_type, reactant_id))
                if value is not None:
                    references.append(float(value))
                    break
        if not references:
            # L3 no longer recomputes the L4 minimum single points: use the
            # prior-level reference energy when the same species was already
            # calculated at the same r2SCAN-3c protocol.
            for reactant_id in reactant_ids:
                value = self.prior_energies.get(reactant_id)
                if value is not None:
                    references.append(float(value))
                    break
        if not references:
            return True, "no_reactant_energy"
        delta = (float(ts_energy) - max(references)) * 627.5094740631
        if delta < -_ts_min_barrier_kcal(self.config):
            return False, f"ts_below_reactant:{delta:.2f}_kcal"
        return True, f"barrier:{delta:.2f}_kcal"

    def _publish_ts_outcome(
        self, obligation: Mapping[str, Any], outcome: JobOutcome
    ) -> JobOutcome:
        """Register the chosen saddle for the downstream TS consumers."""

        step_id = str(obligation.get("step_id") or "")
        # Keep the refined saddle even when the mode count is wrong: it is a
        # far better starting point for the next level / IRC than the scan peak.
        if step_id and outcome.result_geometry is not None:
            self.outputs_by_key[("ts", step_id)] = outcome.result_geometry
            if outcome.output_file is not None:
                self.ts_output_files[step_id] = outcome.output_file
            self.ts_geometries[step_id] = outcome.result_geometry
            if outcome.status == "done" and outcome.frequencies_cm1:
                # OptTS already ran ``Freq`` at this geometry; the standalone
                # frequency obligation must reuse it instead of recomputing.
                self.frequencies_by_key[("ts", step_id)] = outcome.frequencies_cm1
        if outcome.status == "done":
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _ts_fallback_frames(self, obligation: Mapping[str, Any]) -> list[Path]:
        """Scan frames just after the selected peak, for the OptTS retry."""

        step_id = str(obligation.get("step_id") or "")
        if not step_id:
            return []
        limit = _ts_seed_fallback_frames(self.config)
        if limit <= 0:
            return []
        evidence = self.scan_evidence.get(step_id) or {}
        peak = evidence.get("ts_seed_frame_index")
        frames = list(self.scan_frames.get(step_id) or [])
        if not frames:
            frames = self._discover_scan_frames(obligation)
        if not frames or not isinstance(peak, int):
            return []
        start = peak + 1
        end = min(len(frames), start + limit)
        return frames[start:end]

    def _discover_scan_frames(self, obligation: Mapping[str, Any]) -> list[Path]:
        """Recover a reused scan's frame files from its job directory."""

        for dependency in obligation.get("depends_on") or []:
            directory = self.work_dir / "jobs" / str(dependency)
            if not directory.is_dir():
                continue
            # Frames live under ``work/jobs/<obligation>/attempt-<n>/`` since the
            # rule-C2 attempt layout, so discovery looks one level deeper than
            # the legacy flat job directory.
            candidates = [*directory.glob("*.xyz"), *directory.glob("attempt-*/*.xyz")]
            frames = sorted(
                path for path in candidates if _SCAN_FRAME_RE.search(path.name)
            )
            if len(frames) >= 3:
                return frames
        return []

    def _run_frequency(self, obligation: Mapping[str, Any]) -> JobOutcome:
        base = self._input_for(obligation)
        directory = self._attempt_directory(obligation)
        role = str(obligation.get("role") or "")
        expected = 1 if role == "ts" else 0
        # Honour the per-level task keyword (L3's XTB2 frequency is ``NumFreq``;
        # L2's is ``Freq``).  Hardcoding ``freq`` silently ignored the config.
        frequency_task = str(_job_options(obligation).get("task") or "freq")
        step_id = str(obligation.get("step_id") or "")
        cached = self.frequencies_by_key.get(("ts", step_id)) if role == "ts" and step_id else None
        cached_geometry = self.ts_geometries.get(step_id) if role == "ts" and step_id else None
        if cached and cached_geometry is not None:
            try:
                same_geometry = Path(base).resolve() == Path(cached_geometry).resolve()
            except OSError:
                same_geometry = False
            if not same_geometry:
                cached = None
        if cached:
            imaginary = [value for value in cached if value < 0.0]
            ok = len(imaginary) == expected
            output_file = self.ts_output_files.get(step_id)
            outcome = JobOutcome(
                status="done" if ok else "failed",
                job_type="frequency",
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
                input_geometry=base,
                result_geometry=base,
                output_file=output_file,
                energy_hartree=last_scf_energy(output_file),
                frequencies_cm1=cached,
                converged=True,
                error=None if ok else f"expected {expected} imaginary modes, got {len(imaginary)}",
                **_outcome_identity(obligation),
            )
            outcome.evidence.update(
                {
                    "n_imag": len(imaginary),
                    "imaginary_frequencies_cm1": imaginary,
                    "ts_mode_valid": len(imaginary) == 1,
                    "reused_from": "ts_opt",
                    "reuse_reason": (
                        "ts_opt already computed the analytic frequency spectrum at this geometry"
                    ),
                }
            )
            if outcome.status == "done":
                self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
            return outcome
        spec = _qc_spec(obligation, resources=self.resources, task=frequency_task, timeout=self.default_timeout)
        result = qc_jobs.run_frequency(spec, base, directory, self.config)
        frequencies = tuple(float(value) for value in (result.frequencies_cm1 or ()))
        imaginary = [value for value in frequencies if value < 0.0]
        ok = result.status == "complete" and bool(frequencies) and len(imaginary) == expected
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type="frequency",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=result.energy_hartree,
            frequencies_cm1=frequencies,
            converged=True,
            orca_version=result.orca_version,
            error=result.error or (None if ok else f"expected {expected} imaginary modes, got {len(imaginary)}"),
            **_outcome_identity(obligation),
        )
        outcome.evidence.update({"n_imag": len(imaginary)})
        if role == "ts" and frequencies:
            # The contract requires a TS asset to state whether the imaginary
            # mode really is *the* target mode.  Deriving it from the parsed
            # spectrum is what makes the flag auditable: exactly one imaginary
            # frequency is the definition, and the sign convention is ORCA's.
            outcome.evidence["ts_mode_valid"] = len(imaginary) == 1
            outcome.evidence["imaginary_frequencies_cm1"] = list(imaginary)
        if outcome.status != "done" and role != "ts" and imaginary:
            recovered = self._recover_minimum(obligation, base, directory, outcome)
            if recovered is not None:
                recovered.wall_time_s = outcome.wall_time_s
                outcome = recovered
        if outcome.status == "done":
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _recover_minimum(
        self,
        obligation: Mapping[str, Any],
        base: Path,
        directory: Path,
        failed: JobOutcome,
    ) -> JobOutcome | None:
        """Follow the lowest imaginary mode away from a saddle, then re-check.

        A 26-atom flexible substrate frequently lands on a soft saddle at
        r2SCAN-3c.  Blind retries reproduce it, so displace along the mode and
        re-optimise once (the same saddle->minimum step the manual nitrone run
        needed).
        """

        if failed.output_file is None:
            return None
        natoms = geometry_module.xyz_atom_count(base)
        modes = _parse_normal_modes(failed.output_file, natoms)
        if not modes:
            return None
        imaginary_negative = [value for value in failed.frequencies_cm1 if value < 0.0]
        if not imaginary_negative:
            return None
        # ORCA numbers the six rigid-body modes first; the lowest real mode is
        # the first one after them that is negative.
        mode_index = None
        for index in sorted(modes):
            if index < 6:
                continue
            vector = modes[index]
            if any(value != 0.0 for value in vector):
                mode_index = index
                break
        if mode_index is None:
            return None
        vector = modes[mode_index]
        norm = sum(value * value for value in vector) ** 0.5
        if norm <= 0:
            return None
        symbols, coords = _read_xyz(base)
        if len(coords) != natoms:
            return None
        moved = [
            (
                coords[index][0] + 0.5 * vector[3 * index] / norm,
                coords[index][1] + 0.5 * vector[3 * index + 1] / norm,
                coords[index][2] + 0.5 * vector[3 * index + 2] / norm,
            )
            for index in range(natoms)
        ]
        displaced = _write_xyz(symbols, moved, directory / "recovery_start.xyz", f"displaced mode {mode_index}")
        opt_dir = directory / "recovery_opt"
        spec = _qc_spec(obligation, resources=self.resources, task="opt", max_cycles=200, timeout=self.default_timeout, allow_unconverged=True)
        opt_result = qc_jobs.run_optimization(spec, displaced, opt_dir, self.config)
        if opt_result.output_xyz is None:
            return None
        freq_dir = directory / "recovery_freq"
        freq_spec = _qc_spec(obligation, resources=self.resources, task="freq", timeout=self.default_timeout)
        freq_result = qc_jobs.run_frequency(freq_spec, Path(opt_result.output_xyz), freq_dir, self.config)
        frequencies = tuple(float(value) for value in (freq_result.frequencies_cm1 or ()))
        imaginary = [value for value in frequencies if value < 0.0]
        ok = freq_result.status == "complete" and bool(frequencies) and not imaginary
        recovered = JobOutcome(
            status="done" if ok else "failed",
            job_type="frequency",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=Path(opt_result.output_xyz),
            result_geometry=Path(opt_result.output_xyz),
            output_file=Path(freq_result.output_file) if freq_result.output_file else None,
            energy_hartree=last_scf_energy(freq_result.output_file),
            frequencies_cm1=frequencies,
            converged=True,
            orca_version=freq_result.orca_version,
            error=None if ok else f"still {len(imaginary)} imaginary modes after mode following",
            **_outcome_identity(obligation),
        )
        recovered.evidence.update(
            {
                "n_imag": len(imaginary),
                "recovery": "mode_following",
                "recovery_mode_index": mode_index,
                "saddle_imaginary_cm1": imaginary_negative,
            }
        )
        if ok:
            recovered_geometry = Path(opt_result.output_xyz)
            self.outputs_by_key[("species", str(obligation.get("species_id") or ""))] = recovered_geometry
            # Downstream single points depend on the geometry_opt obligation; if
            # the minimum moved, they must use the recovered geometry too.
            for dependency in obligation.get("depends_on") or []:
                self.outputs_by_obligation[str(dependency)] = recovered_geometry
            self.outputs_by_obligation[str(obligation.get("obligation_id"))] = recovered_geometry
        return recovered

    def _run_single_point(self, obligation: Mapping[str, Any]) -> JobOutcome:
        dependency_ids = [str(item) for item in obligation.get("depends_on") or []]
        # Only the L4 ranking SP consumes a conformer-search ensemble; other
        # levels may legitimately resolve their input through the normal
        # geometry cache/embedding path.
        if dependency_ids and (
            obligation.get("conformer_scope")
            or str(obligation.get("level")) == "L4"
        ):
            available = [
                dependency
                for dependency in dependency_ids
                if self.outputs_by_obligation.get(dependency) is not None
                and Path(self.outputs_by_obligation[dependency]).is_file()
            ]
            if not available:
                raise ExecutionError(
                    "single_point dependency geometry is missing; refusing to "
                    "fall back to an unrelated RDKit embedding "
                    f"(expected dependency: {dependency_ids})"
                )
        base = self._input_for(obligation)
        directory = self._attempt_directory(obligation)
        spec = _qc_spec(obligation, resources=self.resources, task="sp", timeout=self.default_timeout)
        result = qc_jobs.run_single_point(spec, base, directory, self.config)
        ok = result.status == "complete" and result.energy_hartree is not None
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type=str(obligation.get("job_type")),
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=result.energy_hartree,
            converged=True,
            orca_version=result.orca_version,
            error=result.error,
            **_outcome_identity(obligation),
        )
        if outcome.status == "done":
            self._attach_population_evidence(outcome, obligation)
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _attach_population_evidence(
        self, outcome: JobOutcome, obligation: Mapping[str, Any]
    ) -> None:
        """Copy orbital energies / charges / bond orders onto the asset.

        The contract asks a single-point asset to carry the electronic-structure
        evidence, and parsing the raw output later forces every consumer to
        duplicate ORCA knowledge.  A route that suppresses populations simply
        leaves the keys absent; nothing here fabricates a value.
        """

        if outcome.output_file is None or not Path(outcome.output_file).is_file():
            return
        try:
            from rph_core.utils import orca_population  # local import: keeps executor import-light

            payload = orca_population.read_population(Path(outcome.output_file))
        except Exception as exc:  # noqa: BLE001 - evidence enrichment must not fail a job
            logger.debug("population parsing failed for %s: %s", outcome.obligation_id, exc)
            return
        for key in ("homo_hartree", "lumo_hartree", "charges", "charge_model", "bond_orders", "bond_order_model", "bond_order_index_space"):
            if key in payload:
                outcome.evidence[key] = payload[key]
        atoms = [int(item) for item in obligation.get("reaction_center_atoms") or []]
        if atoms:
            outcome.evidence["reaction_center_atoms"] = atoms

    def _run_peb_scan(
        self,
        obligation: Mapping[str, Any],
        *,
        job_type: str = "peb_scan",
        options_override: Mapping[str, Any] | None = None,
        extra_evidence: Mapping[str, Any] | None = None,
    ) -> JobOutcome:
        """Relaxed scan along the forming bonds, direction-aware.

        Direction chain (``v5.planning.select.scan_direction``):

        * ``product_first`` (default) -- start from the product minimum and
          stretch the forming bonds (1.70 -> ~4.0 A).  The product is a clean
          minimum, so the barrier is an interior maximum.
        * ``substrate_first`` -- the historical 4.0 -> 1.70 scan.
        * ``neb_ts`` -- double-ended NEB-TS as the last resort.

        A scan whose maximum sits on the first or last frame is rejected: that
        profile is a forced downhill path, not a reaction coordinate, and
        seeding OptTS there lands in a shallow minimum (row_035: -16 cm^-1,
        energy 1.25 kcal below the substrate).
        """

        step_id = str(obligation.get("step_id") or "")
        species_id = str(obligation.get("species_id") or "")
        options = dict(options_override) if options_override is not None else _job_options(obligation)
        bonds = obligation.get("reaction_center_bonds") or []

        if step_id:
            reactant_base, reactant_map = self._step_complex_geometry(step_id)
        else:
            reactant_base, reactant_map = self._species_geometry(species_id)

        pairs: list[tuple[int, int]] = []
        raw_pairs: list[tuple[int, int]] = []
        for item in bonds:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            left, right = int(item[0]), int(item[1])
            raw_pairs.append((left, right))
            if left in reactant_map and right in reactant_map:
                pairs.append((reactant_map[left], reactant_map[right]))
        pairs = pairs[:2]
        if not pairs:
            raise ExecutionError("peb_scan has no resolvable forming bonds")

        # Product endpoint for the product-first scan and the NEB fallback.
        product_base: Path | None = None
        product_map: dict[int, int] = {}
        step = self.steps.get(step_id) or {}
        product_ids = [str(item) for item in step.get("products") or []]
        if step_id and len(product_ids) == 1:
            try:
                candidate, candidate_map = self._species_geometry(product_ids[0])
            except ExecutionError:
                candidate, candidate_map = None, {}
            if candidate is not None and Path(candidate).is_file():
                product_base, product_map = Path(candidate), candidate_map

        symbols, coords = _read_xyz(reactant_base)
        left, right = pairs[0]
        distance = (
            (coords[left][0] - coords[right][0]) ** 2
            + (coords[left][1] - coords[right][1]) ** 2
            + (coords[left][2] - coords[right][2]) ** 2
        ) ** 0.5
        far = max(
            2.8,
            min(scan_direction_module.far_distance(self.config), round(distance, 2)),
        )

        ordering = scan_direction_module.scan_direction_order(self.config)
        attempts: list[dict[str, Any]] = []
        chosen: dict[str, Any] | None = None
        for direction in ordering:
            if direction == "product_first":
                if product_base is None or not product_map:
                    attempts.append(
                        {"direction": direction, "status": "skipped", "reason": "no_product_geometry"}
                    )
                    continue
                scan_pairs = [
                    (product_map[a], product_map[b])
                    for a, b in raw_pairs
                    if a in product_map and b in product_map
                ][:2]
                if not scan_pairs:
                    attempts.append(
                        {"direction": direction, "status": "failed", "reason": "unresolved_product_pairs"}
                    )
                    continue
                base = product_base
                start, end = 1.70, far
            else:
                base = reactant_base
                scan_pairs = pairs
                start, end = far, 1.70
            attempt = self._run_peb_scan_attempt(
                obligation,
                direction=direction,
                base=base,
                pairs=scan_pairs,
                start=start,
                end=end,
                options=options,
            )
            valid, reason = scan_direction_module.validate_scan_profile(
                attempt.get("energies") or [], direction=direction
            )
            attempt["validation"] = {"ok": bool(valid), "reason": reason}
            attempts.append(attempt)
            logger.info(
                "peb_scan %s %s: status=%s frames=%s validation=%s",
                obligation.get("obligation_id"),
                direction,
                attempt.get("status"),
                len(attempt.get("energies") or []),
                reason,
            )
            if valid and attempt.get("seed_path") is not None:
                chosen = attempt
                break

        rescue_cfg = _mapping(
            _mapping(_mapping(self.config.get("refinement")).get("common")).get("rescue")
        )
        neb_ts_cfg = _mapping(rescue_cfg.get("neb_ts"))
        neb_enabled = bool(neb_ts_cfg.get("enabled", False))
        if chosen is None and product_base is not None and neb_enabled:
            neb = self._run_neb_ts_seed(
                obligation,
                reactant_base=reactant_base,
                product_base=product_base,
                options=options,
            )
            attempts.append(neb)
            if neb.get("seed_path") is not None:
                chosen = neb

        if chosen is None:
            reasons = ", ".join(
                f"{item.get('direction')}:"
                f"{(item.get('validation') or {}).get('reason') or item.get('reason') or item.get('status')}"
                for item in attempts
            )
            raise ExecutionError(f"peb_scan found no usable TS seed ({reasons})")

        return self._publish_peb_scan_outcome(
            obligation,
            chosen=chosen,
            attempts=attempts,
            ordering=ordering,
            step_id=step_id,
            pairs=chosen.get("pairs") or pairs,
            job_type=job_type,
            extra_evidence=extra_evidence,
        )

    def _run_peb_scan_attempt(
        self,
        obligation: Mapping[str, Any],
        *,
        direction: str,
        base: Path,
        pairs: Sequence[tuple[int, int]],
        start: float,
        end: float,
        options: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Run one relaxed scan and return its frames, profile and peak seed."""

        method = _normalize_method(options.get("method") or "XTB2")
        scan_solvent, solvent_model = _solvent_options(obligation)
        # The PEB fallback's copied job spec is authoritative for its own
        # solvation; do not silently inherit the path_scan job's gas phase.
        if "solvent" in options:
            scan_solvent = str(options.get("solvent") or "").strip() or None
        if "solvent_model" in options:
            solvent_model = str(options.get("solvent_model") or "").strip() or None
        if method.upper() in _XTB_METHODS and solvent_model and str(solvent_model).upper() != "ALPB":
            solvent_model = "ALPB"
        # PEB is a V5 job: it must use the V5 core budget, not the V4
        # ``resources.nproc`` default.  Without this the 10-core LSF job wrote
        # ``%pal nprocs 20`` (oversubscribing the node) and the embedded xtb was
        # additionally capped to one OpenMP thread.
        cores = max(1, int(self.resources.get("cores_per_worker") or 1))
        spec = SurfaceScanSpec(
            method=method,
            basis=str(options.get("basis") or ""),
            aux_basis="",
            solvent=scan_solvent,
            solvent_model=solvent_model,
            **_outcome_identity(obligation),
            nproc=cores,
            max_cycles=int(options.get("max_cycles") or 100),
            timeout=self.default_timeout,
            coordinates=tuple(
                SurfaceScanCoordinate(kind="B", atoms=(a, b), start=start, end=end, steps=13)
                for a, b in pairs
            ),
            simultaneous=len(pairs) > 1,
            full_scan=True,
            scan_ts=False,
        )
        directory = self._attempt_directory(obligation) / f"scan_{direction}"
        try:
            result = qc_jobs.run_surface_scan(spec, base, directory, self.config)
        except Exception as exc:  # noqa: BLE001 - one failed direction must not skip the chain
            logger.warning(
                "peb_scan %s direction=%s raised %s: %s",
                obligation.get("obligation_id"),
                direction,
                type(exc).__name__,
                exc,
            )
            return {
                "direction": direction,
                "status": "failed",
                "reason": f"scan_error:{type(exc).__name__}",
                "base": base,
                "frames": [],
                "energies": [],
                "scan_pairs": list(pairs),
                "pairs": list(pairs),
                "start": start,
                "end": end,
                "peak_path": None,
                "peak_index": None,
                "seed_path": None,
                "seed_index": None,
            }
        extra = result.extra or {}
        frames = [Path(str(item)) for item in (extra.get("frames") or []) if item]
        energies = [float(value) for value in (extra.get("energies_hartree") or []) if value is not None]
        peak_path: Path | None = None
        peak_index: int | None = None
        if frames and len(energies) == len(frames):
            peak_path, peak_index = ts_seed_module.energy_peak_frame(frames, energies)
        elif result.output_xyz is not None:
            peak_path = Path(result.output_xyz)
        return {
            "direction": direction,
            "status": result.status,
            "result": result,
            "base": base,
            "frames": frames,
            "energies": energies,
            "scan_pairs": list(pairs),
            "pairs": list(pairs),
            "start": start,
            "end": end,
            "peak_path": peak_path,
            "peak_index": peak_index,
            "seed_path": peak_path,
            "seed_index": peak_index,
            "error": result.error,
        }

    def _run_neb_ts_seed(
        self,
        obligation: Mapping[str, Any],
        *,
        reactant_base: Path,
        product_base: Path,
        options: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Double-ended NEB-TS between the reactant and the product."""

        method = _normalize_method(options.get("method") or "XTB2")
        directory = self._attempt_directory(obligation) / "neb_ts"
        directory.mkdir(parents=True, exist_ok=True)
        spec = QCJobSpec(
            engine="orca",
            task="neb_ts",
            method=method,
            basis=str(options.get("basis") or ""),
            aux_basis="",
            route="LOOSE-NEB-TS",
            **_outcome_identity(obligation),
            timeout=self.default_timeout,
            neb_end_xyz=Path(product_base),
        )
        try:
            result = qc_jobs.run_neb_ts(spec, Path(reactant_base), directory, self.config)
        except Exception as exc:  # noqa: BLE001 - NEB is the last resort
            logger.warning("NEB-TS fallback failed for %s: %s", obligation.get("obligation_id"), exc)
            return {
                "direction": "neb_ts",
                "status": "failed",
                "reason": f"neb_error:{type(exc).__name__}",
                "energies": [],
            }
        candidate = Path(result.output_xyz) if result.output_xyz else None
        return {
            "direction": "neb_ts",
            "status": result.status,
            "result": result,
            "base": reactant_base,
            "frames": [candidate] if candidate else [],
            "energies": [],
            "scan_pairs": [],
            "pairs": [],
            "start": None,
            "end": None,
            "peak_path": None,
            "peak_index": None,
            "seed_path": candidate if candidate is not None and candidate.is_file() else None,
            "seed_index": None,
            "candidate_kind": (result.extra or {}).get("candidate_kind"),
            "error": result.error,
        }

    def _publish_peb_scan_outcome(
        self,
        obligation: Mapping[str, Any],
        *,
        chosen: Mapping[str, Any],
        attempts: Sequence[Mapping[str, Any]],
        ordering: Sequence[str],
        step_id: str,
        pairs: Sequence[tuple[int, int]],
        job_type: str = "peb_scan",
        extra_evidence: Mapping[str, Any] | None = None,
    ) -> JobOutcome:
        """Publish the chosen scan seed with the full direction audit trail."""

        result = chosen.get("result")
        frames = list(chosen.get("frames") or [])
        energies = list(chosen.get("energies") or [])
        seed_path = chosen.get("seed_path")
        directory = self._attempt_directory(obligation)
        if seed_path is not None and Path(seed_path).is_file():
            seed_copy = directory / "ts_seed.xyz"
            shutil.copyfile(Path(seed_path), seed_copy)
            seed_path = seed_copy
        if step_id:
            self.scan_frames[step_id] = list(frames)
        select_cfg = dict(
            ((self.config.get("v5") or {}).get("planning") or {}).get("select") or {}
        )
        seed_policy = str(select_cfg.get("ts_seed_policy") or "energy_peak").strip().lower()
        if seed_policy not in {"energy_peak", "knee_shift"}:
            raise ExecutionError(f"unsupported ts_seed_policy {seed_policy!r}")
        selection_mode = str(chosen.get("direction") or "energy_peak")
        ts_seed_evidence: dict[str, Any] = {
            "policy": seed_policy,
            "selection_mode": selection_mode,
            "frame_index": chosen.get("seed_index"),
            "geometry": None if seed_path is None else str(seed_path),
        }
        if chosen.get("candidate_kind"):
            ts_seed_evidence["neb_candidate_kind"] = chosen.get("candidate_kind")
        termination = str(getattr(result, "status", "complete") or "complete")
        # A relaxed scan that aborts at its far end (ORCA's GSTEP cannot impose
        # both constraints once the fragments separate) still yields a usable
        # barrier: the profile validation above already required an interior
        # maximum with a positive barrier, so the seed is kept and the
        # termination status is recorded instead of discarding the frames.
        ok = seed_path is not None and Path(seed_path).is_file()
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type=job_type,
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=Path(chosen.get("base") or (frames[0] if frames else chosen.get("seed_path"))),
            result_geometry=Path(seed_path) if seed_path is not None else frames[0],
            output_file=(
                Path(result.output_file)
                if result is not None and getattr(result, "output_file", None)
                else None
            ),
            energy_hartree=max(energies) if energies else getattr(result, "energy_hartree", None),
            converged=True,
            orca_version=getattr(result, "orca_version", None) if result is not None else None,
            error=None if ok else str(chosen.get("error") or f"{job_type} produced no usable seed"),
            **_outcome_identity(obligation),
        )
        outcome.evidence.update(
            {
                **(dict(extra_evidence) if extra_evidence else {}),
                "scan_kind": "relaxed_bond_scan",
                "scan_direction": chosen.get("direction"),
                "scan_direction_order": list(ordering),
                "scan_attempts": [
                    {
                        "direction": item.get("direction"),
                        "status": item.get("status"),
                        "frames": len(item.get("energies") or []),
                        "validation": item.get("validation"),
                        "reason": item.get("reason"),
                    }
                    for item in attempts
                ],
                "scan_validation": chosen.get("validation"),
                "scan_termination": termination,
                "scan_partial": termination != "complete",
                "scan_fallback": str(chosen.get("direction")) == "neb_ts",
                "scan_bonds": [list(pair) for pair in pairs],
                "scan_simultaneous": len(pairs) > 1,
                "scan_range": [chosen.get("start"), chosen.get("end"), 13],
                "scan_frames": len(frames),
                "scan_peak_energy_hartree": max(energies) if energies else None,
                "scan_peak_index": chosen.get("peak_index"),
                "ts_seed": ts_seed_evidence,
                "ts_seed_frame_index": chosen.get("seed_index"),
                "ts_seed_selection_mode": selection_mode,
                "ts_seed_policy": seed_policy,
                "ts_seed_fallback_reason": None,
            }
        )
        if step_id:
            self.scan_evidence[step_id] = dict(outcome.evidence)
        if outcome.status == "done" and step_id:
            self.outputs_by_key[("ts", step_id)] = outcome.result_geometry
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    # -- product-driven path search --------------------------------------
    def _run_path_scan(self, obligation: Mapping[str, Any]) -> JobOutcome:
        """TS seed from a product-driven reverse SE-GSM, with PEB fallback.

        The primary engine and the fallback both live in the obligation's job
        spec (``parameters``), so switching protocols or changing the fallback
        budget re-keys the job.  An unsupported spin state is *not* reported as
        "GSM failed": it is recorded as ``gsm_unsupported_spin`` and the
        configured fallback runs, exactly as the V5.1 plan requires.
        """

        options = _job_options(obligation)
        parameters = dict(_mapping(options.get("parameters")))
        engine = str(options.get("engine") or obligation.get("engine") or "pygsm").strip().lower()
        if engine in {"peb", "orca", "scan"}:
            step_id = str(obligation.get("step_id") or "")
            if step_id:
                self.path_search_actual[step_id] = "peb"
            charge, multiplicity = self._step_state(step_id)
            peb_obligation = dict(obligation)
            peb_obligation["charge"] = charge
            peb_obligation["multiplicity"] = multiplicity
            try:
                return self._run_peb_scan(
                    peb_obligation,
                    job_type="path_scan",
                    options_override=self._peb_fallback_options(parameters, options),
                    extra_evidence={
                        "path_search_engine": "peb",
                        "path_search_backend": "peb",
                        "path_search_actual": "peb",
                        "engine_actual": "peb",
                        "path_search_fallback": False,
                        "path_candidate_only": True,
                        "validated_ts": False,
                    },
                )
            except ExecutionError as exc:
                raise ExecutionError(f"path_scan peb engine produced no usable seed: {exc}") from exc
        if engine not in {"pygsm", "gsm", "reverse_se_gsm"}:
            raise ExecutionError(f"unsupported path-search engine {engine!r}")

        try:
            outcome = self._run_se_gsm(obligation, parameters)
        except PathSearchError as exc:
            attempt = {
                "engine": "reverse_se_gsm",
                "backend": "pygsm",
                "status": "unsupported",
                "reason": exc.reason,
                "detail": str(exc),
            }
            logger.warning(
                "path_scan %s: %s (%s); using the configured fallback",
                obligation.get("obligation_id"),
                exc.reason,
                exc,
            )
            return self._path_peb_fallback(obligation, parameters, attempt)
        if outcome.status == "done":
            return outcome
        evidence = dict(outcome.evidence or {})
        attempt = {
            "engine": "reverse_se_gsm",
            "backend": "pygsm",
            "status": outcome.status,
            "reason": str(evidence.get("gsm_failure_type") or "gsm_failed"),
            "detail": outcome.error,
        }
        logger.warning(
            "path_scan %s: GSM failed (%s); using the configured fallback",
            obligation.get("obligation_id"),
            outcome.error,
        )
        return self._path_peb_fallback(obligation, parameters, attempt)

    def _path_peb_fallback(
        self,
        obligation: Mapping[str, Any],
        parameters: Mapping[str, Any],
        attempt: Mapping[str, Any],
    ) -> JobOutcome:
        """Run the configured PEB fallback and keep the GSM failure evidence."""

        fallback = str(parameters.get("fallback_engine") or "peb").strip().lower()
        evidence: dict[str, Any] = {
            "path_search_engine": "reverse_se_gsm",
            "path_search_backend": "pygsm",
            "path_search_primary_status": attempt.get("status"),
            "path_search_primary_reason": attempt.get("reason"),
            "path_search_primary_detail": attempt.get("detail"),
            "path_search_fallback_engine": fallback or "none",
            "path_search_fallback": fallback == "peb",
            # The asset must name the tool that actually ran: advertising
            # "pygsm" on a PEB fallback would be a provenance lie.
            "path_search_actual": "peb" if fallback == "peb" else "none",
            "engine_actual": "peb" if fallback == "peb" else "none",
            "path_candidate_only": True,
            "validated_ts": False,
        }
        if fallback in {"", "none", "off", "disabled"}:
            evidence["path_search_fallback"] = False
            return JobOutcome(
                status="failed",
                job_type="path_scan",
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
                error=(
                    f"path_scan primary failed ({attempt.get('reason')}) and the "
                    f"fallback engine is disabled ({fallback or 'unset'})"
                ),
                evidence=evidence,
            )
        if fallback != "peb":
            raise ExecutionError(f"unsupported path-search fallback engine {fallback!r}")
        fallback_options = self._peb_fallback_options(parameters, _job_options(obligation))
        step_id = str(obligation.get("step_id") or "")
        if step_id:
            self.path_search_actual[step_id] = "peb"
        charge, multiplicity = self._step_state(step_id)
        # The PEB fallback must run at the step's electronic state, not at the
        # edge obligation's historical 0/1 default.
        fallback_obligation = dict(obligation)
        fallback_obligation["charge"] = charge
        fallback_obligation["multiplicity"] = multiplicity
        evidence["charge"] = charge
        evidence["multiplicity"] = multiplicity
        try:
            return self._run_peb_scan(
                fallback_obligation,
                job_type="path_scan",
                options_override=fallback_options,
                extra_evidence=evidence,
            )
        except ExecutionError as exc:
            evidence["path_search_fallback_error"] = str(exc)
            return JobOutcome(
                status="failed",
                job_type="path_scan",
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
                error=(
                    f"path_scan found no usable TS seed: primary="
                    f"{attempt.get('reason')}; peb fallback={exc}"
                ),
                evidence=evidence,
            )

    @staticmethod
    def _peb_fallback_options(
        parameters: Mapping[str, Any],
        primary_options: Mapping[str, Any],
    ) -> dict[str, Any]:
        fallback = dict(_mapping(parameters.get("peb_fallback")))
        if not fallback:
            # A hand-written obligation without the copied fallback spec still
            # gets a valid relaxed scan; the method follows the primary job.
            fallback = {
                "engine": "orca",
                "task": "scan",
                "method": str(primary_options.get("method") or "GFN2-xTB"),
                "basis": str(primary_options.get("basis") or ""),
                "solvent": "",
                "solvent_model": "ALPB",
            }
        fallback.setdefault("engine", "orca")
        fallback.setdefault("task", "scan")
        return fallback

    def _step_state(self, step_id: str) -> tuple[int, int]:
        """Return the step's product-side ``(charge, multiplicity)``.

        The graph validates charge conservation; the product side is what GSM
        starts from, so its charge is the one pyGSM/PEB must run with.  A
        multi-fragment product side is treated as a singlet only when every
        product species is a singlet (the first-generation closed-shell scope).
        """

        step = self.steps.get(step_id) or {}
        product_ids = [str(item) for item in step.get("products") or []]
        if not product_ids:
            return 0, 1
        charges = [
            _as_int((self.species.get(species_id) or {}).get("charge"), 0)
            for species_id in product_ids
        ]
        multiplicities = [
            _as_int((self.species.get(species_id) or {}).get("multiplicity"), 1)
            for species_id in product_ids
        ]
        return sum(charges), (multiplicities[0] if len(multiplicities) == 1 else 1)

    def _closed_shell_species(self, species_id: str) -> tuple[Mapping[str, Any], "Chem.Mol"]:
        """Return a species and its RDKit molecule, enforcing the GSM scope."""

        species = self.species.get(species_id)
        if species is None:
            raise ExecutionError(f"unknown species {species_id!r}")
        order = _as_int(species.get("multiplicity"), 1)
        if order != 1:
            raise PathSearchError(
                "gsm_unsupported_spin",
                f"species {species_id!r} has multiplicity {order}; "
                "the first-generation pyGSM xTB backend is closed-shell only",
            )
        mapped_smiles = str(species.get("mapped_smiles") or "").strip()
        if not mapped_smiles:
            raise PathSearchError(
                "gsm_invalid_product_graph", f"{species_id!r} has no mapped_smiles"
            )
        molecule = Chem.MolFromSmiles(mapped_smiles)
        if molecule is None:
            raise PathSearchError(
                "gsm_invalid_product_graph", f"cannot parse {mapped_smiles!r}"
            )
        molecule = Chem.AddHs(molecule)
        if any(atom.GetNumRadicalElectrons() for atom in molecule.GetAtoms()):
            raise PathSearchError(
                "gsm_unsupported_spin",
                f"species {species_id!r} carries radical electrons",
            )
        charge = _as_int(species.get("charge"), 0)
        electron_count = sum(atom.GetAtomicNum() for atom in molecule.GetAtoms()) - charge
        if electron_count % 2:
            raise PathSearchError(
                "gsm_unsupported_spin",
                f"species {species_id!r} has an odd electron count ({electron_count})",
            )
        return species, molecule

    def _run_se_gsm(
        self,
        obligation: Mapping[str, Any],
        parameters: Mapping[str, Any],
    ) -> JobOutcome:
        """Build the graph-driven GSM input and dispatch one pyGSM run."""

        backend = str(parameters.get("backend") or "pygsm").strip().lower()
        if backend not in {"pygsm", ""}:
            raise ExecutionError(f"unsupported GSM backend {backend!r}; only pygsm is implemented")
        direction = str(parameters.get("direction") or "product_to_reactants").strip().lower()
        if direction != "product_to_reactants":
            raise ExecutionError(
                f"unsupported path direction {direction!r}; only product_to_reactants "
                "is implemented (the forward SE-GSM path is not wired)"
            )
        step_id = str(obligation.get("step_id") or "").strip()
        if not step_id:
            raise ExecutionError("path_scan requires a step_id")
        step = self.steps.get(step_id)
        if step is None:
            raise ExecutionError(f"path_scan references unknown step {step_id!r}")
        product_ids = [str(item) for item in step.get("products") or []]
        if len(product_ids) != 1:
            raise PathSearchError(
                "gsm_requires_single_product",
                f"step {step_id!r} declares {len(product_ids)} product species",
            )
        product_id = product_ids[0]
        # The whole step must be closed-shell, not just the product: a
        # doublet+doublet -> singlet recombination would otherwise pass the
        # product-only gate while the reverse path must break a bond
        # homolytically.
        step_species_ids = list(
            dict.fromkeys(
                [*product_ids, *[str(item) for item in step.get("reactants") or []]]
            )
        )
        for species_id in step_species_ids:
            self._closed_shell_species(species_id)
        species, molecule = self._closed_shell_species(product_id)
        if len(Chem.GetMolFrags(molecule)) != 1:
            raise PathSearchError(
                "gsm_requires_single_fragment_product",
                f"product {product_id!r} is not a single connected fragment",
            )
        charge = _as_int(species.get("charge"), 0)
        product_xyz, map_to_xyz = self._species_geometry(product_id)
        try:
            symbols, coords = _read_xyz(Path(product_xyz))
        except (OSError, ValueError, IndexError) as exc:
            raise ExecutionError(f"path_scan cannot read the product geometry {product_xyz}: {exc}") from exc
        expected_symbols = [atom.GetSymbol() for atom in molecule.GetAtoms()]
        if symbols != expected_symbols:
            raise PathSearchError(
                "gsm_atom_order_mismatch",
                f"{product_xyz} does not follow the mapped AddHs order required by pyGSM",
            )
        driving_coordinates = self._reverse_driving_coordinates(
            step, molecule, map_to_xyz, coords
        )
        # ``v5.pathway.gsm.method`` is copied into parameters and hashed into
        # the job key; prefer it so the recorded identity and the executed
        # Hamiltonian cannot disagree.
        method = str(parameters.get("method") or _job_options(obligation).get("method") or "GFN2-xTB")
        spec = GsmSearchSpec(
            method=method,
            coordinate_type=str(parameters.get("coordinate_type") or "DLC"),
            charge=charge,
            multiplicity=1,
            num_nodes=max(4, _as_int(parameters.get("num_nodes"), 12)),
            max_gsm_iters=max(1, _as_int(parameters.get("max_gsm_iters"), 20)),
            max_opt_steps=max(1, _as_int(parameters.get("max_opt_steps"), 8)),
            only_climb=bool(parameters.get("only_climb", True)),
            threads=_gsm_threads(parameters, self.resources),
            mp_cores=max(1, _as_int(parameters.get("mp_cores"), 1)),
            timeout=max(
                1,
                _as_int(parameters.get("timeout_seconds"), 1800),
            ),
            executable=str(parameters.get("executable") or ""),
            max_gradient_calls=(
                _as_int(parameters.get("max_gradient_calls"), 0) or None
                if parameters.get("max_gradient_calls") not in (None, "")
                else None
            ),
        )
        job_dir = self._attempt_directory(obligation)
        gsm_root = job_dir / "gsm"
        gsm_root.mkdir(parents=True, exist_ok=True)
        attempt_index = len([path for path in gsm_root.glob("attempt_*") if path.is_dir()]) + 1
        directory = gsm_root / f"attempt_{attempt_index:02d}"
        result = qc_jobs.run_gsm_search(
            spec,
            Path(product_xyz),
            driving_coordinates,
            expected_symbols,
            directory,
            self.config,
            step_id=step_id,
        )
        extra = dict(result.extra or {})
        if result.status != "complete":
            failed = JobOutcome(
                status="failed",
                job_type="path_scan",
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
                input_geometry=Path(result.input_xyz) if result.input_xyz else Path(product_xyz),
                output_file=Path(result.output_file) if result.output_file else None,
                error=result.error,
                evidence={
                    "path_search_engine": "reverse_se_gsm",
                    "path_search_backend": str(extra.get("backend") or "pygsm"),
                    "path_candidate_only": True,
                    "validated_ts": False,
                    "gsm_failure_type": str(result.failure_type or "gsm_failed"),
                    "path_manifest": extra.get("path_manifest"),
                    "gradient_calls": extra.get("gradient_calls"),
                    "gradient_calls_source": extra.get("gradient_calls_source"),
                    "gsm_wall_seconds": extra.get("wall_seconds"),
                    "drive_coordinates": [
                        list(item) for item in driving_coordinates
                    ],
                },
                charge=charge,
                multiplicity=1,
            )
            for key, name in (
                ("path_manifest", "path_manifest.json"),
                ("path_xyz", "path.xyz"),
                ("gsm_log", "gsm.log"),
            ):
                value = extra.get(key)
                if value and Path(str(value)).is_file():
                    failed.extra_files[name] = Path(str(value))
            return failed
        return self._publish_se_gsm_outcome(
            obligation,
            result,
            driving_coordinates,
            charge=charge,
        )

    def _reverse_driving_coordinates(
        self,
        step: Mapping[str, Any],
        molecule: "Chem.Mol",
        map_to_xyz: Mapping[int, int],
        product_coords: Sequence[Sequence[float]],
    ) -> list[tuple[str, int, int]]:
        """Map forward graph edits to pyGSM's reverse 1-based coordinates."""

        rdkit_by_map = {
            atom.GetAtomMapNum(): atom.GetIdx()
            for atom in molecule.GetAtoms()
            if atom.GetAtomMapNum()
        }
        driving: list[tuple[str, int, int]] = []
        seen: set[tuple[int, int]] = set()
        for edit in step.get("bond_edits") or []:
            if not isinstance(edit, Mapping):
                continue
            operation = str(edit.get("op") or "").strip().lower()
            if operation == "change_order":
                # Electronic bond-order change, not a geometric operation; GFN2
                # determines it electronically within the string relaxation.
                continue
            if operation not in {"form", "break"}:
                raise PathSearchError(
                    "gsm_unsupported_bond_edit",
                    f"unsupported bond edit {operation!r}",
                )
            try:
                first, second = int(edit.get("a")), int(edit.get("b"))
            except (TypeError, ValueError) as exc:
                raise PathSearchError("gsm_invalid_bond_edit", f"invalid atom pair in {edit!r}") from exc
            if (
                first == second
                or first not in map_to_xyz
                or second not in map_to_xyz
                or first not in rdkit_by_map
                or second not in rdkit_by_map
            ):
                raise PathSearchError(
                    "gsm_unmapped_driving_bond",
                    f"bond edit {first}-{second} cannot be resolved to an XYZ index",
                )
            left, right = sorted((map_to_xyz[first] + 1, map_to_xyz[second] + 1))
            if (left, right) in seen:
                raise PathSearchError(
                    "gsm_duplicate_driving_bond",
                    f"duplicate driving coordinate {left}-{right}",
                )
            seen.add((left, right))
            reverse = "BREAK" if operation == "form" else "ADD"
            bond = molecule.GetBondBetweenAtoms(rdkit_by_map[first], rdkit_by_map[second])
            if (reverse == "BREAK") != (bond is not None):
                raise PathSearchError(
                    "gsm_drive_contradicts_product",
                    f"reverse {reverse} {left}-{right} contradicts the product graph",
                )
            if reverse == "BREAK" and _distance(
                product_coords[left - 1], product_coords[right - 1]
            ) > 2.5:
                raise PathSearchError(
                    "gsm_product_bond_already_stretched",
                    f"product bond {left}-{right} is already beyond 2.5 A",
                )
            driving.append((reverse, left, right))
        if not driving:
            raise PathSearchError(
                "gsm_no_geometric_driving_coordinate",
                "the step has no form/break edit to drive the reverse search",
            )
        return driving

    def _publish_se_gsm_outcome(
        self,
        obligation: Mapping[str, Any],
        result: Any,
        driving_coordinates: Sequence[tuple[str, int, int]],
        *,
        charge: int,
    ) -> JobOutcome:
        """Publish the GSM TS candidate and keep the path for OptTS fallback."""

        extra = dict(result.extra or {})
        step_id = str(obligation.get("step_id") or "")
        directory = self._attempt_directory(obligation)
        directory.mkdir(parents=True, exist_ok=True)
        seed_source = Path(str(extra.get("ts_seed") or ""))
        if not seed_source.is_file():
            return JobOutcome(
                status="failed",
                job_type="path_scan",
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
                input_geometry=Path(result.input_xyz) if result.input_xyz else None,
                output_file=Path(result.output_file) if result.output_file else None,
                error="pyGSM completed without a usable TSnode_0.xyz",
                evidence={
                    "path_search_engine": "reverse_se_gsm",
                    "path_search_backend": str(extra.get("backend") or "pygsm"),
                    "validated_ts": False,
                    "path_manifest": extra.get("path_manifest"),
                },
                charge=charge,
                multiplicity=1,
            )
        seed_copy = directory / "ts_seed.xyz"
        shutil.copyfile(seed_source, seed_copy)
        # pyGSM writes the path product -> reactant; V5's OptTS fallback and the
        # descriptor convention both run reactant -> product, so reverse it.
        raw_frames = [
            Path(str(item))
            for item in extra.get("path_frames") or []
            if str(item) and Path(str(item)).is_file()
        ]
        frames: list[Path] = []
        for index, frame in enumerate(reversed(raw_frames)):
            # ``path.000.xyz`` matches the executor's scan-frame discovery
            # (``_SCAN_FRAME_RE``); ``path_000.xyz`` did not and silently
            # disabled the resumed OptTS frame sweep.
            destination = directory / f"path.{index:03d}.xyz"
            shutil.copyfile(frame, destination)
            frames.append(destination)
        peak_index = self._closest_path_frame_index(
            seed_copy, frames, driving_coordinates
        )
        outcome = JobOutcome(
            status="done",
            job_type="path_scan",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=Path(result.input_xyz) if result.input_xyz else None,
            result_geometry=seed_copy,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=result.energy_hartree,
            converged=True,
            error=None,
            charge=charge,
            multiplicity=1,
        )
        for key, name in (
            ("path_xyz", "path.xyz"),
            ("path_manifest", "path_manifest.json"),
        ):
            value = extra.get(key)
            if value and Path(str(value)).is_file():
                outcome.extra_files[name] = Path(str(value))
        isomers = Path(result.input_xyz).parent / "isomers.txt"
        if isomers.is_file():
            outcome.extra_files["isomers.txt"] = isomers
        selection_mode = "reverse_se_gsm_ci_node"
        evidence = {
            "scan_kind": "reverse_single_ended_gsm",
            "path_search_engine": "reverse_se_gsm",
            "path_search_backend": str(extra.get("backend") or "pygsm"),
            "path_search_actual": "reverse_se_gsm",
            "engine_actual": "pygsm",
            "path_direction": "product_to_reactants",
            "path_candidate_only": True,
            "initial_guess_only": True,
            "validated_ts": False,
            "validation_status": str(extra.get("validation_status") or "candidate_only"),
            # pyGSM can exit 0 without reporting convergence; never upgrade
            # "no signal" to "converged".
            "convergence_status": str(extra.get("convergence_status") or "not_reported"),
            "path_manifest": str(extra.get("path_manifest") or ""),
            "path_nodes": extra.get("path_nodes"),
            "path_frames": len(frames),
            "path_start_geometry": str(result.input_xyz) if result.input_xyz else None,
            "path_product_sha256": extra.get("product_sha256"),
            "charge": charge,
            "multiplicity": 1,
            "gsm_drive_distances": extra.get("drive_distances"),
            "drive_coordinates": [list(item) for item in driving_coordinates],
            "gradient_calls": extra.get("gradient_calls"),
            "gradient_calls_source": extra.get("gradient_calls_source"),
            "gsm_wall_seconds": extra.get("wall_seconds"),
            "gsm_executable": extra.get("executable"),
            "gsm_executable_sha256": extra.get("executable_sha256"),
            "scan_frames": len(frames),
            "scan_peak_index": peak_index,
            "ts_seed": {
                "policy": "gsm_climbing_image",
                "selection_mode": selection_mode,
                "frame_index": peak_index,
                "geometry": str(seed_copy),
            },
            "ts_seed_frame_index": peak_index,
            "ts_seed_selection_mode": selection_mode,
            "ts_seed_policy": "gsm_climbing_image",
            "ts_seed_fallback_reason": None,
        }
        outcome.evidence.update(evidence)
        if step_id:
            self.scan_frames[step_id] = list(frames)
            self.scan_evidence[step_id] = dict(evidence)
            self.path_search_actual[step_id] = "pygsm"
            self.outputs_by_key[("ts", step_id)] = seed_copy
        self.outputs_by_obligation[str(obligation["obligation_id"])] = seed_copy
        return outcome

    def _closest_path_frame_index(
        self,
        seed_path: Path,
        frames: Sequence[Path],
        driving_coordinates: Sequence[tuple[str, int, int]],
    ) -> int | None:
        """Index of the string node closest to the CI TS by driving distances.

        Orientation-independent (no superposition): the metric compares the
        forming/broken bond lengths only, which is exactly what the OptTS
        fallback sweeps.  Returns ``None`` when the comparison is impossible.
        """

        if not frames or not driving_coordinates:
            return None
        try:
            _, seed_coords = _read_xyz(Path(seed_path))
        except (OSError, ValueError, IndexError):
            return None
        best: tuple[float, int] | None = None
        for index, frame in enumerate(frames):
            try:
                _, coords = _read_xyz(Path(frame))
            except (OSError, ValueError, IndexError):
                continue
            if len(coords) != len(seed_coords):
                continue
            score = 0.0
            for _operation, first, second in driving_coordinates:
                score += abs(
                    _distance(seed_coords[first - 1], seed_coords[second - 1])
                    - _distance(coords[first - 1], coords[second - 1])
                )
            if best is None or score < best[0]:
                best = (score, index)
        return None if best is None else best[1]

    def _run_conformer_generate(self, obligation: Mapping[str, Any]) -> JobOutcome:
        """Conformer generation only; never starts xTB/ORCA optimisation.

        The engine is config-driven: AvgFlow 64M on a GPU node or CREST GFN-FF
        on a CPU node.  Both must produce the same four-file exchange contract
        (``raw.xyz`` / ``accepted.xyz`` / ``stereo.jsonl`` /
        ``generation_manifest.json``) before this returns ``done``.
        """

        from rph_core.v5.planning.conformer import generate as generate_module

        directory = self._attempt_directory(obligation)
        directory.mkdir(parents=True, exist_ok=True)
        options = _job_options(obligation)
        engine = str(options.get("engine") or obligation.get("engine") or "avgflow")
        species_id = str(obligation.get("species_id") or "")
        species = self.species_by_id.get(species_id) or {}
        try:
            payload = generate_module.run_conformer_generation(
                species=dict(species),
                obligation=dict(obligation),
                options=options,
                directory=directory,
                config=self.config,
                # The run-time resource plan (``--resources`` / LSF slots) must
                # reach the sampler: reading the config default instead made a
                # 10-slot job launch a 20-thread CREST search.
                resources=dict(self.resources),
            )
        except generate_module.GenerationError as exc:
            # Low-yield / OOM failures still leave raw/accepted/manifest
            # diagnostics in the job directory; preserve them on the failed
            # asset instead of reducing the failure to a bare message.
            failed = JobOutcome(
                status="failed",
                job_type="conformer_generate",
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
                error=str(exc),
            )
            for name in ("raw.xyz", "accepted.xyz", "stereo.jsonl", "generation_manifest.json"):
                candidate = directory / name
                if candidate.is_file():
                    failed.extra_files[name] = candidate
            if (directory / "raw.xyz").is_file():
                failed.result_geometry = directory / "raw.xyz"
            log_candidates = [directory / "avgflow.log", directory / "crest.out"]
            # CREST runs live in a per-attempt directory; expose the newest log.
            log_candidates.extend(
                sorted(directory.glob("crest/attempt_*/crest.out"), reverse=True)
            )
            log_candidates.append(directory / "crest" / "crest.out")
            for log_candidate in log_candidates:
                if log_candidate.is_file():
                    failed.output_file = log_candidate
                    break
            failed.evidence["failure_type"] = str(
                getattr(exc, "failure_type", "") or "conformer_generate_failed"
            )
            failed.evidence["generator_error"] = dict(getattr(exc, "extra", {}) or {})
            return failed
        raw_xyz = Path(str(payload["raw_xyz"]))
        accepted_value = payload.get("accepted_xyz")
        accepted_xyz = Path(str(accepted_value)) if accepted_value else None
        stereo_value = payload.get("stereo_jsonl")
        stereo_jsonl = Path(str(stereo_value)) if stereo_value else None
        manifest = Path(str(payload["generation_manifest"]))
        log_path = payload.get("log")
        outcome = JobOutcome(
            status="done",
            job_type="conformer_generate",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=None,
            result_geometry=raw_xyz,
            output_file=Path(str(log_path)) if log_path else None,
            converged=True,
            **_outcome_identity(obligation),
        )
        outcome.extra_files["generation_manifest.json"] = manifest
        if accepted_xyz is not None and accepted_xyz.is_file():
            outcome.extra_files["accepted.xyz"] = accepted_xyz
        if stereo_jsonl is not None and stereo_jsonl.is_file():
            outcome.extra_files["stereo.jsonl"] = stereo_jsonl
        generator_evidence = dict(payload.get("evidence") or {})
        # The engine label must follow the job spec: a CREST GFN-FF asset that
        # reports "avgflow 64M" would be a provenance lie in the F2 chain.
        outcome.evidence["engine_actual"] = str(
            generator_evidence.get("engine_actual")
            or generator_evidence.get("engine")
            or engine
        )
        outcome.evidence["generator"] = generator_evidence
        outcome.evidence["n_frames"] = int(payload.get("n_frames") or 0)
        outcome.evidence["n_accepted"] = int(payload.get("n_accepted") or 0)
        outcome.evidence["target_accepted"] = int(payload.get("target_accepted") or 0)
        outcome.evidence["reused"] = bool(payload.get("reused"))
        if payload.get("raw_sha256"):
            outcome.evidence["raw_sha256"] = payload["raw_sha256"]
        if payload.get("accepted_sha256"):
            outcome.evidence["accepted_sha256"] = payload["accepted_sha256"]
        self.outputs_by_obligation[str(obligation["obligation_id"])] = raw_xyz
        if accepted_xyz is not None and accepted_xyz.is_file():
            self.accepted_by_obligation[str(obligation["obligation_id"])] = accepted_xyz
        return outcome

    def _run_conformer_search(self, obligation: Mapping[str, Any]) -> JobOutcome:
        """CPU job: consume the generation seed bank and build the F2 ensemble.

        The input is resolved from the declared dependency cache *only*.  A
        missing upstream raw file fails loudly instead of falling back to the
        species' single RDKit embedding -- an ensemble built on one starting
        structure would silently poison F2 with the wrong chemistry.  The
        generation engine (AvgFlow GPU or CREST GFN-FF CPU) is transparent
        here: ``accepted.xyz`` + ``generation_manifest.json`` are the only
        handoff.
        """

        from rph_core.utils import qc_jobs  # local import: optional dependency

        if not obligation.get("depends_on"):
            # A single-job L4 plan (CREST / AvgFlow generation folded into one
            # conformer_search job) declares no upstream seed bank and runs the
            # conformer engine itself.  The two-job plan always declares the
            # conformer_generate dependency and takes the seed-bank path below.
            return self._run_conformer_search_crest(obligation)

        dependency_ids = [str(item) for item in obligation.get("depends_on") or []]
        raw_ensemble: Path | None = None
        accepted_ensemble: Path | None = None
        for dependency in dependency_ids:
            accepted = self.accepted_by_obligation.get(dependency)
            if accepted is not None and Path(accepted).is_file():
                accepted_ensemble = Path(accepted)
            candidate = self.outputs_by_obligation.get(dependency)
            if candidate is not None and Path(candidate).is_file():
                raw_ensemble = Path(candidate)
            if accepted_ensemble is not None:
                break
        if accepted_ensemble is not None:
            search_input = accepted_ensemble
            stereo_filtered = True
        elif raw_ensemble is not None:
            manifest_candidate = raw_ensemble.parent / "generation_manifest.json"
            try:
                manifest_data = (
                    json.loads(manifest_candidate.read_text(encoding="utf-8"))
                    if manifest_candidate.is_file()
                    else {}
                )
            except (OSError, ValueError):
                manifest_data = {}
            if bool(manifest_data.get("stereo_filtered")) or int(
                manifest_data.get("target_accepted") or 0
            ) > 0:
                raise ExecutionError(
                    "conformer_generate accepted.xyz is missing for a new-style "
                    "GPU asset; refusing to fall back to raw frames without the "
                    "GPU stereo gate"
                )
            search_input = raw_ensemble
            stereo_filtered = False
        else:
            raise ExecutionError(
                "conformer_generate raw ensemble is missing; refusing to "
                "fall back to a single RDKit embedding (expected dependency: "
                f"{dependency_ids or ['<none declared>']})"
            )
        manifest_path = search_input.parent / "generation_manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            hash_key = "accepted_sha256" if stereo_filtered else "raw_sha256"
            expected_sha = str(manifest.get(hash_key) or "")
            if expected_sha:
                actual_sha = contracts.sha256_file(search_input)
                if actual_sha.lower() != str(expected_sha).split(":", 1)[-1].lower():
                    raise ExecutionError(
                        "conformer_generate input hash mismatch: "
                        f"{actual_sha} != {expected_sha}; the seed bank was replaced "
                        "after the generation job completed"
                    )
        directory = self._attempt_directory(obligation)
        directory.mkdir(parents=True, exist_ok=True)
        options = _job_options(obligation)
        species_id = str(obligation.get("species_id") or "")
        species = self.species_by_id.get(species_id) or {}
        result = qc_jobs.run_conformer_search(
            species=dict(species),
            raw_ensemble=search_input,
            obligation=dict(obligation),
            options=options,
            directory=directory,
            config=self.config,
            resources=dict(self.resources),
            prefiltered=stereo_filtered,
        )
        if result.status != "complete":
            raise ExecutionError(result.error or "conformer search failed")
        payload = dict(result.extra or {})
        geometry_path = Path(str(payload["best_conformer"]))
        # The seed bank is this job's real input.  It is recorded so rule A3 can
        # fingerprint exactly what the runner previews before dispatch; the
        # asset builder hashes it without copying the multi-frame file into
        # ``assets/`` (the upstream generation qc_asset stays the authoritative
        # raw copy, and F2 reads the ensemble files attached below).
        outcome = JobOutcome(
            status="done",
            job_type="conformer_search",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=search_input,
            result_geometry=geometry_path,
            output_file=Path(str(payload["log"])) if payload.get("log") else None,
            converged=True,
            **_outcome_identity(obligation),
        )
        outcome.evidence.update(dict(payload.get("evidence") or {}))
        for key in (
            "conformers_xyz",
            "conformers_energies",
            "thermo_json",
            "candidates_xyz",
            "candidates_energies",
            "basins",
            "stereo_jsonl",
            "energies_jsonl",
            "accepted_xyz",
        ):
            raw_path = payload.get(key)
            if raw_path is None:
                continue
            path = Path(str(raw_path))
            if path.is_file():
                outcome.extra_files[path.name] = path
        self.outputs_by_obligation[str(obligation["obligation_id"])] = geometry_path
        if species_id:
            self.outputs_by_key[("species", species_id)] = geometry_path
        return outcome

    def _run_conformer_search_crest(self, obligation: Mapping[str, Any]) -> JobOutcome:
        """Single-job L4 path: run CREST and declare the whole ensemble (rule A2).

        Kept beside the two-job seed-bank path because both plan shapes are
        supported: the historical CREST plan folds generation and relaxation
        into one ``conformer_search`` obligation, while the current default plan
        separates ``conformer_generate`` from the CPU search.
        """

        from rph_core.utils.qc_interface import CRESTInterface  # local import: optional dependency

        base = self._input_for(obligation)
        directory = self._attempt_directory(obligation)
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
        options = _job_options(obligation)
        crest_solvent = str(options.get("solvent") or "").strip() or None
        runner = CRESTInterface(
            gfn_level=2,
            solvent=crest_solvent,
            nproc=int(self.resources.get("total_cores") or 1),
            config=dict(self.config),
            energy_window_kcal=options.get("energy_window_kcal"),
        )
        ensemble = runner.run_conformer_search(base, directory)
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        # CREST writes crest_conformers.xyz sorted by energy (lowest first).
        lines = Path(ensemble).read_text(encoding="utf-8").splitlines()
        best: list[str] = []
        if lines:
            count = int(lines[0])
            best = lines[: 2 + count]
        if not best:
            raise ExecutionError("CREST produced no conformers")
        geometry_path = geometry_module.write_xyz(
            "\n".join(best) + "\n", directory / "best_conformer.xyz"
        )
        outcome = JobOutcome(
            status="done",
            job_type="conformer_search",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=geometry_path,
            output_file=Path(ensemble),
            converged=True,
            input_deck=deck,
            job_directory=directory,
            terminated_normally=True,
            engine_status="complete",
            **_outcome_identity(obligation),
        )
        outcome.evidence.update(
            {
                "conformer_source": "crest_conformers.xyz (lowest-energy frame)",
                "engine": "crest",
                "input_deck_source": deck_source,
            }
        )
        # Declare the full ensemble CREST actually wrote so downstream consumers
        # (F2) can read every conformer instead of only the best frame.  CREST
        # may return crest_best.xyz (one frame) while writing the full ensemble
        # beside it, so prefer the real multi-frame file.
        ensemble_path = directory / "crest_conformers.xyz"
        if not ensemble_path.is_file():
            ensemble_path = Path(ensemble)
        energies_path = directory / "crest.energies"
        if outcome.energy_hartree is None and energies_path.is_file():
            # CREST writes one GFN2-xTB energy per conformer (Eh); the lowest is
            # the ensemble reference energy.
            try:
                values = [float(token) for token in energies_path.read_text().split()]
            except (OSError, ValueError):
                values = []
            if values:
                outcome.energy_hartree = min(values)
        outcome.evidence["conformer_ensemble"] = {
            "geometry_file": _run_relative(self.run_dir, ensemble_path),
            "energy_file": (
                _run_relative(self.run_dir, energies_path)
                if energies_path.is_file()
                else None
            ),
            "energy_method": "GFN2-xTB",
            "n_conformers": _count_xyz_frames(ensemble_path),
        }
        if ensemble_path.is_file():
            outcome.extra_files["conformer_ensemble.xyz"] = ensemble_path
        if energies_path.is_file():
            outcome.extra_files["conformer_energies.dat"] = energies_path
        self.outputs_by_obligation[str(obligation["obligation_id"])] = geometry_path
        species_id = str(obligation.get("species_id") or "")
        if species_id:
            self.outputs_by_key[("species", species_id)] = geometry_path
        return outcome

    def _run_irc(self, obligation: Mapping[str, Any]) -> JobOutcome:
        # IRC does not go through ``_qc_spec`` (it renders an ``IRCJobSpec``), so
        # it resolves the identity explicitly here as well as at the execute()
        # gate -- rule A4 covers every handler.
        charge, multiplicity = _resolved_identity(obligation)
        base = self._input_for(obligation)
        step_id = str(obligation.get("step_id") or "")
        ts_output = self.ts_output_files.get(step_id)
        directory = self._attempt_directory(obligation)
        options = _job_options(obligation)
        # Reuse the TS Hessian: IRC with ``InitHess read`` and no filename
        # aborts (documented ORCA behaviour), and recomputing an analytic
        # Hessian costs ~20 min.  When the TS job preserved no ``.hess`` this
        # must fall back to ``calc_anfreq`` -- never render ``InitHess read``
        # without a Hess_Filename (``_render_irc_block`` also hard-fails).
        hessian_name: str | None = None
        if ts_output is not None:
            candidate = Path(ts_output).with_suffix(".hess")
            if candidate.is_file():
                directory.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(candidate, directory / "init.hess")
                hessian_name = "init.hess"
        spec = IRCJobSpec(
            direction="both",
            max_iter=int(options.get("max_iter") or 50),
            method=_normalize_method(options.get("method") or ""),
            basis=str(options.get("basis") or ""),
            init_hessian="read" if hessian_name else "calc_anfreq",
            hessian_filename=hessian_name,
        )
        irc_solvent, irc_solvent_model = _solvent_options(obligation)
        result = qc_jobs.run_irc(
            spec,
            base,
            directory,
            self.config,
            charge=charge,
            spin=multiplicity,
            # ``""`` = gas phase: without this the IRC interface inherits the V4
            # low-level solvation profile and silently re-solvates the run.
            solvent=irc_solvent,
            solvent_model=irc_solvent_model,
        )
        extra = result.extra or {}
        endpoint_a = Path(extra["endpoint_a_xyz"]) if extra.get("endpoint_a_xyz") else None
        endpoint_b = Path(extra["endpoint_b_xyz"]) if extra.get("endpoint_b_xyz") else None
        source_names: dict[str, str] = {}
        raw_sources = extra.get("endpoint_sources")
        if isinstance(raw_sources, Mapping):
            source_names = {
                str(key): str(value) for key, value in raw_sources.items() if value
            }
        endpoints = self._identify_endpoints(
            endpoint_a,
            endpoint_b,
            step_id,
            charge=charge,
            source_names=source_names,
        )
        forward = endpoints.get("forward")
        reverse = endpoints.get("reverse")
        endpoint_ok = bool(
            result.status == "complete" and forward and reverse and forward != reverse
        )
        identity_ok = bool(endpoints.get("identity_ok"))
        ok = endpoint_ok and identity_ok
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type="irc",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=last_scf_energy(result.output_file),
            converged=True,
            orca_version=result.orca_version,
            error=result.error or (None if ok else "IRC endpoints could not be assigned to the step species"),
            **_outcome_identity(obligation),
        )
        outcome.evidence["irc_endpoints"] = endpoints
        outcome.evidence["endpoint_ok"] = endpoint_ok
        outcome.evidence["identity_ok"] = identity_ok
        outcome.evidence["endpoint_files"] = {
            "forward": endpoints.get("forward_file"),
            "reverse": endpoints.get("reverse_file"),
        }
        if result.output_file:
            outcome.evidence["irc_attempt"] = Path(result.output_file).name
        label_paths = {"a": endpoint_a, "b": endpoint_b}
        forward_label = endpoints.get("forward_label")
        reverse_label = endpoints.get("reverse_label")
        if forward_label in label_paths and label_paths[forward_label] is not None:
            outcome.extra_files["endpoint_forward.xyz"] = label_paths[forward_label]
        if reverse_label in label_paths and label_paths[reverse_label] is not None:
            outcome.extra_files["endpoint_reverse.xyz"] = label_paths[reverse_label]
        outcome.extra_files["endpoint_a.xyz"] = endpoint_a
        outcome.extra_files["endpoint_b.xyz"] = endpoint_b
        if outcome.status == "done":
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _identify_endpoints(
        self,
        endpoint_a: Path | None,
        endpoint_b: Path | None,
        step_id: str,
        *,
        charge: int,
        source_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        return identify_irc_endpoints(
            self.graph,
            step_id,
            endpoint_a,
            endpoint_b,
            charge=charge,
            source_names=source_names,
        )


def _species_smiles(species: Mapping[str, Any]) -> str:
    return str(species.get("canonical_smiles") or species.get("smiles") or "").strip()


def _flat_smiles(smiles: str) -> str | None:
    if not smiles:
        return None
    molecule = Chem.MolFromSmiles(smiles)
    return None if molecule is None else Chem.MolToSmiles(molecule, isomericSmiles=False)


def _skeleton_signature(smiles: str | None) -> str | None:
    """Element-labelled heavy-atom connectivity, ignoring bond orders/charges.

    IRC endpoint perception can pick a different resonance form for the same
    species (row_003's nitrone came back as ``C-[O+]``/``N-[O-]`` instead of
    ``C=[N+]([O-])``), which defeats both the isomeric and the non-isomeric
    SMILES comparison even though the IRC connected the right minima.  This
    weaker Weisfeiler-Lehman signature lets the endpoint be assigned to the
    species with the same heavy-atom skeleton; it is always recorded explicitly
    as ``match_kind="skeleton"``.
    """

    molecule = Chem.MolFromSmiles(str(smiles or ""))
    if molecule is None or molecule.GetNumAtoms() == 0:
        return None
    molecule = Chem.RemoveHs(molecule)
    labels = [atom.GetSymbol() for atom in molecule.GetAtoms()]
    for _ in range(3):
        labels = [
            f"{labels[atom.GetIdx()]}("
            + ",".join(sorted(labels[n.GetIdx()] for n in atom.GetNeighbors()))
            + ")"
            for atom in molecule.GetAtoms()
        ]
    return "|".join(sorted(labels))


def _combined_side_smiles(
    species_ids: Sequence[str],
    species: Mapping[str, Mapping[str, Any]],
    *,
    isomeric: bool,
) -> str | None:
    """Canonical SMILES of a multi-species side (e.g. both [3+2] reactants).

    The IRC reverse endpoint of a bimolecular step is the non-covalent complex
    of the reactants, so it can never match a single species.  Comparing the
    perceived multi-fragment structure with the dot-joined side recovers the
    identity without weakening the single-species match.
    """

    fragments: list[str] = []
    for species_id in species_ids:
        canonical = _species_smiles(species.get(species_id) or {})
        if not canonical:
            continue
        fragments.append(canonical)
    if len(fragments) < 2:
        return None
    molecule = Chem.MolFromSmiles(".".join(fragments))
    if molecule is None:
        return None
    return Chem.MolToSmiles(molecule, isomericSmiles=isomeric)


def _match_endpoint_identity(
    perceived: str,
    perceived_flat: str | None,
    species_ids: Sequence[str],
    species: Mapping[str, Mapping[str, Any]],
    *,
    perceived_skeleton: str | None = None,
    allow_skeleton: bool = True,
) -> tuple[str | None, str | None]:
    """Match one perceived endpoint against a side's species.

    Returns ``(species_id, match_kind)`` with ``match_kind``:

    * ``"isomeric"`` -- exact canonical-SMILES match;
    * ``"heavy_atom"`` -- non-isomeric heavy-atom graph match;
    * ``"skeleton"`` -- same element-labelled connectivity with bond orders and
      formal charges ignored (resonance/charge representation differences).

    Ambiguous matches (several species fit) return ``(None, None)``.
    """

    isomeric_hits: list[str] = []
    heavy_hits: list[str] = []
    skeleton_hits: list[str] = []
    for species_id in species_ids:
        canonical = _species_smiles(species.get(species_id) or {})
        if not canonical:
            continue
        if perceived == canonical:
            isomeric_hits.append(species_id)
            continue
        flat = _flat_smiles(canonical)
        if perceived_flat is not None and flat is not None and perceived_flat == flat:
            heavy_hits.append(species_id)
            continue
        if allow_skeleton and perceived_skeleton is not None:
            skeleton = _skeleton_signature(canonical)
            if skeleton is not None and skeleton == perceived_skeleton:
                skeleton_hits.append(species_id)
    if len(isomeric_hits) == 1:
        return isomeric_hits[0], "isomeric"
    if not isomeric_hits and len(heavy_hits) == 1:
        return heavy_hits[0], "heavy_atom"
    if not isomeric_hits and not heavy_hits and len(skeleton_hits) == 1:
        return skeleton_hits[0], "skeleton"
    return None, None


def identify_irc_endpoints(
    graph: Mapping[str, Any],
    step_id: str,
    endpoint_a: Path | None,
    endpoint_b: Path | None,
    *,
    charge: int = 0,
    source_names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Assign IRC endpoint geometries to the step's reactant/product species.

    The identity comparison is the heavy-atom graph perceived from the XYZ
    geometry: bond perception rarely reproduces the input SMILES' exact stereo
    descriptors, so an exact isomeric match is preferred and a non-isomeric
    heavy-atom match is accepted as a weaker, explicitly recorded ``match_kind``.
    Two endpoints that match the same side (or the same species on both sides)
    never produce a usable result.
    """

    species = {
        str(item.get("species_id")): item
        for item in graph.get("species") or []
        if isinstance(item, Mapping)
    }
    step = next(
        (
            item
            for item in graph.get("steps") or []
            if isinstance(item, Mapping) and str(item.get("step_id")) == step_id
        ),
        {},
    )
    products = [str(item) for item in step.get("products") or []]
    reactants = [str(item) for item in step.get("reactants") or []]
    names = {str(key): str(value) for key, value in (source_names or {}).items()}

    combined_sides: dict[str, dict[str, Any]] = {}
    for side_name, species_ids in (("forward", products), ("reverse", reactants)):
        if len(species_ids) < 2:
            continue
        canonical = _combined_side_smiles(species_ids, species, isomeric=True)
        flat = _combined_side_smiles(species_ids, species, isomeric=False)
        if canonical:
            combined_sides[side_name] = {
                "id": "+".join(species_ids),
                "canonical": canonical,
                "flat": flat,
            }

    identified: dict[str, Any] = {
        "forward": None,
        "reverse": None,
        "identity_ok": False,
        "forward_file": None,
        "reverse_file": None,
        "forward_match": None,
        "reverse_match": None,
        "forward_label": None,
        "reverse_label": None,
        "match_kind": None,
        "ambiguous": [],
    }
    for label, path in (("a", endpoint_a), ("b", endpoint_b)):
        if path is None or not Path(path).is_file():
            continue
        try:
            molecule = Chem.MolFromXYZFile(str(path))
            if molecule is None:
                raise ValueError(f"RDKit could not read endpoint geometry {path}")
            rdDetermineBonds.DetermineBonds(molecule, charge=int(charge))
            heavy = Chem.RemoveHs(molecule)
            perceived = Chem.MolToSmiles(heavy)
            perceived_flat = Chem.MolToSmiles(heavy, isomericSmiles=False)
            perceived_skeleton = _skeleton_signature(perceived)
        except Exception as exc:  # noqa: BLE001 - an unreadable endpoint is not a crash
            logger.warning("could not perceive IRC endpoint %s: %s", path, exc)
            identified["ambiguous"].append(
                {"label": label, "file": names.get(label), "error": str(exc)}
            )
            continue
        # Strong matches first: a skeleton-only match must never steal an
        # endpoint from the side that identifies it exactly (ethanol's skeleton
        # is also acetaldehyde's, so the weak pass would otherwise misassign the
        # reverse endpoint to the product).
        matched_id = None
        match_kind = None
        side = "forward"
        for allow_skeleton in (False, True):
            matched_id, match_kind = _match_endpoint_identity(
                perceived,
                perceived_flat,
                products,
                species,
                perceived_skeleton=perceived_skeleton,
                allow_skeleton=allow_skeleton,
            )
            side = "forward"
            if matched_id is None:
                matched_id, match_kind = _match_endpoint_identity(
                    perceived,
                    perceived_flat,
                    reactants,
                    species,
                    perceived_skeleton=perceived_skeleton,
                    allow_skeleton=allow_skeleton,
                )
                side = "reverse"
            if matched_id is None and not allow_skeleton:
                # A multi-reactant step's IRC endpoint is the reactant
                # complex: match the perceived multi-fragment structure
                # against the dot-joined side before giving up.
                for side_name in ("forward", "reverse"):
                    combined = combined_sides.get(side_name)
                    if not combined:
                        continue
                    if perceived == combined["canonical"]:
                        matched_id, match_kind = combined["id"], "complex"
                        side = side_name
                        break
                    if (
                        perceived_flat is not None
                        and combined.get("flat") is not None
                        and perceived_flat == combined["flat"]
                    ):
                        matched_id, match_kind = combined["id"], "complex_heavy"
                        side = side_name
                        break
            if matched_id is not None:
                break
        if matched_id is None:
            continue
        if identified[side] is not None:
            identified["ambiguous"].append(
                {
                    "label": label,
                    "file": names.get(label),
                    "matched": matched_id,
                    "note": f"second {side} match",
                }
            )
            continue
        identified[side] = matched_id
        identified[f"{side}_file"] = names.get(label)
        identified[f"{side}_match"] = match_kind
        identified[f"{side}_label"] = label

    forward = identified["forward"]
    reverse = identified["reverse"]
    identity_ok = bool(forward and reverse and forward != reverse)
    identified["identity_ok"] = identity_ok
    if identity_ok:
        kinds = (identified["forward_match"], identified["reverse_match"])
        if any(str(kind or "").startswith("complex") for kind in kinds):
            identified["match_kind"] = "complex"
        elif all(kind == "isomeric" for kind in kinds):
            identified["match_kind"] = "isomeric"
        elif all(kind in {"isomeric", "heavy_atom"} for kind in kinds):
            identified["match_kind"] = "heavy_atom"
        else:
            identified["match_kind"] = "skeleton"
    return identified



def _energy_reference(options: Mapping[str, Any]) -> str:
    """Describe the electronic-energy reference from the job's own options.

    The reference is a property of the *route*, not of the stage: a run without
    a solvent is gas phase, and the solvent model/solvent name come from config
    (``v5.levels.*.jobs.*``).  Hardcoding ``cpcm(acetone)`` here would mislabel
    every gas-phase and every other-solvent run.
    """

    solvent = str(options.get("solvent") or "").strip()
    if not solvent or solvent.upper() == "NONE":
        return "gas"
    model = str(options.get("solvent_model") or "").strip()
    model = model or "implicit"
    return f"{model.lower()}({solvent.lower()})"


def _engine_version_label(
    obligation: Mapping[str, Any],
    outcome: Any,
    options: Mapping[str, Any],
) -> str | None:
    """Version label of the engine that actually produced the asset.

    The observed version is authoritative whenever the engine printed one.  An
    ORCA job that printed nothing stays ``None`` -- never the historical
    ``"6.1.1"`` fallback.  A non-ORCA engine (AvgFlow/CREST/ETKDG) has no
    version banner at all, so its configured build label is the honest value.
    """

    observed = str(getattr(outcome, "orca_version", "") or "").strip()
    if observed:
        return observed
    engine = str(options.get("engine") or obligation.get("engine") or "orca").strip().lower()
    if engine in {"orca", "gaussian", "g16"}:
        return None
    configured = str(obligation.get("engine_version") or "").strip()
    return configured or None


def _asset_atom_order_ref(
    graph: Mapping[str, Any] | None, obligation: Mapping[str, Any]
) -> str:
    """Return a deterministic reference to the atom order of the input geometry.

    Rule A2 requires ``atom_order_ref`` so a consumer can tell which atom order
    a geometry/energy pair is expressed in.  V5 keeps the mapped SMILES order
    (map number -> XYZ index); the reference hashes the declaration that fixes
    it -- the species' mapped SMILES or the step's reactant composition.
    """

    graph = graph or {}
    species = {
        str(item.get("species_id")): item
        for item in graph.get("species") or []
        if isinstance(item, Mapping)
    }
    steps = {
        str(item.get("step_id")): item
        for item in graph.get("steps") or []
        if isinstance(item, Mapping)
    }
    species_id = str(obligation.get("species_id") or "")
    step_id = str(obligation.get("step_id") or "")
    payload: dict[str, Any] = {"schema_version": "atom_order_ref.v1"}
    if species_id and species_id in species:
        payload["species"] = {
            "species_id": species_id,
            "mapped_smiles": str(species[species_id].get("mapped_smiles") or ""),
        }
    elif step_id and step_id in steps:
        reactant_ids = [str(item) for item in steps[step_id].get("reactants") or []]
        payload["step"] = {
            "step_id": step_id,
            "mapped_smiles": [
                str((species.get(reactant_id) or {}).get("mapped_smiles") or "")
                for reactant_id in reactant_ids
            ],
        }
    else:
        payload["obligation_id"] = str(obligation.get("obligation_id") or "")
    return "sha256:" + contracts.hash_json(payload)


def real_energy_payload(
    obligation: Mapping[str, Any],
    energy_hartree: float | None,
    options: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Build the rule-A2 energy record of a real asset.

    The A2 triple ``kind``/``reference``/``ensemble_scope`` tells downstream
    consumers what the number is; the legacy ``method``/``basis``/``hartree``
    keys are kept so the existing F reader keeps working until R3-5 moves to the
    new fields.  This function labels a computed electronic energy -- it never
    decides whether the value is scientifically usable (G-1).
    """

    if energy_hartree is None:
        return None
    job_type = str(obligation.get("job_type") or "")
    return {
        "value": float(energy_hartree),
        "unit": contracts.UNITS["energy_hartree"],
        "kind": "electronic_energy",
        "model_profile_ref": str(
            obligation.get("profile_id") or obligation.get("job_spec") or ""
        ),
        "reference": _energy_reference(options),
        "ensemble_scope": (
            "conformer_ensemble" if job_type == "conformer_search" else "single_conformer"
        ),
        "method": _normalize_method(str(options.get("method") or "")),
        "basis": options.get("basis") or None,
        "hartree": float(energy_hartree),
    }


#: Jobs whose input geometry is fingerprinted in place but never copied into the
#: asset directory.  ``conformer_search`` consumes the upstream (possibly
#: multi-frame) seed bank; the upstream generation asset owns the authoritative
#: copy, so re-copying it would double the storage of every L4 ensemble.
REFERENCE_ONLY_INPUT_JOB_TYPES = frozenset({"conformer_search"})

#: Jobs whose input is a structure declaration rather than an input XYZ file.
#: ``conformer_generate`` starts from the species' mapped SMILES, so its A2
#: input digest covers the declared deck only; every other job must capture the
#: geometry it actually consumed.
_NO_INPUT_GEOMETRY_JOB_TYPES = frozenset({"conformer_generate"})


def build_real_asset(
    *,
    obligation: Mapping[str, Any],
    graph: Mapping[str, Any],
    run_id: str,
    attempt: int,
    outcome: JobOutcome,
    out_dir: Path,
    asset_id: str,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build a ``qc_asset.v1`` entry from a real job outcome.

    Rule A2 (decision D-020): a real asset records its ``execution_mode``, the
    input/output digests, the deterministic input fingerprint, the *observed*
    engine version (``null`` when the engine printed none -- there is no
    ``"6.1.1"`` fallback), the explicit electronic state, the engine's reported
    completion record and the complete file list.  The rendered input deck is
    copied as a first-class ``input_deck`` artifact (decision D-017); when a
    handler could not capture the deck bytes the asset may not claim ``done`` --
    it is recorded as failed with an ``integrity_error`` instead.
    """

    from rph_core.v5.planning import assets as asset_module

    out_dir = Path(out_dir)
    asset_dir = out_dir / "assets" / asset_id
    asset_dir.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []
    job_type = str(obligation.get("job_type") or "")
    needs_input_geometry = job_type not in _NO_INPUT_GEOMETRY_JOB_TYPES

    def _keep(kind: str, source: Path | None, name: str, role: str) -> None:
        if source is None or not Path(source).is_file():
            return
        destination = asset_dir / name
        if Path(source).resolve() != destination.resolve():
            shutil.copyfile(source, destination)
        files.append(
            {
                "artifact_ref": f"{asset_id}:{name}",
                "kind": kind,
                "path": contracts.ensure_relative_path(
                    f"assets/{asset_id}/{name}", label=f"{asset_id}/{name}"
                ),
                "sha256": contracts.sha256_file(destination),
                "size_bytes": int(destination.stat().st_size),
                "mime_type": contracts.mime_type_for(name),
                "role": role,
            }
        )

    input_geometry = Path(outcome.input_geometry) if outcome.input_geometry else None
    if input_geometry is not None and input_geometry.is_file():
        if job_type not in REFERENCE_ONLY_INPUT_JOB_TYPES:
            _keep("input_xyz", input_geometry, "input.xyz", "input")
    input_geometry_sha = (
        contracts.sha256_file(input_geometry)
        if input_geometry is not None and input_geometry.is_file()
        else None
    )

    input_deck = Path(outcome.input_deck) if outcome.input_deck else None
    if input_deck is not None and input_deck.is_file():
        deck_suffix = input_deck.suffix.lower() or ".json"
        deck_name = "input_deck.json" if deck_suffix == ".json" else f"input{deck_suffix}"
        _keep("input_deck", input_deck, deck_name, "deck")
    input_deck_sha = (
        contracts.sha256_file(input_deck)
        if input_deck is not None and input_deck.is_file()
        else None
    )

    if job_type == "conformer_generate":
        # GPU generation carries a seed bank (raw.xyz) and its provenance
        # manifest -- not an input/output geometry pair.
        _keep("raw_xyz", outcome.result_geometry, "raw.xyz", "raw")
        _keep(
            "accepted_xyz",
            outcome.extra_files.get("accepted.xyz"),
            "accepted.xyz",
            "accepted",
        )
        _keep(
            "stereo_jsonl",
            outcome.extra_files.get("stereo.jsonl"),
            "stereo.jsonl",
            "stereo",
        )
        _keep(
            "generation_manifest",
            outcome.extra_files.get("generation_manifest.json"),
            "generation_manifest.json",
            "manifest",
        )
    elif outcome.result_geometry is not None and job_type in {
        "geometry_opt",
        "ts_opt",
        "conformer_search",
        "peb_scan",
        "path_scan",
    }:
        if job_type == "path_scan":
            # The path-search result is a *candidate* TS seed, not an optimized
            # stationary point; keep the contract role honest.
            _keep("opt_xyz", outcome.result_geometry, "ts_seed.xyz", "ts_seed")
        else:
            _keep("opt_xyz", outcome.result_geometry, "opt.xyz", "optimized")

    if outcome.output_file is not None and Path(outcome.output_file).is_file():
        output_suffix = Path(outcome.output_file).suffix.lower()
        output_name = (
            "output.out" if output_suffix in {".out", ".log", ""} else f"output{output_suffix}"
        )
        _keep("log", outcome.output_file, output_name, "log")

    for name, path in outcome.extra_files.items():
        if job_type == "conformer_generate" and name in {
            "generation_manifest.json",
            "accepted.xyz",
            "stereo.jsonl",
        }:
            continue
        if name == "path.xyz":
            _keep("path_xyz", path, "path.xyz", "path")
        elif name == "path_manifest.json":
            _keep("path_manifest", path, "path_manifest.json", "manifest")
        elif name == "gsm.log":
            continue
        else:
            kind = name.split(".")[0]
            _keep(kind, path, name, _EXTRA_FILE_ROLES.get(kind, "evidence"))

    options = _job_options(obligation)
    units = {
        "energy": contracts.UNITS["energy_hartree"],
        "distance": contracts.UNITS["distance_angstrom"],
    }
    geometry_source = outcome.result_geometry or outcome.input_geometry
    geometry_sha = (
        contracts.sha256_file(geometry_source)
        if geometry_source is not None and Path(geometry_source).is_file()
        else ""
    )
    result_geometry_sha = (
        contracts.sha256_file(outcome.result_geometry)
        if outcome.result_geometry is not None and Path(outcome.result_geometry).is_file()
        else None
    )
    input_digest = (
        "sha256:"
        + contracts.hash_json(
            {
                "input_geometry_sha256": input_geometry_sha,
                "input_deck_sha256": input_deck_sha,
            }
        )
        if input_deck_sha is not None and (input_geometry_sha is not None or not needs_input_geometry)
        else None
    )
    output_entries = sorted(
        (entry["kind"], entry["sha256"])
        for entry in files
        if entry["kind"] not in {"input_xyz", "input_deck"}
    )
    output_digest = (
        "sha256:"
        + contracts.hash_json(
            {
                "artifacts": output_entries,
                "result_geometry_sha256": result_geometry_sha,
            }
        )
        if output_entries
        else None
    )
    input_fingerprint = integrity_module.input_fingerprint(
        obligation,
        input_geometry_sha256=input_geometry_sha,
        upstream_assets=upstream_assets,
    )

    charge = outcome.charge if outcome.charge is not None else obligation.get("charge")
    multiplicity = (
        outcome.multiplicity
        if outcome.multiplicity is not None
        else obligation.get("multiplicity")
    )
    terminated = outcome.terminated_normally
    if terminated is None:
        terminated = outcome.status == "done"
    energy_hartree = outcome.energy_hartree
    n_imaginary = len(outcome.imaginary_frequencies)

    integrity_errors: list[str] = []
    if outcome.status == "done":
        if input_deck_sha is None:
            integrity_errors.append("input_deck_unavailable")
        if needs_input_geometry and input_geometry_sha is None:
            integrity_errors.append("input_geometry_unavailable")
        if input_digest is None:
            integrity_errors.append("input_digest_unavailable")
        if output_digest is None:
            integrity_errors.append("output_digest_unavailable")
        if input_fingerprint is None:
            integrity_errors.append("input_fingerprint_unavailable")
        if not isinstance(charge, int) or isinstance(charge, bool):
            integrity_errors.append("electronic_state_unresolved")
        if not isinstance(multiplicity, int) or isinstance(multiplicity, bool) or multiplicity < 1:
            integrity_errors.append("electronic_state_unresolved")
        if not terminated:
            integrity_errors.append("not_terminated")
    status = "done" if outcome.status == "done" and not integrity_errors else "failed"
    error = outcome.error
    if not error and integrity_errors:
        error = "integrity_error: " + ",".join(integrity_errors)

    try:
        natoms = (
            int(geometry_module.xyz_atom_count(geometry_source))
            if geometry_source is not None and Path(geometry_source).is_file()
            else int(obligation.get("expected_atom_count") or 0)
        )
    except Exception:
        natoms = int(obligation.get("expected_atom_count") or 0)

    evidence: dict[str, Any] = {
        "natoms": natoms,
        "atom_count": natoms,
        "converged": bool(outcome.converged),
        "synthetic": False,
        "wall_time_s": outcome.wall_time_s,
        "energy_source": (
            None
            if job_type == "conformer_generate"
            else "last FINAL SINGLE POINT ENERGY"
        ),
        "engine_status": outcome.engine_status,
        **outcome.evidence,
    }
    if outcome.frequencies_cm1:
        evidence["frequencies_cm1"] = list(outcome.frequencies_cm1)
        evidence["imaginary_frequencies_cm1"] = outcome.imaginary_frequencies
        evidence["n_imag"] = n_imaginary
    if integrity_errors:
        evidence["integrity_errors"] = list(integrity_errors)
    if outcome.status != "done" and outcome.error:
        evidence["error"] = outcome.error

    asset: dict[str, Any] = {
        "asset_id": asset_id,
        "job_key": str(obligation.get("job_key") or ""),
        "obligation_id": str(obligation.get("obligation_id") or ""),
        "attempt": int(attempt),
        "run_id": run_id,
        "species_id": obligation.get("species_id"),
        "step_id": obligation.get("step_id"),
        "pathway_id": obligation.get("pathway_id"),
        "conformer_id": obligation.get("conformer_id"),
        "profile_id": str(obligation.get("profile_id") or ""),
        "level": str(obligation.get("level") or ""),
        "job_type": job_type,
        "job_spec": str(obligation.get("job_spec") or ""),
        "job_spec_options": options,
        "role": str(obligation.get("role") or ""),
        "status": status,
        # Rule A2 / D-015: execution_mode is the authoritative real-data marker;
        # synthetic stays for the legacy reader and is derived from it.
        "execution_mode": "real",
        "synthetic": False,
        "geometry_sha256": geometry_sha,
        "geometry_ref": geometry_sha or None,
        "atom_order_ref": _asset_atom_order_ref(graph, obligation),
        "input_digest": input_digest,
        "output_digest": output_digest,
        "input_fingerprint": input_fingerprint,
        "observed_engine_version": (
            str(outcome.orca_version).strip() if outcome.orca_version else None
        ),
        "engine": str(options.get("engine") or obligation.get("engine") or "orca"),
        # The obligation knows which engine version produced this job; ORCA's
        # version only applies when ORCA actually ran.  Reporting "6.1.1" for a
        # conformer/AvgFlow asset was a provenance lie.
        "engine_version": _engine_version_label(obligation, outcome, options),
        # The primary engine and the actual method stack differ for L4:
        # conformer_search runs xTB (GFN2), and the ranking single point that
        # follows it is the one that launches ORCA (r2SCAN-3c).
        "engine_actual": str(
            evidence.get("engine_actual") or options.get("engine") or ""
        ),
        "electronic_state": {"charge": charge, "multiplicity": multiplicity},
        "engine_reported": {
            "terminated_normally": bool(terminated),
            "optimization_converged": outcome.converged,
            "n_imaginary": n_imaginary,
        },
        "units": units,
        "files": files,
        "energy": real_energy_payload(obligation, energy_hartree, options),
        "evidence": evidence,
        "error": error,
        # Same field set as a dry-run asset: the two builders disagreeing was
        # how a real IRC asset ended up with no ``created_utc`` at all.
        "created_utc": contracts.utc_now_iso(),
        "optional": bool(obligation.get("optional", False)),
        "method_label": obligation.get("label"),
        "conformer_scope": obligation.get("conformer_scope"),
        "charge": charge,
        "multiplicity": multiplicity,
    }
    return asset

__all__ = [
    "ExecutionError",
    "IDENTITY_UNRESOLVED",
    "IdentityUnresolved",
    "JobOutcome",
    "RealExecutor",
    "build_real_asset",
    "identify_irc_endpoints",
    "last_scf_energy",
    "real_energy_payload",
    "terminated_normally",
]
