"""``coverage.v1.json``: source coverage, mechanism completion and training.

The plan (section 1) signs off "the whole table" with two reconciled ledgers:

* **source coverage** = registered source rows / total source rows;
* **mechanism completion** = paths with complete evidence / paths planned for
  the table (plus the unresolved rows and paths still blocking completion).

Without a ``reaction_graph.v1.json`` the mechanism ledger is reported as
``not_available`` with an explicit estimable denominator (one candidate pathway
per unique explicit substrate/product structure pair) and the reason; numbers
are never invented.  The training ledger reports the observations, substrate
groups, documents and coverage used by the trained models, with the point-label
denominator spelled out separately from the restricted labels.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from rph_core.v5.contracts import (
    FILE_COVERAGE,
    SCHEMA_COVERAGE,
    ContractError,
    read_json,
    utc_now_iso,
    write_json,
)
from rph_ml.observations import load_observations, substrate_components

logger = logging.getLogger(__name__)

_NUMBERED_EXPERIMENT_RE = re.compile(r"^exp_(\d+)$")


def _load_mapping(value: Any, *, label: str) -> Mapping[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return value
    path = Path(value)
    if not path.is_file():
        raise ContractError(f"{label} file not found: {path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ContractError(f"{label} must contain a JSON object: {path}")
    return payload


def _experiment_stats(frame: pd.DataFrame) -> dict[str, Any]:
    experiment_ids = frame["experiment_id"].astype(str)
    numbered = experiment_ids.str.fullmatch(r"exp_\d+")
    numbered_experiments = sorted(set(experiment_ids[numbered]))
    unnumbered_rows = frame.loc[~numbered, ["observation_id", "source_row_id", "experiment_id"]].to_dict("records")
    counts = experiment_ids.value_counts()
    multi_row = sorted(counts[counts > 1].index.tolist())
    return {
        "numbered_experiments": len(numbered_experiments),
        "numbered_rows": int(numbered.sum()),
        "unnumbered_rows": len(unnumbered_rows),
        "unnumbered_examples": unnumbered_rows[:5],
        "multi_row_experiments": len(multi_row),
        "multi_row_examples": multi_row[:10],
    }


def _structure_stats(
    observations: pd.DataFrame,
    structure_candidates: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if structure_candidates is not None:
        rows = list(structure_candidates.get("rows", []))
        substrates = {str(row.get("substrate_smiles")) for row in rows if row.get("substrate_smiles")}
        fragments: set[str] = set()
        for substrate in substrates:
            fragments.update(part for part in substrate.split(".") if part.strip())
        pairs = {
            (str(row.get("substrate_smiles")), str(row.get("product_smiles")))
            for row in rows
            if row.get("substrate_smiles") and row.get("product_smiles")
        }
        return {
            "substrate_strings": len(substrates),
            "substrate_components": len(fragments),
            "structure_pairs": len(pairs),
            "candidate_rows": len(rows),
            "basis": "structure_candidates.v1 rows",
        }
    # Fall back to the observation ledger identities; component counts are not
    # recoverable from hashed ids, so they are reported as unavailable.
    return {
        "substrate_strings": int(observations["substrate_id"].nunique(dropna=True)),
        "substrate_components": None,
        "structure_pairs": int(observations["product_id"].nunique(dropna=True)),
        "candidate_rows": int(len(observations)),
        "basis": "observation substrate/product ids (component count unavailable)",
    }


def _mechanism_completion(
    graph: Mapping[str, Any] | None,
    *,
    estimated_paths: int,
) -> dict[str, Any]:
    if graph is None:
        return {
            "status": "not_available",
            "reason": "no reaction_graph.v1.json was provided; mechanism completion cannot be certified",
            "denominator_basis": (
                "estimated from unique explicit substrate-product structure pairs "
                "(one candidate pathway per pair); replace with graph.pathways once P delivers the graph"
            ),
            "estimated_paths": int(estimated_paths),
            "completed_paths": 0,
            "completion_fraction": 0.0,
            "evidence_required": [
                "approved pathway with an ordered step list",
                "QC assets for every step with endpoint/TS/IRC evidence",
            ],
            "evidence_available": False,
        }
    pathways = list(graph.get("pathways", []))
    approved = [pathway for pathway in pathways if str(pathway.get("review_status")) == "approved"]
    completed = [
        pathway
        for pathway in approved
        if pathway.get("step_ids") and pathway.get("product_species_id")
    ]
    denominator = len(pathways) if pathways else int(estimated_paths)
    review = graph.get("review", {}) if isinstance(graph.get("review"), Mapping) else {}
    unresolved = list(review.get("unresolved", [])) if isinstance(review, Mapping) else []
    return {
        "status": "available" if pathways else "not_available",
        "reason": None if pathways else "graph carries no pathways; falling back to the structure-pair estimate",
        "graph_id": str(graph.get("graph_id")) if graph.get("graph_id") else None,
        "denominator_basis": "graph.pathways",
        "total_pathways": len(pathways),
        "approved_pathways": len(approved),
        "completed_paths": len(completed),
        "estimated_paths": denominator,
        "completion_fraction": (len(completed) / denominator) if denominator else 0.0,
        "graph_unresolved_rows": len(unresolved),
        "evidence_available": False,
        "evidence_note": "completion counts approved pathways with steps; QC evidence completeness is validated on qc_asset.v1.json",
    }


def coverage_report(
    observations: pd.DataFrame | Path | str | Mapping[str, Any],
    graph: Mapping[str, Any] | Path | str | None = None,
    out_dir: Path | str | None = None,
    *,
    structure_candidates: Mapping[str, Any] | Path | str | None = None,
    source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build (and optionally write) the ``coverage.v1.json`` ledger."""

    frame = load_observations(observations)
    graph_payload = _load_mapping(graph, label="reaction graph")
    candidates_payload = _load_mapping(structure_candidates, label="structure candidates")

    kinds = frame["value_kind"].astype(str)
    scopes = frame["yield_scope"].astype(str)
    point_mask = (kinds == "point") & frame["value"].notna()
    trainable_mask = point_mask & (scopes == "single_product")

    experiment_stats = _experiment_stats(frame)
    structure_stats = _structure_stats(frame, candidates_payload)

    documents = frame["doi"].dropna().astype(str)
    documents = documents[documents.str.strip() != ""]
    trainable = frame.loc[trainable_mask]
    groups = frame["group_id"].dropna().astype(str)
    trainable_groups = trainable["group_id"].dropna().astype(str)
    trainable_documents = trainable["doi"].dropna().astype(str)
    trainable_documents = trainable_documents[trainable_documents.str.strip() != ""]

    kind_counts = {kind: int((kinds == kind).sum()) for kind in _value_kinds()}
    scope_counts = {str(scope): int(count) for scope, count in scopes.value_counts().sort_index().items()}

    total_rows = int(len(frame))
    registered_rows = int(frame["source_row_id"].notna().sum())
    training_payload = {
        "observations_total": total_rows,
        "observations_point": int(point_mask.sum()),
        "observations_trainable": int(trainable_mask.sum()),
        "excluded_by_kind": {
            kind: int(count)
            for kind, count in kind_counts.items()
            if kind not in {"point"}
        },
        "substrate_groups": int(groups.nunique()),
        "substrate_components": structure_stats["substrate_components"],
        "unique_structure_pairs": structure_stats["structure_pairs"],
        "unique_documents": int(documents.nunique()),
        "groups_with_trainable": int(trainable_groups.nunique()),
        "documents_with_trainable": int(trainable_documents.nunique()),
        "observation_coverage": (float(trainable_mask.sum()) / total_rows) if total_rows else 0.0,
        "group_coverage": (
            float(trainable_groups.nunique()) / float(groups.nunique()) if groups.nunique() else 0.0
        ),
        "document_coverage": (
            float(trainable_documents.nunique()) / float(documents.nunique()) if documents.nunique() else 0.0
        ),
        "value_kind_counts": kind_counts,
        "yield_scope_counts": scope_counts,
    }
    source_coverage = {
        "total_source_rows": total_rows,
        "registered_source_rows": registered_rows,
        "registered_fraction": (float(registered_rows) / total_rows) if total_rows else 0.0,
        "sheet": str(frame["source_sheet"].dropna().iloc[0]) if frame["source_sheet"].notna().any() else None,
        "source_sha256": None if source is None else source.get("sha256"),
        "data_columns": 11,
        **experiment_stats,
        "unique_documents": int(documents.nunique()),
        "structure_strings": structure_stats["substrate_strings"],
        "structure_components": structure_stats["substrate_components"],
        "structure_pairs": structure_stats["structure_pairs"],
    }

    dr_rows = frame.loc[frame["dr_raw"].notna(), ["observation_id", "source_row_id", "experiment_id", "dr_raw", "dr_kind", "dr_value"]]
    dr_kind_counts: dict[str, int] = {}
    for kind in dr_rows["dr_kind"].dropna().astype(str):
        dr_kind_counts[kind] = dr_kind_counts.get(kind, 0) + 1
    unresolved = {
        "label_gaps": frame.loc[
            kinds.isin(["missing", "non_reported", "not_determined"]),
            ["observation_id", "source_row_id", "value_kind", "raw_text"],
        ].to_dict("records"),
        "unnumbered_rows": experiment_stats["unnumbered_examples"],
        "dr_pending_assignment": [
            {
                "observation_id": str(row["observation_id"]),
                "source_row_id": str(row["source_row_id"]),
                "dr_raw": None if pd.isna(row["dr_raw"]) else str(row["dr_raw"]),
                "reason": "A/B product order must be confirmed by P before dr is used as branch evidence",
            }
            for _, row in dr_rows.iterrows()
        ],
        "graph_unresolved": [],
    }
    if graph_payload is not None:
        review = graph_payload.get("review", {})
        if isinstance(review, Mapping):
            unresolved["graph_unresolved"] = [
                {"reason": str(item.get("reason")) if isinstance(item, Mapping) else str(item)}
                for item in review.get("unresolved", [])
            ]

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_COVERAGE,
        "generated_utc": utc_now_iso(),
        "source": {
            "workbook_sha256": None if source is None else source.get("sha256"),
            "workbook_sheet": source_coverage["sheet"],
            "total_source_rows": total_rows,
        },
        "source_coverage": source_coverage,
        "mechanism_completion": _mechanism_completion(
            graph_payload, estimated_paths=structure_stats["structure_pairs"] or len(frame)
        ),
        "unresolved": unresolved,
        "training": training_payload,
        "labels": {
            "value_kind_counts": kind_counts,
            "yield_scope_counts": scope_counts,
            "units": {
                str(unit): int(count)
                for unit, count in frame["units"].dropna().astype(str).value_counts().sort_index().items()
            },
        },
        "dr": {
            "rows": int(len(dr_rows)),
            "dr_kind_counts": dr_kind_counts,
            "note": "dr_kind/dr_value are parsed labels; ln(A/B) targets are derived at fit/evaluate time",
        },
    }
    if out_dir is not None:
        out_path = Path(out_dir) / FILE_COVERAGE
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        write_json(out_path, payload)
        payload["artifact"] = str(out_path)
        logger.info(
            "wrote %s: rows=%d registered=%d trainable=%d groups=%d",
            out_path,
            total_rows,
            registered_rows,
            training_payload["observations_trainable"],
            training_payload["substrate_groups"],
        )
    return payload


def _value_kinds() -> tuple[str, ...]:
    from rph_core.v5.contracts import VALUE_KINDS

    return tuple(VALUE_KINDS)


__all__ = ["coverage_report"]
