"""V5 TS-seed selection: reuse V4's S2 knee-shift selector, not the energy peak.

These tests pin the two things that make the V5 wire-up trustworthy:

* the frame that seeds OptTS is the selector's knee-shifted choice, which is
  **not** the highest-energy frame (the historical behaviour), and
* every failure mode of that selection is reported with a reason instead of
  silently falling back to the peak.

They also pin the gas-phase default: a V5 profile/job without a solvent must
render a route with no implicit solvation, while the V4 inherit rule stays
available for callers that leave the solvent unspecified (``None``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rph_core.steps.step2_retro.path_selector import SelectionPolicy
from rph_core.utils.config_loader import load_config
from rph_core.v5.planning import profiles
from rph_core.v5.planning import ts_seed as ts_seed_module
from rph_core.v5.planning.executor import _energy_reference

HARTREE_PER_KCAL = 1.0 / 627.509

FRAME_TEMPLATE = (
    "4\n"
    "frame d={distance:.2f}\n"
    "C 0.000 {height:.3f} 0.0\n"
    "C 1.400 {height:.3f} 0.0\n"
    "C {distance:.3f} 0.000 0.0\n"
    "C {far:.3f} 0.000 0.0\n"
)


def _write_frame(path: Path, distance: float, *, height: float = 6.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        FRAME_TEMPLATE.format(distance=distance, height=height, far=1.4 + distance),
        encoding="utf-8",
    )
    return path


def _scan(
    tmp_path: Path,
    *,
    energies_kcal: tuple[float, ...],
    distances: tuple[float, ...] | None = None,
) -> tuple[list[Path], list[float], Path]:
    count = len(energies_kcal)
    if distances is None:
        distances = tuple(4.0 - 0.19 * index for index in range(count))
    frames = [
        _write_frame(tmp_path / f"frame_{index:02d}.xyz", distance)
        for index, distance in enumerate(distances)
    ]
    energies = [-100.0 + value * HARTREE_PER_KCAL for value in energies_kcal]
    reference = _write_frame(tmp_path / "start.xyz", distances[0])
    return frames, energies, reference


def _default_profile(tmp_path: Path) -> tuple[list[Path], list[float], Path]:
    # Barrier peaking at frame 9 with a curvature knee at frame 8: the selector
    # must move right of the knee, and must not simply take frame 9.
    return _scan(
        tmp_path,
        energies_kcal=(0.0, 0.1, 0.2, 0.4, 0.8, 1.4, 2.0, 2.5, 2.8, 3.0, 2.4, 2.0, 1.8),
    )


def test_selected_seed_is_the_knee_shift_not_the_energy_peak(tmp_path: Path) -> None:
    frames, energies, reference = _default_profile(tmp_path)

    decision = ts_seed_module.select_ts_seed(
        frames=frames,
        energies_hartree=energies,
        forming_bonds=[(0, 2), (1, 3)],
        reference_xyz=reference,
        policy=ts_seed_module.selection_policy(None),
    )

    peak_path, peak_index = ts_seed_module.energy_peak_frame(frames, energies)
    assert peak_index == 9
    assert decision.resolved
    assert decision.selection_mode == "knee_shifted_ts"
    assert decision.frame_index == 10
    # The whole point: the seed is not the maximum-energy frame.
    assert decision.frame_index != peak_index
    assert decision.geometry is not None
    assert decision.geometry.name == "frame_10.xyz"
    assert decision.geometry != peak_path
    evidence = decision.evidence
    assert evidence["selection_algorithm"] == ts_seed_module.SELECTION_ALGORITHM
    assert evidence["knee_frame_index"] == 8
    assert float(evidence["right_shift_A"]) > 0.0
    assert evidence["topology_reference"] == "scan_start_geometry"
    assert evidence["stationary_point_claimed"] is False
    assert "selection" in evidence


def test_energy_peak_frame_is_the_documented_fallback(tmp_path: Path) -> None:
    frames, energies, _reference = _default_profile(tmp_path)

    peak_path, peak_index = ts_seed_module.energy_peak_frame(frames, energies)

    assert peak_index == 9
    assert peak_path is not None
    assert peak_path.name == "frame_09.xyz"


@pytest.mark.parametrize(
    "energies_kcal, reason",
    [
        ((0.0, 1.0), "insufficient_frames"),
    ],
)
def test_short_scan_falls_back_with_a_reason(
    tmp_path: Path, energies_kcal: tuple[float, ...], reason: str
) -> None:
    frames, energies, reference = _scan(tmp_path, energies_kcal=energies_kcal)

    decision = ts_seed_module.select_ts_seed(
        frames=frames,
        energies_hartree=energies,
        forming_bonds=[(0, 2), (1, 3)],
        reference_xyz=reference,
    )

    assert not decision.resolved
    assert decision.geometry is None
    assert decision.selection_mode == ts_seed_module.ENERGY_PEAK_FALLBACK
    assert decision.rejection_reason == reason


def test_missing_frame_energy_is_not_silently_interpolated(tmp_path: Path) -> None:
    frames, energies, reference = _default_profile(tmp_path)
    broken = list(energies)
    broken[5] = None

    decision = ts_seed_module.select_ts_seed(
        frames=frames,
        energies_hartree=broken,
        forming_bonds=[(0, 2), (1, 3)],
        reference_xyz=reference,
    )

    assert not decision.resolved
    assert decision.rejection_reason == "incomplete_energy_vector"


def test_missing_topology_reference_falls_back(tmp_path: Path) -> None:
    frames, energies, reference = _default_profile(tmp_path)
    reference.unlink()

    decision = ts_seed_module.select_ts_seed(
        frames=frames,
        energies_hartree=energies,
        forming_bonds=[(0, 2), (1, 3)],
        reference_xyz=reference,
    )

    assert not decision.resolved
    assert decision.rejection_reason == "topology_reference_missing"


def test_policy_defaults_match_v4_and_disable_the_scaffold_gate() -> None:
    policy = ts_seed_module.selection_policy(None)

    assert isinstance(policy, SelectionPolicy)
    assert policy.min_reaction_progress == pytest.approx(0.35)
    assert policy.ts_right_shift_base_A == pytest.approx(0.15)
    assert policy.ts_right_shift_max_A == pytest.approx(0.40)
    # The V5 topology reference is the scan start, so an RMSD-to-product gate
    # would mean the wrong thing; it must stay off.
    assert policy.require_scaffold_for_search_seed is False


def test_policy_reads_the_v5_config_block() -> None:
    config = {
        "v5": {
            "planning": {
                "select": {
                    "ts_right_shift_base_A": 0.30,
                    "ts_right_shift_max_A": 0.35,
                    "min_reaction_progress": 0.5,
                }
            }
        }
    }

    policy = ts_seed_module.selection_policy(config)

    assert policy.ts_right_shift_base_A == pytest.approx(0.30)
    assert policy.ts_right_shift_max_A == pytest.approx(0.35)
    assert policy.min_reaction_progress == pytest.approx(0.5)
    assert policy.require_scaffold_for_search_seed is False


def test_override_shift_moves_the_seed_to_the_knee_neighbour(tmp_path: Path) -> None:
    frames, energies, reference = _default_profile(tmp_path)
    config = {"v5": {"planning": {"select": {"ts_right_shift_override_A": 0.0}}}}

    decision = ts_seed_module.select_ts_seed(
        frames=frames,
        energies_hartree=energies,
        forming_bonds=[(0, 2), (1, 3)],
        reference_xyz=reference,
        policy=ts_seed_module.selection_policy(config),
    )

    assert decision.resolved
    # A zero shift still clamps to the minimum displacement and therefore lands
    # on the first frame to the right of the knee instead of further downhill.
    assert decision.frame_index is not None
    assert decision.frame_index <= 10


# ---------------------------------------------------------------------------
# Gas phase is the V5 default
# ---------------------------------------------------------------------------


def test_v5_profiles_default_to_gas_phase() -> None:
    config = load_config(None)

    for level in ("L4", "L3", "L2", "L1"):
        profile = profiles.load_profile(level, config)
        assert profile["solvent"] == "", level
        for name, spec in profile["jobs"].items():
            if name == "conformer_generate":
                # GPU generation never touches a QC engine, so it has no
                # solvent key at all; the gas-phase contract applies to QC jobs.
                continue
            assert spec.get("solvent") == "", f"{level}.{name}"


def test_energy_reference_label_follows_the_route() -> None:
    assert _energy_reference({}) == "gas"
    assert _energy_reference({"solvent": ""}) == "gas"
    assert _energy_reference({"solvent": "none"}) == "gas"
    assert _energy_reference({"solvent": "acetone", "solvent_model": "CPCM"}) == "cpcm(acetone)"
    assert _energy_reference({"solvent": "water"}) == "implicit(water)"
