"""ML admission (rule A6): may a feature row enter **real** training?

The feature layer already records where a value came from (``execution_mode`` /
``derivation`` columns plus ``feature_provenance.v1``), and the E layer records
whether an observation was verified.  This module combines both into the
deterministic ``admission_report.v1`` artifact (design section 2, rule A6; design
section 6.2; decisions D-024/D-026).

A row may enter **real** training only when:

1. its label comes from a reviewed observation (``review_status == "verified"``)
   whose ``evidence_ref`` recomputes to the RFC-8785/JCS digest of the evidence
   entry it points at (D-024) -- no third evidence channel is introduced;
2. every *intrinsic* feature value it uses comes from ``real`` assets with
   verified integrity and an observed engine version (A8: an
   ``observed_engine_version == null`` historical asset is
   ``legacy_unverified`` and stays out of real training; an ``explain``-derived
   feature row is refused per rule B5);
3. its own aggregated ``execution_mode`` is ``real`` (a dry-run/skeleton row can
   never be re-labelled, rule A5 / B-4).

**Exploratory mode.**  Round 3 usually has no real QC assets yet, so
``fit_models``/``evaluate`` default to ``training_mode="exploratory"``: the
admission report still records every decision, but the fit is explicitly labelled
exploratory and can never be presented as real training data.  ``real`` mode is
strict: rejected rows are excluded from the training mask and a run with no
admitted rows is ``not_estimable`` (never fabricated).

The report is deterministic (no timestamps).  It is written by
:mod:`rph_ml.api` next to ``models.v1.json`` and also summarised inside the model
summary so a later evaluation can prove its OOF predictions came from the same
inputs (rule F-2).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5 import contracts
from rph_features import io as feature_io
from rph_features import schema as feature_schema
from rph_ml.observations import load_observations

logger = logging.getLogger(__name__)

#: Training modes of the ML layer (R4 mitigation: real rules are never relaxed).
TRAINING_MODES = ("real", "exploratory")
#: Default mode while round 3 has no real assets (recorded, never silent).
DEFAULT_TRAINING_MODE = "exploratory"

#: Decision values of one admission row.
ADMISSION_DECISIONS = ("admitted", "rejected")

#: Reasons that make a row ineligible for real training.
ADMISSION_REASONS = (
    "label_unreviewed",
    "label_evidence_missing",
    "label_evidence_mismatch",
    "label_status_unverified",
    "execution_mode_not_real",
    "legacy_unverified",
    "integrity_failed",
    "energy_kind_mismatch",
    "derivation_forbidden",
    "unknown_provenance",
)


# ---------------------------------------------------------------------------
# Deterministic hashing helpers
# ---------------------------------------------------------------------------


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if np.isfinite(value) else None
    if hasattr(value, "tolist") and callable(value.tolist):
        # numpy arrays/scalars (parquet round-trips list columns as arrays)
        return _json_safe(value.tolist())
    return str(value)


def observations_sha256(observations: pd.DataFrame) -> str:
    """Return the canonical digest of an observation ledger."""

    records = [
        {column: _json_safe(record.get(column)) for column in observations.columns}
        for record in observations.to_dict(orient="records")
    ]
    return contracts.hash_json(records)


def _table_sha256(tables: Mapping[str, pd.DataFrame]) -> str:
    payload: dict[str, Any] = {}
    for kind in sorted(tables):
        frame = tables[kind]
        payload[kind] = {
            "columns": [str(column) for column in frame.columns],
            "rows": [
                {column: _json_safe(record.get(column)) for column in frame.columns}
                for record in frame.to_dict(orient="records")
            ],
        }
    return contracts.hash_json(payload)


def _canonical_sha256(value: Any) -> str:
    """RFC-8785/JCS + SHA-256, matching the E-layer evidence digest (D-024)."""

    # One module object: import through the package locator, not by the private
    # ``rph_e.contracts.v2`` path, which would create a second ``ContractError`` class.
    from rph_e import contracts as jcs

    return jcs.sha256_hex(jcs.canonical_json(_json_safe(value)))


# ---------------------------------------------------------------------------
# Feature bundle resolution (tables + provenance)
# ---------------------------------------------------------------------------


@dataclass
class AdmissionInputs:
    """Resolved feature inputs of one training run."""

    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    provenance: Mapping[str, Any] | None = None
    feature_version: str | None = None
    profile_id: str | None = None
    source: str | None = None

    @property
    def asset_provenance(self) -> Mapping[str, Mapping[str, Any]]:
        provenance = self.provenance or {}
        assets = provenance.get("source_assets")
        return assets if isinstance(assets, Mapping) else {}

    @property
    def tables_sha256(self) -> str:
        return _table_sha256(self.tables)

    @property
    def provenance_sha256(self) -> str | None:
        if not self.provenance:
            return None
        return contracts.hash_json(_json_safe(self.provenance))


def resolve_admission_inputs(
    features: Any,
    *,
    feature_provenance: Any = None,
) -> AdmissionInputs:
    """Resolve ``features`` (bundle dir / mapping / DataFrame) for admission.

    Accepted inputs match :func:`rph_ml.features.resolve_feature_tables`: a
    bundle directory with ``features.v1.json`` (the provenance sidecar is read
    automatically), a mapping ``{"tables": ...}`` or plain tables, or one long
    table DataFrame.  ``feature_provenance`` may supply the provenance payload
    explicitly when the caller only has parquet tables.
    """

    if features is None:
        return AdmissionInputs()
    provenance: Mapping[str, Any] | None = None
    index: Mapping[str, Any] | None = None
    feature_version: str | None = None
    profile_id: str | None = None
    source: str | None = None

    if isinstance(features, (str, Path)):
        path = Path(features)
        if not path.exists():
            raise contracts.ContractError(f"features path not found: {path}")
        if path.is_dir():
            try:
                bundle = feature_io.read_feature_bundle(path)
                tables = dict(bundle.get("tables") or {})
                provenance = bundle.get("feature_provenance")
                index = bundle
                feature_version = bundle.get("feature_version")
                profile_id = bundle.get("profile_id")
            except contracts.ContractError:
                # Legacy / loose bundle directory: the historical ML entry points
                # accepted normalised long tables without the frozen column
                # layout, so admission reads them the same way (provenance=None
                # means every row adapts to ``unknown`` and is refused for real
                # training -- never silently upgraded).
                tables = _read_loose_feature_dir(path)
                index = None
            source = str(path)
        else:
            tables = {"species": pd.read_parquet(path)}
            source = str(path)
    elif isinstance(features, pd.DataFrame):
        tables = {"species": features.copy()}
        source = "dataframe"
    elif isinstance(features, Mapping):
        raw_tables = features.get("tables") if isinstance(features.get("tables"), Mapping) else features
        tables = {}
        for key, value in raw_tables.items():
            if key == "tables":
                continue
            kind = _table_kind(str(key))
            if kind is None:
                continue
            if isinstance(value, pd.DataFrame):
                tables[kind] = value.copy()
            elif isinstance(value, Mapping):
                tables[kind] = pd.DataFrame(value)
            else:
                tables[kind] = pd.read_parquet(Path(value))
        provenance = features.get("feature_provenance") or features.get("provenance")
        if not isinstance(provenance, Mapping):
            provenance = None
        index = features if isinstance(features.get("tables"), Mapping) else None
        feature_version = features.get("feature_version")
        if feature_version is None and isinstance(provenance, Mapping):
            feature_version = provenance.get("feature_version")
        profile_id = features.get("profile_id")
        source = "mapping"
    else:  # pragma: no cover - defensive
        raise contracts.ContractError(f"unsupported features input: {type(features).__name__}")

    if feature_provenance is not None and provenance is None:
        if isinstance(feature_provenance, (str, Path)):
            payload = contracts.read_json(Path(feature_provenance))
            provenance = payload if isinstance(payload, Mapping) else None
        elif isinstance(feature_provenance, Mapping):
            provenance = feature_provenance
        if provenance is not None:
            feature_schema.validate_feature_provenance(provenance)
            if feature_version is None:
                feature_version = provenance.get("feature_version")
    if provenance is not None and not isinstance(provenance, Mapping):
        provenance = None
    return AdmissionInputs(
        tables=tables,
        provenance=provenance,
        feature_version=feature_version,
        profile_id=profile_id,
        source=source,
    )


def _table_kind(key: str) -> str | None:
    lowered = key.lower()
    if lowered in {"e1", "condition", "conditions"}:
        return "E1"
    if lowered in {"e2", "intrinsic"}:
        return "E2"
    for kind in ("species", "path", "pair"):
        if kind in lowered:
            return kind
    return None


_LOOSE_TABLE_FILES = {
    "species": "species_features.parquet",
    "path": "path_features.parquet",
    "pair": "pair_features.parquet",
}


def _read_loose_feature_dir(path: Path) -> dict[str, pd.DataFrame]:
    """Read a bundle directory without enforcing the frozen column layout.

    Historically the ML layer accepted any long table with
    ``entity_id``/``feature_id``/``value``/``status``; admission keeps that read
    compatibility for old bundles.  Missing provenance is *not* invented: the
    tables have no ``execution_mode`` column, so every row adapts to ``unknown``
    and real training refuses it (A8).
    """

    tables: dict[str, pd.DataFrame] = {}
    index_path = path / "features.v1.json"
    pointers: dict[str, str] = {}
    if index_path.is_file():
        try:
            payload = contracts.read_json(index_path)
        except contracts.ContractError:
            payload = None
        if isinstance(payload, Mapping) and isinstance(payload.get("tables"), Mapping):
            for table, pointer in payload["tables"].items():
                if isinstance(pointer, str):
                    pointers[str(table)] = pointer
    for table, filename in _LOOSE_TABLE_FILES.items():
        candidate = path / pointers.get(table, filename)
        if not candidate.is_file():
            candidate = path / filename
        if candidate.is_file():
            tables[table] = pd.read_parquet(candidate)
    if not tables:
        raise contracts.ContractError(
            f"no recognised feature parquet tables found under {path}"
        )
    return tables


# ---------------------------------------------------------------------------
# Label evidence (D-024; E layer not yet wired, so an explicit input)
# ---------------------------------------------------------------------------


def _normalize_evidence_entry(
    observation_id: str, entry: Mapping[str, Any]
) -> dict[str, Any]:
    review_status = str(
        entry.get("review_status") or entry.get("status") or ""
    ).strip().lower()
    evidence_ref = entry.get("evidence_ref")
    return {
        "observation_id": observation_id,
        "review_status": review_status,
        "evidence_ref": None if evidence_ref is None else str(evidence_ref),
        "entry": dict(entry),
    }


def load_label_evidence(source: Any) -> dict[str, dict[str, Any]]:
    """Normalize label-review evidence to ``{observation_id: entry}``.

    Accepted inputs: ``None``, an ``observation_evidence.v1`` payload (or its
    observation list), a DataFrame/JSON list of entries with
    ``observation_id``/``review_status``/``evidence_ref``, an ``obs_id ->
    entry`` mapping, or a path to one of those JSON documents.
    """

    if source is None:
        return {}
    if isinstance(source, (str, Path)):
        payload = contracts.read_json(Path(source))
        return load_label_evidence(payload)
    if isinstance(source, pd.DataFrame):
        entries: dict[str, dict[str, Any]] = {}
        for record in source.to_dict(orient="records"):
            observation_id = str(record.get("observation_id") or "").strip()
            if observation_id:
                entries[observation_id] = _normalize_evidence_entry(observation_id, record)
        return entries
    if isinstance(source, Mapping):
        observations = source.get("observations")
        if isinstance(observations, Sequence) and not isinstance(observations, (str, bytes)):
            entries = {}
            for item in observations:
                if not isinstance(item, Mapping):
                    continue
                observation_id = str(item.get("observation_id") or "").strip()
                if observation_id:
                    entries[observation_id] = _normalize_evidence_entry(observation_id, item)
            return entries
        if "observation_id" in source:
            observation_id = str(source.get("observation_id") or "").strip()
            return (
                {observation_id: _normalize_evidence_entry(observation_id, source)}
                if observation_id
                else {}
            )
        entries = {}
        for observation_id, entry in source.items():
            text = str(observation_id)
            if isinstance(entry, Mapping):
                entries[text] = _normalize_evidence_entry(text, entry)
            elif isinstance(entry, str):
                entries[text] = _normalize_evidence_entry(
                    text, {"review_status": entry}
                )
        return entries
    if isinstance(source, Sequence):
        entries = {}
        for item in source:
            if not isinstance(item, Mapping):
                continue
            observation_id = str(item.get("observation_id") or "").strip()
            if observation_id:
                entries[observation_id] = _normalize_evidence_entry(observation_id, item)
        return entries
    raise contracts.ContractError(
        "label evidence must be an observation_evidence.v1 payload, an "
        "observation_id mapping, a DataFrame/list of entries or a JSON path"
    )


def _evidence_ref_recomputes(entry: Mapping[str, Any], evidence_ref: Any) -> bool:
    if evidence_ref is None:
        return False
    reference = str(evidence_ref).replace("sha256:", "").strip().lower()
    if not reference:
        return False
    payload = entry.get("entry") if isinstance(entry, Mapping) else None
    if not isinstance(payload, Mapping):
        return False
    # The digest covers the evidence entry itself (the observation_evidence.v1
    # observation object) so it can be recomputed from the payload alone.
    candidate = {key: value for key, value in payload.items() if key not in ("review_status", "evidence_ref")}
    try:
        return _canonical_sha256(candidate) == reference
    except Exception as exc:  # noqa: BLE001 - a non-JSON evidence entry never validates
        logger.debug("evidence_ref recompute failed: %s", exc)
        return False


def label_admission(
    observation_id: str,
    evidence: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Return the label part of one admission decision."""

    entry = evidence.get(str(observation_id))
    if entry is None:
        return {
            "review_status": None,
            "evidence_ref": None,
            "verified": False,
            "reasons": ["label_unreviewed"],
        }
    status = str(entry.get("review_status") or "").strip().lower()
    if status != "verified":
        return {
            "review_status": status or None,
            "evidence_ref": entry.get("evidence_ref"),
            "verified": False,
            "reasons": ["label_status_unverified"] if status else ["label_unreviewed"],
        }
    if entry.get("evidence_ref") in (None, ""):
        return {
            "review_status": status,
            "evidence_ref": None,
            "verified": False,
            "reasons": ["label_evidence_missing"],
        }
    if not _evidence_ref_recomputes(entry, entry.get("evidence_ref")):
        return {
            "review_status": status,
            "evidence_ref": entry.get("evidence_ref"),
            "verified": False,
            "reasons": ["label_evidence_mismatch"],
        }
    return {
        "review_status": status,
        "evidence_ref": entry.get("evidence_ref"),
        "verified": True,
        "reasons": [],
    }


