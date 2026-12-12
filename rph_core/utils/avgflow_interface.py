"""Subprocess boundary for the V5 L4 AvgFlow generation step.

The main V5 environment deliberately does **not** import JAX/Flax: AvgFlow
lives in its own venv and is reached through ``scripts/v5/avgflow_generate.py``.
This module owns everything around that boundary:

* preflight (paths, atom count, element whitelist, explicit stereochemistry),
* request construction and the deterministic seed policy,
* timeout and exit-code mapping (10 no GPU, 11 OOM, 12 atom limit, 13 ckpt),
* output validation (symbols must match ``AddHs(mapped_smiles)`` exactly),
* atomicity (the launcher writes ``.tmp`` files and renames them).

Nothing here launches a QC program by itself except through that one script.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from rph_core.utils.launch_guard import require_launch_permit
from rph_core.v5 import contracts

logger = logging.getLogger(__name__)

#: AvgFlow ``dataset=drugs`` element table (``data_utils.py``).  Anything else
#: fails at model input time with an opaque ``KeyError``; preflight it instead.
AVGFLOW_ELEMENTS: frozenset[str] = frozenset(
    {
        "H", "Li", "B", "C", "N", "O", "F", "Na", "Mg", "Al", "Si", "P", "S",
        "Cl", "K", "Ca", "V", "Cr", "Mn", "Cu", "Zn", "Ga", "Ge", "As", "Se",
        "Br", "Ag", "In", "Sb", "I", "Gd", "Pt", "Au", "Hg", "Bi",
    }
)

EXIT_NO_GPU = 10
EXIT_OOM = 11
EXIT_ATOM_LIMIT = 12
EXIT_CHECKPOINT = 13
EXIT_LOW_YIELD = 14

_MANIFEST_SCHEMA = "avgflow_generation.v1"


class AvgFlowError(RuntimeError):
    """A generation failure with a stable machine-readable code."""

    def __init__(self, code: int, reason: str, detail: str = "") -> None:
        self.code = int(code)
        self.reason = str(reason)
        self.detail = str(detail)
        message = f"avgflow_{self.code}:{self.reason}"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


@dataclass(frozen=True)
class AvgFlowConfig:
    enabled: bool
    repo: Path | None
    python: Path | None
    checkpoint: Path | None
    generation_config: Path | None
    device: str
    batch_size: int
    batch_fallbacks: tuple[int, ...]
    n_steps: int
    solver: str
    t_schedule: str
    max_atoms_exclusive: int
    timeout_seconds: int

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "AvgFlowConfig":
        raw = dict((config.get("v5") or {}).get("avgflow") or {})
        return cls(
            enabled=bool(raw.get("enabled", False)),
            repo=_optional_path(raw.get("repo")),
            python=_optional_path(raw.get("python")),
            checkpoint=_optional_path(raw.get("checkpoint")),
            generation_config=_optional_path(raw.get("generation_config")),
            device=str(raw.get("device") or "gpu"),
            batch_size=int(raw.get("batch_size") or 64),
            batch_fallbacks=tuple(int(item) for item in raw.get("batch_fallbacks") or (32, 16)),
            n_steps=int(raw.get("n_steps") or 100),
            solver=str(raw.get("solver") or "euler"),
            t_schedule=str(raw.get("t_schedule") or "uniform"),
            max_atoms_exclusive=int(raw.get("max_atoms_exclusive") or 100),
            timeout_seconds=int(raw.get("timeout_seconds") or 5400),
        )


def _optional_path(value: Any) -> Path | None:
    text = str(value or "").strip()
    return Path(text) if text else None


def expected_symbols(mapped_smiles: str) -> tuple[str, ...]:
    """Return the AvgFlow output atom order for ``mapped_smiles``.

    AvgFlow emits ``Chem.AddHs(Chem.MolFromSmiles(smiles))`` order: heavy atoms
    in SMILES parse order, hydrogens appended.  Callers must pass the *mapped*
    SMILES so the order matches the V5 geometry index space.
    """

    try:
        from rdkit import Chem
    except ImportError as exc:  # pragma: no cover - rdkit is a hard dependency
        raise AvgFlowError(EXIT_ATOM_LIMIT, "rdkit_missing", str(exc)) from exc
    mol = Chem.MolFromSmiles(str(mapped_smiles or ""))
    if mol is None:
        raise AvgFlowError(EXIT_ATOM_LIMIT, "invalid_mapped_smiles")
    if len(Chem.GetMolFrags(mol)) > 1:
        raise AvgFlowError(EXIT_ATOM_LIMIT, "multi_fragment")
    return tuple(atom.GetSymbol() for atom in Chem.AddHs(mol).GetAtoms())


def preflight(
    species: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    stereo: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate everything that can be checked without a GPU."""

    cfg = AvgFlowConfig.from_config(config)
    if not cfg.enabled:
        raise AvgFlowError(EXIT_CHECKPOINT, "avgflow_disabled")
    for label, path in (
        ("repo", cfg.repo),
        ("python", cfg.python),
        ("checkpoint", cfg.checkpoint),
    ):
        if path is None or not Path(path).exists():
            raise AvgFlowError(EXIT_CHECKPOINT, f"{label}_missing", str(path or ""))
    if cfg.generation_config is not None and not Path(cfg.generation_config).is_file():
        raise AvgFlowError(
            EXIT_CHECKPOINT,
            "generation_config_missing",
            str(cfg.generation_config),
        )
    mapped = str(species.get("mapped_smiles") or "").strip()
    if not mapped:
        raise AvgFlowError(EXIT_ATOM_LIMIT, "missing_mapped_smiles")
    # Enforce the same stereo contract before a 5400 s GPU generation run.
    # A model that is blind to configuration must not be asked to sample a
    # molecule whose target stereo cannot be stated unambiguously.
    try:
        from rph_core.utils.stereo_filter import StereoError, extract_stereo_targets

        stereo_cfg = dict(stereo or {})
        extract_stereo_targets(
            mapped,
            require_explicit=bool(stereo_cfg.get("require_explicit", True)),
            exclude_nitrogen_centres=bool(
                stereo_cfg.get("exclude_nitrogen_centres", True)
            ),
        )
    except StereoError as exc:
        raise AvgFlowError(
            EXIT_ATOM_LIMIT,
            f"stereo_{exc.code}",
            str(exc),
        ) from exc
    symbols = expected_symbols(mapped)
    if len(symbols) >= cfg.max_atoms_exclusive:
        raise AvgFlowError(
            EXIT_ATOM_LIMIT,
            "natoms_exceeds_limit",
            f"{len(symbols)} >= {cfg.max_atoms_exclusive}",
        )
    unknown = sorted({symbol for symbol in symbols if symbol not in AVGFLOW_ELEMENTS})
    if unknown:
        raise AvgFlowError(EXIT_ATOM_LIMIT, "element_not_supported", ",".join(unknown))
    return {
        "natoms": len(symbols),
        "symbols": list(symbols),
        "checkpoint_sha256": contracts.sha256_file(cfg.checkpoint),
    }


