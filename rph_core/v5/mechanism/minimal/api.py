"""Public API of RPH-P Minimal V1.0 (Wave 0 frozen signatures).

Six deterministic tools, all ``Mapping`` in / ``Mapping`` out (JSON wire
format validated by :mod:`rph_core.v5.mechanism.minimal.models`)::

    inspect_reaction(record, *, mode)                      -> inspection payload
    transform_species(record, inspection, *, mode, rule_id=None)
                                                           -> species-candidates payload
    identify_center(species_candidates, *, mode)           -> core-graph payload
    enumerate_dissipation(core_graph, inspection, species_candidates)
                                                           -> dissipation payload
    compile_graph(core_graph, dissipation, species_candidates)
                                                           -> completed-graph payload
    validate_reaction(graph)                               -> validation payload

Plus the batch helper :func:`run_record` used by ``rph-p run`` and the I/O
helpers.  Implementations live in per-workstream modules and are imported
lazily so that the frozen contract (and the CLI) can be imported and tested
before every workstream is merged.
"""

from __future__ import annotations

import inspect as _pyinspect
import json
import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models

logger = logging.getLogger(__name__)

#: ``(module name, callable, workstream, accepted payload kind)`` for each tool.
_TOOLS: dict[str, tuple[str, str, str]] = {
    "inspect": ("inspect", "inspect_reaction", "recovery"),
    "transform": ("transform", "transform_species", "recovery"),
    "identify": ("center", "identify_center", "reaction-centre"),
    "dissipation": ("dissipation", "enumerate_dissipation", "dissipation"),
    "compile": ("compile", "compile_completed_graph", "dissipation"),
    "validate": ("validate", "validate_reaction", "audit"),
}


def _tool(name: str):
    module_name, attribute, owner = _TOOLS[name]
    module_path = f"rph_core.v5.mechanism.minimal.{module_name}"
    try:
        module = __import__(module_path, fromlist=[attribute])
        function = getattr(module, attribute)
    except (ImportError, AttributeError) as exc:  # pragma: no cover - Wave 0 only
        raise NotImplementedError(
            f"RPH-P Minimal tool {name!r} is not available yet: {module_path}.{attribute} "
            f"belongs to workstream {owner!r} and has not been merged"
        ) from exc
    return function


# ---------------------------------------------------------------------------
# Frozen tool signatures
# ---------------------------------------------------------------------------


def inspect_reaction(record: Mapping[str, Any] | Path | str, *, mode: str = "predict") -> dict[str, Any]:
    """Diagnose one structure record and return an ``rph_p_inspection.v1`` payload."""

    payload = _coerce_payload(record, "record")
    _check_mode(mode)
    result = _tool("inspect")(payload, mode=mode)
    models.validate_inspection(result)
    return result


def transform_species(
    record: Mapping[str, Any] | Path | str,
    inspection: Mapping[str, Any] | Path | str | None = None,
    *,
    mode: str = "predict",
    rule_id: str | None = None,
) -> dict[str, Any]:
    """Reconstruct active species and return ``rph_p_species_candidates.v1``."""

    record_payload = _coerce_payload(record, "record")
    _check_mode(mode)
    if inspection is None:
        inspection_payload = inspect_reaction(record_payload, mode=mode)
    else:
        inspection_payload = _coerce_payload(inspection, "inspection")
        models.validate_inspection(inspection_payload)
    result = _tool("transform")(
        record_payload, inspection_payload, mode=mode, rule_id=rule_id
    )
    models.validate_species_candidates(result)
    return result


def identify_center(
    species_candidates: Mapping[str, Any] | Path | str,
    *,
    mode: str = "predict",
) -> dict[str, Any]:
    """Enumerate core reaction paths and return a ``core_reaction_graph.v1`` payload."""

    payload = _coerce_payload(species_candidates, "species_candidates")
    _check_mode(mode)
    result = _tool("identify")(payload, mode=mode)
    models.validate_core_graph(result)
    return result


