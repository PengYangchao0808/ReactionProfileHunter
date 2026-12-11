"""``descriptor_table.v1`` -- the read-only ACP projection (decision D-025).

``features.v1.json`` plus the three long tables remain the authoritative F -> ML
exchange.  ACP only needs a *cropped, per-entity view* of the same numbers, so
this module derives that view on demand instead of storing a second authoritative
table:

* columns are cropped to ``value``/``unit``/``status``/``reason`` and the round-3
  traceability columns ``execution_mode``/``derivation``;
* rows are grouped by entity (``entity_id``), deterministic ordering;
* no new file is written by default -- the caller asks for the projection.

There is deliberately no read path: a consumer must always regenerate it from
the bundle, which keeps ``features.v1.json`` the single authority (D-025).
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import pandas as pd

from rph_core.v5 import contracts

SCHEMA_DESCRIPTOR_TABLE = "descriptor_table.v1"

#: Long-table columns kept in the ACP projection.
DESCRIPTOR_COLUMNS = (
    "entity_id",
    "feature_family",
    "feature_id",
    "value",
    "unit",
    "status",
    "reason",
    "execution_mode",
    "derivation",
)

#: Extra identity columns preserved per table (they are part of the entity key).
_ENTITY_EXTRA_COLUMNS = {
    "species": (),
    "path": ("pathway_id", "step_id"),
    "pair": ("pathway_a", "pathway_b"),
}


def _tables_from_bundle(bundle: Mapping[str, Any] | None, tables: Any = None) -> Mapping[str, pd.DataFrame]:
    if tables is not None:
        return tables
    if isinstance(bundle, Mapping) and isinstance(bundle.get("tables"), Mapping):
        return bundle["tables"]
    raise contracts.ContractError(
        "descriptor_table.v1 requires a feature bundle with a 'tables' mapping"
    )


def build_descriptor_table(
    bundle: Mapping[str, Any] | None = None,
    *,
    tables: Any = None,
    entity_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build the deterministic ``descriptor_table.v1`` projection of a bundle."""

    resolved = _tables_from_bundle(bundle, tables)
    wanted = {str(item) for item in entity_ids} if entity_ids is not None else None
    entries: list[dict[str, Any]] = []
    entity_order: list[str] = []
    seen_entities: set[str] = set()
    for table_name in ("species", "path", "pair"):
        frame = resolved.get(table_name)
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        available = [column for column in DESCRIPTOR_COLUMNS if column in frame.columns]
        extra = [column for column in _ENTITY_EXTRA_COLUMNS.get(table_name, ()) if column in frame.columns]
        for record in frame[available + [column for column in extra if column not in available]].to_dict(
            orient="records"
        ):
            entity_id = str(record.get("entity_id") or "")
            if wanted is not None and entity_id not in wanted:
                continue
            row: dict[str, Any] = {"table": table_name}
            for column in available:
                value = record.get(column)
                if isinstance(value, float) and value != value:  # NaN
                    value = None
                row[column] = value
            for column in extra:
                row.setdefault(column, record.get(column))
            entries.append(row)
            if entity_id not in seen_entities:
                seen_entities.add(entity_id)
                entity_order.append(entity_id)
    entries.sort(
        key=lambda row: (
            str(row.get("table") or ""),
            str(row.get("entity_id") or ""),
            str(row.get("feature_id") or ""),
        )
    )
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_DESCRIPTOR_TABLE,
        "authority": {
            "source": contracts.SCHEMA_FEATURES_INDEX,
            "note": "read-only projection; features.v1.json remains the authority (D-025)",
        },
        "feature_version": (bundle or {}).get("feature_version") if isinstance(bundle, Mapping) else None,
        "profile_id": (bundle or {}).get("profile_id") if isinstance(bundle, Mapping) else None,
        "entities": entity_order,
        "columns": list(DESCRIPTOR_COLUMNS),
        "entries": entries,
    }
    return payload


__all__ = [
    "DESCRIPTOR_COLUMNS",
    "SCHEMA_DESCRIPTOR_TABLE",
    "build_descriptor_table",
]
