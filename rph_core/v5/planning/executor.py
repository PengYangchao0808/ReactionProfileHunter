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
  pre-optimisation that produces the TS starting geometry,
  ``conformer_search`` -> the CREST runner from :mod:`rph_core.utils.qc_interface`.
* **Energy**: optimisation jobs record the **last** ``FINAL SINGLE POINT
  ENERGY`` of the output.  ``qc_jobs.run_optimization`` returns the *first* one
  (the input geometry of cycle 1), which is fine for a status flag but wrong for
  a thermodynamic value -- see the note in ``docs/v5_audit``.
* **Assets**: a real asset is built with ``synthetic: false``, real file hashes
  and real evidence.  A failed job never claims usable output.
"""

from __future__ import annotations

import logging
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
from rph_core.utils.qc_models import IRCJobSpec, QCJobSpec, SurfaceScanCoordinate, SurfaceScanSpec
from rph_core.v5 import contracts
from rph_core.v5.planning import geometry as geometry_module
from rph_core.v5.planning import integrity as integrity_module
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


def _job_options(obligation: Mapping[str, Any]) -> dict[str, Any]:
    options = obligation.get("job_options")
    return dict(options) if isinstance(options, Mapping) else {}


_XTB_METHODS = {"XTB1", "XTB2", "XTB", "GFN2-XTB", "GFN1-XTB"}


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
    task: str | None = None,
    bond_constraints: Sequence[tuple[int, int, float | None]] = (),
    max_cycles: int | None = None,
    timeout: int | None = None,
    allow_unconverged: bool = False,
) -> QCJobSpec:
    options = _job_options(obligation)
    method = _normalize_method(options.get("method") or obligation.get("method") or "")
    solvent, solvent_model = _solvent_options(obligation)
    if method.upper() in _XTB_METHODS and solvent_model and str(solvent_model).upper() != "ALPB":
        # ORCA refuses CPCM/PCM with the XTB Hamiltonians; ALPB is the
        # documented semi-empirical solvent model.
        solvent_model = "ALPB"
    # Rule A4: no ``or 0`` / ``or 1`` fallback.  An unresolved identity raises
    # here too, so no QCJobSpec can ever be built with a defaulted state.
    charge, multiplicity = _resolved_identity(obligation)
    return QCJobSpec(
        engine=str(options.get("engine") or obligation.get("engine") or "orca"),
        task=task or str(options.get("task") or obligation.get("task") or "sp"),
        method=method,
        basis=str(options.get("basis") or obligation.get("basis") or ""),
        aux_basis=str(options.get("aux_basis") or obligation.get("aux_basis") or ""),
        solvent=solvent,
        solvent_model=solvent_model,
        route=str(options.get("route") or obligation.get("route") or ""),
        route_extras=str(options.get("route_extras") or obligation.get("route_extras") or ""),
        grid=options.get("grid"),
        scf=options.get("scf"),
        max_cycles=max_cycles if max_cycles is not None else options.get("max_cycles"),
        charge=charge,
        multiplicity=multiplicity,
        timeout=timeout if timeout is not None else options.get("timeout"),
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
        self.steps = {
            str(item.get("step_id")): item for item in graph.get("steps") or [] if isinstance(item, Mapping)
        }
        self.map_tables: dict[str, dict[int, int]] = {}
        self.complex_map_tables: dict[str, dict[int, int]] = {}
        self.outputs_by_obligation: dict[str, Path] = {}
        self.outputs_by_key: dict[tuple[str, str], Path] = {}
        self.ts_output_files: dict[str, Path] = {}
        self.prior: dict[tuple[str, str], Path] = {}
        if (self.run_dir / "geometry_index.json").is_file():
            self._load_prior(self.run_dir)
        for prior in prior_dirs:
            self._load_prior(Path(prior))
        self.resources = dict((config.get("v5", {}) or {}).get("resources", {}) or {})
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
        path = geometry_module.write_xyz(embedded.xyz_text, directory / "start.xyz")
        self.outputs_by_key.setdefault(("species", species_id), path)
        return dict(embedded.map_to_xyz)

    def _species_geometry(self, species_id: str) -> tuple[Path, dict[int, int]]:
        species = self.species.get(species_id)
        if species is None:
            raise ExecutionError(f"unknown species {species_id!r}")
        map_table = self._map_table(species_id)
        cached = self.prior.get(("species", species_id)) or self.outputs_by_key.get(("species", species_id))
        if cached is not None:
            return cached, map_table
        directory = self.work_dir / "geometry" / "species" / species_id
        path = self.outputs_by_key.get(("species", species_id)) or (directory / "start.xyz")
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
        return self.prior.get(("ts", step_id)) or self.outputs_by_key.get(("ts", step_id))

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
            "geometry_opt": self._run_geometry_opt,
            "ts_opt": self._run_ts_opt,
            "frequency": self._run_frequency,
            "single_point": self._run_single_point,
            "single_point_bridge": self._run_single_point,
            "irc": self._run_irc,
            "peb_scan": self._run_peb_scan,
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
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
        # Rule A-1: normal termination with complete files is ``done`` even when
        # the geometry did not converge; ``engine_reported.optimization_converged``
        # carries that fact and F decides whether the numbers are usable (R3-5).
        spec = _qc_spec(
            obligation,
            task="opt",
            timeout=self.default_timeout,
            allow_unconverged=True,
        )
        result = qc_jobs.run_optimization(spec, base, directory, self.config)
        energy = last_scf_energy(result.output_file)
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        terminated = terminated_normally(result, result.output_file)
        completed = result.status in {"complete", "partial"}
        ok = completed and terminated and result.output_xyz is not None
        if result.status == "complete":
            converged: bool | None = True if result.optimization_converged is None else bool(
                result.optimization_converged
            )
        else:
            converged = False if result.optimization_converged is None else bool(
                result.optimization_converged
            )
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type=str(obligation.get("job_type")),
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=Path(result.output_xyz) if result.output_xyz else base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=energy,
            converged=converged,
            orca_version=result.orca_version,
            error=result.error,
            input_deck=deck,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        outcome.evidence["input_deck_source"] = deck_source
        if not ok and result.error is None:
            outcome.error = (
                f"optimisation did not produce a usable record "
                f"(status={result.status!r}, terminated_normally={terminated})"
            )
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
        directory = self._attempt_directory(obligation)
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
        # OptTS + Freq: the frequency evidence is part of the TS asset contract.
        # A calculated initial Hessian is what makes OptTS follow the *right*
        # mode; with the default model Hessian a 26-atom floppy substrate just
        # slides downhill (observed on row_039 at XTB2).
        options_max_cycles = _job_options(obligation).get("max_cycles") or 200
        spec = _qc_spec(obligation, task="ts_freq", timeout=self.default_timeout)
        spec = replace(
            spec,
            initial_hessian="calculate",
            max_cycles=max(int(options_max_cycles), 200),
        )
        result = qc_jobs.run_optimization(spec, base, directory, self.config)
        frequencies = tuple(float(value) for value in (result.frequencies_cm1 or ()))
        energy = last_scf_energy(result.output_file)
        imaginary = [value for value in frequencies if value < 0.0]
        converged = bool(result.optimization_converged)
        ok = result.status == "complete" and converged and len(imaginary) == 1
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        terminated = terminated_normally(result, result.output_file)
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
            error=result.error or (None if ok else f"expected exactly one imaginary mode, got {len(imaginary)}"),
            input_deck=deck,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        outcome.evidence.update(
            {"n_imag": len(imaginary), "ts_mode_valid": len(imaginary) == 1, "input_deck_source": deck_source}
        )
        # Keep the refined saddle even when the mode count is wrong: it is a
        # far better starting point for the next level / IRC than the scan peak.
        step_id = str(obligation.get("step_id") or "")
        if step_id and outcome.result_geometry is not None:
            self.outputs_by_key[("ts", step_id)] = outcome.result_geometry
            if outcome.output_file is not None:
                self.ts_output_files[step_id] = outcome.output_file
        if outcome.status == "done":
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _run_frequency(self, obligation: Mapping[str, Any]) -> JobOutcome:
        base = self._input_for(obligation)
        directory = self._attempt_directory(obligation)
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
        spec = _qc_spec(obligation, task="freq", timeout=self.default_timeout)
        result = qc_jobs.run_frequency(spec, base, directory, self.config)
        frequencies = tuple(float(value) for value in (result.frequencies_cm1 or ()))
        imaginary = [value for value in frequencies if value < 0.0]
        role = str(obligation.get("role") or "")
        expected = 1 if role == "ts" else 0
        ok = result.status == "complete" and bool(frequencies) and len(imaginary) == expected
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        terminated = terminated_normally(result, result.output_file)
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
            input_deck=deck,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        outcome.evidence.update({"n_imag": len(imaginary), "input_deck_source": deck_source})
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
        spec = _qc_spec(obligation, task="opt", max_cycles=200, timeout=self.default_timeout, allow_unconverged=True)
        opt_result = qc_jobs.run_optimization(spec, displaced, opt_dir, self.config)
        if opt_result.output_xyz is None:
            return None
        freq_dir = directory / "recovery_freq"
        recovery_deck = self._prepare_declared_deck(obligation, freq_dir, Path(opt_result.output_xyz))
        freq_spec = _qc_spec(obligation, task="freq", timeout=self.default_timeout)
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
            input_deck=self._resolve_input_deck(freq_dir, recovery_deck)[0],
            job_directory=directory,
            terminated_normally=terminated_normally(freq_result, freq_result.output_file),
            engine_status=freq_result.status,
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
        base = self._input_for(obligation)
        directory = self._attempt_directory(obligation)
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
        spec = _qc_spec(obligation, task="sp", timeout=self.default_timeout)
        result = qc_jobs.run_single_point(spec, base, directory, self.config)
        ok = result.status == "complete" and result.energy_hartree is not None
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        terminated = terminated_normally(result, result.output_file)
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
            input_deck=deck,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        outcome.evidence["input_deck_source"] = deck_source
        if outcome.status == "done":
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _run_peb_scan(self, obligation: Mapping[str, Any]) -> JobOutcome:
        """Relaxed scan along the forming bonds; the selector seeds OptTS.

        A doubly-constrained pre-optimisation (both new bonds fixed) distorts a
        flexible substrate and lands ~120 kcal above the minimum -- useless as a
        TS guess.  Relaxing the rest of the molecule while the forming bonds are
        scanned is the PEB idea; the *frame* chosen out of that scan is decided
        by :mod:`rph_core.v5.planning.ts_seed` (V4's knee-shift selector), not by
        the energy maximum.

        The scan runs on the step's *complex* geometry, so a bimolecular step
        scans both partners instead of silently dropping one.
        """

        base = self._input_for(obligation)
        step_id = str(obligation.get("step_id") or "")
        species_id = str(obligation.get("species_id") or "")
        if step_id:
            base, map_table = self._step_complex_geometry(step_id)
        else:
            map_table = self._map_table(species_id) if species_id else {}
        directory = self._attempt_directory(obligation)
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
        options = _job_options(obligation)
        bonds = obligation.get("reaction_center_bonds") or []
        pairs: list[tuple[int, int]] = []
        for item in bonds:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            left, right = int(item[0]), int(item[1])
            if left in map_table and right in map_table:
                pairs.append((map_table[left], map_table[right]))
        pairs = pairs[:2]
        if not pairs:
            raise ExecutionError("peb_scan has no resolvable forming bonds")
        symbols, coords = _read_xyz(base)
        left, right = pairs[0]
        distance = (
            (coords[left][0] - coords[right][0]) ** 2
            + (coords[left][1] - coords[right][1]) ** 2
            + (coords[left][2] - coords[right][2]) ** 2
        ) ** 0.5
        start = max(2.8, min(4.0, round(distance, 2)))
        method = _normalize_method(options.get("method") or "XTB2")
        scan_solvent, solvent_model = _solvent_options(obligation)
        if method.upper() in _XTB_METHODS and solvent_model and str(solvent_model).upper() != "ALPB":
            solvent_model = "ALPB"
        spec = SurfaceScanSpec(
            method=method,
            basis=str(options.get("basis") or ""),
            aux_basis="",
            # Explicit empty string = gas phase; ``None`` would inherit the V4
            # low-level solvent in ``resolve_surface_scan_spec``.
            solvent=scan_solvent,
            solvent_model=solvent_model,
            **_outcome_identity(obligation),
            max_cycles=int(options.get("max_cycles") or 100),
            timeout=self.default_timeout,
            coordinates=tuple(
                SurfaceScanCoordinate(kind="B", atoms=(a, b), start=start, end=1.70, steps=13)
                for a, b in pairs
            ),
            simultaneous=len(pairs) > 1,
            full_scan=True,
            scan_ts=False,
        )
        directory = self._attempt_directory(obligation)
        result = qc_jobs.run_surface_scan(spec, base, directory, self.config)
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        terminated = terminated_normally(result, result.output_file)
        extra = result.extra or {}
        frames = [Path(str(item)) for item in (extra.get("frames") or []) if item]
        energies = [float(value) for value in (extra.get("energies_hartree") or []) if value is not None]
        peak_path: Path | None
        peak_index: int | None = None
        if frames and len(energies) == len(frames):
            peak_path, peak_index = ts_seed_module.energy_peak_frame(frames, energies)
        else:
            peak_path = Path(result.output_xyz) if result.output_xyz is not None else None

        # The scan's energy maximum is not the TS (see ``ts_seed``): select the
        # seed with the V4 knee-shift selector over the frames that are on the
        # path, and keep the peak only as an audited fallback.
        seed_decision = ts_seed_module.select_ts_seed(
            frames=frames,
            energies_hartree=energies,
            forming_bonds=pairs,
            reference_xyz=base,
            policy=ts_seed_module.selection_policy(self.config),
            source_provenance={
                "obligation_id": obligation.get("obligation_id"),
                "step_id": step_id,
                "scan_bonds": [list(pair) for pair in pairs],
            },
        )
        selected_index = seed_decision.frame_index
        fallback_reason = seed_decision.rejection_reason
        selection_path = seed_decision.geometry
        if selection_path is None:
            selection_path = peak_path
            selected_index = peak_index
        seed_path: Path | None = selection_path
        if seed_path is not None and seed_path.is_file():
            seed_copy = directory / (
                "ts_seed.xyz" if seed_decision.resolved else "ts_peak.xyz"
            )
            shutil.copyfile(seed_path, seed_copy)
            seed_path = seed_copy
        ok = result.status == "complete" and seed_path is not None and seed_path.is_file()
        outcome = JobOutcome(
            status="done" if ok else "failed",
            job_type="peb_scan",
            level=str(obligation.get("level")),
            obligation_id=str(obligation.get("obligation_id")),
            input_geometry=base,
            result_geometry=seed_path if seed_path is not None else base,
            output_file=Path(result.output_file) if result.output_file else None,
            energy_hartree=max(energies) if energies else result.energy_hartree,
            converged=True,
            orca_version=result.orca_version,
            error=result.error,
            input_deck=deck,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        ts_seed_evidence = seed_decision.to_dict()
        if seed_decision.rejection_reason is not None:
            ts_seed_evidence["fallback_reason"] = seed_decision.rejection_reason
            ts_seed_evidence["fallback_selection_mode"] = ts_seed_module.ENERGY_PEAK_FALLBACK
        outcome.evidence.update(
            {
                "scan_kind": "relaxed_bond_scan",
                "scan_bonds": [list(pair) for pair in pairs],
                "scan_simultaneous": len(pairs) > 1,
                "scan_range": [start, 1.70, 13],
                "scan_frames": len(frames),
                "scan_peak_energy_hartree": max(energies) if energies else None,
                "scan_peak_index": peak_index,
                "ts_seed": ts_seed_evidence,
                "ts_seed_frame_index": selected_index,
                "ts_seed_selection_mode": seed_decision.selection_mode,
                "ts_seed_fallback_reason": fallback_reason,
                "input_deck_source": deck_source,
            }
        )
        if outcome.status == "done" and step_id:
            self.outputs_by_key[("ts", step_id)] = outcome.result_geometry
            self.outputs_by_obligation[str(obligation["obligation_id"])] = outcome.result_geometry
        return outcome

    def _run_conformer_search(self, obligation: Mapping[str, Any]) -> JobOutcome:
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
        geometry_path = geometry_module.write_xyz("\n".join(best) + "\n", directory / "best_conformer.xyz")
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
        # Declare the full ensemble CREST actually wrote so downstream
        # consumers (F2) can read every conformer instead of just the best
        # frame.  Purely additional evidence: the selected geometry above is
        # unchanged.  CREST may return crest_best.xyz (one frame) even though it
        # wrote the full ensemble beside it, so prefer the real multi-frame file
        # when it exists and fall back to whatever CREST returned otherwise.
        ensemble_path = directory / "crest_conformers.xyz"
        if not ensemble_path.is_file():
            ensemble_path = Path(ensemble)
        energies_path = directory / "crest.energies"
        if outcome.energy_hartree is None and energies_path.is_file():
            # CREST writes one GFN2-xTB energy per conformer (Eh); the lowest is
            # the ensemble reference energy.  Recorded explicitly so the asset
            # energy is a computed number rather than "not reported".
            try:
                values = [float(token) for token in energies_path.read_text().split()]
            except (OSError, ValueError):
                values = []
            if values:
                outcome.energy_hartree = min(values)
        outcome.evidence["conformer_ensemble"] = {
            "geometry_file": _run_relative(self.run_dir, ensemble_path),
            "energy_file": (
                _run_relative(self.run_dir, energies_path) if energies_path.is_file() else None
            ),
            "energy_method": "GFN2-xTB",
            "n_conformers": _count_xyz_frames(ensemble_path),
        }
        # The conformer ensemble members are declared as first-class file
        # artifacts (rule A2): F2 must be able to read every conformer from the
        # asset instead of falling back to the run directory layout (R3-5 removes
        # that fallback).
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
        declared_deck = self._prepare_declared_deck(obligation, directory, base)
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
        deck, deck_source = self._resolve_input_deck(directory, declared_deck)
        terminated = terminated_normally(result, result.output_file)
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
            input_deck=deck,
            job_directory=directory,
            terminated_normally=terminated,
            engine_status=result.status,
            **_outcome_identity(obligation),
        )
        outcome.evidence["input_deck_source"] = deck_source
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


def _match_endpoint_identity(
    perceived: str,
    perceived_flat: str | None,
    species_ids: Sequence[str],
    species: Mapping[str, Mapping[str, Any]],
) -> tuple[str | None, str | None]:
    """Match one perceived endpoint against a side's species.

    Returns ``(species_id, match_kind)`` with ``match_kind`` ``"isomeric"`` for
    an exact canonical-SMILES match and ``"heavy_atom"`` for a non-isomeric
    heavy-atom graph match.  Ambiguous matches (several species fit) return
    ``(None, None)`` rather than guessing.
    """

    isomeric_hits: list[str] = []
    heavy_hits: list[str] = []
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
    if len(isomeric_hits) == 1:
        return isomeric_hits[0], "isomeric"
    if not isomeric_hits and len(heavy_hits) == 1:
        return heavy_hits[0], "heavy_atom"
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
        except Exception as exc:  # noqa: BLE001 - an unreadable endpoint is not a crash
            logger.warning("could not perceive IRC endpoint %s: %s", path, exc)
            identified["ambiguous"].append(
                {"label": label, "file": names.get(label), "error": str(exc)}
            )
            continue
        matched_id, match_kind = _match_endpoint_identity(
            perceived, perceived_flat, products, species
        )
        side = "forward"
        if matched_id is None:
            matched_id, match_kind = _match_endpoint_identity(
                perceived, perceived_flat, reactants, species
            )
            side = "reverse"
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
        identified["match_kind"] = (
            "isomeric" if all(kind == "isomeric" for kind in kinds) else "heavy_atom"
        )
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


def _asset_atom_order_ref(
    graph: Mapping[str, Any], obligation: Mapping[str, Any]
) -> str:
    """Return a deterministic reference to the atom order of the input geometry.

    Rule A2 requires ``atom_order_ref`` so a consumer can tell which atom order
    a geometry/energy pair is expressed in.  V5 keeps the mapped SMILES order
    (map number -> XYZ index); the reference hashes the declaration that fixes
    it -- the species' mapped SMILES or the step's reactant composition.
    """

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

    out_dir = Path(out_dir)
    asset_dir = out_dir / "assets" / asset_id
    asset_dir.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []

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

    if outcome.result_geometry is not None and outcome.job_type in {
        "geometry_opt",
        "ts_opt",
        "conformer_search",
        "peb_scan",
    }:
        _keep("opt_xyz", outcome.result_geometry, "opt.xyz", "optimized")
    if outcome.output_file is not None and Path(outcome.output_file).is_file():
        output_suffix = Path(outcome.output_file).suffix.lower()
        output_name = "output.out" if output_suffix in {".out", ".log", ""} else f"output{output_suffix}"
        _keep("log", outcome.output_file, output_name, "log")
    for name, path in outcome.extra_files.items():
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
        if input_geometry_sha is not None and input_deck_sha is not None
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
        if input_geometry_sha is None:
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

    evidence: dict[str, Any] = {
        "natoms": (
            int(geometry_module.xyz_atom_count(geometry_source))
            if geometry_source is not None and Path(geometry_source).is_file()
            else int(obligation.get("expected_atom_count") or 0)
        ),
        "atom_count": (
            int(geometry_module.xyz_atom_count(geometry_source))
            if geometry_source is not None and Path(geometry_source).is_file()
            else int(obligation.get("expected_atom_count") or 0)
        ),
        "converged": bool(outcome.converged),
        "synthetic": False,
        "wall_time_s": outcome.wall_time_s,
        "energy_source": "last FINAL SINGLE POINT ENERGY",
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
        "run_id": run_id,
        "species_id": obligation.get("species_id"),
        "step_id": obligation.get("step_id"),
        "pathway_id": obligation.get("pathway_id"),
        "conformer_id": obligation.get("conformer_id"),
        "profile_id": str(obligation.get("profile_id") or ""),
        "level": str(obligation.get("level") or ""),
        "job_type": str(obligation.get("job_type") or ""),
        "job_spec": str(obligation.get("job_spec") or ""),
        "job_spec_options": options,
        "role": str(obligation.get("role") or ""),
        "status": status,
        "attempt": int(attempt),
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
        # No "6.1.1" fallback: the observed version is what the engine printed
        # (or null); the configured expected version lives in the fingerprint.
        "engine_version": (
            str(outcome.orca_version).strip() if outcome.orca_version else None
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
