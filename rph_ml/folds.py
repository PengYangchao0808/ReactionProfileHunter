"""Frozen group folds for the V5 training ledger (leakage-free splits).

Grouping contract (plan section 7, "防泄漏实现"):

* outer folds are frozen by the approved active-substrate identity
  (``group_id``; while P has not assigned one, the canonical substrate
  combination is the fallback),
* every product/pathway of the same experiment shares the group, so all rows
  of an experiment land in one fold,
* repeated conditions of the same substrate share a fold,
* a dotted two-component substrate keeps its whole combination as the group,
* inner folds are built **inside a training fold only**, again grouped by
  ``group_id``; a substrate never spans an outer or inner split.

Fold assignment is deterministic: groups are ordered by descending size then by
``hash(seed, group_id)`` and greedily placed into the currently smallest fold.
No RNG state is used, so the same ledger always produces the same folds.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5.contracts import (
    FILE_FOLD_ASSIGNMENTS,
    FOLD_COLUMNS,
    ContractError,
    hash_json,
    utc_now_iso,
)
from rph_ml.observations import load_observations

logger = logging.getLogger(__name__)

DEFAULT_N_SPLITS = 5
DEFAULT_INNER_SPLITS = 3
DEFAULT_SEED = 42
DEFAULT_INNER_SEED = 43


def _group_order(groups: Sequence[str], seed: int) -> list[str]:
    counts: dict[str, int] = {}
    for group in groups:
        text = str(group)
        counts[text] = counts.get(text, 0) + 1
    return sorted(
        counts,
        key=lambda group: (-counts[group], hash_json({"seed": int(seed), "group_id": group})),
    )


def assign_group_folds(
    groups: Sequence[str],
    *,
    n_splits: int = DEFAULT_N_SPLITS,
    seed: int = DEFAULT_SEED,
    prefix: str = "outer",
) -> np.ndarray:
    """Assign every element to a balanced fold without splitting any group.

    Returns an array of fold labels (``outer_0`` ...) aligned with ``groups``.
    """

    values = [str(group) for group in groups]
    if not values:
        raise ContractError("cannot assign folds for an empty group sequence")
    unique = sorted(set(values))
    if len(unique) < 2:
        raise ContractError("at least two distinct substrate groups are required to build folds")
    requested = int(n_splits)
    if requested < 2:
        raise ContractError(f"n_splits must be >= 2, got {n_splits!r}")
    folds = min(requested, len(unique))
    counts = {group: values.count(group) for group in unique}
    sizes = [0] * folds
    assignment: dict[str, int] = {}
    for group in _group_order(values, seed):
        target = min(range(folds), key=lambda index: (sizes[index], index))
        assignment[group] = target
        sizes[target] += counts[group]
    labels = [f"{prefix}_{assignment[group]}" for group in values]
    logger.debug("assigned %d groups to %d folds (fold sizes=%s)", len(unique), folds, sizes)
    return np.asarray(labels, dtype=object)


def make_folds(
    observations: pd.DataFrame | Path | str | Mapping[str, Any],
    *,
    n_splits: int = DEFAULT_N_SPLITS,
    seed: int = DEFAULT_SEED,
    group_column: str = "group_id",
) -> pd.DataFrame:
    """Build the frozen outer fold assignment for every observation."""

    frame = load_observations(observations)
    if group_column not in frame.columns:
        raise ContractError(f"observations are missing the grouping column {group_column!r}")
    groups = frame[group_column].astype(object)
    if groups.isna().any():
        missing = frame.loc[groups.isna(), "observation_id"].tolist()
        raise ContractError(f"observations without a {group_column!r} cannot be folded: {missing}")
    fold_ids = assign_group_folds(groups.tolist(), n_splits=n_splits, seed=seed, prefix="outer")
    folds = pd.DataFrame(
        {
            "observation_id": frame["observation_id"].astype(str).tolist(),
            "group_id": groups.astype(str).tolist(),
            "fold_id": fold_ids.tolist(),
            "split_role": ["outer"] * len(frame),
        }
    )
    validate_folds(folds, frame)
    logger.info("froze %d observations into %d outer folds", len(folds), folds["fold_id"].nunique())
    return folds


def inner_splits(
    groups: Sequence[str],
    *,
    n_splits: int = DEFAULT_INNER_SPLITS,
    seed: int = DEFAULT_INNER_SEED,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return grouped inner folds *relative to the given training rows*."""

    values = [str(group) for group in groups]
    unique = set(values)
    folds = min(int(n_splits), len(unique))
    if folds < 2 or len(values) < 2:
        return []
    labels = assign_group_folds(values, n_splits=folds, seed=seed, prefix="inner")
    splits: list[tuple[np.ndarray, np.ndarray]] = []
    for label in sorted(set(labels.tolist())):
        validation = np.flatnonzero(labels == label)
        training = np.flatnonzero(labels != label)
        if len(training) == 0 or len(validation) == 0:
            continue
        splits.append((training, validation))
    return splits


