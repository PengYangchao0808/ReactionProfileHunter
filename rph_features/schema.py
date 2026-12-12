"""F-owned contract increments for the round-3 feature layer (D-026).

The frozen exchange contract lives in :mod:`rph_core.v5.contracts`.  Round 3 adds
four *additive* artifacts and two traceability columns on the three published
long tables (recon R3-5 section 3, items 1--5; decision D-026):

======================  =============================================
artifact/schema         writer
======================  =============================================
``feature_provenance.v1``  :mod:`rph_features.io`
``energy_profile.v1``      :mod:`rph_features.profile`
``field_asset_manifest.v1``: :mod:`rph_features.fields`
``admission_report.v1``    :mod:`rph_ml.admission`
======================  =============================================

The task card for R3-5 restricts the writable tree to ``rph_features/**`` and
``rph_ml/**`` (``rph_core/**`` is read-only), so the two extra long-table columns
and the artifact schema identifiers are declared **here**, next to their only
writer, instead of in :mod:`rph_core.v5.contracts`.  The read paths accept both
the historical 11/13/13-column tables and the round-3 tables, so old bundles stay
readable (D-016 adaptation principle).  The constants are named to mirror the
``rph_core.v5.contracts`` style so a later task can lift them into the frozen
contract without changing call sites.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts

# ---------------------------------------------------------------------------
# Artifact schema identifiers / file names (additive contract, D-026)
# ---------------------------------------------------------------------------

SCHEMA_FEATURE_PROVENANCE = "feature_provenance.v1"
FILE_FEATURE_PROVENANCE = "feature_provenance.v1.json"

SCHEMA_ENERGY_PROFILE = "energy_profile.v1"
FILE_ENERGY_PROFILE = "energy_profile.v1.json"

SCHEMA_FIELD_ASSET_MANIFEST = "field_asset_manifest.v1"
FILE_FIELD_ASSET_MANIFEST = "field_asset_manifest.v1.json"

SCHEMA_ADMISSION_REPORT = "admission_report.v1"
FILE_ADMISSION_REPORT = "admission_report.v1.json"

#: Execution modes that may appear on an asset / feature row / aggregated mode.
EXECUTION_MODES = ("real", "dry_run", "skeleton", "unknown")
#: Aggregated execution modes of a bundle (design section 8.4).
AGGREGATE_EXECUTION_MODES = ("real", "dry_run", "mixed", "unknown")
#: Research derivation modes a feature row may carry (B2).
DERIVATION_MODES = ("predict", "explain")

# ---------------------------------------------------------------------------
# Long-table column contract v2: + execution_mode + derivation
# ---------------------------------------------------------------------------

#: Round-3 traceability columns appended to every published long table.
EXTRA_FEATURE_COLUMNS = ("execution_mode", "derivation")

#: Round-3 long-table columns (11/13 columns of the frozen contract + 2).
FEATURE_TABLE_COLUMNS_V2: Mapping[str, tuple[str, ...]] = {
    table: tuple(columns) + EXTRA_FEATURE_COLUMNS
    for table, columns in contracts.FEATURE_TABLE_COLUMNS.items()
}

#: Historical long-table columns (read-only compatibility).
LEGACY_FEATURE_TABLE_COLUMNS: Mapping[str, tuple[str, ...]] = {
    table: tuple(columns) for table, columns in contracts.FEATURE_TABLE_COLUMNS.items()
}


def feature_columns(table: str) -> tuple[str, ...]:
    """Return the round-3 column contract of ``table``."""

    try:
        return FEATURE_TABLE_COLUMNS_V2[table]
    except KeyError as exc:  # pragma: no cover - defensive
        raise contracts.ContractError(f"unknown feature table {table!r}") from exc


def legacy_feature_columns(table: str) -> tuple[str, ...]:
    """Return the historical column contract of ``table`` (compatibility reads)."""

    try:
        return LEGACY_FEATURE_TABLE_COLUMNS[table]
    except KeyError as exc:  # pragma: no cover - defensive
        raise contracts.ContractError(f"unknown feature table {table!r}") from exc


def feature_table_layout(table: str, columns: Iterable[Any]) -> str:
    """Classify a table's columns as ``"v2"`` (round 3) or ``"legacy"``.

    Raises :class:`rph_core.v5.contracts.ContractError` when neither exact column
    contract matches, so a malformed bundle is never silently accepted.
    """

    actual = [str(column) for column in columns]
    if actual == list(feature_columns(table)):
        return "v2"
    if actual == list(legacy_feature_columns(table)):
        return "legacy"
    raise contracts.ContractError(
        f"{table} feature table columns do not match the round-3 contract: "
        f"expected {list(feature_columns(table))} (or the historical "
        f"{list(legacy_feature_columns(table))}), got {actual}"
    )


def validate_feature_table_columns(table: str, columns: Iterable[Any]) -> str:
    """Alias of :func:`feature_table_layout` used by the IO layer."""

    return feature_table_layout(table, columns)


# ---------------------------------------------------------------------------
# Small shared validators for the additive artifacts
# ---------------------------------------------------------------------------


def require_schema(payload: Mapping[str, Any], schema: str, *, label: str) -> None:
    value = payload.get("schema_version")
    if str(value) != str(schema):
        raise contracts.ContractError(
            f"{label}.schema_version must be {schema!r}, got {value!r}"
        )


def require_execution_mode(value: Any, *, label: str) -> str:
    text = str(value or "")
    if text not in EXECUTION_MODES:
        raise contracts.ContractError(
            f"{label} must be one of {list(EXECUTION_MODES)}, got {value!r}"
        )
    return text


def require_derivation(value: Any, *, label: str) -> str | None:
    if value is None or value == "":
        return None
    text = str(value)
    if text not in DERIVATION_MODES:
        raise contracts.ContractError(
            f"{label} must be one of {list(DERIVATION_MODES)} or null, got {value!r}"
        )
    return text


def validate_feature_provenance(payload: Mapping[str, Any]) -> None:
    """Validate ``feature_provenance.v1.json`` (deterministic, no timestamps)."""

    if not isinstance(payload, Mapping):
        raise contracts.ContractError("feature provenance must be a JSON object")
    require_schema(payload, SCHEMA_FEATURE_PROVENANCE, label="feature_provenance")
    contracts.require_keys(
        payload,
        ("schema_version", "feature_version", "execution_modes", "rows"),
        label="feature_provenance",
    )
    modes = payload.get("execution_modes")
    if not isinstance(modes, Mapping):
        raise contracts.ContractError("feature_provenance.execution_modes must be an object")
    for key in ("real", "dry_run", "skeleton", "unknown"):
        value = modes.get(key, 0)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise contracts.ContractError(
                f"feature_provenance.execution_modes.{key} must be a non-negative integer"
            )
    rows = payload.get("rows")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise contracts.ContractError("feature_provenance.rows must be a JSON array")
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise contracts.ContractError(f"feature_provenance.rows[{index}] must be an object")
        contracts.require_keys(
            row,
            ("table", "entity_id", "feature_id", "execution_mode", "derivation", "source_asset_ids"),
            label=f"feature_provenance.rows[{index}]",
        )
        require_execution_mode(
            row["execution_mode"], label=f"feature_provenance.rows[{index}].execution_mode"
        )
        require_derivation(row["derivation"], label=f"feature_provenance.rows[{index}].derivation")


def validate_energy_profile(payload: Mapping[str, Any]) -> None:
    """Validate ``energy_profile.v1.json`` (deterministic)."""

    if not isinstance(payload, Mapping):
        raise contracts.ContractError("energy profile must be a JSON object")
    require_schema(payload, SCHEMA_ENERGY_PROFILE, label="energy_profile")
    contracts.require_keys(
        payload,
        ("schema_version", "graph_id", "feature_version", "points", "pathways", "comparisons"),
        label="energy_profile",
    )
    points = payload.get("points")
    if not isinstance(points, Sequence) or isinstance(points, (str, bytes)):
        raise contracts.ContractError("energy_profile.points must be a JSON array")
    for index, point in enumerate(points):
        if not isinstance(point, Mapping):
            raise contracts.ContractError(f"energy_profile.points[{index}] must be an object")
        contracts.require_keys(
            point,
            ("pathway_id", "step_id", "step_index", "delta_e_kcal", "status", "reason"),
            label=f"energy_profile.points[{index}]",
        )
        require_execution_mode(
            point.get("execution_mode", "unknown"),
            label=f"energy_profile.points[{index}].execution_mode",
        )
    return


def validate_field_asset_manifest(payload: Mapping[str, Any], *, kinds: Sequence[str] = ()) -> None:
    """Validate ``field_asset_manifest.v1.json``."""

    if not isinstance(payload, Mapping):
        raise contracts.ContractError("field asset manifest must be a JSON object")
    require_schema(payload, SCHEMA_FIELD_ASSET_MANIFEST, label="field_asset_manifest")
    contracts.require_keys(
        payload,
        ("schema_version", "generated_by", "entries", "summary"),
        label="field_asset_manifest",
    )
    entries = payload.get("entries")
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise contracts.ContractError("field_asset_manifest.entries must be a JSON array")
    allowed_kinds = set(kinds) if kinds else None
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise contracts.ContractError(f"field_asset_manifest.entries[{index}] must be an object")
        contracts.require_keys(
            entry,
            (
                "artifact_ref",
                "source_asset_id",
                "kind",
                "relative_path",
                "sha256",
                "size_bytes",
                "mime_type",
                "status",
                "detail_level",
                "source_execution_mode",
                "integrity_ok",
                "permit_kind",
            ),
            label=f"field_asset_manifest.entries[{index}]",
        )
        if allowed_kinds is not None and str(entry["kind"]) not in allowed_kinds:
            raise contracts.ContractError(
                f"field_asset_manifest.entries[{index}] has unknown kind {entry['kind']!r}"
            )
        require_execution_mode(
            entry["source_execution_mode"],
            label=f"field_asset_manifest.entries[{index}].source_execution_mode",
        )


def validate_admission_report(payload: Mapping[str, Any]) -> None:
    """Validate ``admission_report.v1.json`` (deterministic, no timestamps)."""

    if not isinstance(payload, Mapping):
        raise contracts.ContractError("admission report must be a JSON object")
    require_schema(payload, SCHEMA_ADMISSION_REPORT, label="admission_report")
    contracts.require_keys(
        payload,
        ("schema_version", "training_mode", "decisions", "summary", "inputs"),
        label="admission_report",
    )
    if str(payload["training_mode"]) not in ("real", "exploratory"):
        raise contracts.ContractError(
            "admission_report.training_mode must be 'real' or 'exploratory'"
        )
    decisions = payload.get("decisions")
    if not isinstance(decisions, Sequence) or isinstance(decisions, (str, bytes)):
        raise contracts.ContractError("admission_report.decisions must be a JSON array")
    for index, decision in enumerate(decisions):
        if not isinstance(decision, Mapping):
            raise contracts.ContractError(f"admission_report.decisions[{index}] must be an object")
        contracts.require_keys(
            decision,
            ("observation_id", "decision", "reasons"),
            label=f"admission_report.decisions[{index}]",
        )
        if str(decision["decision"]) not in ("admitted", "rejected"):
            raise contracts.ContractError(
                f"admission_report.decisions[{index}].decision must be admitted/rejected"
            )


__all__ = [
    "AGGREGATE_EXECUTION_MODES",
    "DERIVATION_MODES",
    "EXECUTION_MODES",
    "EXTRA_FEATURE_COLUMNS",
    "FEATURE_TABLE_COLUMNS_V2",
    "FILE_ADMISSION_REPORT",
    "FILE_ENERGY_PROFILE",
    "FILE_FEATURE_PROVENANCE",
    "FILE_FIELD_ASSET_MANIFEST",
    "LEGACY_FEATURE_TABLE_COLUMNS",
    "SCHEMA_ADMISSION_REPORT",
    "SCHEMA_ENERGY_PROFILE",
    "SCHEMA_FEATURE_PROVENANCE",
    "SCHEMA_FIELD_ASSET_MANIFEST",
    "feature_columns",
    "feature_table_layout",
    "legacy_feature_columns",
    "require_derivation",
    "require_execution_mode",
    "require_schema",
    "validate_admission_report",
    "validate_energy_profile",
    "validate_feature_provenance",
    "validate_feature_table_columns",
    "validate_field_asset_manifest",
]
