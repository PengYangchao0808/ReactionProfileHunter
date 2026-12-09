"""CPU job orchestration for the V5 L4 CREST GFN-FF generation step.

This is the engine alternative to the AvgFlow sampler: when the
``conformer_generate`` job spec declares ``engine: crest``, the raw seed bank
comes from a CREST search at the GFN-FF level (``crest -gff``).  CREST runs
both the metadynamics search *and* the GFN-FF geometry optimisation itself, so
this module launches no xTB/ORCA optimisation at all -- that is the whole point
of the cheap generation stage.

The exchange contract with ``conformer_search`` is unchanged (four files)::

    raw.xyz                  every GFN-FF-optimised conformer, search order
    accepted.xyz             stereo-valid frames inside the GFN-FF window
    stereo.jsonl             one decision record per raw frame
    generation_manifest.json provenance, hashes, counts and preflight

``accepted.xyz`` is the **GFN-FF 6 kcal window** (configurable), already
stereo-gated, so the CPU job only pays the GFN2 relaxation for frames that can
still matter after the method change.  That split is deliberate: a frame that
is high on the GFN-FF surface is not guaranteed to stay high on GFN2, so the
window filter happens upstream where the GFN-FF energies are free, while the
ranking downstream is always done on GFN2 energies.

There is no GPU in this path and no CREST fallback inside ``conformer_search``:
the two jobs stay independently schedulable, and a generation failure is
reported as a failed generation asset rather than a silently different search.
"""

from __future__ import annotations

import json
import logging
import socket
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.utils.avgflow_interface import AVGFLOW_ELEMENTS
from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.utils.json_io import write_json_atomic
from rph_core.utils.qc_interface import CREST_CONFORMER_METHOD_FLAGS, CRESTInterface
from rph_core.utils.stereo_filter import (
    RawFrame,
    StereoError,
    extract_stereo_targets,
    filter_raw_frames,
    read_xyz_frames,
    write_xyz_frames_atomic,
)
from rph_core.v5.planning import geometry as geometry_module

logger = logging.getLogger(__name__)

__all__ = ["CrestGenerationError", "generate_crest_ensemble"]

#: V5's supported-element whitelist is shared with the AvgFlow preflight on
#: purpose: switching the generator must not silently widen the chemistry the
#: L4 stage accepts.
SUPPORTED_ELEMENTS = AVGFLOW_ELEMENTS

#: Frame comment written by CREST is the GFN-FF electronic energy in hartree;
#: ``crest.energies`` carries the same numbers as relative kcal/mol.
_REL_KCAL_TOLERANCE = 5.0e-3

#: Default GFN-FF preselection window when the job spec leaves it unset.  It is
#: deliberately independent from CREST's ``--ewin`` (the search window): the
#: two decide different things and must never fall back into each other.
DEFAULT_PRESELECT_WINDOW_KCAL = 6.0

#: Human-readable label per supported CREST Hamiltonian.
_METHOD_LABELS = {
    "gfnff": "GFN-FF",
    "gfn2": "GFN2-xTB",
    "gfn1": "GFN1-xTB",
    "gfn0": "GFN0-xTB",
}


