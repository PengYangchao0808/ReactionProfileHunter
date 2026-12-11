"""ETKDGv3 L4 conformer-generation engine (CPU).

This is the third ``conformer_generate`` engine beside AvgFlow (GPU) and CREST
GFN-FF (CPU).  It keeps the same four-file exchange contract so the existing
``conformer_search`` CPU refinement is unchanged::

    raw.xyz                  every ETKDG seed after GFN-FF relaxation
    accepted.xyz             seeds inside the GFN-FF preselection window
    stereo.jsonl             one audit record per raw frame (gate disabled)
    generation_manifest.json provenance, hashes, counts and settings

Design notes:

* ETKDGv3 itself enforces the requested tetrahedral chirality and E/Z
  configuration (``enforceChirality=True``), so this engine deliberately does
  **not** run the AvgFlow-style raw stereo gate.  The manifest records
  ``stereo_filtered: false`` and the downstream refinement job is expected to
  run with ``stereo_gate: false`` as well.
* ETKDG is a geometry generator with no energy model.  A cheap GFN-FF
  relaxation (``xtb --gff --opt``) is run for every seed, both to relax ring
  puckers and to provide the energy needed for the 6 kcal preselection.  This
  is the same GFN-FF level CREST uses for its generation search and costs
  ~1.7 s per 139-atom frame single-threaded (measured on this host).
* The default seed budget is 2000.  The preselection keeps every relaxed frame
  within ``preselect_window_kcal`` of the lowest one; the CPU GFN2 job then
  applies the normal dedup/retention rules.
"""

from __future__ import annotations

import json
import logging
import shutil
import socket
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from rdkit import Chem, rdBase
from rdkit.Chem import AllChem

from rph_core.utils import qc_jobs
from rph_core.utils.avgflow_interface import AVGFLOW_ELEMENTS, AvgFlowError, expected_symbols
from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.utils.json_io import write_json_atomic
from rph_core.utils.stereo_filter import RawFrame, write_xyz_frames_atomic
from rph_core.v5 import contracts

logger = logging.getLogger(__name__)

__all__ = ["EtkdgGenerationError", "generate_etkdg_ensemble"]

DEFAULT_NUM_CONFORMERS = 2000
DEFAULT_PRESELECT_WINDOW_KCAL = 6.0
DEFAULT_SEED = 0xC0FFEE
SUPPORTED_ELEMENTS = set(AVGFLOW_ELEMENTS)


class EtkdgGenerationError(RuntimeError):
    """An ETKDG generation failure with a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = str(code)
        self.extra = dict(extra or {})
        super().__init__(f"{code}: {message}")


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


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _sha256(path: Path) -> str:
    return "sha256:" + contracts.sha256_file(Path(path))


def _remove_gfnff_work(directory: Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Delete the per-seed GFN-FF scratch tree after the batch has been archived.

    The retained record is ``raw.xyz`` (every relaxed seed, ``E_GFNFF=...`` in
    the comment line) plus ``generation_manifest.json`` (energies and counts).
    The ``gfnff/conf_NNNN/`` tree only holds xtb topology/log scratch and would
    otherwise cost ~8 MB per seed.  The tree is only removed after ``raw.xyz``
    matches the manifest's recorded sha256; a missing/corrupt record keeps the
    scratch for diagnosis.
    """

    work = Path(directory) / "gfnff"
    files = [item for item in work.rglob("*") if item.is_file()] if work.is_dir() else []
    total = sum(item.stat().st_size for item in files)
    raw = Path(directory) / "raw.xyz"
    expected = str(manifest.get("raw_sha256") or "")
    verified = bool(expected) and raw.is_file() and _sha256(raw) == expected
    if not verified:
        logger.warning(
            "retaining GFN-FF per-seed work tree %s: raw.xyz missing or not matching manifest",
            work,
        )
        return {
            "retained": True,
            "removed": False,
            "verified": False,
            "files": len(files),
            "bytes": total,
        }
    if work.is_dir():
        shutil.rmtree(work, ignore_errors=True)
    removed = not work.exists()
    if removed:
        logger.info(
            "removed GFN-FF per-seed work tree %s (%d files, %.1f MiB)",
            work,
            len(files),
            total / 2**20,
        )
    else:
        logger.warning("could not remove GFN-FF per-seed work tree %s", work)
    return {
        "retained": not removed,
        "removed": removed,
        "verified": True,
        "files": len(files),
        "bytes": total,
    }



