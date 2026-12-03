"""Pick the TS starting geometry out of a relaxed forming-bond scan.

A relaxed scan's energy maximum is **not** the transition state: the scan keeps
relaxing along the forming-bond coordinate, so the highest frame sits too far
toward the product and an OptTS started there slides into the product minimum.
V4 solved this in :mod:`rph_core.steps.step2_retro.path_selector` with a
knee-anchored, span-proportional right shift over topology-valid frames
(``endpoint_knee_shift_midpoint_v1``): the seed is displaced from the curvature
knee toward the product by ``max(base, span_fraction * span)``, clamped, and the
frame closest to that target is taken.

V5 **reuses** that selector rather than reimplementing it -- one algorithm, one
set of defaults, one set of diagnostics -- and only translates V5's exchange
files into the selector's :class:`PathProfile`:

* V5 scan frames live in the step's *reactant* index space and run
  reactant -> product, so the topology reference handed to the profile is the
  scan's **start** geometry (V4's PEB scan ran product -> reactant, which is why
  its reference was the product geometry).  ``PathFrameEvidence.rmsd_to_product``
  therefore means "RMSD to the scan start" here; the scaffold gate that consumes
  it is disabled and that fact is recorded in the decision evidence.
* the selection policy comes from ``v5.planning.select``; every key that is
  absent falls back to :class:`SelectionPolicy`'s defaults, so an empty block is
  valid and reproduces V4's behaviour.

Nothing in this module launches QC: it reads the scan frames that already exist
on disk and returns a path to the chosen one.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.steps.step2_retro.path_profile import build_orca_scan_profile
from rph_core.steps.step2_retro.path_selector import (
    SelectionPolicy,
    policy_from_config,
    select_path_seeds,
)

logger = logging.getLogger(__name__)

#: Identifier of the reused V4 selection algorithm (recorded in asset evidence).
SELECTION_ALGORITHM = "endpoint_knee_shift_midpoint_v1"

#: Why the scan's energy maximum is a fallback rather than the default choice.
ENERGY_PEAK_FALLBACK = "energy_peak_fallback"


@dataclass(frozen=True)
class TsSeedDecision:
    """Outcome of the TS-seed selection for one relaxed scan."""

    geometry: Path | None
    frame_index: int | None
    selection_mode: str
    confidence: str | None = None
    rejection_reason: str | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def resolved(self) -> bool:
        return self.geometry is not None and self.frame_index is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "selection_mode": self.selection_mode,
            "frame_index": self.frame_index,
            "geometry": None if self.geometry is None else str(self.geometry),
            "confidence": self.confidence,
            "rejection_reason": self.rejection_reason,
            "evidence": dict(self.evidence),
        }


def selection_policy(config: Mapping[str, Any] | None = None) -> SelectionPolicy:
    """Build the selector policy from ``v5.planning.select``.

    An absent or empty block yields :class:`SelectionPolicy` defaults, i.e. the
    same behaviour as V4 with no selection overrides.
    """

    v5_cfg = config.get("v5") if isinstance(config, Mapping) else None
    planning = v5_cfg.get("planning") if isinstance(v5_cfg, Mapping) else None
    select_cfg = planning.get("select") if isinstance(planning, Mapping) else None
    policy = policy_from_config(select_cfg if isinstance(select_cfg, Mapping) else {})
    # The profile's topology/scaffold reference is the scan start, not the
    # product, so an RMSD-to-product admission gate would be meaningless here.
    policy.require_scaffold_for_search_seed = False
    return policy


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def energy_peak_frame(
    frames: Sequence[Path | str],
    energies_hartree: Sequence[Any],
) -> tuple[Path | None, int | None]:
    """Return the highest-energy frame and its index (the historical choice)."""

    best: tuple[float, int, Path] | None = None
    for index, frame in enumerate(frames):
        if index >= len(energies_hartree):
            break
        energy = _finite(energies_hartree[index])
        path = Path(frame)
        if energy is None or not path.is_file():
            continue
        if best is None or energy > best[0]:
            best = (energy, index, path)
    if best is None:
        return None, None
    return best[2], best[1]


def select_ts_seed(
    *,
    frames: Sequence[Path | str],
    energies_hartree: Sequence[Any],
    forming_bonds: Sequence[tuple[int, int]],
    reference_xyz: Path | str,
    policy: SelectionPolicy | None = None,
    source_provenance: Mapping[str, Any] | None = None,
) -> TsSeedDecision:
    """Run the V4 knee-shift selector on one V5 relaxed scan.

    ``reference_xyz`` is the scan's **start** geometry: it defines the expected
    bond graph (the forming bonds are, by construction, not yet present) and the
    coordinate direction.  Returns an unresolved decision with a reason when the
    scan cannot support a selection -- the caller then falls back to the energy
    peak and records why.
    """

    frame_paths = [Path(frame) for frame in frames]
    energies = [_finite(value) for value in energies_hartree]
    evidence: dict[str, Any] = {
        "selection_algorithm": SELECTION_ALGORITHM,
        "frame_count": len(frame_paths),
        "topology_reference": "scan_start_geometry",
        "scaffold_gate": "disabled_start_geometry_reference",
    }

    if len(frame_paths) < 3:
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="insufficient_frames",
            evidence=evidence,
        )
    if len(energies) != len(frame_paths) or any(value is None for value in energies):
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="incomplete_energy_vector",
            evidence=evidence,
        )
    if not forming_bonds:
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="no_forming_bonds",
            evidence=evidence,
        )
    reference_path = Path(reference_xyz)
    if not reference_path.is_file():
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="topology_reference_missing",
            evidence=evidence,
        )
    missing = [str(path.name) for path in frame_paths if not path.is_file()]
    if missing:
        evidence["missing_frames"] = missing[:5]
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="frame_missing",
            evidence=evidence,
        )

    profile = build_orca_scan_profile(
        frames=frame_paths,
        energies_hartree=[float(value) for value in energies],  # type: ignore[arg-type]
        forming_bonds=[(int(a), int(b)) for a, b in forming_bonds],
        product_xyz=reference_path,
        energy_source="orca_relaxed_scan",
        source_provenance=dict(source_provenance or {}),
    )
    if not profile.complete:
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="incomplete_profile",
            evidence=evidence,
        )

    resolved_policy = policy if policy is not None else selection_policy(None)
    selection = select_path_seeds(profile, resolved_policy)
    selection_payload = selection.to_dict()
    evidence["selection"] = selection_payload
    evidence["s2_state"] = selection.s2_state
    evidence["seed_evidence"] = selection.seed_evidence

    seed = selection.ts_search_seed
    if not seed or not seed.get("xyz"):
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason=selection.rejection_reason or "selector_unresolved",
            evidence=evidence,
        )
    seed_path = Path(str(seed["xyz"]))
    if not seed_path.is_file():
        return TsSeedDecision(
            geometry=None,
            frame_index=None,
            selection_mode=ENERGY_PEAK_FALLBACK,
            rejection_reason="seed_frame_missing",
            evidence=evidence,
        )
    frame_index = seed.get("frame_index")
    evidence["knee_frame_index"] = seed.get("knee_frame_index")
    evidence["right_shift_A"] = seed.get("right_shift_A")
    evidence["selection_mode_detail"] = seed.get("selection_mode")
    evidence["stationary_point_claimed"] = bool(seed.get("stationary_point_claimed", False))
    return TsSeedDecision(
        geometry=seed_path,
        frame_index=None if frame_index is None else int(frame_index),
        selection_mode=str(seed.get("selection_mode") or "knee_shifted_ts"),
        confidence=None if seed.get("confidence") is None else str(seed.get("confidence")),
        rejection_reason=None,
        evidence=evidence,
    )


__all__ = [
    "ENERGY_PEAK_FALLBACK",
    "SELECTION_ALGORITHM",
    "TsSeedDecision",
    "energy_peak_frame",
    "select_ts_seed",
    "selection_policy",
]
