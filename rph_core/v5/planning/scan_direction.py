"""PEB scan-direction policy.

A relaxed scan along the forming bonds is only informative when its maximum
sits *inside* the scanned window.  A substrate-first scan of a strongly
exergonic reaction often slides downhill into the product without ever showing
a maximum: the peak then lands on the last frame, and seeding OptTS there
lands in a shallow minimum instead of the saddle (row_035).

The default is therefore a **product-first** scan: start from the product
minimum -- a clean minimum with normal bond lengths -- and stretch the forming
bonds outwards.  The barrier is then an interior maximum.  A substrate-first
scan remains as the fallback, and a double-ended NEB-TS is the last resort.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

SCAN_DIRECTIONS: tuple[str, ...] = ("product_first", "substrate_first")
DEFAULT_SCAN_DIRECTION = "product_first"
DEFAULT_MIN_BARRIER_KCAL = 1.0
DEFAULT_SCAN_FAR_DISTANCE = 3.2
KCAL_PER_HARTREE = 627.5094740631


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def scan_direction_order(config: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the direction chain: configured primary first, then the other."""

    planning = (config.get("v5") or {}).get("planning") or {}
    select = planning.get("select") or {}
    primary = _text(select.get("scan_direction"), DEFAULT_SCAN_DIRECTION).lower()
    if primary not in SCAN_DIRECTIONS:
        raise ValueError(
            f"unsupported scan_direction {primary!r}; expected one of {list(SCAN_DIRECTIONS)}"
        )
    return (primary, *(item for item in SCAN_DIRECTIONS if item != primary))


def far_distance(config: Mapping[str, Any], *, minimum: float = 2.8, maximum: float = 4.0) -> float:
    """Far end of the relaxed scan.

    ORCA's GSTEP cannot impose two distance constraints once the forming
    fragments are far enough apart to be perceived as separate (row_052 aborts
    at ~3.4 A).  The barrier sits near 2.3 A and the plateau is reached by
    ~3.2 A, so capping the far end keeps the useful window and avoids the
    abort.  ``v5.planning.select.scan_far_distance`` overrides the default.
    """

    planning = (config.get("v5") or {}).get("planning") or {}
    select = planning.get("select") or {}
    raw = select.get("scan_far_distance", DEFAULT_SCAN_FAR_DISTANCE)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = DEFAULT_SCAN_FAR_DISTANCE
    return max(float(minimum), min(float(maximum), value))


def validate_scan_profile(
    energies: Sequence[float],
    *,
    direction: str,
    min_barrier_kcal: float = DEFAULT_MIN_BARRIER_KCAL,
) -> tuple[bool, str]:
    """A usable scan has an interior maximum and a positive barrier.

    ``energies`` are ordered as the scan runs.  A maximum on the first or last
    frame means the profile is a forced downhill path (the classic
    substrate-first failure) and must not seed OptTS.
    """

    values = [float(item) for item in energies]
    if len(values) < 3:
        return False, "too_few_frames"
    peak = max(range(len(values)), key=lambda index: values[index])
    if peak == 0:
        return False, "peak_at_first_frame"
    if peak == len(values) - 1:
        return False, "peak_at_last_frame"
    barrier = (values[peak] - values[0]) * KCAL_PER_HARTREE
    if barrier < float(min_barrier_kcal):
        return False, f"barrier_too_small:{barrier:.2f}_kcal"
    return True, "ok"


__all__ = [
    "DEFAULT_MIN_BARRIER_KCAL",
    "DEFAULT_SCAN_FAR_DISTANCE",
    "DEFAULT_SCAN_DIRECTION",
    "KCAL_PER_HARTREE",
    "SCAN_DIRECTIONS",
    "far_distance",
    "scan_direction_order",
    "validate_scan_profile",
]
