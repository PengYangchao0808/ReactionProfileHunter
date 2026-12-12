"""Design-matrix assembly for the B0-B3 baselines and the F1-F4 ablation.

The training view is deliberately assembled here rather than inside sklearn:

* **E1 (condition)** features are T-owned: temperature, time, concentration and
  deterministic hashed tokens for solvent/reagent text.  A richer E1 table can
  be supplied by the importer (``condition_features.parquet``) through
  ``features={"E1": <long table>}``.
* **Intrinsic** features come from the F workstream long tables
  (``species`` / ``path`` / ``pair``, or the ``E2`` alias) and are joined on
  ``entity_id`` against ``observations.substrate_id``, ``product_id``,
  ``pathway_id`` and ``observation_id`` (pair tables additionally match
  ``pathway_a`` against ``observations.pathway_id``).
* Missing joins are **not** errors: the affiliate columns become ``NaN`` and a
  ``missing_reasons`` record explains what was unavailable.  When no intrinsic
  feature can be joined, B2/B3 are marked "intrinsic features unavailable" but
  B0/B1 still run.
* Combined-source/experiment identifiers are never used as features.
* ``aliases`` (entity id -> observation-scoped id, or a sequence of ids) is an
  optional identity bridge produced by :mod:`rph_ml.bridge`.  It rewrites (and,
  for ambiguous/multi-target entities, duplicates) the long-table ``entity_id``
  values before joining, so graph-native entity ids can meet the hash-based ids
  of the observation ledger.  The caller's tables are never mutated and the
  no-alias code path is unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5.contracts import (
    FILE_PAIR_FEATURES,
    FILE_PATH_FEATURES,
    FILE_SPECIES_FEATURES,
    FEATURE_FAMILIES,
    ContractError,
    sha256_text,
)
from rph_ml.labels import parse_concentration_molar, parse_time_hours
from rph_ml.observations import load_observations

logger = logging.getLogger(__name__)

FEATURE_TABLE_KEYS = ("species", "path", "pair", "E1", "E2")
_FEATURE_FILE_HINTS = {
    "species": FILE_SPECIES_FEATURES,
    "path": FILE_PATH_FEATURES,
    "pair": FILE_PAIR_FEATURES,
}
_ENGINE_CONDITION_HASH_DIM = 8


@dataclass
class FeatureMatrices:
    """Aligned design matrices for one training run."""

    intrinsic: pd.DataFrame
    condition: pd.DataFrame
    family_columns: dict[str, list[str]] = field(default_factory=dict)
    missing_reasons: dict[str, Any] = field(default_factory=dict)
    tables_found: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    alias_report: dict[str, Any] = field(default_factory=dict)
    dropped_empty_columns: list[str] = field(default_factory=list)

    @property
    def has_intrinsic(self) -> bool:
        return not self.intrinsic.empty and len(self.intrinsic.columns) > 0

    @property
    def has_condition(self) -> bool:
        return not self.condition.empty and len(self.condition.columns) > 0

    @property
    def n_intrinsic_columns_with_values(self) -> int:
        return int(sum(1 for column in self.intrinsic.columns if self.intrinsic[column].notna().any()))

    def intrinsic_columns(self, families: Sequence[str] | None = None) -> list[str]:
        if families is None:
            return list(self.intrinsic.columns)
        selected: list[str] = []
        for family in families:
            selected.extend(self.family_columns.get(str(family), []))
        seen: set[str] = set()
        return [column for column in selected if not (column in seen or seen.add(column))]

    def intrinsic_for(self, families: Sequence[str] | None = None) -> pd.DataFrame:
        columns = self.intrinsic_columns(families)
        return self.intrinsic.loc[:, columns] if columns else self.intrinsic.iloc[:, 0:0]


def _table_kind(key: str) -> str | None:
    lowered = str(key).lower()
    if lowered in {"e1", "condition", "conditions"}:
        return "E1"
    if lowered in {"e2", "intrinsic"}:
        return "E2"
    for kind in ("species", "path", "pair"):
        if kind in lowered:
            return kind
    return None


def _load_parquet(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise ContractError(f"feature table not found: {path}")
    return pd.read_parquet(path)


def resolve_feature_tables(features: Any) -> dict[str, pd.DataFrame]:
    """Resolve the supported ``features`` inputs to canonical long tables.

    Accepted inputs: ``None``, a single long-table DataFrame (treated as the
    species table), a parquet file/directory, or a mapping of table names to
    DataFrames/paths (optionally wrapped in ``{"tables": {...}}``).
    """

    if features is None:
        return {}
    if isinstance(features, pd.DataFrame):
        return {"species": features}
    if isinstance(features, Mapping):
        if "tables" in features:
            tables = resolve_feature_tables(features["tables"])
            for key, value in features.items():
                kind = _table_kind(str(key)) if str(key) != "tables" else None
                if kind and value is not None:
                    tables[kind] = _coerce_table(value)
            return tables
        resolved: dict[str, pd.DataFrame] = {}
        for key, value in features.items():
            kind = _table_kind(str(key))
            if kind is None:
                if isinstance(value, pd.DataFrame) and "entity_id" in value.columns:
                    kind = "species"
                else:
                    logger.debug("ignoring unknown feature mapping key %r", key)
                    continue
            resolved[kind] = _coerce_table(value)
        return resolved
    path = Path(features)
    if not path.exists():
        raise ContractError(f"features path not found: {path}")
    if path.is_file():
        kind = _table_kind(path.name) or "species"
        return {kind: _load_parquet(path)}
    resolved = {}
    for kind, file_name in _FEATURE_FILE_HINTS.items():
        candidate = path / file_name
        if candidate.is_file():
            resolved[kind] = _load_parquet(candidate)
    e1_candidate = path / "condition_features.parquet"
    if e1_candidate.is_file():
        resolved["E1"] = _load_parquet(e1_candidate)
    for extra in sorted(path.glob("*.parquet")):
        if extra.name in {item.name for item in resolved.values() if False}:
            continue
        kind = _table_kind(extra.name)
        if kind and kind not in resolved:
            resolved[kind] = _load_parquet(extra)
    if not resolved:
        raise ContractError(f"no recognised feature parquet tables found under {path}")
    return resolved


def _coerce_table(value: Any) -> pd.DataFrame:
    if isinstance(value, pd.DataFrame):
        return _normalize_feature_table(value)
    return _normalize_feature_table(_load_parquet(Path(value)))


def _normalize_feature_table(table: pd.DataFrame) -> pd.DataFrame:
    frame = table.copy()
    if "entity_id" not in frame.columns:
        if "pathway_id" in frame.columns:
            frame["entity_id"] = frame["pathway_id"]
        else:
            raise ContractError("feature table is missing the required 'entity_id' column")
    if "feature_id" not in frame.columns:
        raise ContractError("feature table is missing the required 'feature_id' column")
    if "value" not in frame.columns:
        frame["value"] = np.nan
    if "status" not in frame.columns:
        frame["status"] = "ok"
    if "feature_family" not in frame.columns:
        frame["feature_family"] = None
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    frame["status"] = frame["status"].fillna("ok").astype(str)
    frame["value"] = frame["value"].where(frame["status"] == "ok", np.nan)
    frame["entity_id"] = frame["entity_id"].astype(object)
    frame["feature_id"] = frame["feature_id"].astype(str)
    return frame


def _hash_token(token: str, *, dim: int = _ENGINE_CONDITION_HASH_DIM) -> dict[str, float]:
    bucket = int(sha256_text(token)[:8], 16) % dim
    return {f"token_hash_{bucket:02d}": 1.0}


# ---------------------------------------------------------------------------
# identity aliases (graph-native entity id -> observation-scoped id)
# ---------------------------------------------------------------------------


def _normalize_aliases(aliases: Mapping[str, Any] | None) -> dict[str, list[str]]:
    """Normalize ``entity_id -> id | [ids]`` to a deterministic mapping."""

    if not aliases:
        return {}
    if not isinstance(aliases, Mapping):
        raise ContractError("aliases must be a mapping of entity_id to observation-scoped id(s)")
    normalized: dict[str, list[str]] = {}
    for entity_id, targets in aliases.items():
        if targets is None:
            continue
        if isinstance(targets, str):
            values = [targets]
        elif isinstance(targets, (list, tuple, set, frozenset)):
            values = [str(value) for value in targets if value is not None]
        else:
            values = [str(targets)]
        targets_clean = sorted(dict.fromkeys(value for value in values if value))
        if targets_clean:
            normalized[str(entity_id)] = targets_clean
    return normalized


def _apply_table_aliases(
    table: pd.DataFrame,
    alias_map: Mapping[str, Sequence[str]],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Return a copy of ``table`` with aliased ``entity_id`` values expanded.

    Rows whose ``entity_id`` appears in ``alias_map`` are rewritten to each
    target id (in the target order), which duplicates a row when an entity maps
    to several observation-scoped ids.  Rows without an alias keep their
    original order and value, and the caller's frame is never mutated.
    """

    empty_stats: dict[str, Any] = {
        "entities_matched": 0,
        "source_rows": 0,
        "output_rows": int(len(table)),
        "duplicated_rows": 0,
    }
    if not alias_map or table.empty or "entity_id" not in table.columns:
        return table, empty_stats

    original_entities = table["entity_id"].astype(str).tolist()
    positions: list[int] = []
    targets: list[str] = []
    matched_rows = 0
    matched_entities: set[str] = set()
    for position, entity_id in enumerate(original_entities):
        wanted = [target for target in alias_map.get(entity_id, ()) if str(target) != entity_id]
        if not wanted:
            positions.append(position)
            targets.append(entity_id)
            continue
        matched_rows += 1
        matched_entities.add(entity_id)
        for target in wanted:
            positions.append(position)
            targets.append(str(target))
    if not matched_entities:
        return table, empty_stats

    frame = table.iloc[positions].copy().reset_index(drop=True)
    frame["entity_id"] = pd.Series(targets, dtype=object)
    stats = {
        "entities_matched": len(matched_entities),
        "source_rows": matched_rows,
        "output_rows": int(len(frame)),
        "duplicated_rows": int(len(frame) - len(table)),
    }
    return frame, stats