def job_seed(*, run_id: str, obligation_id: str, species_id: str) -> int:
    """Deterministic per-job seed (JAX key) shared by a rerun of the same job."""

    digest = contracts.hash_json(
        {
            "run_id": str(run_id or ""),
            "obligation_id": str(obligation_id or ""),
            "species_id": str(species_id or ""),
        }
    )
    return int(str(digest).replace("sha256:", "")[:8], 16)


def np_seed_from_job_seed(seed: int) -> int:
    # AvgFlow flips random signs of positional encodings through np.random
    # (``data_utils.py``), so the numpy RNG must be seeded as well.
    return int(seed) ^ 0x5EED


@dataclass(frozen=True)
class AvgFlowRequest:
    mapped_smiles: str
    n_seeds: int  # hard raw cap (max_raw_conformers)
    seed: int
    np_seed: int
    symbols: tuple[str, ...]
    target_accepted: int = 0
    rounds: tuple[int, ...] = field(default_factory=tuple)
    work_dir: Path | None = None


def _round_sizes(n_seeds: int, round_raw_size: int) -> tuple[int, ...]:
    size = max(1, int(round_raw_size))
    remaining = max(0, int(n_seeds))
    rounds: list[int] = []
    while remaining > 0:
        take = min(size, remaining)
        rounds.append(take)
        remaining -= take
    return tuple(rounds)