def enumerate_dissipation(
    core_graph: Mapping[str, Any] | Path | str,
    inspection: Mapping[str, Any] | Path | str | None = None,
    species_candidates: Mapping[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    """Enumerate first-order peripheral dissipation channels."""

    core_payload = _coerce_payload(core_graph, "core_graph")
    inspect_payload = _coerce_payload(inspection, "inspection") if inspection is not None else None
    candidates_payload = (
        _coerce_payload(species_candidates, "species_candidates")
        if species_candidates is not None
        else None
    )
    result = _tool("dissipation")(core_payload, inspect_payload, candidates_payload)
    models.validate_dissipation(result)
    return result


def compile_graph(
    core_graph: Mapping[str, Any] | Path | str,
    dissipation: Mapping[str, Any] | Path | str | None = None,
    species_candidates: Mapping[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    """Compile the full bipartite graph and the three downstream specs."""

    core_payload = _coerce_payload(core_graph, "core_graph")
    dissipation_payload = (
        _coerce_payload(dissipation, "dissipation") if dissipation is not None else None
    )
    candidates_payload = (
        _coerce_payload(species_candidates, "species_candidates")
        if species_candidates is not None
        else None
    )
    result = _tool("compile")(core_payload, dissipation_payload, candidates_payload)
    models.validate_completed_graph(result)
    return result


def validate_reaction(graph: Mapping[str, Any] | Path | str) -> dict[str, Any]:
    """Independently replay and audit a core or completed reaction graph."""

    payload = _coerce_payload_any_graph(graph)
    result = _tool("validate")(payload)
    models.validate_validation_report(result)
    return result


# ---------------------------------------------------------------------------
# Payload I/O helpers
# ---------------------------------------------------------------------------


def load_payload(path: Path | str) -> dict[str, Any]:
    """Read a JSON object from ``path`` (raising :class:`ContractError`)."""

    return dict(contracts.read_json_mapping(Path(path)))


def save_payload(payload: Mapping[str, Any], path: Path | str) -> Path:
    """Validate-nothing JSON writer used for intermediate artifacts."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    contracts.write_json(target, dict(payload))
    return target


def write_artifact(
    kind: str, payload: Mapping[str, Any], out_dir: Path | str, filename: str | None = None
) -> Path:
    """Validate and write one artifact into ``out_dir`` under its frozen name."""

    models.validate_payload(kind, payload)
    names = {
        "inspection": models.FILE_INSPECTION,
        "species_candidates": models.FILE_SPECIES_CANDIDATES,
        "core_graph": models.FILE_CORE_GRAPH,
        "dissipation": models.FILE_DISSIPATION,
        "completed_graph": models.FILE_COMPLETED_GRAPH,
        "validation": models.FILE_VALIDATION,
    }
    target = Path(out_dir) / (filename or names[kind])
    target.parent.mkdir(parents=True, exist_ok=True)
    contracts.write_json(target, dict(payload))
    return target


def _coerce_payload(value: Mapping[str, Any] | Path | str, kind: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        payload: Mapping[str, Any] = value
    else:
        payload = load_payload(Path(value))
    models.validate_payload(kind, payload)
    return payload


def _coerce_payload_any_graph(value: Mapping[str, Any] | Path | str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        payload: Mapping[str, Any] = value
    else:
        payload = load_payload(Path(value))
    schema = payload.get("schema_version")
    if schema not in (models.SCHEMA_CORE_GRAPH, models.SCHEMA_COMPLETED_GRAPH):
        raise contracts.ContractError(
            f"validate_reaction expects a core or completed graph, got schema {schema!r}"
        )
    return payload


def _check_mode(mode: str) -> None:
    if mode not in models.MODES:
        raise contracts.ContractError(f"mode must be one of {list(models.MODES)}, got {mode!r}")


# ---------------------------------------------------------------------------
# Batch pipeline used by ``rph-p run``
# ---------------------------------------------------------------------------


def run_record(
    record: Mapping[str, Any] | Path | str,
    *,
    mode: str = "predict",
    out_dir: Path | str | None = None,
    rule_id: str | None = None,
) -> dict[str, Any]:
    """Run the six tools over one record and collect the artifacts.

    Returns ``{"artifacts": {...}, "status": ..., "validation": ...,
    "unresolved": [...]}``.  Unresolved items are always reported with a
    diagnostic; the pipeline never silently drops a record.
    """

    record_payload = _coerce_payload(record, "record")
    _check_mode(mode)
    record_id = str(record_payload.get("record_id") or "record")
    artifacts: dict[str, dict[str, Any]] = {}
    unresolved: list[dict[str, Any]] = []

    inspection = inspect_reaction(record_payload, mode=mode)
    artifacts["inspection"] = inspection
    if inspection["status"] not in ("READY", "NEEDS_COMPLETION"):
        unresolved.append(_unresolved(record_id, "inspection", inspection["status"], inspection))

    candidates = transform_species(record_payload, inspection, mode=mode, rule_id=rule_id)
    artifacts["species_candidates"] = candidates
    if candidates["status"] not in ("READY", "NEEDS_COMPLETION"):
        unresolved.append(
            _unresolved(record_id, "transform", candidates["status"], candidates)
        )

    core_graph = identify_center(candidates, mode=mode)
    artifacts["core_graph"] = core_graph
    if core_graph["status"] != "READY":
        # Never fabricate peripheral/compilation artifacts for chemistry that was
        # not even enumerated: downstream consumers must see the unresolved gap.
        unresolved.append(_unresolved(record_id, "identify", core_graph["status"], core_graph))
        if out_dir is not None:
            _write_artifacts(artifacts, Path(out_dir), unresolved)
        return {
            "record_id": record_id,
            "mode": mode,
            "status": core_graph["status"],
            "artifacts": artifacts,
            "validation": {},
            "unresolved": unresolved,
        }

    dissipation = enumerate_dissipation(core_graph, inspection, candidates)
    artifacts["dissipation"] = dissipation

    completed = compile_graph(core_graph, dissipation, candidates)
    artifacts["completed_graph"] = completed

    validation = validate_reaction(completed)
    artifacts["validation"] = validation
    if not validation.get("valid"):
        unresolved.append(_unresolved(record_id, "validate", validation["status"], validation))

    status = completed["status"]
    if not validation.get("valid"):
        status = "INVALID"

    if out_dir is not None:
        _write_artifacts(artifacts, Path(out_dir), unresolved)

    return {
        "record_id": record_id,
        "mode": mode,
        "status": status,
        "artifacts": artifacts,
        "validation": validation,
        "unresolved": unresolved,
    }


def _write_artifacts(
    artifacts: Mapping[str, Mapping[str, Any]],
    target: Path,
    unresolved: Sequence[Mapping[str, Any]],
) -> None:
    for kind, payload in artifacts.items():
        write_artifact(kind, payload, target)
    unresolved_path = target / models.FILE_UNRESOLVED
    unresolved_path.parent.mkdir(parents=True, exist_ok=True)
    unresolved_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in unresolved),
        encoding="utf-8",
    )


def _unresolved(
    record_id: str, tool: str, status: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "tool": tool,
        "status": status,
        "diagnostics": [dict(item) for item in payload.get("diagnostics") or []],
    }


__all__ = [
    "compile_graph",
    "enumerate_dissipation",
    "identify_center",
    "inspect_reaction",
    "load_payload",
    "run_record",
    "save_payload",
    "transform_species",
    "validate_reaction",
    "write_artifact",
]

# Keep ``inspect`` importable as a module attribute for tooling that inspects
# this module's public surface; it is intentionally unused otherwise.
_ = _pyinspect