def apply_feature_aliases(
    features: Any,
    aliases: Mapping[str, Any] | None,
) -> dict[str, pd.DataFrame]:
    """Resolve ``features`` and return normalized tables with aliases applied.

    Only the intrinsic long tables (``species`` / ``path`` / ``pair`` / ``E2``)
    are rewritten; ``E1`` condition tables and the identity of every row are
    preserved.  With no aliases this is exactly :func:`resolve_feature_tables`.
    """

    tables = resolve_feature_tables(features)
    alias_map = _normalize_aliases(aliases)
    if not alias_map:
        return tables
    result = dict(tables)
    for kind, table in tables.items():
        if kind in {"species", "path", "pair", "E2"}:
            result[kind] = _apply_table_aliases(table, alias_map)[0]
    return result


def _tokens(text: Any) -> list[str]:
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return []
    raw = str(text)
    for separator in ("(", ")", "/", ",", ";"):
        raw = raw.replace(separator, " ")
    return [token for token in raw.split() if token]


def engine_condition_matrix(observations: pd.DataFrame) -> pd.DataFrame:
    """Build the fallback E1 matrix directly from the observation ledger."""

    records: list[dict[str, float]] = []
    for _, row in observations.iterrows():
        record: dict[str, float] = {}
        temperature = row.get("temperature_c")
        if temperature is None or (isinstance(temperature, float) and np.isnan(temperature)):
            record["temperature_c"] = np.nan
            record["temperature_missing"] = 1.0
        else:
            record["temperature_c"] = float(temperature)
            record["temperature_missing"] = 0.0

        time_reading = parse_time_hours(row.get("reaction_time"))
        record["time_hours"] = np.nan if time_reading.hours is None else float(time_reading.hours)
        record["time_missing"] = 1.0 if time_reading.hours is None else 0.0
        record["time_overnight"] = 1.0 if time_reading.is_overnight else 0.0

        concentration = parse_concentration_molar(row.get("concentration"))
        record["concentration_molar"] = np.nan if concentration.molar is None else float(concentration.molar)
        record["concentration_missing"] = 1.0 if concentration.molar is None else 0.0

        for token in _tokens(row.get("solvent")):
            for feature_id, value in _hash_token(f"solvent={token}").items():
                record[feature_id] = value
        for token in _tokens(row.get("reagents")):
            for feature_id, value in _hash_token(f"reagent={token}").items():
                record[feature_id] = value
        records.append(record)

    frame = pd.DataFrame.from_records(records, index=observations["observation_id"].astype(str).tolist())
    return frame.fillna(np.nan)