def _count_xyz_frames(path: Path) -> int:
    """Count complete frames in a (possibly multi-frame) XYZ file."""

    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    frames = 0
    cursor = 0
    while cursor < len(lines):
        stripped = lines[cursor].strip()
        if not stripped:
            cursor += 1
            continue
        try:
            natoms = int(stripped)
        except ValueError:
            return 0
        if natoms <= 0:
            return 0
        cursor += 2 + natoms
        if cursor > len(lines):
            return 0
        frames += 1
    return frames


def _payload_from_manifest(
    manifest: Mapping[str, Any],
    *,
    checks: Mapping[str, Any],
    cfg: AvgFlowConfig,
    raw_path: Path,
    accepted_path: Path,
    stereo_path: Path,
    manifest_path: Path,
    log_path: Path,
    reused: bool,
) -> dict[str, Any]:
    """Build the job payload and the generator evidence block."""

    stereo = dict(manifest.get("stereo") or {})
    target = int(manifest.get("target_accepted") or 0)
    n_accepted = int(manifest.get("n_accepted") or 0)
    return {
        "raw_xyz": str(raw_path),
        "accepted_xyz": str(accepted_path),
        "stereo_jsonl": str(stereo_path),
        "generation_manifest": str(manifest_path),
        "log": str(log_path),
        "n_frames": int(manifest.get("n_frames") or 0),
        "n_accepted": n_accepted,
        "target_accepted": target,
        "raw_sha256": str(manifest.get("raw_sha256") or ""),
        "accepted_sha256": str(manifest.get("accepted_sha256") or ""),
        "reused": bool(reused),
        "evidence": {
            "model": str(manifest.get("model") or "avgflow_64m"),
            "checkpoint_sha256": checks["checkpoint_sha256"],
            "preflight": {
                "natoms": checks["natoms"],
                "symbols_sha256": "sha256:"
                + __import__("hashlib")
                .sha256(",".join(checks["symbols"]).encode("utf-8"))
                .hexdigest(),
            },
            "n_steps": int(manifest.get("n_steps") or cfg.n_steps),
            "solver": str(manifest.get("solver") or cfg.solver),
            "t_schedule": str(manifest.get("t_schedule") or cfg.t_schedule),
            "batch_size": int(manifest.get("batch_size") or cfg.batch_size),
            "device": str(manifest.get("device") or cfg.device),
            "jax_version": str(manifest.get("jax_version") or ""),
            "job_seed": int(manifest.get("job_seed") or 0),
            "np_random_seed": int(manifest.get("np_seed") or 0),
            "n_seeds_raw": int(manifest.get("n_frames") or 0),
            "max_raw_conformers": int(manifest.get("max_raw_conformers") or 0),
            "target_accepted": target,
            "n_accepted": n_accepted,
            "stereo_filtered": bool(manifest.get("stereo_filtered", False)),
            "stereo": stereo,
            "rounds": list(manifest.get("rounds") or ()),
            "generation_config_sha256": manifest.get("generation_config_sha256"),
            "reused": bool(reused),
            "wall_s": manifest.get("wall_s"),
        },
    }

