"""TS saddle gates: soft-mode threshold and barrier floor."""

from __future__ import annotations

from rph_core.v5.planning import executor


def test_soft_mode_default_and_override() -> None:
    assert executor._ts_soft_mode_cm1({}) == 100.0
    cfg = {"v5": {"planning": {"select": {"ts_soft_mode_cm1": 35}}}}
    assert executor._ts_soft_mode_cm1(cfg) == 35.0
    cfg = {"v5": {"planning": {"select": {"ts_soft_mode_cm1": "40"}}}}
    assert executor._ts_soft_mode_cm1(cfg) == 40.0


def test_barrier_floor_default_and_override() -> None:
    assert executor._ts_min_barrier_kcal({}) == 1.0
    cfg = {"v5": {"planning": {"select": {"ts_min_barrier_kcal": 2.5}}}}
    assert executor._ts_min_barrier_kcal(cfg) == 2.5


def test_invalid_values_fall_back_to_defaults() -> None:
    bad = {"v5": {"planning": {"select": {"ts_soft_mode_cm1": "x", "ts_min_barrier_kcal": None}}}}
    assert executor._ts_soft_mode_cm1(bad) == 100.0
    assert executor._ts_min_barrier_kcal(bad) == 1.0