def _candidate_keys(observation: pd.Series, kind: str) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    for column, prefix in (
        ("substrate_id", "substrate"),
        ("product_id", "product"),
        ("pathway_id", "pathway"),
        ("condition_id", "condition"),
        ("observation_id", "observation"),
    ):
        value = observation.get(column)
        if value is None or (isinstance(value, float) and np.isnan(value)) or str(value) == "nan":
            continue
        keys.append((prefix, str(value)))
    return keys


def _match_feature_rows(table: pd.DataFrame, observation: pd.Series, *, kind: str) -> list[pd.Series]:
    keys = _candidate_keys(observation, kind)
    if not keys:
        return []
    values = [value for _, value in keys]
    mask = table["entity_id"].astype(str).isin(values)
    if kind == "pair":
        pathway_id = observation.get("pathway_id")
        if pathway_id is not None and not (isinstance(pathway_id, float) and np.isnan(pathway_id)):
            for column in ("pathway_a", "pathway_b"):
                if column in table.columns:
                    mask = mask | (table[column].astype(str) == str(pathway_id))
    if not mask.any():
        return []
    return [row for _, row in table[mask].iterrows()]


def build_feature_matrices(
    observations: pd.DataFrame | Path | str | Mapping[str, Any],
    features: Any = None,
    *,
    families: Sequence[str] | None = None,
    condition_features: Any = None,
    aliases: Mapping[str, Any] | None = None,
    admitted_observations: Iterable[str] | None = None,
) -> FeatureMatrices:
    """Build the aligned intrinsic and condition design matrices.

    ``aliases`` optionally rewrites graph-native entity ids to the
    observation-scoped ids they were bridged to (see :mod:`rph_ml.bridge`).

    ``admitted_observations`` (rule A6, real training mode only) restricts the
    intrinsic join to the observations the admission report admitted.  Rows that
    are not admitted keep no intrinsic values, so a dry-run / explain-derived
    feature row can never leak into a real fit (negative cases B-4/B-5/F-3).
    Columns that end up with no value at all are dropped and recorded, so
    "all features missing" is reported as unavailable rather than as an
    all-NaN design matrix.
    """

    frame = load_observations(observations)
    tables = resolve_feature_tables(features)
    admitted = (
        {str(item) for item in admitted_observations}
        if admitted_observations is not None
        else None
    )
    if condition_features is not None and "E1" not in tables:
        e1 = condition_features
        tables["E1"] = e1 if isinstance(e1, pd.DataFrame) else _load_parquet(Path(e1))
        tables["E1"] = _normalize_feature_table(tables["E1"])

    allowed_families = None if families is None else {str(family) for family in families}
    intrinsic_tables = {
        kind: table
        for kind, table in tables.items()
        if kind in {"species", "path", "pair", "E2"}
    }
    alias_map = _normalize_aliases(aliases)
    alias_report: dict[str, Any] = {}
    if alias_map:
        aliased_tables: dict[str, pd.DataFrame] = {}
        present_entities: set[str] = set()
        entity_table_hits = 0
        for kind, table in intrinsic_tables.items():
            if "entity_id" in table.columns:
                present_entities.update(table["entity_id"].astype(str))
            aliased_table, stats = _apply_table_aliases(table, alias_map)
            aliased_tables[kind] = aliased_table
            if stats["entities_matched"]:
                alias_report[kind] = stats
                entity_table_hits += int(stats["entities_matched"])
        intrinsic_tables = aliased_tables
        alias_report["entity_table_hits"] = entity_table_hits
        alias_report["n_entities_provided"] = len(alias_map)
        alias_report["unused_entities"] = sorted(set(alias_map) - present_entities)
    notes: list[str] = []
    missing_reasons: dict[str, Any] = {}

    # ---- intrinsic design matrix -------------------------------------------
    column_source: dict[str, tuple[str, str]] = {}
    column_family: dict[str, str] = {}
    matched_observations = 0
    observations_without_features: list[str] = []
    unmatched_tables: list[str] = []

    def register(kind: str, feature_id: str, family: str | None) -> str:
        family_name = str(family) if family else "F1"
        base = feature_id
        existing = column_source.get(base)
        if existing is None:
            column = base
        elif existing == (kind, feature_id):
            column = base
        else:
            column = f"{kind}::{feature_id}"
        column_source[column] = (kind, feature_id)
        column_family.setdefault(column, family_name)
        return column

    per_observation: dict[str, dict[str, float]] = {}
    table_hit: dict[str, int] = {kind: 0 for kind in intrinsic_tables}
    admitted_excluded = 0
    for _, observation in frame.iterrows():
        observation_id = str(observation["observation_id"])
        record: dict[str, float] = {}
        if admitted is not None and observation_id not in admitted:
            admitted_excluded += 1
            per_observation[observation_id] = record
            continue
        for kind, table in intrinsic_tables.items():
            matches = _match_feature_rows(table, observation, kind=kind)
            if not matches:
                continue
            table_hit[kind] += 1
            for feature_row in matches:
                family = feature_row.get("feature_family")
                if family is not None and not (isinstance(family, float) and np.isnan(family)):
                    if allowed_families is not None and str(family) not in allowed_families:
                        continue
                elif allowed_families is not None:
                    notes.append(f"{kind}: feature rows without feature_family are kept for every ablation step")
                column = register(kind, str(feature_row["feature_id"]), family if family is None or isinstance(family, str) else None)
                value = feature_row.get("value")
                if value is None or (isinstance(value, float) and np.isnan(value)):
                    record[column] = np.nan
                else:
                    record[column] = float(value)
        if record:
            matched_observations += 1
        else:
            observations_without_features.append(observation_id)
        per_observation[observation_id] = record

    for kind, table in intrinsic_tables.items():
        if table_hit.get(kind, 0) == 0:
            unmatched_tables.append(kind)

    dropped_empty_columns: list[str] = []
    if column_source:
        intrinsic = pd.DataFrame.from_records(
            [per_observation[observation_id] for observation_id in frame["observation_id"].astype(str)],
            index=frame["observation_id"].astype(str).tolist(),
        )
        intrinsic = intrinsic.reindex(columns=list(column_source))
        intrinsic = intrinsic.fillna(np.nan)
        # Empty columns are *reported*, not dropped: the historical bundle shape
        # is preserved (callers see the declared columns), while the fit treats
        # "no value in any row" as unavailable instead of fitting an all-NaN
        # matrix.
        dropped_empty_columns = [
            column for column in intrinsic.columns if not intrinsic[column].notna().any()
        ]
    else:
        intrinsic = pd.DataFrame(index=frame["observation_id"].astype(str).tolist())

    family_columns: dict[str, list[str]] = {family: [] for family in FEATURE_FAMILIES}
    for column, family in column_family.items():
        family_columns.setdefault(family, []).append(column)
    for family in list(family_columns):
        family_columns[family] = sorted(family_columns[family])

    if not column_source:
        missing_reasons["intrinsic_features"] = {
            "status": "missing",
            "reason": "intrinsic features unavailable: no F1-F4 feature row joined on entity_id",
            "tables_found": sorted(tables),
        }
    if unmatched_tables:
        missing_reasons["unjoined_feature_tables"] = {
            "status": "partial",
            "reason": "feature tables present but no row matched the observation identities",
            "tables": sorted(unmatched_tables),
        }
    if observations_without_features:
        missing_reasons["observations_without_intrinsic_features"] = {
            "status": "partial",
            "count": len(observations_without_features),
            "examples": observations_without_features[:5],
        }
    pathway_values = frame["pathway_id"].dropna()
    if pathway_values.empty:
        if alias_map and (alias_report.get("path") or alias_report.get("pair")):
            missing_reasons["pathway_join"] = {
                "status": "aliased",
                "reason": (
                    "observations.pathway_id is empty; path/pair feature rows joined through "
                    "observation-scoped identity aliases instead of a pathway id"
                ),
            }
        else:
            missing_reasons["pathway_join"] = {
                "status": "missing",
                "reason": "observations.pathway_id is empty; path/pair feature joins are unavailable",
            }
    entity_ids = frame["substrate_id"].dropna()
    if entity_ids.empty:
        missing_reasons["entity_join"] = {
            "status": "missing",
            "reason": "observations.substrate_id is empty; intrinsic joins cannot be matched",
        }
    if dropped_empty_columns:
        missing_reasons["intrinsic_columns_without_values"] = {
            "status": "partial",
            "count": len(dropped_empty_columns),
            "columns": dropped_empty_columns,
            "reason": (
                "intrinsic feature columns had no usable value (missing/not real); "
                "an all-NaN matrix is reported as unavailable, never fitted"
            ),
        }
    if admitted is not None and admitted_excluded:
        missing_reasons["admission_excluded_observations"] = {
            "status": "partial",
            "count": admitted_excluded,
            "reason": (
                "observations rejected by the rule-A6 admission report do not "
                "contribute intrinsic features to a real fit"
            ),
        }

    # ---- condition design matrix -------------------------------------------
    engine_condition = engine_condition_matrix(frame)
    if "E1" in tables:
        e1_table = tables["E1"]
        e1_records: dict[str, dict[str, float]] = {}
        e1_hits = 0
        for _, observation in frame.iterrows():
            observation_id = str(observation["observation_id"])
            matches = _match_feature_rows(e1_table, observation, kind="E1")
            record: dict[str, float] = {}
            for feature_row in matches:
                e1_hits += 1
                column = f"e1::{feature_row['feature_id']}"
                value = feature_row.get("value")
                record[column] = np.nan if value is None or (isinstance(value, float) and np.isnan(value)) else float(value)
            e1_records[observation_id] = record
        e1_frame = pd.DataFrame.from_records(
            [e1_records[observation_id] for observation_id in frame["observation_id"].astype(str)],
            index=frame["observation_id"].astype(str).tolist(),
        )
        if e1_hits == 0:
            missing_reasons["e1_features"] = {
                "status": "missing",
                "reason": "an E1 condition table was provided but no row joined on condition_id/observation_id",
            }
        condition = pd.concat([engine_condition, e1_frame.fillna(np.nan)], axis=1)
    else:
        condition = engine_condition
        missing_reasons.setdefault(
            "e1_features",
            {
                "status": "fallback",
                "reason": "no E1 table provided; using engine condition features derived from observations",
            },
        )

    condition = condition.reindex(columns=sorted(condition.columns))
    matrices = FeatureMatrices(
        intrinsic=intrinsic,
        condition=condition,
        family_columns=family_columns,
        missing_reasons=missing_reasons,
        tables_found=sorted(tables),
        notes=notes,
        alias_report=alias_report,
        dropped_empty_columns=dropped_empty_columns,
    )
    logger.info(
        "built design matrices: observations=%d intrinsic_columns=%d condition_columns=%d families=%s",
        len(frame),
        len(intrinsic.columns),
        len(condition.columns),
        sorted(family_columns),
    )
    return matrices


def family_definitions() -> dict[str, tuple[str, ...]]:
    """Return the ablation family sets in the order used by the plan."""

    return {
        "F1": ("F1",),
        "F1+F2": ("F1", "F2"),
        "F1+F2+F3": ("F1", "F2", "F3"),
        "F1+F2+F3+F4": ("F1", "F2", "F3", "F4"),
    }


__all__ = [
    "FEATURE_TABLE_KEYS",
    "FeatureMatrices",
    "apply_feature_aliases",
    "build_feature_matrices",
    "engine_condition_matrix",
    "family_definitions",
    "resolve_feature_tables",
]