def validate_folds(folds: pd.DataFrame, observations: pd.DataFrame | None = None) -> None:
    """Validate the fold contract and prove there is no group leakage."""

    missing = [column for column in FOLD_COLUMNS if column not in folds.columns]
    if missing:
        raise ContractError(f"fold table is missing columns: {missing}")
    if folds.empty:
        raise ContractError("fold table must not be empty")
    if folds["observation_id"].duplicated().any():
        raise ContractError("fold table contains duplicate observation_id values")
    grouped = folds.groupby("group_id")["fold_id"].nunique()
    leaking = grouped[grouped > 1]
    if not leaking.empty:
        raise ContractError(f"substrate groups span multiple folds: {sorted(leaking.index.tolist())[:5]}")
    if observations is not None:
        missing_observations = set(observations["observation_id"].astype(str)) - set(folds["observation_id"].astype(str))
        if missing_observations:
            raise ContractError(f"fold table is missing observations: {sorted(missing_observations)[:5]}")
    roles = set(folds["split_role"].astype(str))
    if not roles <= {"outer", "inner", "excluded"}:
        raise ContractError(f"unknown split_role values: {sorted(roles)}")


def fold_fingerprint(folds: pd.DataFrame) -> str:
    """Return a stable fingerprint of a fold assignment (for ablation parity)."""

    pairs = sorted(zip(folds["observation_id"].astype(str), folds["fold_id"].astype(str)))
    return hash_json({"folds": pairs})


def write_folds(folds: pd.DataFrame, out_dir: Path) -> Path:
    validate_folds(folds)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / FILE_FOLD_ASSIGNMENTS
    folds[list(FOLD_COLUMNS)].to_parquet(path, index=False)
    logger.info("wrote %s (%d rows)", path, len(folds))
    return path


def load_folds(folds: Path | str | pd.DataFrame | Mapping[str, Any] | None) -> pd.DataFrame | None:
    """Resolve folds from a DataFrame / parquet path / mapping / ``None``."""

    if folds is None:
        return None
    if isinstance(folds, pd.DataFrame):
        validate_folds(folds)
        return folds
    if isinstance(folds, Mapping):
        if "folds" in folds:
            return load_folds(folds["folds"])
        if "path" in folds:
            return load_folds(folds["path"])
        raise ContractError("folds mapping must contain a 'folds' or 'path' entry")
    path = Path(folds)
    if not path.is_file():
        raise ContractError(f"fold assignment file not found: {path}")
    frame = pd.read_parquet(path)
    validate_folds(frame)
    return frame


def attach_folds(observations: pd.DataFrame, folds: pd.DataFrame | None) -> pd.DataFrame:
    """Return a fold table covering every observation.

    Observations missing from ``folds`` are labelled ``excluded`` when they are
    not trainable; trainable rows without a fold are a contract error.
    """

    if folds is None:
        return make_folds(observations)
    frame = folds.copy()
    if frame.empty:
        return make_folds(observations)
    known = set(frame["observation_id"].astype(str))
    missing = observations[~observations["observation_id"].astype(str).isin(known)]
    if not missing.empty:
        trainable_missing = missing[missing["value_kind"].astype(str) == "point"]
        if not trainable_missing.empty:
            raise ContractError(
                "fold table is missing trainable observations: "
                f"{trainable_missing['observation_id'].tolist()[:5]}"
            )
        fallback = pd.DataFrame(
            {
                "observation_id": missing["observation_id"].astype(str).tolist(),
                "group_id": missing["group_id"].astype(str).tolist(),
                "fold_id": ["excluded"] * len(missing),
                "split_role": ["excluded"] * len(missing),
            }
        )
        frame = pd.concat([frame, fallback], ignore_index=True)
    validate_folds(frame, observations)
    return frame


def split_role_frame(observations: pd.DataFrame, folds: pd.DataFrame) -> pd.DataFrame:
    """Mark trainable point rows as ``outer`` and the rest as ``excluded``."""

    frame = folds.copy()
    trainable = set(
        observations.loc[
            (observations["value_kind"].astype(str) == "point") & observations["value"].notna(),
            "observation_id",
        ].astype(str)
    )
    frame["split_role"] = [
        role if str(observation_id) in trainable else "excluded"
        for observation_id, role in zip(frame["observation_id"].astype(str), frame["split_role"].astype(str))
    ]
    return frame


__all__ = [
    "DEFAULT_INNER_SEED",
    "DEFAULT_INNER_SPLITS",
    "DEFAULT_N_SPLITS",
    "DEFAULT_SEED",
    "assign_group_folds",
    "attach_folds",
    "fold_fingerprint",
    "inner_splits",
    "load_folds",
    "make_folds",
    "split_role_frame",
    "validate_folds",
    "write_folds",
]