def _single_fragment_symbols(mapped_smiles: str) -> tuple[str, ...]:
    try:
        return tuple(expected_symbols(mapped_smiles))
    except AvgFlowError as exc:
        raise EtkdgGenerationError(
            "invalid_mapped_smiles", str(exc), extra={"reason": exc.reason}
        ) from exc


def _build_molecule(mapped_smiles: str, symbols: Sequence[str]) -> Chem.Mol:
    molecule = Chem.MolFromSmiles(mapped_smiles)
    if molecule is None:
        raise EtkdgGenerationError(
            "invalid_mapped_smiles", f"RDKit could not parse {mapped_smiles!r}"
        )
    molecule = Chem.AddHs(molecule)
    actual = tuple(atom.GetSymbol() for atom in molecule.GetAtoms())
    if actual != tuple(symbols):
        raise EtkdgGenerationError(
            "atom_order_mismatch",
            "AddHs(mapped_smiles) order disagrees with the expected symbol table",
        )
    return molecule


def _frame_comment(index: int, energy: float, minimum: float) -> str:
    relative = (float(energy) - float(minimum)) * HARTREE_TO_KCAL
    return (
        f"E_GFNFF={float(energy):.10f} rel_kcal={relative:.4f} "
        f"etkdg_index={int(index)}"
    )


def _manifest_matches(
    manifest: Mapping[str, Any],
    *,
    mapped_smiles: str,
    symbols: Sequence[str],
    num_conformers: int,
    prune_rms: float,
    seed: int,
) -> bool:
    if str(manifest.get("engine")) != "etkdg" or not bool(manifest.get("complete")):
        return False
    if str(manifest.get("mapped_smiles")) != mapped_smiles:
        return False
    if tuple(str(item) for item in manifest.get("symbols") or ()) != tuple(symbols):
        return False
    etkdg = _mapping(manifest.get("etkdg"))
    if _int(etkdg.get("num_conformers"), -1) != int(num_conformers):
        return False
    if abs(_float(etkdg.get("prune_rms_thresh"), -1.0) - float(prune_rms)) > 1e-9:
        return False
    if _int(etkdg.get("random_seed"), -1) != int(seed):
        return False
    return True


def _payload_from_manifest(
    manifest: Mapping[str, Any],
    *,
    directory: Path,
    reused: bool,
) -> dict[str, Any]:
    return {
        "raw_xyz": str(directory / "raw.xyz"),
        "accepted_xyz": str(directory / "accepted.xyz"),
        "stereo_jsonl": str(directory / "stereo.jsonl"),
        "generation_manifest": str(directory / "generation_manifest.json"),
        "log": str(directory / "etkdg.log"),
        "n_frames": int(manifest.get("n_frames") or 0),
        "n_accepted": int(manifest.get("n_accepted") or 0),
        "target_accepted": int(manifest.get("target_accepted") or 0),
        "raw_sha256": str(manifest.get("raw_sha256") or ""),
        "accepted_sha256": str(manifest.get("accepted_sha256") or ""),
        "reused": bool(reused),
        "evidence": {
            "engine": "etkdg",
            "engine_actual": "etkdg",
            "engine_version": str(manifest.get("engine_version") or ""),
            "model": str(manifest.get("model") or "etkdg_v3"),
            "method": "ETKDGv3",
            "device": "cpu",
            "stereo_filtered": False,
            "stereo_gate": "disabled",
            "n_seeds_raw": int(manifest.get("n_frames") or 0),
            "n_accepted": int(manifest.get("n_accepted") or 0),
            "target_accepted": int(manifest.get("target_accepted") or 0),
            "n_embedded": int(manifest.get("n_embedded") or 0),
            "n_gfnff_ok": int(manifest.get("n_gfnff_ok") or 0),
            "n_gfnff_failed": int(manifest.get("n_gfnff_failed") or 0),
            "wall_s": manifest.get("wall_s"),
            "gfnff_wall_s": manifest.get("gfnff_wall_s"),
        },
    }