def _manifest_matches(
    manifest: Mapping[str, Any],
    *,
    mapped_smiles: str,
    symbols: tuple[str, ...],
    max_raw: int,
    target_accepted: int,
    checkpoint_sha256: str,
    generation_config_sha256: str | None = None,
) -> bool:
    if not manifest.get("complete"):
        return False
    n_frames = int(manifest.get("n_frames") or 0)
    if n_frames <= 0 or n_frames > int(max_raw):
        return False
    if target_accepted > 0:
        if not manifest.get("stereo_filtered"):
            return False
        n_accepted = int(manifest.get("n_accepted") or 0)
        if n_accepted < int(target_accepted) or n_accepted > n_frames:
            return False
    elif n_frames != int(max_raw):
        # Legacy fixed-budget mode keeps its exact-frame contract.
        return False
    if tuple(str(item) for item in manifest.get("symbols") or ()) != symbols:
        return False
    if str(manifest.get("smiles") or "") != mapped_smiles:
        return False
    expected = str(manifest.get("checkpoint_sha256") or "")
    if expected and expected.split(":", 1)[-1] != str(checkpoint_sha256).split(":", 1)[-1]:
        return False
    recorded_config = str(manifest.get("generation_config_sha256") or "")
    current_config = str(generation_config_sha256 or "")
    if recorded_config or current_config:
        if recorded_config.split(":", 1)[-1] != current_config.split(":", 1)[-1]:
            return False
    return True

