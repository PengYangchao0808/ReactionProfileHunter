"""Versioned RPH-E JSON schema objects (additive, decision D-008).

These are the two **new** contract objects introduced by R3-1; no ChemEx V2
object is modified. They live outside ``rph_e/contracts/v2/`` on purpose: that
directory is a byte-frozen vendor copy (D-002), while these are RPH-E-owned
versioned objects.

Because the RPH runtime has no ``jsonschema`` dependency in this slice (and
R3-1a must add no third-party dependency), each schema ships with a small,
explicit structural validator in this module. The JSON Schema files are the
frozen artefact; the Python validators are the executable mirror used at every
E -> P hand-off and by the test suite.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from rph_e.contracts import HASH_ALGORITHM

__all__ = [
    "HASH_ALGORITHM",
    "SCHEMA_LITERATURE_GRAPH",
    "SCHEMA_OBSERVATION_EVIDENCE",
    "SCHEMA_DIR",
    "SchemaError",
    "literature_graph_schema_path",
    "load_schema",
    "observation_evidence_schema_path",
    "schema_paths",
    "validate_literature_graph",
    "validate_observation_evidence",
]

#: Version identifiers of the additive RPH-E objects.
SCHEMA_LITERATURE_GRAPH = "literature_graph.v1"
SCHEMA_OBSERVATION_EVIDENCE = "observation_evidence.v1"

SCHEMA_DIR = Path(__file__).resolve().parent

_SCHEMA_FILES = {
    SCHEMA_LITERATURE_GRAPH: "literature_graph.v1.schema.json",
    SCHEMA_OBSERVATION_EVIDENCE: "observation_evidence.v1.schema.json",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LITERATURE_GRAPH_ID_RE = re.compile(r"^lg_[0-9a-f]{24}$")
_OBSERVATION_ID_RE = re.compile(r"^obs_[0-9a-f]{16}$")
_EDGE_ID_RE = re.compile(r"^he_[0-9a-f]{16}$")

_QTY_OPERATORS = ("=", "<", ">", "<=", ">=", "~", "range", "not_reported")
_SELECTIVITY_KINDS = ("dr", "ee", "rr", "er", "other")
_OBSERVED_ROLES = ("substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other")
_METRICS = ("yield", "selectivity")


class SchemaError(ValueError):
    """A payload violates one of the additive RPH-E schemas."""

    code = "schema_violation"

    def __init__(self, message: str, *, path: str = "$") -> None:
        super().__init__(f"{self.code}: {message} (at {path})")
        self.message = message
        self.path = path


def _fail(message: str, path: str) -> None:
    raise SchemaError(message, path=path)


def _mapping(value: object, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail("must be an object", path)
    return value


def _keys(value: dict[str, Any], required: tuple[str, ...], path: str) -> None:
    missing = [key for key in required if key not in value]
    if missing:
        _fail(f"is missing required keys {missing}", path)


def _string(value: object, path: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value:
        _fail("must be a non-empty string", path)
    return value


def _optional_string(value: object, path: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _fail("must be a string or null", path)
    return value


def _count(value: object, path: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        _fail("must be a non-negative integer", path)
    return value


def _seq(value: object, path: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        _fail("must be a non-negative integer", path)
    return value


def _sha_or_null(value: object, path: str) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not _SHA256_RE.match(value):
        _fail("must be 64 lowercase hex characters or null", path)


def _string_list(value: object, path: str) -> list[str]:
    if not isinstance(value, list):
        _fail("must be a list", path)
    for index, item in enumerate(value):
        _string(item, f"{path}[{index}]")
    return value


def _check_source(payload: dict[str, Any], path: str) -> None:
    source = _mapping(payload.get("source"), f"{path}.source")
    _keys(source, ("journal_seq", "journal_last_sha256"), f"{path}.source")
    _seq(source["journal_seq"], f"{path}.source.journal_seq")
    _sha_or_null(source["journal_last_sha256"], f"{path}.source.journal_last_sha256")


def _check_digest(payload: dict[str, Any], path: str) -> None:
    digest = _mapping(payload.get("digest"), f"{path}.digest")
    _keys(digest, ("algorithm", "canonical_sha256"), f"{path}.digest")
    if digest["algorithm"] != HASH_ALGORITHM:
        _fail(f"algorithm must be {HASH_ALGORITHM!r}", f"{path}.digest.algorithm")
    value = digest["canonical_sha256"]
    if not isinstance(value, str) or not _SHA256_RE.match(value):
        _fail("must be 64 lowercase hex characters", f"{path}.digest.canonical_sha256")


def _check_common_header(payload: object, expected: str) -> dict[str, Any]:
    value = _mapping(payload, "$")
    _keys(value, ("schema_version", "project_id", "paper_id", "created_at", "hash_algorithm"), "$")
    if value["schema_version"] != expected:
        _fail(f"schema_version must be {expected!r}", "$.schema_version")
    _string(value["project_id"], "$.project_id")
    _string(value["paper_id"], "$.paper_id")
    _string(value["created_at"], "$.created_at")
    if value["hash_algorithm"] != HASH_ALGORITHM:
        _fail(f"hash_algorithm must be {HASH_ALGORITHM!r}", "$.hash_algorithm")
    _check_source(value, "$")
    return value


# --------------------------------------------------------------------------- #
# literature_graph.v1
# --------------------------------------------------------------------------- #


def _validate_node(node: object, path: str) -> None:
    value = _mapping(node, path)
    _keys(value, ("node_id", "node_kind", "smiles", "observed_roles"), path)
    if not isinstance(value["node_id"], str) or not re.fullmatch(r"mol_[0-9a-f]{16}", value["node_id"]):
        _fail("node_id must look like mol_<16 lowercase hex>", f"{path}.node_id")
    if value["node_kind"] != "observed_structure":
        _fail("node_kind must be 'observed_structure'", f"{path}.node_kind")
    _string(value["smiles"], f"{path}.smiles")
    roles = value["observed_roles"]
    if not isinstance(roles, list) or not roles:
        _fail("observed_roles must be a non-empty list", f"{path}.observed_roles")
    for index, role in enumerate(roles):
        if role not in _OBSERVED_ROLES:
            _fail(f"unknown observed role {role!r}", f"{path}.observed_roles[{index}]")


def _validate_evidence_ref(ref: object, path: str) -> None:
    value = _mapping(ref, path)
    _keys(value, ("evidence_id", "source_id", "anchor", "entry_label"), path)
    _string(value["evidence_id"], f"{path}.evidence_id")
    _optional_string(value["source_id"], f"{path}.source_id")
    if not isinstance(value["anchor"], dict):
        _fail("anchor must be an object", f"{path}.anchor")
    _optional_string(value["entry_label"], f"{path}.entry_label")


def _validate_participants(participants: object, path: str) -> None:
    value = _mapping(participants, path)
    _keys(value, ("reactants", "reagents", "products", "unresolved"), path)
    for group in ("reactants", "reagents", "products"):
        _string_list(value[group], f"{path}.{group}")
    unresolved = value["unresolved"]
    if not isinstance(unresolved, list):
        _fail("must be a list", f"{path}.unresolved")
    for index, item in enumerate(unresolved):
        label = f"{path}.unresolved[{index}]"
        entry = _mapping(item, label)
        _keys(entry, ("participant_id", "role", "label"), label)
        _string(entry["participant_id"], f"{label}.participant_id")
        _string(entry["role"], f"{label}.role")
        _optional_string(entry["label"], f"{label}.label")


def _validate_decision(decision: object, path: str) -> None:
    value = _mapping(decision, path)
    _keys(value, ("event_id", "actor_id", "at", "tag"), path)
    for key in ("event_id", "actor_id", "at", "tag"):
        _optional_string(value[key], f"{path}.{key}")
    if "note" in value:
        _optional_string(value["note"], f"{path}.note")


def _validate_hyperedge(edge: object, path: str) -> None:
    value = _mapping(edge, path)
    _keys(
        value,
        (
            "edge_id",
            "reaction_id",
            "version",
            "status",
            "decision",
            "participants",
            "conditions",
            "outcomes",
            "evidence_refs",
            "source_crop_ids",
        ),
        path,
    )
    if not isinstance(value["edge_id"], str) or not _EDGE_ID_RE.match(value["edge_id"]):
        _fail("edge_id must look like he_<16 lowercase hex>", f"{path}.edge_id")
    _string(value["reaction_id"], f"{path}.reaction_id")
    version = value["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        _fail("version must be an integer >= 1", f"{path}.version")
    if value["status"] != "verified":
        _fail("a literature-graph hyperedge must be 'verified'", f"{path}.status")
    _validate_decision(value["decision"], f"{path}.decision")
    _validate_participants(value["participants"], f"{path}.participants")
    if not isinstance(value["conditions"], dict):
        _fail("conditions must be an object", f"{path}.conditions")
    outcomes = value["outcomes"]
    if not isinstance(outcomes, list):
        _fail("outcomes must be a list", f"{path}.outcomes")
    evidence_refs = value["evidence_refs"]
    if not isinstance(evidence_refs, list):
        _fail("evidence_refs must be a list", f"{path}.evidence_refs")
    for index, ref in enumerate(evidence_refs):
        _validate_evidence_ref(ref, f"{path}.evidence_refs[{index}]")
    _string_list(value["source_crop_ids"], f"{path}.source_crop_ids")


def validate_literature_graph(payload: object) -> None:
    """Structurally validate a ``literature_graph.v1`` document."""
    value = _check_common_header(payload, SCHEMA_LITERATURE_GRAPH)
    _keys(value, ("graph_id", "nodes", "hyperedges", "exclusions", "digest"), "$")
    if not isinstance(value["graph_id"], str) or not _LITERATURE_GRAPH_ID_RE.match(value["graph_id"]):
        _fail("graph_id must look like lg_<24 lowercase hex>", "$.graph_id")

    nodes = value["nodes"]
    if not isinstance(nodes, list):
        _fail("nodes must be a list", "$.nodes")
    node_ids: set[str] = set()
    for index, node in enumerate(nodes):
        _validate_node(node, f"$.nodes[{index}]")
        node_id = node["node_id"]
        if node_id in node_ids:
            _fail(f"duplicate node_id {node_id!r}", f"$.nodes[{index}].node_id")
        node_ids.add(node_id)

    edges = value["hyperedges"]
    if not isinstance(edges, list):
        _fail("hyperedges must be a list", "$.hyperedges")
    edge_ids: set[str] = set()
    for index, edge in enumerate(edges):
        _validate_hyperedge(edge, f"$.hyperedges[{index}]")
        edge_id = edge["edge_id"]
        if edge_id in edge_ids:
            _fail(f"duplicate edge_id {edge_id!r}", f"$.hyperedges[{index}].edge_id")
        edge_ids.add(edge_id)

    exclusions = _mapping(value["exclusions"], "$.exclusions")
    _keys(exclusions, ("pending", "flagged", "rejected", "non_verified"), "$.exclusions")
    for key in ("pending", "flagged", "rejected", "non_verified"):
        _count(exclusions[key], f"$.exclusions.{key}")
    _check_digest(value, "$")


# --------------------------------------------------------------------------- #
# observation_evidence.v1
# --------------------------------------------------------------------------- #


def _validate_qty(qty: object, path: str) -> None:
    value = _mapping(qty, path)
    _keys(value, ("raw", "operator", "value", "range", "unit"), path)
    if not isinstance(value["raw"], str):
        _fail("raw must be a string", f"{path}.raw")
    operator = value["operator"]
    if operator is not None and operator not in _QTY_OPERATORS:
        _fail(f"unknown Qty operator {operator!r}", f"{path}.operator")
    number = value["value"]
    if number is not None and (not isinstance(number, (int, float)) or isinstance(number, bool)):
        _fail("value must be a number or null", f"{path}.value")
    bounds = value["range"]
    if bounds is not None:
        bounds = _mapping(bounds, f"{path}.range")
        _keys(bounds, ("min", "max"), f"{path}.range")
        for key in ("min", "max"):
            item = bounds[key]
            if not isinstance(item, (int, float)) or isinstance(item, bool):
                _fail("must be a number", f"{path}.range.{key}")
    _optional_string(value["unit"], f"{path}.unit")


def _validate_selectivity(selectivity: object, path: str) -> None:
    value = _mapping(selectivity, path)
    _keys(value, ("kind", "raw", "ratio_parts", "percent", "assignment"), path)
    if value["kind"] not in _SELECTIVITY_KINDS:
        _fail(f"unknown selectivity kind {value['kind']!r}", f"{path}.kind")
    if not isinstance(value["raw"], str):
        _fail("raw must be a string", f"{path}.raw")
    ratio_parts = value["ratio_parts"]
    if ratio_parts is not None:
        if not isinstance(ratio_parts, list):
            _fail("must be a list or null", f"{path}.ratio_parts")
        for index, item in enumerate(ratio_parts):
            if not isinstance(item, (int, float)) or isinstance(item, bool):
                _fail("must be a number", f"{path}.ratio_parts[{index}]")
    percent = value["percent"]
    if percent is not None and (not isinstance(percent, (int, float)) or isinstance(percent, bool)):
        _fail("percent must be a number or null", f"{path}.percent")
    _optional_string(value["assignment"], f"{path}.assignment")


def _validate_observation(observation: object, path: str) -> None:
    value = _mapping(observation, path)
    _keys(
        value,
        (
            "observation_id",
            "reaction_id",
            "outcome_id",
            "product_id",
            "metric",
            "status",
            "decision_event_id",
            "evidence_ids",
            "evidence",
        ),
        path,
    )
    if not isinstance(value["observation_id"], str) or not _OBSERVATION_ID_RE.match(value["observation_id"]):
        _fail("observation_id must look like obs_<16 lowercase hex>", f"{path}.observation_id")
    _string(value["reaction_id"], f"{path}.reaction_id")
    _string(value["outcome_id"], f"{path}.outcome_id")
    _optional_string(value["product_id"], f"{path}.product_id")
    if value["metric"] not in _METRICS:
        _fail(f"unknown metric {value['metric']!r}", f"{path}.metric")
    if value["status"] != "verified":
        _fail("only verified outcomes may become observations", f"{path}.status")
    _optional_string(value["decision_event_id"], f"{path}.decision_event_id")
    _string_list(value["evidence_ids"], f"{path}.evidence_ids")
    evidence = value["evidence"]
    if not isinstance(evidence, list):
        _fail("must be a list", f"{path}.evidence")
    for index, ref in enumerate(evidence):
        _validate_evidence_ref(ref, f"{path}.evidence[{index}]")
    if value["metric"] == "yield":
        _keys(value, ("qty", "basis", "scope"), path)
        _validate_qty(value["qty"], f"{path}.qty")
        _optional_string(value["basis"], f"{path}.basis")
        _optional_string(value["scope"], f"{path}.scope")
    else:
        _keys(value, ("selectivity",), path)
        _validate_selectivity(value["selectivity"], f"{path}.selectivity")


def validate_observation_evidence(payload: object) -> None:
    """Structurally validate an ``observation_evidence.v1`` document."""
    value = _check_common_header(payload, SCHEMA_OBSERVATION_EVIDENCE)
    _keys(value, ("observations", "exclusions", "digest"), "$")
    observations = value["observations"]
    if not isinstance(observations, list):
        _fail("observations must be a list", "$.observations")
    observation_ids: set[str] = set()
    for index, observation in enumerate(observations):
        _validate_observation(observation, f"$.observations[{index}]")
        observation_id = observation["observation_id"]
        if observation_id in observation_ids:
            _fail(f"duplicate observation_id {observation_id!r}", f"$.observations[{index}]")
        observation_ids.add(observation_id)
    exclusions = _mapping(value["exclusions"], "$.exclusions")
    _keys(
        exclusions,
        ("non_verified_reactions", "not_reported_outcomes", "unresolved_structures"),
        "$.exclusions",
    )
    for key in ("non_verified_reactions", "not_reported_outcomes", "unresolved_structures"):
        _count(exclusions[key], f"$.exclusions.{key}")
    _check_digest(value, "$")


# --------------------------------------------------------------------------- #
# Schema file access
# --------------------------------------------------------------------------- #


def schema_paths() -> dict[str, Path]:
    """``{schema_version: path}`` for the additive RPH-E schemas."""
    return {version: SCHEMA_DIR / name for version, name in _SCHEMA_FILES.items()}


def literature_graph_schema_path() -> Path:
    return SCHEMA_DIR / _SCHEMA_FILES[SCHEMA_LITERATURE_GRAPH]


def observation_evidence_schema_path() -> Path:
    return SCHEMA_DIR / _SCHEMA_FILES[SCHEMA_OBSERVATION_EVIDENCE]


def load_schema(version: str) -> dict[str, Any]:
    """Read one of the additive RPH-E schema documents."""
    try:
        path = schema_paths()[version]
    except KeyError:
        raise SchemaError(f"unknown RPH-E schema version {version!r}") from None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):  # pragma: no cover - frozen artefact
        raise SchemaError(f"{path} is not a JSON Schema object")
    return value