def generate_etkdg_ensemble(
    *,
    species: Mapping[str, Any],
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Mapping[str, Any],
    resources: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate an ETKDGv3 seed bank and return the job payload."""

    started = time.monotonic()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    params = _mapping(options.get("parameters"))
    mapped_smiles = _text(species.get("mapped_smiles")).strip()
    if not mapped_smiles:
        raise EtkdgGenerationError("missing_mapped_smiles", "species has no mapped_smiles")

    symbols = _single_fragment_symbols(mapped_smiles)
    unknown = sorted(set(symbols) - SUPPORTED_ELEMENTS)
    if unknown:
        raise EtkdgGenerationError(
            "element_not_supported", f"unsupported elements: {','.join(unknown)}"
        )
    max_atoms = _int(params.get("max_atoms_exclusive"), 500)
    if len(symbols) >= max_atoms:
        raise EtkdgGenerationError(
            "natoms_exceeds_limit", f"{len(symbols)} >= {max_atoms} atom limit"
        )

    num_conformers = max(1, _int(params.get("num_conformers"), DEFAULT_NUM_CONFORMERS))
    prune_rms = _float(params.get("prune_rms_thresh"), -1.0)
    seed = _int(params.get("random_seed"), DEFAULT_SEED)
    use_random_coords = _bool(params.get("use_random_coords"), True)
    use_small_ring = _bool(params.get("use_small_ring_torsions"), False)
    use_macrocycle = _bool(params.get("use_macrocycle_torsions"), False)
    enforce_chirality = _bool(params.get("enforce_chirality"), True)

    resource_cfg = dict(resources or {})
    cores = max(1, _int(resource_cfg.get("cores_per_worker"), 1))
    embed_threads = _int(params.get("num_threads"), cores)
    if embed_threads <= 0:
        embed_threads = cores
    if embed_threads > cores:
        embed_threads = cores
    embed_threads = max(1, embed_threads)

    charge = int(obligation.get("charge") or species.get("charge") or 0)
    multiplicity = int(
        obligation.get("multiplicity") or species.get("multiplicity") or 1
    )

    # A completed generation is reusable without re-running RDKit/xTB.  The
    # manifest settings and the two file hashes are the completion proof.
    raw_candidate = directory / "raw.xyz"
    accepted_candidate = directory / "accepted.xyz"
    manifest_candidate = directory / "generation_manifest.json"
    if raw_candidate.is_file() and accepted_candidate.is_file() and manifest_candidate.is_file():
        try:
            existing = json.loads(manifest_candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        if isinstance(existing, Mapping) and _manifest_matches(
            existing,
            mapped_smiles=mapped_smiles,
            symbols=symbols,
            num_conformers=num_conformers,
            prune_rms=prune_rms,
            seed=seed,
        ):
            raw_ok = contracts.sha256_file(raw_candidate) == str(
                existing.get("raw_sha256") or ""
            ).split(":", 1)[-1]
            accepted_ok = contracts.sha256_file(accepted_candidate) == str(
                existing.get("accepted_sha256") or ""
            ).split(":", 1)[-1]
            if raw_ok and accepted_ok:
                logger.info("ETKDG generation reused: %s", directory)
                return _payload_from_manifest(existing, directory=directory, reused=True)

    molecule = _build_molecule(mapped_smiles, symbols)
    embed_params = AllChem.ETKDGv3()
    embed_params.randomSeed = int(seed)
    embed_params.numThreads = int(embed_threads)
    embed_params.pruneRmsThresh = float(prune_rms)
    embed_params.useRandomCoords = bool(use_random_coords)
    embed_params.useSmallRingTorsions = bool(use_small_ring)
    embed_params.useMacrocycleTorsions = bool(use_macrocycle)
    embed_params.enforceChirality = bool(enforce_chirality)

    log_lines: list[str] = [
        f"engine=etkdg",
        f"rdkit={rdBase.rdkitVersion}",
        f"mapped_smiles={mapped_smiles}",
        f"n_requested={num_conformers}",
        f"prune_rms_thresh={prune_rms}",
        f"random_seed={seed}",
        f"num_threads={embed_threads}",
        f"use_random_coords={use_random_coords}",
        f"use_small_ring_torsions={use_small_ring}",
        f"use_macrocycle_torsions={use_macrocycle}",
        f"enforce_chirality={enforce_chirality}",
    ]

    embed_started = time.monotonic()
    try:
        conformer_ids = list(
            AllChem.EmbedMultipleConfs(
                molecule,
                numConfs=int(num_conformers),
                params=embed_params,
            )
        )
    except Exception as exc:  # noqa: BLE001 - RDKit raises several concrete types
        raise EtkdgGenerationError(
            "etkdg_embed_failed", f"RDKit embedding failed: {exc}"
        ) from exc
    embed_wall = round(time.monotonic() - embed_started, 2)
    if not conformer_ids:
        raise EtkdgGenerationError("etkdg_embed_failed", "RDKit returned no conformers")
    log_lines.append(f"n_embedded={len(conformer_ids)}")
    log_lines.append(f"embed_wall_s={embed_wall}")

    frames: list[dict[str, Any]] = []
    for index, conformer_id in enumerate(conformer_ids):
        positions = molecule.GetConformer(int(conformer_id)).GetPositions()
        frames.append(
            {
                "conf_id": f"conf_{index:04d}",
                "symbols": tuple(symbols),
                "coords": positions.tolist(),
            }
        )

    gfnff_cfg = _mapping(params.get("gfnff"))
    workers = _int(gfnff_cfg.get("workers"), cores)
    if workers <= 0:
        workers = cores
    if workers > cores:
        workers = cores
    workers = max(1, workers)
    opt_level = str(gfnff_cfg.get("opt_level") or "tight")
    gfnff_timeout = _float(
        gfnff_cfg.get("timeout_seconds"), _float(resource_cfg.get("timeout_seconds"), 0.0)
    )
    max_failure_fraction = _float(gfnff_cfg.get("max_failure_fraction"), 0.05)

    log_lines.append(f"gfnff_workers={workers}")
    log_lines.append(f"gfnff_opt_level={opt_level}")
    log_lines.append(f"gfnff_max_failure_fraction={max_failure_fraction}")

    gfnff_started = time.monotonic()
    batch = qc_jobs.run_xtb_ensemble(
        frames,
        directory=directory / "gfnff",
        config=dict(config),
        charge=charge,
        multiplicity=multiplicity,
        solvent=None,
        workers=workers,
        opt_level=opt_level,
        retry_cycles=int(gfnff_cfg.get("retry_cycles") or 500),
        timeout=(gfnff_timeout if gfnff_timeout > 0 else None),
        max_failure_fraction=max_failure_fraction,
        method="gfnff",
    )
    gfnff_wall = round(time.monotonic() - gfnff_started, 2)
    log_lines.append(f"gfnff_wall_s={gfnff_wall}")
    log_lines.append(
        f"gfnff_ok={batch.get('n_ok', 0)} gfnff_failed={batch.get('n_failed', 0)}"
    )
    if not batch.get("ok"):
        raise EtkdgGenerationError(
            "gfnff_batch_failed",
            "GFN-FF relaxation batch failed: "
            f"n_ok={batch.get('n_ok')} n_failed={batch.get('n_failed')} "
            f"failure_fraction={batch.get('failure_fraction')}",
            extra={
                "n_ok": int(batch.get("n_ok") or 0),
                "n_failed": int(batch.get("n_failed") or 0),
                "failure_fraction": float(batch.get("failure_fraction") or 0.0),
            },
        )

    results = list(batch.get("results") or ())
    successful: list[dict[str, Any]] = []
    for index, item in enumerate(results):
        if item.get("status") != "ok":
            continue
        coords = item.get("coords")
        energy = item.get("energy_hartree")
        if coords is None or energy is None:
            continue
        successful.append(
            {
                "index": index,
                "energy": float(energy),
                "coords": coords,
            }
        )
    if not successful:
        raise EtkdgGenerationError(
            "gfnff_no_success", "no ETKDG seed survived GFN-FF relaxation"
        )

    successful.sort(key=lambda item: (item["energy"], item["index"]))
    minimum = float(successful[0]["energy"])
    window = _float(
        params.get("preselect_window_kcal"),
        _float(options.get("energy_window_kcal"), DEFAULT_PRESELECT_WINDOW_KCAL),
    )
    if window < 0.0:
        raise EtkdgGenerationError("invalid_preselect_window", f"negative window {window}")
    window_accepted = [
        item
        for item in successful
        if (item["energy"] - minimum) * HARTREE_TO_KCAL <= window
    ]
    target_accepted = _int(params.get("target_accepted"), 0)
    fallback_frames = max(1, _int(params.get("fallback_frames"), 200))
    accepted = window_accepted
    preselect_fallback: str | None = None
    log_lines.append(f"preselect_window_kcal={window}")
    log_lines.append(f"n_window_accepted={len(window_accepted)}")
    log_lines.append(f"target_accepted={target_accepted}")
    log_lines.append(f"fallback_frames={fallback_frames}")
    if target_accepted > 0 and len(window_accepted) < target_accepted:
        # A single GFN-FF collapse can anchor the window on an artefact (row_065
        # reactant: 1 frame within 3 kcal, GFN2 later put it ~162 kcal above the
        # normal cluster).  Do not fail the whole generation on that: keep the
        # window frames and fill up to the fallback floor with the lowest-energy
        # GFN-FF frames; the CPU GFN2 stage performs the real energy windowing.
        if len(successful) < fallback_frames:
            raise EtkdgGenerationError(
                "low_yield",
                f"only {len(successful)} GFN-FF frames available "
                f"(< fallback {fallback_frames})",
                extra={
                    "n_requested": num_conformers,
                    "n_embedded": len(conformer_ids),
                    "n_gfnff_ok": len(successful),
                    "n_window_accepted": len(window_accepted),
                    "n_accepted": len(successful),
                    "target_accepted": target_accepted,
                    "fallback_frames": fallback_frames,
                },
            )
        accepted = successful[: max(fallback_frames, len(window_accepted))]
        preselect_fallback = "lowest_n"
        logger.warning(
            "ETKDG window accepted %d < target %d; falling back to lowest %d "
            "GFN-FF frames (window=%.2f kcal)",
            len(window_accepted),
            target_accepted,
            len(accepted),
            window,
        )
        log_lines.append(
            f"preselect_fallback=lowest_n n_accepted={len(accepted)}"
        )

    raw_frames = [
        RawFrame(
            index=item["index"],
            symbols=tuple(symbols),
            coords=item["coords"],
            comment=_frame_comment(item["index"], item["energy"], minimum),
        )
        for item in sorted(successful, key=lambda item: item["index"])
    ]
    accepted_frames = [
        RawFrame(
            index=item["index"],
            symbols=tuple(symbols),
            coords=item["coords"],
            comment=_frame_comment(item["index"], item["energy"], minimum)
            + f" raw_index={item['index']}",
        )
        for item in accepted
    ]
    raw_path = directory / "raw.xyz"
    accepted_path = directory / "accepted.xyz"
    write_xyz_frames_atomic(raw_path, raw_frames)
    write_xyz_frames_atomic(accepted_path, accepted_frames)

    stereo_path = directory / "stereo.jsonl"
    stereo_records = [
        {
            "stage": "etkdg_generation",
            "frame_index": int(frame.index),
            "verdict": "not_checked",
            "ok": True,
            "reason": "stereo_gate_disabled",
            "stereo_enforced_by": "ETKDGv3",
            "coords_sha256": "sha256:"
            + contracts.sha256_text(
                ";".join(
                    f"{float(x):.10f},{float(y):.10f},{float(z):.10f}"
                    for x, y, z in frame.coords
                )
            ),
        }
        for frame in raw_frames
    ]
    stereo_path.write_text(
        "\n".join(json.dumps(record, sort_keys=True) for record in stereo_records) + "\n",
        encoding="utf-8",
    )

    raw_order = sorted(successful, key=lambda item: item["index"])
    raw_energies = [item["energy"] for item in raw_order]
    raw_relative = [(energy - minimum) * HARTREE_TO_KCAL for energy in raw_energies]
    manifest = {
        "schema_version": "l4_generation_manifest.v1",
        "engine": "etkdg",
        "engine_version": rdBase.rdkitVersion,
        "model": "etkdg_v3",
        "method": "ETKDGv3",
        "device": "cpu",
        "host": socket.gethostname(),
        "species_id": str(obligation.get("species_id") or ""),
        "role": str(obligation.get("role") or ""),
        "mapped_smiles": mapped_smiles,
        "smiles": str(species.get("smiles") or ""),
        "symbols": [str(item) for item in symbols],
        "natoms": len(symbols),
        "charge": charge,
        "multiplicity": multiplicity,
        "etkdg": {
            "num_conformers": int(num_conformers),
            "n_embedded": len(conformer_ids),
            "num_threads": int(embed_threads),
            "prune_rms_thresh": float(prune_rms),
            "random_seed": int(seed),
            "use_random_coords": bool(use_random_coords),
            "use_small_ring_torsions": bool(use_small_ring),
            "use_macrocycle_torsions": bool(use_macrocycle),
            "enforce_chirality": bool(enforce_chirality),
            "embed_wall_s": embed_wall,
        },
        "gfnff": {
            "method": "GFN-FF",
            "opt_level": opt_level,
            "workers": int(workers),
            "max_failure_fraction": float(max_failure_fraction),
            "wall_s": gfnff_wall,
        },
        "n_frames": len(raw_frames),
        "n_embedded": len(conformer_ids),
        "n_gfnff_ok": len(successful),
        "n_gfnff_failed": len(results) - len(successful),
        "n_accepted": len(accepted_frames),
        "n_window_accepted": len(window_accepted),
        "preselect_fallback": preselect_fallback,
        "fallback_frames": int(fallback_frames),
        "n_stereo_accepted": len(raw_frames),
        "n_rejected": 0,
        "n_mirrored_rescued": 0,
        "stereo_filtered": False,
        "stereo_gate": "disabled",
        "stereo_gate_reason": "etkdg_enforces_chirality",
        "target_accepted": int(target_accepted),
        "preselect_window_kcal": float(window),
        "selection_reference_kcal": 0.0,
        "energy_source": "GFN-FF (xtb --gff --opt)",
        "energies_hartree": [round(value, 10) for value in raw_energies],
        "relative_energies_kcal": [round(value, 6) for value in raw_relative],
        "raw_sha256": _sha256(raw_path),
        "accepted_sha256": _sha256(accepted_path),
        "preflight": {
            "natoms": len(symbols),
            "symbols_sha256": "sha256:"
            + contracts.sha256_text(",".join(str(item) for item in symbols)),
        },
        "embed_wall_s": embed_wall,
        "gfnff_wall_s": gfnff_wall,
        "wall_s": round(time.monotonic() - started, 2),
        "complete": True,
        "reused": False,
        "generation_config_sha256": contracts.hash_json(
            {
                "engine": "etkdg",
                "mapped_smiles": mapped_smiles,
                "symbols": [str(item) for item in symbols],
                "num_conformers": int(num_conformers),
                "prune_rms_thresh": float(prune_rms),
                "random_seed": int(seed),
                "use_random_coords": bool(use_random_coords),
                "use_small_ring_torsions": bool(use_small_ring),
                "use_macrocycle_torsions": bool(use_macrocycle),
                "enforce_chirality": bool(enforce_chirality),
                "preselect_window_kcal": float(window),
                "fallback_frames": int(fallback_frames),
                "gfnff": {
                    "opt_level": opt_level,
                    "workers": int(workers),
                    "max_failure_fraction": float(max_failure_fraction),
                },
                "charge": charge,
                "multiplicity": multiplicity,
            }
        ),
    }
    manifest_path = directory / "generation_manifest.json"
    # The per-seed GFN-FF scratch is not part of the four-file contract: the
    # retained record is raw.xyz (relaxed geometry + E_GFNFF per frame) plus the
    # manifest energies.  Drop gfnff/conf_NNNN/ before publishing.
    manifest["gfnff_work"] = _remove_gfnff_work(directory, manifest)
    write_json_atomic(manifest_path, manifest)
    (directory / "etkdg.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    logger.info(
        "ETKDG generation: requested=%s embedded=%s gfnff_ok=%s window=%s",
        num_conformers,
        len(conformer_ids),
        len(successful),
        len(accepted_frames),
    )
    return _payload_from_manifest(manifest, directory=directory, reused=False)