# ---------------------------------------------------------------------------
# Feature-row admission
# ---------------------------------------------------------------------------


def _candidate_keys(observation: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for column in ("substrate_id", "product_id", "pathway_id", "condition_id", "observation_id"):
        value = observation.get(column)
        if value is None or (isinstance(value, float) and np.isnan(value)) or str(value) == "nan":
            continue
        values.append(str(value))
    return values


def iter_joined_feature_rows(
    observation: Mapping[str, Any],
    tables: Mapping[str, pd.DataFrame],
) -> list[tuple[str, Mapping[str, Any]]]:
    """Return ``(table_kind, row)`` of the intrinsic tables joined to an observation.

    The join rules are identical to :func:`rph_ml.features.build_feature_matrices`
    (``substrate_id``/``product_id``/``pathway_id``/``condition_id``/
    ``observation_id`` against ``entity_id``; pair tables also match
    ``pathway_a``/``pathway_b``), so admission and the training matrix agree on
    *which* rows back a training row.
    """

    keys = _candidate_keys(observation)
    if not keys:
        return []
    joined: list[tuple[str, Mapping[str, Any]]] = []
    for kind in ("species", "path", "pair", "E2"):
        table = tables.get(kind)
        if not isinstance(table, pd.DataFrame) or table.empty:
            continue
        if "entity_id" not in table.columns:
            continue
        mask = table["entity_id"].astype(str).isin(keys)
        if kind == "pair":
            pathway_id = observation.get("pathway_id")
            if pathway_id is not None and not (
                isinstance(pathway_id, float) and np.isnan(pathway_id)
            ):
                for column in ("pathway_a", "pathway_b"):
                    if column in table.columns:
                        mask = mask | (table[column].astype(str) == str(pathway_id))
        if not mask.any():
            continue
        for record in table[mask].to_dict(orient="records"):
            joined.append((kind, record))
    return joined


def _row_mode(row: Mapping[str, Any]) -> str:
    mode = str(row.get("execution_mode") or "unknown")
    return mode if mode in ("real", "dry_run", "skeleton", "mixed", "unknown") else "unknown"


def _row_source_ids(row: Mapping[str, Any]) -> list[str]:
    value = row.get("source_asset_ids")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                loaded = json.loads(text)
                if isinstance(loaded, list):
                    return [str(item) for item in loaded]
            except ValueError:
                return [text]
        return [text]
    if value is None or isinstance(value, Mapping):
        return []
    # Parquet round-trips list columns as numpy arrays, so any iterable of
    # scalars is accepted (never a string, never a mapping).
    if hasattr(value, "__iter__"):
        return [str(item) for item in value if str(item or "").strip()]
    return [str(value)]


def feature_admission(
    observation: Mapping[str, Any],
    tables: Mapping[str, pd.DataFrame],
    asset_provenance: Mapping[str, Mapping[str, Any]],
    *,
    require_real: bool = True,
) -> dict[str, Any]:
    """Return the feature part of one admission decision.

    Only ``ok`` rows contribute a value; a ``missing`` row is not a real-data
    claim.  Every contributing row must be ``real``, ``predict``-derived and
    backed by assets whose provenance records ``real`` + integrity + an observed
    engine version (A6/A8/B5).  A row with no intrinsic value at all is
    admissible for the label-only baselines (B0/B1) and records
    ``no_intrinsic_features`` as a note, not a rejection.
    """

    joined = iter_joined_feature_rows(observation, tables)
    ok_rows = [
        (kind, row)
        for kind, row in joined
        if str(row.get("status") or "") == "ok"
        and row.get("value") is not None
        and not (isinstance(row.get("value"), float) and np.isnan(row.get("value")))
    ]
    reasons: set[str] = set()
    modes: list[str] = []
    source_ids: list[str] = []
    derivations: list[str] = []
    tables_used: list[str] = []
    for kind, row in ok_rows:
        tables_used.append(kind)
        mode = _row_mode(row)
        modes.append(mode)
        derivation = row.get("derivation")
        if derivation not in (None, ""):
            derivations.append(str(derivation))
        ids = _row_source_ids(row)
        source_ids.extend(ids)
        if not require_real:
            continue
        if mode == "unknown":
            reasons.add("legacy_unverified")
        elif mode != "real":
            reasons.add("execution_mode_not_real")
        if str(derivation or "") == "explain":
            reasons.add("derivation_forbidden")
        if not ids:
            reasons.add("unknown_provenance")
        for asset_id in ids:
            entry = asset_provenance.get(asset_id)
            if not isinstance(entry, Mapping):
                reasons.add("unknown_provenance")
                continue
            asset_mode = str(entry.get("execution_mode") or "unknown")
            if asset_mode == "unknown":
                reasons.add("legacy_unverified")
            elif asset_mode != "real":
                reasons.add("execution_mode_not_real")
            if entry.get("integrity_ok") is not True:
                reasons.add("integrity_failed")
            if entry.get("observed_engine_version") in (None, ""):
                reasons.add("legacy_unverified")
    if not ok_rows:
        reasons.discard("unknown_provenance")
    # The row's execution mode describes *all* joined feature rows (design
    # section 8.4), including missing ones: a dry-run upstream stays visible in
    # the report even when the value itself is missing.
    joined_modes = [_row_mode(row) for _kind, row in joined]
    mode = _aggregate_modes(joined_modes) if joined_modes else "unknown"
    return {
        "execution_mode": mode,
        "derivation": max(derivations) if derivations else None,
        "source_asset_ids": sorted(set(source_ids)),
        "tables": sorted(set(tables_used)),
        "n_ok_rows": len(ok_rows),
        "n_joined_rows": len(joined),
        "no_intrinsic_features": not ok_rows,
        "reasons": sorted(reasons),
    }


def _aggregate_modes(modes: Iterable[Any]) -> str:
    from rph_features.sources import aggregate_execution_mode

    return aggregate_execution_mode(modes)


# ---------------------------------------------------------------------------
# Report builder
# ---------------------------------------------------------------------------


def _validate_training_mode(training_mode: Any) -> str:
    text = str(training_mode or DEFAULT_TRAINING_MODE)
    if text not in TRAINING_MODES:
        raise contracts.ContractError(
            f"training_mode must be one of {list(TRAINING_MODES)}, got {training_mode!r}"
        )
    return text


def build_admission_report(
    observations: Any,
    features: Any = None,
    *,
    training_mode: str = DEFAULT_TRAINING_MODE,
    label_evidence: Any = None,
    folds: Any = None,
    feature_provenance: Any = None,
) -> dict[str, Any]:
    """Build the deterministic ``admission_report.v1`` payload (rule A6).

    ``training_mode`` is recorded but never changes a decision: ``real`` mode
    *uses* the admitted mask, ``exploratory`` mode reports it and labels the run
    exploratory.  Decisions are identical, so the same report proves what a real
    training run would have used.
    """

    mode = _validate_training_mode(training_mode)
    frame = load_observations(observations)
    inputs = resolve_admission_inputs(features, feature_provenance=feature_provenance)
    evidence = load_label_evidence(label_evidence)
    decisions: list[dict[str, Any]] = []
    reason_counts: dict[str, int] = {}
    for record in frame.to_dict(orient="records"):
        observation_id = str(record.get("observation_id") or "")
        label = label_admission(observation_id, evidence)
        # Decisions are identical in both modes: exploratory training may use
        # the rows, but the report still says what real training would refuse.
        feature = feature_admission(
            record,
            inputs.tables,
            inputs.asset_provenance,
            require_real=True,
        )
        reasons = sorted(set(label["reasons"]) | set(feature["reasons"]))
        for reason in reasons:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
        decision = "admitted" if not reasons else "rejected"
        decisions.append(
            {
                "observation_id": observation_id,
                "group_id": None if record.get("group_id") is None else str(record.get("group_id")),
                "decision": decision,
                "reasons": reasons,
                "execution_mode": feature["execution_mode"],
                "derivation": feature["derivation"],
                "label": {
                    "review_status": label["review_status"],
                    "evidence_ref": label["evidence_ref"],
                    "verified": label["verified"],
                },
                "features": feature,
            }
        )
    decisions.sort(key=lambda item: item["observation_id"])
    execution_modes = {"real": 0, "dry_run": 0, "skeleton": 0, "unknown": 0}
    for decision in decisions:
        row_mode = str(decision["execution_mode"])
        if row_mode in execution_modes:
            execution_modes[row_mode] += 1
    admitted = sum(1 for decision in decisions if decision["decision"] == "admitted")
    payload: dict[str, Any] = {
        "schema_version": feature_schema.SCHEMA_ADMISSION_REPORT,
        "training_mode": mode,
        "real_training_eligible": bool(mode == "real" and admitted > 0 and admitted == len(decisions)),
        "inputs": {
            "observations_sha256": observations_sha256(frame),
            "feature_tables_sha256": inputs.tables_sha256,
            "feature_provenance_sha256": inputs.provenance_sha256,
            "feature_version": inputs.feature_version,
            "profile_id": inputs.profile_id,
            "feature_source": inputs.source,
            "label_evidence": "provided" if evidence else None,
            "n_evidence_entries": len(evidence),
        },
        "execution_modes": {
            **execution_modes,
            "overall": _aggregate_modes(
                decision["execution_mode"] for decision in decisions
            ),
        },
        "summary": {
            "n_observations": len(decisions),
            "n_admitted": admitted,
            "n_rejected": len(decisions) - admitted,
            "by_reason": dict(sorted(reason_counts.items())),
            "label_verified": sum(
                1 for decision in decisions if decision["label"]["verified"]
            ),
            "intrinsic_available": sum(
                1
                for decision in decisions
                if not decision["features"]["no_intrinsic_features"]
            ),
        },
        "decisions": decisions,
    }
    if folds is not None:
        from rph_ml.folds import load_folds

        fold_frame = load_folds(folds)
        if fold_frame is not None:
            from rph_ml.folds import fold_fingerprint

            payload["inputs"]["fold_fingerprint"] = fold_fingerprint(fold_frame)
    feature_schema.validate_admission_report(payload)
    return payload


def admitted_observation_ids(report: Mapping[str, Any]) -> set[str]:
    """Return the observation ids a ``real`` training run may use."""

    return {
        str(decision.get("observation_id"))
        for decision in report.get("decisions", ())
        if str(decision.get("decision")) == "admitted"
    }


def admission_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Return the compact admission summary embedded into ``models.v1.json``."""

    return {
        "schema_version": report.get("schema_version"),
        "training_mode": report.get("training_mode"),
        "real_training_eligible": report.get("real_training_eligible"),
        "summary": dict(report.get("summary") or {}),
        "execution_modes": dict(report.get("execution_modes") or {}),
        "inputs": dict(report.get("inputs") or {}),
    }


def write_admission_report(payload: Mapping[str, Any], out_dir: Path) -> Path:
    """Write ``admission_report.v1.json`` and return its path."""

    feature_schema.validate_admission_report(payload)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    path = out_path / feature_schema.FILE_ADMISSION_REPORT
    contracts.write_json(path, payload)
    return path


def report_sha256(payload: Mapping[str, Any]) -> str:
    return contracts.hash_json(_json_safe(dict(payload)))


# ---------------------------------------------------------------------------
# Fit/evaluate input provenance (rule F-2)
# ---------------------------------------------------------------------------


def input_provenance(
    observations: Any,
    features: Any = None,
    *,
    folds: Any = None,
    training_mode: str = DEFAULT_TRAINING_MODE,
    admission_report: Mapping[str, Any] | None = None,
    label_evidence: Any = None,
    feature_provenance: Any = None,
) -> dict[str, Any]:
    """Return the deterministic input summary recorded in ``models.v1.json``."""

    frame = load_observations(observations)
    inputs = resolve_admission_inputs(features, feature_provenance=feature_provenance)
    provenance: dict[str, Any] = {
        "observations_sha256": observations_sha256(frame),
        "feature_tables_sha256": inputs.tables_sha256,
        "feature_provenance_sha256": inputs.provenance_sha256,
        "feature_version": inputs.feature_version,
        "training_mode": _validate_training_mode(training_mode),
        "label_evidence_sha256": None,
        "admission_sha256": None,
    }
    evidence = load_label_evidence(label_evidence)
    if evidence:
        provenance["label_evidence_sha256"] = contracts.hash_json(
            {key: _json_safe(value.get("entry")) for key, value in evidence.items()}
        )
    if admission_report is not None:
        provenance["admission_sha256"] = report_sha256(admission_report)
    if folds is not None:
        from rph_ml.folds import fold_fingerprint, load_folds

        fold_frame = load_folds(folds)
        if fold_frame is not None:
            provenance["fold_fingerprint"] = fold_fingerprint(fold_frame)
    return provenance


def stale_oof_source_reason(
    current: Mapping[str, Any],
    stored: Mapping[str, Any] | None,
) -> str | None:
    """Return why stored OOF/fold artifacts may not be reused (rule F-2).

    ``None`` means the stored artifacts were produced from exactly the current
    observations/features/folds and may be reused.  Any mismatch is a hard
    ``stale_oof_source`` (never silently mixed).
    """

    if not stored:
        return "models.v1.json is missing its input provenance"
    for key in ("observations_sha256", "feature_tables_sha256", "feature_provenance_sha256"):
        if str(stored.get(key) or "") != str(current.get(key) or ""):
            return f"{key} differs from the current inputs"
    stored_fold = stored.get("fold_fingerprint")
    current_fold = current.get("fold_fingerprint")
    if stored_fold and current_fold and stored_fold != current_fold:
        return "fold_fingerprint differs from the current fold assignment"
    stored_mode = str(stored.get("training_mode") or DEFAULT_TRAINING_MODE)
    current_mode = str(current.get("training_mode") or DEFAULT_TRAINING_MODE)
    if stored_mode != current_mode:
        return f"training_mode differs ({stored_mode!r} != {current_mode!r})"
    return None


__all__ = [
    "ADMISSION_DECISIONS",
    "ADMISSION_REASONS",
    "AdmissionInputs",
    "DEFAULT_TRAINING_MODE",
    "TRAINING_MODES",
    "admission_summary",
    "admitted_observation_ids",
    "build_admission_report",
    "feature_admission",
    "input_provenance",
    "iter_joined_feature_rows",
    "label_admission",
    "load_label_evidence",
    "observations_sha256",
    "report_sha256",
    "resolve_admission_inputs",
    "stale_oof_source_reason",
    "write_admission_report",
]