class CrestGenerationError(RuntimeError):
    """A CREST generation failure with a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = str(code)
        self.extra = dict(extra or {})
        super().__init__(f"{self.code}: {message}")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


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


def _write_jsonl_atomic(path: Path, records: Sequence[Mapping[str, Any]]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    lines = [json.dumps(dict(record), sort_keys=True) for record in records]
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    tmp.replace(path)
    return path


def _element_whitelist_error(symbols: Sequence[str]) -> str | None:
    unknown = sorted({symbol for symbol in symbols if symbol not in SUPPORTED_ELEMENTS})
    return ",".join(unknown) if unknown else None


def _single_fragment(mapped_smiles: str) -> tuple[tuple[str, ...], str | None]:
    """Return ``(symbols, error)`` for the mapped molecule.

    The symbol order is ``Chem.AddHs(mol)`` order -- the same order the
    refinement job and the stereo targets use.
    """

    try:
        from rdkit import Chem
    except ImportError as exc:  # pragma: no cover - rdkit is a hard dependency
        return (), f"rdkit_missing: {exc}"

    molecule = Chem.MolFromSmiles(str(mapped_smiles or ""))
    if molecule is None:
        return (), "invalid_mapped_smiles"
    if len(Chem.GetMolFrags(molecule)) > 1:
        return (), "multi_fragment"
    return tuple(atom.GetSymbol() for atom in Chem.AddHs(molecule).GetAtoms()), None


def _frame_energies(
    frames: Sequence[RawFrame], *, crest_energies: Path | None
) -> tuple[list[float] | None, list[float] | None, str]:
    """Energy table aligned with ``frames``.

    Returns ``(absolute_hartree, relative_kcal, source)``.  CREST writes the
    absolute GFN-FF energy into every frame comment; ``crest.energies`` is the
    relative kcal/mol table.  If the comments are unusable the relative table
    is enough for the window preselection, but it must **not** be published as
    if it were absolute: ``absolute_hartree`` stays ``None`` in that case.
    """

    absolute: list[float] = []
    for frame in frames:
        token = str(frame.comment or "").strip().split()
        try:
            absolute.append(float(token[0]))
        except (IndexError, ValueError):
            absolute = []
            break

    relative_from_crest: list[float] | None = None
    if crest_energies is not None and Path(crest_energies).is_file():
        values: list[float] = []
        try:
            for line in Path(crest_energies).read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    values.append(float(parts[1]))
        except (OSError, ValueError):
            values = []
        if len(values) == len(frames):
            relative_from_crest = values

    if not absolute:
        if relative_from_crest is None:
            raise CrestGenerationError(
                "crest_energies_unreadable",
                "neither the frame comments nor crest.energies carry a usable "
                "GFN-FF energy table",
            )
        base = min(relative_from_crest)
        return (
            None,
            [float(value) - base for value in relative_from_crest],
            "crest.energies_relative",
        )

    base = min(absolute)
    relative = [(value - base) * HARTREE_TO_KCAL for value in absolute]
    if relative_from_crest is not None:
        drift = max(
            abs(value - rel) for value, rel in zip(relative_from_crest, relative)
        )
        if drift > _REL_KCAL_TOLERANCE:
            logger.warning(
                "crest.energies disagrees with the frame comments by up to "
                "%.3f kcal/mol; using the frame comments",
                drift,
            )
    return absolute, relative, "frame_comments"


def _select_in_window(
    accepted: Sequence[Any],
    relative_kcal: Sequence[float],
    window_kcal: float,
) -> tuple[list[Any], float | None]:
    """Pick stereo-valid frames inside the GFN-FF window.

    The window is anchored on the **lowest stereo-valid frame**, not on the
    raw minimum: a stereo-rejected structure sitting below the valid ensemble
    must not shrink the window (and a large gap must not fake a low yield).
    """

    if not accepted:
        return [], None
    accepted_values = [
        float(relative_kcal[int(decision.frame_index)]) for decision in accepted
    ]
    reference = min(accepted_values)
    selected = [
        decision
        for decision, value in zip(accepted, accepted_values)
        if value - reference <= float(window_kcal)
    ]
    return selected, reference


def _next_attempt(crest_root: Path) -> int:
    """Return a fresh attempt number so a retry never reuses stale output."""

    crest_root = Path(crest_root)
    if not crest_root.is_dir():
        return 1
    attempts = []
    for item in crest_root.iterdir():
        suffix = item.name.rsplit("_", 1)[-1]
        if item.is_dir() and item.name.startswith("attempt_") and suffix.isdigit():
            attempts.append(int(suffix))
    return max(attempts) + 1 if attempts else 1


def _build_manifest(
    *,
    species: Mapping[str, Any],
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    params: Mapping[str, Any],
    symbols: Sequence[str],
    targets: Any,
    frames: Sequence[RawFrame],
    absolute_energies: Sequence[float] | None,
    relative_energies: Sequence[float],
    energy_source: str,
    raw_pass: Any,
    selected: Sequence[Any],
    accepted_reference_kcal: float | None,
    window_kcal: float,
    ewin_kcal: float | None,
    method_key: str,
    method_label: str,
    method_flag: str,
    charge: int,
    multiplicity: int,
    run: Mapping[str, Any],
    crest_version: str,
    preflight: Mapping[str, Any],
    wall_s: float,
    error: str | None = None,
) -> dict[str, Any]:
    relative = [float(value) for value in relative_energies]
    return {
        "schema_version": "l4_generation_manifest.v1",
        "engine": "crest",
        "engine_version": crest_version,
        "method": method_label,
        "method_key": method_key,
        "method_flag": method_flag,
        # Downstream evidence shows this as ``generator.model``; without it the
        # refine job would fall back to the AvgFlow label.
        "model": "crest_gfnff" if method_key == "gfnff" else f"crest_{method_key}",
        "command": list(run.get("command") or ()),
        "device": "cpu",
        "host": socket.gethostname(),
        "attempt": int(run.get("attempt") or 1),
        "nproc": int(run.get("nproc") or 0),
        "timeout_seconds": run.get("timeout_seconds"),
        "charge": int(charge),
        "multiplicity": int(multiplicity),
        "solvent": str(options.get("solvent") or "").strip() or None,
        "ewin_kcal": ewin_kcal,
        "preselect_window_kcal": float(window_kcal),
        "mapped_smiles": str(species.get("mapped_smiles") or ""),
        "smiles": str(species.get("smiles") or ""),
        "species_id": str(obligation.get("species_id") or ""),
        "role": str(obligation.get("role") or ""),
        "symbols": [str(item) for item in symbols],
        "n_frames": len(frames),
        "n_stereo_accepted": len(raw_pass.accepted),
        "n_accepted": len(selected),
        "n_mirrored_rescued": int(raw_pass.n_mirrored),
        "n_rejected": int(raw_pass.n_rejected),
        "target_accepted": int(preflight.get("target_accepted") or 0),
        "stereo_filtered": True,
        "raw_sha256": contracts.sha256_file(Path(str(run["raw_xyz"]))),
        "accepted_sha256": contracts.sha256_file(Path(str(run["accepted_xyz"]))),
        "input_xyz_sha256": str(preflight.get("input_xyz_sha256") or ""),
        "energy_source": energy_source,
        # ``None`` when only the relative crest.energies table was readable:
        # publishing a fabricated absolute scale would poison provenance.
        "energies_hartree": (
            [round(float(value), 10) for value in absolute_energies]
            if absolute_energies is not None
            else None
        ),
        "relative_energies_kcal": [round(value, 6) for value in relative],
        "stereo_accepted_relative_energies_kcal": [
            round(relative[int(decision.frame_index)], 6)
            for decision in raw_pass.accepted
        ],
        "selection_reference_kcal": (
            round(float(accepted_reference_kcal), 6)
            if accepted_reference_kcal is not None
            else None
        ),
        "stereo": {
            "target_centres": [centre.atom_indices[0] for centre in targets.tetrahedral],
            "target_ez_bonds": [list(centre.atom_indices) for centre in targets.ez_bonds],
            "excluded_centres": list(targets.excluded_nitrogen),
            "n_checked": int(raw_pass.checked),
            "n_accepted": len(raw_pass.accepted),
            "n_mirrored_rescued": int(raw_pass.n_mirrored),
            "n_rejected": int(raw_pass.n_rejected),
        },
        "preflight": dict(preflight),
        "wall_s": round(float(wall_s), 3),
        "crest_wall_s": round(float(run.get("wall_s") or 0.0), 3),
        "returncode": run.get("returncode"),
        "timed_out": bool(run.get("timed_out")),
        "complete": error is None,
        "error": error,
        "reused": False,
        "generation_config_sha256": contracts.hash_json(
            {
                "engine": "crest",
                "method": method_key,
                "ewin_kcal": ewin_kcal,
                "preselect_window_kcal": float(window_kcal),
                "search_mode": params.get("search_mode"),
                "additional_flags": params.get("additional_flags"),
                "solvent": options.get("solvent") or "",
                "charge": int(charge),
                "multiplicity": int(multiplicity),
                "nproc": int(run.get("nproc") or 0),
                "symbols": [str(item) for item in symbols],
                "mapped_smiles": str(species.get("mapped_smiles") or ""),
            }
        ),
    }


def generate_crest_ensemble(
    *,
    species: Mapping[str, Any],
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Mapping[str, Any],
    resources: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one ``conformer_generate`` obligation with CREST GFN-FF."""

    started = time.monotonic()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    params = _mapping(options.get("parameters"))
    stereo_cfg = _mapping(params.get("stereo"))

    mapped_smiles = str(species.get("mapped_smiles") or "").strip()
    if not mapped_smiles:
        raise CrestGenerationError("missing_mapped_smiles", "species has no mapped_smiles")

    try:
        targets = extract_stereo_targets(
            mapped_smiles,
            require_explicit=_bool(stereo_cfg.get("require_explicit"), True),
            exclude_nitrogen_centres=_bool(
                stereo_cfg.get("exclude_nitrogen_centres"), True
            ),
        )
    except StereoError as exc:
        raise CrestGenerationError(f"stereo_{exc.code}", str(exc)) from exc

    symbols, molecule_error = _single_fragment(mapped_smiles)
    if molecule_error:
        raise CrestGenerationError("invalid_mapped_smiles", molecule_error)
    if tuple(symbols) != tuple(targets.symbols):
        raise CrestGenerationError(
            "atom_order_mismatch",
            "AddHs(mapped_smiles) order disagrees with the stereo target order",
        )
    natoms = len(symbols)
    max_atoms = _int(params.get("max_atoms_exclusive"), 100)
    if natoms >= max_atoms:
        raise CrestGenerationError(
            "natoms_exceeds_limit", f"{natoms} >= {max_atoms} atom limit"
        )
    unknown = _element_whitelist_error(symbols)
    if unknown:
        raise CrestGenerationError(
            "element_not_supported", f"unsupported elements: {unknown}"
        )

    # -- input geometry: one deterministic RDKit embedding -----------------
    seed = _int(params.get("seed"), geometry_module.DEFAULT_SEED)
    try:
        embedded = geometry_module.embed_species(mapped_smiles, seed=seed)
    except geometry_module.GeometryError as exc:
        raise CrestGenerationError("embed_failed", str(exc)) from exc
    embedded_frames = read_xyz_frames_from_text(embedded.xyz_text)
    input_symbols = tuple(embedded_frames[0].symbols) if embedded_frames else ()
    if input_symbols != tuple(symbols):
        raise CrestGenerationError(
            "atom_order_mismatch",
            "RDKit embedding order disagrees with AddHs(mapped_smiles)",
        )
    input_xyz = directory / "input.xyz"
    write_xyz_frames_atomic(
        input_xyz,
        embedded_frames,
        comments=["l4 crest gfnff input (rdkit etkdg, mmff)"],
    )

    # -- CREST search: method / windows / threads / charge -------------------
    # The job-spec ``method`` is what the obligation records; the nested
    # ``search_method`` is the legacy spelling.  They must not disagree.
    method_key = str(
        options.get("method") or params.get("search_method") or "gfnff"
    ).strip().lower()
    method_key = method_key.replace("-", "").replace("_", "").replace(" ", "")
    if method_key in {"gfn2xtb", "gfn2"}:
        method_key = "gfn2"
    method_flag = CREST_CONFORMER_METHOD_FLAGS.get(method_key)
    if method_flag is None:
        raise CrestGenerationError(
            "unsupported_method",
            f"unsupported CREST search method {options.get('method')!r}; "
            f"expected one of {sorted(CREST_CONFORMER_METHOD_FLAGS)}",
        )
    method_label = _METHOD_LABELS.get(method_key, method_key)

    # CREST ``--ewin`` and the GFN-FF preselection window are two different
    # knobs; never let one fall back into the other.
    ewin_source = params.get("ewin_kcal")
    if ewin_source is None:
        ewin_source = options.get("energy_window_kcal")
    ewin_kcal = None if ewin_source is None else _float(ewin_source, 10.0)

    preselect_source = params.get("preselect_window_kcal")
    window_kcal = (
        DEFAULT_PRESELECT_WINDOW_KCAL
        if preselect_source is None
        else _float(preselect_source, DEFAULT_PRESELECT_WINDOW_KCAL)
    )
    if window_kcal < 0.0:
        raise CrestGenerationError(
            "invalid_preselect_window", f"negative window {window_kcal}"
        )
    target_accepted = _int(params.get("target_accepted"), 256)

    # The runtime plan is a ceiling: a 10-slot LSF job must not launch a
    # 20-thread CREST search just because defaults.yaml or the job spec says 20.
    resource_plan = _mapping(resources)
    config_resources = _mapping(_mapping(config.get("v5")).get("resources"))
    runtime_cores = _int(
        resource_plan.get("cores_per_worker"),
        _int(
            config_resources.get("cores_per_worker"),
            _int(_mapping(config.get("resources")).get("nproc"), 1),
        ),
    )
    requested_cores = _int(params.get("nproc"), runtime_cores)
    nproc = max(1, min(requested_cores, runtime_cores))
    if requested_cores > runtime_cores:
        logger.warning(
            "conformer_generate requested %d threads but the runtime plan grants "
            "%d; capping CREST at %d",
            requested_cores,
            runtime_cores,
            nproc,
        )
    timeout_seconds = _int(resource_plan.get("timeout_seconds"), 0) or None
    charge = int(obligation.get("charge") or species.get("charge") or 0)
    multiplicity = int(
        obligation.get("multiplicity") or species.get("multiplicity") or 1
    )
    crest_version = str(
        _mapping(_mapping(config.get("v5")).get("engine_versions")).get("crest") or ""
    )

    # A retry must never publish the previous attempt's ensemble as its own.
    crest_root = directory / "crest"
    attempt = _next_attempt(crest_root)
    work_dir = crest_root / f"attempt_{attempt:02d}"

    interface = CRESTInterface(
        gfn_level=2,
        solvent=str(options.get("solvent") or "").strip() or None,
        nproc=nproc,
        config=dict(config),
        additional_flags=params.get("additional_flags") or None,
        search_mode=params.get("search_mode") or None,
        energy_window_kcal=ewin_kcal,
    )
    try:
        run = interface.run_conformer_ensemble(
            input_xyz,
            work_dir,
            method=method_key,
            energy_window_kcal=ewin_kcal,
            timeout_seconds=timeout_seconds,
            charge=charge,
            spin=multiplicity,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise CrestGenerationError("crest_search_failed", str(exc)) from exc
    run = {
        **dict(run),
        "nproc": nproc,
        "input_xyz": str(input_xyz),
        "attempt": attempt,
        "timeout_seconds": timeout_seconds,
    }
    if not bool(run.get("complete")):
        # A timeout / non-zero exit is a failed generation.  The partial
        # ensemble stays on disk as a diagnostic, never as a completed asset.
        raise CrestGenerationError(
            "crest_search_incomplete",
            f"CREST did not complete (rc={run.get('returncode')}, "
            f"timed_out={bool(run.get('timed_out'))}, attempt={attempt})",
            extra={
                "attempt": attempt,
                "returncode": run.get("returncode"),
                "timed_out": bool(run.get("timed_out")),
            },
        )

    ensemble_path = Path(str(run.get("ensemble_xyz") or ""))
    try:
        frames = read_xyz_frames(ensemble_path)
    except StereoError as exc:
        # A malformed/empty/truncated ensemble is a *generation* failure: the
        # parser raises StereoError, which would otherwise escape the typed
        # handler in ``qc_jobs`` and lose the CREST diagnostics on the asset.
        raise CrestGenerationError(
            "crest_ensemble_unreadable",
            f"CREST ensemble could not be parsed: {exc}",
            extra={"ensemble_xyz": str(ensemble_path)},
        ) from exc
    if not frames:
        raise CrestGenerationError("crest_empty_ensemble", f"no frames in {ensemble_path}")
    frame_symbols = tuple(frames[0].symbols)
    if frame_symbols != tuple(symbols):
        raise CrestGenerationError(
            "atom_order_mismatch",
            "CREST ensemble atom order disagrees with the mapped species",
        )

    absolute_energies, relative, energy_source = _frame_energies(
        frames, crest_energies=ensemble_path.parent / "crest.energies"
    )

    # -- write raw.xyz (full search ensemble) --------------------------------
    raw_xyz = directory / "raw.xyz"
    if absolute_energies is not None:
        raw_comments = [
            f"gfnff_E={energy:.10f} rel_kcal={rel:.4f}"
            for energy, rel in zip(absolute_energies, relative)
        ]
    else:
        raw_comments = [
            f"{method_label}_rel_kcal={rel:.4f}" for rel in relative
        ]
    write_xyz_frames_atomic(raw_xyz, frames, comments=raw_comments)

    # -- stereo gate on the GFN-FF geometries --------------------------------
    try:
        raw_pass = filter_raw_frames(
            frames,
            targets,
            rescue_global_mirror=_bool(stereo_cfg.get("rescue_global_mirror"), True),
        )
    except StereoError as exc:
        raise CrestGenerationError(
            "stereo_filter_failed",
            f"stereo gate failed on the CREST ensemble: {exc}",
            extra={"ensemble_xyz": str(ensemble_path)},
        ) from exc

    # -- GFN-FF preselect: window anchored on the stereo-valid minimum ------
    selected, accepted_reference = _select_in_window(
        raw_pass.accepted, relative, window_kcal
    )
    accepted_xyz = directory / "accepted.xyz"
    try:
        write_xyz_frames_atomic(
            accepted_xyz,
            [
                RawFrame(
                    index=position,
                    symbols=decision.symbols,
                    coords=decision.coords
                    if decision.coords is not None
                    else _zero_coords(decision.symbols),
                    comment="",
                )
                for position, decision in enumerate(selected)
            ],
            comments=[
                f"raw_frame={decision.frame_index} "
                f"mirrored={int(decision.mirrored)} stereo_ok=1 "
                f"rel_kcal={(relative[int(decision.frame_index)] - (accepted_reference or 0.0)):.4f} "
                f"gfnff_rel_kcal={relative[int(decision.frame_index)]:.4f} "
                f"ewin={window_kcal:g}"
                for decision in selected
            ],
        )
    except StereoError as exc:
        raise CrestGenerationError(
            "accepted_xyz_write_failed", str(exc)
        ) from exc
    stereo_path = directory / "stereo.jsonl"
    _write_jsonl_atomic(stereo_path, raw_pass.records)

    preflight = {
        "natoms": natoms,
        "symbols_sha256": "sha256:"
        + contracts.sha256_text(",".join(str(item) for item in symbols)),
        "mapped_smiles": mapped_smiles,
        "stereo_defined": True,
        "target_accepted": target_accepted,
        "max_atoms_exclusive": max_atoms,
        "seed": seed,
        "input_xyz_sha256": "sha256:" + contracts.sha256_file(input_xyz),
    }
    run_payload = {
        **run,
        "raw_xyz": str(raw_xyz),
        "accepted_xyz": str(accepted_xyz),
    }
    wall_s = time.monotonic() - started
    manifest = _build_manifest(
        species=species,
        obligation=obligation,
        options=options,
        params=params,
        symbols=symbols,
        targets=targets,
        frames=frames,
        absolute_energies=absolute_energies,
        relative_energies=relative,
        energy_source=energy_source,
        raw_pass=raw_pass,
        selected=selected,
        accepted_reference_kcal=accepted_reference,
        window_kcal=window_kcal,
        ewin_kcal=ewin_kcal,
        method_key=method_key,
        method_label=method_label,
        method_flag=method_flag,
        charge=charge,
        multiplicity=multiplicity,
        run=run_payload,
        crest_version=crest_version,
        preflight=preflight,
        wall_s=wall_s,
        error=(
            None
            if len(selected) >= target_accepted
            else f"low_stereo_yield: accepted={len(selected)} target={target_accepted}"
        ),
    )
    manifest_path = directory / "generation_manifest.json"
    write_json_atomic(manifest_path, manifest, indent=2)

    if len(selected) < target_accepted:
        raise CrestGenerationError(
            "low_stereo_yield",
            f"accepted frames {len(selected)} < target {target_accepted} "
            f"(raw={len(frames)}, stereo={len(raw_pass.accepted)})",
            extra={
                "n_frames": len(frames),
                "n_accepted": len(selected),
                "target_accepted": target_accepted,
            },
        )

    logger.info(
        "CREST %s generation (attempt %d): raw=%d stereo=%d accepted=%d "
        "(%.1f s CREST)",
        method_label,
        attempt,
        len(frames),
        len(raw_pass.accepted),
        len(selected),
        float(run.get("wall_s") or 0.0),
    )
    return {
        "raw_xyz": str(raw_xyz),
        "accepted_xyz": str(accepted_xyz),
        "stereo_jsonl": str(stereo_path),
        "generation_manifest": str(manifest_path),
        "log": str(run.get("crest_out") or ""),
        "n_frames": len(frames),
        "n_accepted": len(selected),
        "target_accepted": target_accepted,
        "raw_sha256": manifest["raw_sha256"],
        "accepted_sha256": manifest["accepted_sha256"],
        "reused": False,
        "evidence": {
            "engine": "crest",
            "engine_version": crest_version,
            "method": method_label,
            "model": manifest["model"],
            "attempt": attempt,
            "n_seeds_raw": len(frames),
            "n_stereo_accepted": len(raw_pass.accepted),
            "n_accepted": len(selected),
            "target_accepted": target_accepted,
            "n_mirrored_rescued": int(raw_pass.n_mirrored),
            "stereo_filtered": True,
            "stereo": dict(manifest["stereo"]),
            "charge": charge,
            "multiplicity": multiplicity,
            "ewin_kcal": ewin_kcal,
            "preselect_window_kcal": window_kcal,
            "selection_reference_kcal": accepted_reference,
            "timeout_seconds": timeout_seconds,
            "energy_source": energy_source,
            "command": list(run.get("command") or ()),
            "wall_s": round(float(run.get("wall_s") or 0.0), 3),
            "device": "cpu",
            "host": socket.gethostname(),
            "rounds": [],
            "preflight": dict(preflight),
            "generation_config_sha256": manifest["generation_config_sha256"],
            "reused": False,
        },
    }


def _zero_coords(symbols: Sequence[str]) -> Any:
    import numpy as np

    return np.zeros((len(symbols), 3), dtype=float)


def read_xyz_frames_from_text(text: str) -> list[RawFrame]:
    """Parse a single-frame XYZ block (RDKit embedding) into ``RawFrame``\\ s."""

    from rph_core.utils.stereo_filter import RawFrame as _RawFrame
    import numpy as np

    lines = str(text or "").splitlines()
    frames: list[_RawFrame] = []
    cursor = 0
    while cursor < len(lines):
        stripped = lines[cursor].strip()
        if not stripped:
            cursor += 1
            continue
        try:
            natoms = int(stripped)
        except ValueError as exc:
            raise CrestGenerationError("invalid_xyz_text", f"bad atom count: {stripped!r}") from exc
        comment = lines[cursor + 1].strip() if cursor + 1 < len(lines) else ""
        symbols: list[str] = []
        coords: list[list[float]] = []
        for offset in range(natoms):
            row = lines[cursor + 2 + offset].split()
            if len(row) < 4:
                raise CrestGenerationError("invalid_xyz_text", "short coordinate row")
            symbols.append(row[0])
            coords.append([float(row[1]), float(row[2]), float(row[3])])
        frames.append(
            _RawFrame(
                index=len(frames),
                symbols=tuple(symbols),
                coords=np.asarray(coords, dtype=float),
                comment=comment,
            )
        )
        cursor += 2 + natoms
    return frames
