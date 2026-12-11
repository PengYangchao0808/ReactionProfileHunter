"""Build the ``observations.parquet`` label ledger from a source workbook.

Every source row becomes **at least one** observation (the connection table of
plan section 3), even when its yield cell is empty, ``n.r.`` or ``n.d.``.
Columns are exactly :data:`rph_core.v5.contracts.OBSERVATION_COLUMNS`.

Identity policy (used until Agent P provides approved active-species ids):

* ``substrate_id`` / ``group_id`` derive from the canonicalised substrate
  identity; a dotted two-component substrate keeps its full combination
  (components canonicalised and sorted), so ``A.B`` and ``B.A`` share a group
  while ``A`` alone does not;
* ``product_id`` derives from the canonical product SMILES;
* ``condition_id`` derives from the full raw condition tuple;
* rows without an experiment number get an ``exp_unnumbered_rowNNN`` id and
  never inherit the number of the row above (row 52 red line).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5.contracts import (
    FILE_OBSERVATIONS,
    OBSERVATION_COLUMNS,
    UNITS,
    VALUE_KINDS,
    ContractError,
    stable_id,
    utc_now_iso,
    write_json,
)
from rph_ml.labels import (
    FILE_LABEL_CONVERSIONS,
    SCHEMA_LABEL_CONVERSIONS,
    classify_dr,
    classify_yield,
    normalize_label_text,
    parse_concentration_molar,
    parse_temperature,
    parse_time_hours,
)
from rph_ml.workbook import WorkbookRow, WorkbookTable

logger = logging.getLogger(__name__)

#: Number of hashed buckets used for free-text condition tokens.
CONDITION_HASH_DIM = 8

_DR_KINDS = (None, "point", "lower_bound", "upper_bound")


# ---------------------------------------------------------------------------
# Chemical identity
# ---------------------------------------------------------------------------


def canonicalize_smiles(raw: Any) -> str | None:
    """Return an RDKit canonical isomeric SMILES (whitespace fallback)."""

    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        from rdkit import Chem, RDLogger

        RDLogger.DisableLog("rdApp.*")
        molecule = Chem.MolFromSmiles(text)
        if molecule is None:
            logger.warning("unparsable SMILES kept verbatim (length=%d)", len(text))
            return text
        return Chem.MolToSmiles(molecule, isomericSmiles=True)
    except ImportError:  # pragma: no cover - RDKit is a declared dependency
        return text


def substrate_identity(raw: Any) -> str | None:
    """Return the canonical substrate identity, preserving dotted combinations."""

    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    components = [part for part in text.split(".") if part.strip()]
    canonical = [canonicalize_smiles(part) for part in components]
    cleaned = sorted(item for item in canonical if item)
    if not cleaned:
        return text
    return ".".join(cleaned)


def substrate_components(raw: Any) -> list[str]:
    """Return the canonical individual components of a (possibly dotted) substrate."""

    if raw is None:
        return []
    text = str(raw).strip()
    if not text:
        return []
    return [item for item in (canonicalize_smiles(part) for part in text.split(".") if part.strip()) if item]


# ---------------------------------------------------------------------------
# Row parsing
# ---------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float):
        text = repr(float(value))
        return text[:-2] if text.endswith(".0") else text
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = str(value).strip()
    return text or None


def _experiment_id(raw: Any, *, source_row: int) -> str:
    """Derive a stable experiment id; unnumbered rows never inherit a number."""

    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, (int, float)):
        numeric = float(raw)
        if numeric.is_integer() and numeric >= 0:
            return f"exp_{int(numeric):03d}"
        return f"exp_{stable_id('raw', _text(raw), length=8)}"
    text = _text(raw)
    if text is None:
        return f"exp_unnumbered_row{int(source_row):03d}"
    return f"exp_{stable_id('raw', text, length=8)}"


def _row_condition_payload(row: WorkbookRow) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for field_name in ("temperature", "solvent", "concentration", "reagents", "reaction_time"):
        cell = row.cell(field_name)
        payload[field_name] = None if cell is None else _text(cell.value)
        payload[f"{field_name}_fmt"] = None if cell is None else cell.number_format
    return payload


def _row_observation(row: WorkbookRow, *, source_sheet: str) -> dict[str, Any]:
    source_row = int(row.source_row)
    source_row_id = f"row_{source_row:03d}"

    yield_cell = row.cell("yield")
    number_format = None if yield_cell is None else yield_cell.number_format
    # Legacy workbook import path (J-4): the only place where a 0-1 Excel cell may
    # be multiplied by 100 -- and the authoritative E-layer conversion record is
    # kept next to the observation.
    label = classify_yield(row.value("yield"), number_format, legacy_import=True)
    dr = classify_dr(row.value("dr"))

    substrate_raw = row.value("substrate_smiles")
    product_raw = row.value("product_smiles")
    substrate_key = substrate_identity(substrate_raw)
    product_key = canonicalize_smiles(product_raw)

    substrate_id = stable_id("sub", substrate_key) if substrate_key else None
    product_id = stable_id("prod", product_key) if product_key else None
    group_id = stable_id("grp", {"substrate_identity": substrate_key}) if substrate_key else None
    condition_payload = _row_condition_payload(row)
    condition_id = stable_id("cond", condition_payload)
    experiment_id = _experiment_id(row.value("experiment_id"), source_row=source_row)

    temperature = parse_temperature(row.value("temperature"))
    mechanism_scope = "two_step_sequence" if label.yield_scope == "two_step_total" else "intrinsic_3_2_candidate"

    assigned = bool(
        product_id is not None
        and label.value_kind in ("point", "upper_bound", "lower_bound", "two_step_total", "mixture_total", "reported_sum")
    )

    row_payload: dict[str, Any] = {
        "observation_id": f"obs_{source_row:03d}",
        "experiment_id": experiment_id,
        "source_row_id": source_row_id,
        "product_id": product_id,
        "pool_id": None,
        "condition_id": condition_id,
        "substrate_id": substrate_id,
        "group_id": group_id,
        "reaction_id": None,
        "pathway_id": None,
        "value_kind": label.value_kind,
        "value": label.value,
        "lower": label.lower,
        "upper": label.upper,
        "units": label.units,
        "yield_scope": label.yield_scope,
        "dr_raw": dr.dr_raw,
        "dr_value": dr.ratio,
        "dr_kind": dr.dr_kind,
        "temperature_c": temperature.value_c,
        "solvent": _text(row.value("solvent")),
        "concentration": _text(row.value("concentration")),
        "reagents": _text(row.value("reagents")),
        "reaction_time": _text(row.value("reaction_time")),
        "doi": _text(row.value("doi")),
        "source_sheet": source_sheet,
        "source_cell": None if yield_cell is None else yield_cell.source_cell,
        "raw_text": label.raw_text,
        "measurement_method": label.measurement_method,
        "mechanism_scope": mechanism_scope,
        "assigned": assigned,
        "inclusion_reason": label.inclusion_reason,
    }
    return row_payload


def build_observations(table: WorkbookTable) -> pd.DataFrame:
    """Build the observation ledger for every data row of ``table``."""

    records = [_row_observation(row, source_sheet=table.sheet) for row in table.rows]
    frame = pd.DataFrame.from_records(records)
    if frame.empty:
        frame = pd.DataFrame(columns=list(OBSERVATION_COLUMNS))
    else:
        frame = frame.reindex(columns=list(OBSERVATION_COLUMNS))
    for column in ("value", "lower", "upper", "dr_value", "temperature_c"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
    frame["assigned"] = frame["assigned"].astype(bool)
    validate_observations(frame)
    logger.info("built %d observations from %d data rows", len(frame), len(table.rows))
    return frame


# ---------------------------------------------------------------------------
# Observation table IO / validation
# ---------------------------------------------------------------------------


def validate_observations(observations: pd.DataFrame) -> None:
    """Validate the strict ``observations.parquet`` contract."""

    columns = list(observations.columns)
    missing = [column for column in OBSERVATION_COLUMNS if column not in columns]
    extra = [column for column in columns if column not in OBSERVATION_COLUMNS]
    if missing or extra:
        raise ContractError(
            f"observations columns do not match the contract; missing={missing} extra={extra}"
        )
    if observations.empty:
        return
    if observations["observation_id"].duplicated().any():
        raise ContractError("observations contain duplicate observation_id values")
    kinds = observations["value_kind"].astype(str)
    unknown = sorted(set(kinds) - set(VALUE_KINDS))
    if unknown:
        raise ContractError(f"unknown value_kind values: {unknown}")
    for index, kind in enumerate(kinds):
        value = observations["value"].iloc[index]
        if kind in ("point", "two_step_total", "mixture_total", "reported_sum") and pd.isna(value):
            raise ContractError(f"value_kind={kind!r} requires a numeric value (observation {observations['observation_id'].iloc[index]})")
        if kind == "upper_bound" and pd.isna(observations["upper"].iloc[index]):
            raise ContractError(f"upper_bound requires the upper column (observation {observations['observation_id'].iloc[index]})")
        if kind == "lower_bound" and pd.isna(observations["lower"].iloc[index]):
            raise ContractError(f"lower_bound requires the lower column (observation {observations['observation_id'].iloc[index]})")
    units_values = set(UNITS.values())
    for unit in observations["units"].dropna().unique():
        if str(unit) not in units_values:
            raise ContractError(f"unknown units value {unit!r}")
    for kind in observations["dr_kind"].dropna().unique():
        if str(kind) not in _DR_KINDS:
            raise ContractError(f"unknown dr_kind {kind!r}")


def write_observations(observations: pd.DataFrame, out_dir: Path) -> Path:
    """Validate and write ``observations.parquet`` to ``out_dir``."""

    validate_observations(observations)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / FILE_OBSERVATIONS
    observations.to_parquet(path, index=False)
    logger.info("wrote %s (%d rows)", path, len(observations))
    return path


def load_observations(observations: Path | str | pd.DataFrame | Mapping[str, Any]) -> pd.DataFrame:
    """Resolve a DataFrame / parquet path / ``{"observations": ...}`` input."""

    if isinstance(observations, pd.DataFrame):
        return observations
    if isinstance(observations, Mapping):
        if "observations" in observations:
            return load_observations(observations["observations"])
        if "path" in observations:
            return load_observations(observations["path"])
        raise ContractError("observations mapping must contain an 'observations' or 'path' entry")
    path = Path(observations)
    if not path.is_file():
        raise ContractError(f"observations file not found: {path}")
    if path.suffix.lower() == ".json":
        raise ContractError("observations must be a parquet table, not JSON")
    frame = pd.read_parquet(path)
    validate_observations(frame)
    return frame


# ---------------------------------------------------------------------------
# structure candidates (T -> P hand-off)
# ---------------------------------------------------------------------------


def structure_candidates_payload(table: WorkbookTable) -> dict[str, Any]:
    """Build ``structure_candidates.v1.json`` (T -> P column projection)."""

    rows = []
    for row in table.rows:
        rows.append(
            {
                "source_row_id": f"row_{int(row.source_row):03d}",
                "experiment_id": _experiment_id(row.value("experiment_id"), source_row=int(row.source_row)),
                "substrate_smiles": row.value("substrate_smiles"),
                "product_smiles": row.value("product_smiles"),
                "doi": _text(row.value("doi")),
            }
        )
    return {
        "schema_version": "structure_candidates.v1",
        "created_utc": utc_now_iso(),
        "rows": rows,
    }


def write_structure_candidates(table: WorkbookTable, out_dir: Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "structure_candidates.v1.json"
    write_json(path, structure_candidates_payload(table))
    return path


# ---------------------------------------------------------------------------
# condition features (E1) derived from the raw cells
# ---------------------------------------------------------------------------


def _hash_buckets(token: str, *, dim: int = CONDITION_HASH_DIM) -> dict[str, float]:
    from rph_core.v5.contracts import sha256_text

    digest = sha256_text(token)
    bucket = int(digest[:8], 16) % dim
    return {f"hash_{bucket:02d}": 1.0}


def build_condition_features(table: WorkbookTable, observations: pd.DataFrame) -> pd.DataFrame:
    """Build the T-owned E1 condition feature table (long format).

    Columns mirror the F long-table shape so the same design-matrix builder can
    consume it: ``entity_id`` is the ``condition_id`` and ``feature_family`` is
    ``E1``.  The importer writes this table next to ``observations.parquet``;
    ``fit_models`` also accepts it through ``features={"E1": <df>}``.
    """

    if len(table.rows) != len(observations):
        raise ContractError(
            f"observation/row mismatch while building condition features: {len(observations)} vs {len(table.rows)}"
        )
    records: list[dict[str, Any]] = []
    for row, (_, observation) in zip(table.rows, observations.iterrows()):
        condition_id = observation["condition_id"]
        temperature = parse_temperature(row.value("temperature"))
        time_reading = parse_time_hours(row.value("reaction_time"))
        concentration = parse_concentration_molar(row.value("concentration"))

        def add(feature_id: str, value: Any, *, unit: str | None, status: str = "ok") -> None:
            records.append(
                {
                    "entity_id": condition_id,
                    "observation_id": observation["observation_id"],
                    "feature_id": feature_id,
                    "feature_family": "E1",
                    "feature_version": "e1.1.0",
                    "value": None if value is None else float(value),
                    "unit": unit,
                    "status": status,
                    "reason": None if status == "ok" else "no_reported_value",
                }
            )

        add("temperature_c", temperature.value_c, unit="degC")
        if temperature.value_c is None:
            records[-1]["status"] = "missing"
            records[-1]["reason"] = f"temperature_{temperature.kind}"
            records[-1]["value"] = None
        add("temperature_min_c", temperature.min_c, unit="degC")
        add("temperature_max_c", temperature.max_c, unit="degC")
        add("is_reflux", 1.0 if temperature.is_reflux else 0.0, unit="dimensionless")
        add("is_microwave", 1.0 if temperature.is_microwave else 0.0, unit="dimensionless")

        add("time_hours", time_reading.hours, unit="h")
        if time_reading.hours is None:
            records[-1]["status"] = "missing"
            records[-1]["reason"] = f"time_{time_reading.kind}"
            records[-1]["value"] = None
        add("is_overnight", 1.0 if time_reading.is_overnight else 0.0, unit="dimensionless")

        add("concentration_molar", concentration.molar, unit="mol/L")
        if concentration.molar is None:
            records[-1]["status"] = "missing"
            records[-1]["reason"] = "concentration_unparsed"
            records[-1]["value"] = None

        solvent = _text(row.value("solvent"))
        if solvent:
            tokens = [_text(part) for part in normalize_label_text(solvent).replace("(", " ").replace(")", " ").split() if _text(part)]
            for token in tokens:
                for bucket, value in _hash_buckets(f"solvent={token}").items():
                    add(f"solvent_{bucket}", value, unit="dimensionless")
        reagents = _text(row.value("reagents"))
        if reagents:
            tokens = [_text(part) for part in normalize_label_text(reagents).replace("(", " ").replace(")", " ").split() if _text(part)]
            for token in tokens:
                for bucket, value in _hash_buckets(f"reagent={token}").items():
                    add(f"reagent_{bucket}", value, unit="dimensionless")

    frame = pd.DataFrame.from_records(records)
    if frame.empty:
        frame = pd.DataFrame(
            columns=[
                "entity_id",
                "observation_id",
                "feature_id",
                "feature_family",
                "feature_version",
                "value",
                "unit",
                "status",
                "reason",
            ]
        )
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    logger.info("built %d E1 condition feature rows", len(frame))
    return frame


# ---------------------------------------------------------------------------
# legacy label conversions (J-3/J-4 sidecar, D-007)
# ---------------------------------------------------------------------------


def label_conversion_payload(table: WorkbookTable) -> dict[str, Any]:
    """Build the ``label_conversions.v1`` sidecar of a workbook import.

    Every yield cell re-runs the authoritative E-layer conversion and records
    its ``qty_conversion.v1`` record, so a legacy x100 / range-preservation
    decision is auditable per source row (J-3/J-4, D-007).  The observation
    ledger itself keeps the frozen column contract; this additive artifact is
    where the conversion records live.
    """

    records: list[dict[str, Any]] = []
    for row in table.rows:
        source_row = int(row.source_row)
        yield_cell = row.cell("yield")
        number_format = None if yield_cell is None else yield_cell.number_format
        label = classify_yield(row.value("yield"), number_format, legacy_import=True)
        conversion = dict(label.conversion or {})
        records.append(
            {
                "observation_id": f"obs_{source_row:03d}",
                "source_row_id": f"row_{source_row:03d}",
                "source_cell": None if yield_cell is None else yield_cell.source_cell,
                "raw_text": label.raw_text,
                "value_kind": label.value_kind,
                "label": {
                    "value": label.value,
                    "lower": label.lower,
                    "upper": label.upper,
                    "units": label.units,
                    "value_kind": label.value_kind,
                },
                "conversion": conversion,
            }
        )
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_LABEL_CONVERSIONS,
        "created_utc": utc_now_iso(),
        "source": {"sheet": table.sheet, "rows": len(table.rows)},
        "records": records,
    }
    return payload


def write_label_conversions(table: WorkbookTable, out_dir: Path) -> Path:
    """Write ``label_conversions.v1.json`` to ``out_dir``."""

    path = Path(out_dir) / FILE_LABEL_CONVERSIONS
    payload = label_conversion_payload(table)
    write_json(path, payload)
    return path


__all__ = [
    "CONDITION_HASH_DIM",
    "FILE_LABEL_CONVERSIONS",
    "SCHEMA_LABEL_CONVERSIONS",
    "build_condition_features",
    "build_observations",
    "canonicalize_smiles",
    "label_conversion_payload",
    "load_observations",
    "structure_candidates_payload",
    "substrate_components",
    "substrate_identity",
    "validate_observations",
    "write_label_conversions",
    "write_observations",
    "write_structure_candidates",
]