def generate_raw_ensemble(
    *,
    species: Mapping[str, Any],
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    """Generate a stereo-valid seed bank; returns the job payload.

    The GPU job now owns the raw stereo gate: the launcher generates rounds
    until ``target_accepted`` frames pass the mirror-rescue filter (or the raw
    cap is reached).  ``accepted.xyz`` is the CPU job's input; ``raw.xyz`` is
    retained for provenance/diagnostics.
    """

    cfg = AvgFlowConfig.from_config(config)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    parameters = dict(options.get("parameters") or {})
    target_accepted = int(parameters.get("target_accepted") or 0)
    max_raw = int(
        parameters.get("max_raw_conformers")
        or parameters.get("n_seeds_raw")
        or 4096
    )
    round_raw_size = int(parameters.get("round_raw_size") or 2048)
    if target_accepted < 0:
        raise AvgFlowError(EXIT_ATOM_LIMIT, "negative_target_accepted", str(target_accepted))
    if target_accepted > max_raw:
        raise AvgFlowError(
            EXIT_ATOM_LIMIT,
            "target_exceeds_raw_budget",
            f"{target_accepted} > {max_raw}",
        )

    checks = preflight(species, config, stereo=parameters.get("stereo"))
    seed = job_seed(
        run_id=str(obligation.get("run_id") or ""),
        obligation_id=str(obligation.get("obligation_id") or ""),
        species_id=str(species.get("species_id") or ""),
    )
    request = AvgFlowRequest(
        mapped_smiles=str(species.get("mapped_smiles") or ""),
        n_seeds=max_raw,
        target_accepted=target_accepted,
        seed=seed,
        np_seed=np_seed_from_job_seed(seed),
        symbols=tuple(checks["symbols"]),
        rounds=_round_sizes(max_raw, round_raw_size),
        work_dir=directory,
    )
    raw_path = directory / "raw.xyz"
    accepted_path = directory / "accepted.xyz"
    stereo_path = directory / "stereo.jsonl"
    manifest_path = directory / "generation_manifest.json"
    log_path = directory / "avgflow.log"
    current_config_sha = (
        "sha256:" + contracts.sha256_file(cfg.generation_config)
        if cfg.generation_config is not None
        else None
    )

    # A completed job is reusable without touching the GPU: raw/accepted hashes
    # and the symbol table are the completion proof.
    if raw_path.is_file() and manifest_path.is_file() and (
        target_accepted <= 0 or accepted_path.is_file()
    ):
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        if isinstance(existing, Mapping) and _manifest_matches(
            existing,
            mapped_smiles=request.mapped_smiles,
            symbols=request.symbols,
            max_raw=max_raw,
            target_accepted=target_accepted,
            checkpoint_sha256=checks["checkpoint_sha256"],
            generation_config_sha256=current_config_sha,
        ):
            raw_ok = contracts.sha256_file(raw_path).lower() == str(
                existing.get("raw_sha256") or ""
            ).split(":", 1)[-1].lower()
            accepted_ok = True
            if target_accepted > 0:
                accepted_ok = contracts.sha256_file(accepted_path).lower() == str(
                    existing.get("accepted_sha256") or ""
                ).split(":", 1)[-1].lower()
                if accepted_ok and _count_xyz_frames(accepted_path) != int(
                    existing.get("n_accepted") or 0
                ):
                    accepted_ok = False
            if not raw_ok:
                logger.warning("avgflow raw hash mismatch; regenerating")
            elif not accepted_ok:
                logger.warning("avgflow accepted hash mismatch; regenerating")
            else:
                logger.info("avgflow generation reused: %s", directory)
                return _payload_from_manifest(
                    existing,
                    checks=checks,
                    cfg=cfg,
                    raw_path=raw_path,
                    accepted_path=accepted_path,
                    stereo_path=stereo_path,
                    manifest_path=manifest_path,
                    log_path=log_path,
                    reused=True,
                )

    # No external program may start without a qc launch permit (plan §11.1).
    require_launch_permit("utils.avgflow_interface.generate_raw_ensemble", "qc")
    launcher = Path(__file__).resolve().parents[2] / "scripts" / "v5" / "avgflow_generate.py"
    if not launcher.is_file():
        raise AvgFlowError(EXIT_CHECKPOINT, "launcher_missing", str(launcher))

    command = [
        str(cfg.python),
        str(launcher),
        "--repo",
        str(cfg.repo),
        "--checkpoint",
        str(cfg.checkpoint),
        "--smiles",
        request.mapped_smiles,
        "--n-seeds",
        str(max_raw),
        "--target-accepted",
        str(target_accepted),
        "--round-size",
        str(round_raw_size),
        "--seed",
        str(request.seed),
        "--np-seed",
        str(request.np_seed),
        "--device",
        cfg.device,
        "--batch",
        str(cfg.batch_size),
        "--batch-fallbacks",
        ",".join(str(item) for item in cfg.batch_fallbacks),
        "--steps",
        str(cfg.n_steps),
        "--solver",
        cfg.solver,
        "--t-schedule",
        cfg.t_schedule,
        "--max-atoms",
        str(cfg.max_atoms_exclusive),
        "--out",
        str(directory),
    ]
    stereo_parameters = dict(parameters.get("stereo") or {})
    if not bool(stereo_parameters.get("require_explicit", True)):
        command.append("--no-stereo-require-explicit")
    if not bool(stereo_parameters.get("exclude_nitrogen_centres", True)):
        command.append("--no-stereo-exclude-nitrogen")
    if not bool(stereo_parameters.get("rescue_global_mirror", True)):
        command.append("--no-stereo-rescue-mirror")
    if cfg.generation_config is not None:
        command.extend(["--generation-config", str(cfg.generation_config)])
    logger.info(
        "avgflow preflight passed: natoms=%d target_accepted=%d max_raw=%d seed=%d",
        checks["natoms"],
        target_accepted,
        max_raw,
        seed,
    )
    # The design puts the generation lock at the run root, not inside one
    # job directory: two different GPU jobs must not race for the node.
    lock_dir = directory
    if directory.parent.name == "jobs" and directory.parent.parent.name == "work":
        lock_dir = directory.parents[2]
    lock_path = lock_dir / ".avgflow_gpu.lock"
    lock_handle = lock_path.open("w", encoding="utf-8")
    try:
        try:
            import fcntl

            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AvgFlowError(
                EXIT_OOM, "gpu_busy", f"another generation holds {lock_path}"
            ) from exc
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=max(60, cfg.timeout_seconds),
            )
        except subprocess.TimeoutExpired as exc:
            raise AvgFlowError(EXIT_OOM, "timeout", f"{cfg.timeout_seconds}s") from exc
        except OSError as exc:
            raise AvgFlowError(EXIT_CHECKPOINT, "launcher_os_error", str(exc)) from exc
        log_path.write_text(
            (completed.stdout or "") + (completed.stderr or ""),
            encoding="utf-8",
            errors="replace",
        )
        if completed.returncode != 0:
            allowed = {
                EXIT_NO_GPU,
                EXIT_OOM,
                EXIT_ATOM_LIMIT,
                EXIT_CHECKPOINT,
                EXIT_LOW_YIELD,
            }
            code = completed.returncode if completed.returncode in allowed else EXIT_OOM
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or [""]
            reason = "low_stereo_yield" if code == EXIT_LOW_YIELD else "launcher_failed"
            raise AvgFlowError(code, reason, detail[0][:400])
    finally:
        try:
            lock_handle.close()
        except OSError:  # pragma: no cover - best-effort lock release
            pass

    required = [raw_path, manifest_path]
    if target_accepted > 0:
        required.extend([accepted_path, stereo_path])
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise AvgFlowError(EXIT_OOM, "missing_outputs", ",".join(missing))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, Mapping):
        raise AvgFlowError(EXIT_OOM, "invalid_manifest")
    symbols = tuple(str(item) for item in manifest.get("symbols") or ())
    if symbols != request.symbols:
        raise AvgFlowError(
            EXIT_ATOM_LIMIT,
            "atom_order_mismatch",
            f"manifest={len(symbols)} expected={len(request.symbols)}",
        )
    n_frames = int(manifest.get("n_frames") or 0)
    if n_frames <= 0 or n_frames > max_raw:
        raise AvgFlowError(
            EXIT_OOM,
            "incomplete_generation",
            f"n_frames={n_frames} max_raw={max_raw}",
        )
    raw_frames = _count_xyz_frames(raw_path)
    if raw_frames != n_frames:
        raise AvgFlowError(
            EXIT_OOM,
            "raw_frame_mismatch",
            f"file={raw_frames} manifest={n_frames}",
        )
    if target_accepted <= 0 and n_frames != max_raw:
        raise AvgFlowError(
            EXIT_OOM,
            "incomplete_generation",
            f"n_frames={n_frames} expected={max_raw}",
        )
    if target_accepted > 0:
        n_accepted = int(manifest.get("n_accepted") or 0)
        if n_accepted > n_frames:
            raise AvgFlowError(
                EXIT_OOM,
                "accepted_exceeds_raw",
                f"accepted={n_accepted} raw={n_frames}",
            )
        if n_accepted < target_accepted:
            raise AvgFlowError(
                EXIT_LOW_YIELD,
                "low_stereo_yield",
                f"accepted={n_accepted} target={target_accepted} raw={n_frames}",
            )
        accepted_frames = _count_xyz_frames(accepted_path)
        if accepted_frames != n_accepted:
            raise AvgFlowError(
                EXIT_OOM,
                "accepted_frame_mismatch",
                f"file={accepted_frames} manifest={n_accepted}",
            )
    return _payload_from_manifest(
        manifest,
        checks=checks,
        cfg=cfg,
        raw_path=raw_path,
        accepted_path=accepted_path,
        stereo_path=stereo_path,
        manifest_path=manifest_path,
        log_path=log_path,
        reused=False,
    )


__all__ = [
    "AVGFLOW_ELEMENTS",
    "AvgFlowConfig",
    "AvgFlowError",
    "AvgFlowRequest",
    "EXIT_ATOM_LIMIT",
    "EXIT_CHECKPOINT",
    "EXIT_LOW_YIELD",
    "EXIT_NO_GPU",
    "EXIT_OOM",
    "expected_symbols",
    "generate_raw_ensemble",
    "job_seed",
    "np_seed_from_job_seed",
    "preflight",
]
