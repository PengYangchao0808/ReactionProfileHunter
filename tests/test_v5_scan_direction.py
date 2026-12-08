"""PEB scan-direction policy tests.

The default chain is product-first -> substrate-first -> NEB-TS.  A scan whose
energy maximum sits on the first or last frame is a forced downhill path and
must be rejected before it seeds OptTS.
"""

from __future__ import annotations

import pytest

from rph_core.v5.planning import scan_direction


def test_default_order_is_product_then_substrate() -> None:
    assert scan_direction.scan_direction_order({}) == ("product_first", "substrate_first")


def test_configured_substrate_first_falls_back_to_product() -> None:
    config = {"v5": {"planning": {"select": {"scan_direction": "substrate_first"}}}}
    assert scan_direction.scan_direction_order(config) == (
        "substrate_first",
        "product_first",
    )


def test_unknown_direction_is_rejected() -> None:
    config = {"v5": {"planning": {"select": {"scan_direction": "sideways"}}}}
    with pytest.raises(ValueError):
        scan_direction.scan_direction_order(config)


def test_interior_peak_with_positive_barrier_is_valid() -> None:
    # Product-first profile: minimum at the product, barrier, then separation.
    energies = [-90.0, -89.99, -89.97, -89.95, -89.98, -90.01]
    ok, reason = scan_direction.validate_scan_profile(energies, direction="product_first")
    assert ok is True
    assert reason == "ok"


def test_peak_on_the_last_frame_is_rejected() -> None:
    # The classic failure: the scan keeps climbing towards its end frame, so the
    # "peak" is the last point (row_035: 4.0 -> 1.7 A, maximum at 1.7 A).
    energies = [-89.20, -89.15, -89.10, -89.05, -89.00]
    ok, reason = scan_direction.validate_scan_profile(energies, direction="substrate_first")
    assert ok is False
    assert reason == "peak_at_last_frame"


def test_peak_on_the_first_frame_is_rejected() -> None:
    energies = [-89.0, -89.1, -89.2, -89.3]
    ok, reason = scan_direction.validate_scan_profile(energies, direction="product_first")
    assert ok is False
    assert reason == "peak_at_first_frame"


def test_barrier_below_threshold_is_rejected() -> None:
    # 0.5 kcal/mol is below the 1.0 kcal/mol default.
    energies = [-90.0, -89.9992, -89.9985, -90.001]
    ok, reason = scan_direction.validate_scan_profile(energies, direction="product_first")
    assert ok is False
    assert reason.startswith("barrier_too_small")


def test_too_few_frames_is_rejected() -> None:
    ok, reason = scan_direction.validate_scan_profile([-90.0, -89.0], direction="product_first")
    assert ok is False
    assert reason == "too_few_frames"


def test_far_distance_default_is_capped_below_the_fragment_limit() -> None:
    assert scan_direction.far_distance({}) == 3.2


def test_far_distance_is_clamped_to_the_scan_window() -> None:
    high = {"v5": {"planning": {"select": {"scan_far_distance": 4.5}}}}
    low = {"v5": {"planning": {"select": {"scan_far_distance": 2.0}}}}
    assert scan_direction.far_distance(high) == 4.0
    assert scan_direction.far_distance(low) == 2.8


def test_truncated_scan_with_interior_maximum_still_validates() -> None:
    # row_052: ORCA aborts at the far end after 9 frames; the barrier at 2.28 A
    # is inside the successful window and must remain usable.
    energies = [-81.336, -81.304, -81.279, -81.270, -81.273, -81.277, -81.279, -81.280, -81.280]
    ok, reason = scan_direction.validate_scan_profile(energies, direction="product_first")
    assert ok is True
    assert reason == "ok"
