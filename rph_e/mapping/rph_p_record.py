"""RPH-E -> RPH-P hand-off: verified ChemEx V2 Reaction -> ``rph_p_record.v1``.

R3-1a S4. This module is the only place ``rph_e`` converts a reviewed reaction
into the P-side input record. The record is validated with the **frozen** P
validator ``rph_core.v5.mechanism.minimal.models.validate_record`` (imported as a
pure function; ``rph_core`` is not modified). The P package is otherwise not a
dependency of ``rph_e``.

Rules carried over from the design (plan §6.2, §13 B-1):

* only ``status == "verified"`` reactions may become records; anything else is
  rejected loudly (a pending/flagged row never leaks into P);
* an ``explain`` record carries the observed outcome chemistry; a ``predict``
  record must not — its ``observed`` stays empty and product participants are
  excluded from ``compounds``. A predict record that carries product chemistry is
  rejected by ``validate_record`` (negative case B-1);
* reported structures are used verbatim; unresolved participants are simply
  absent — no structure is invented;
* the literature graph / observation-evidence digests are attached as
  provenance so P can pin the E snapshot it consumed.

The hand-off bundle writer emits the three contract files in one directory:
``literature_graph.v1.json``, ``observation_evidence.v1.json`` and one
``rph_p_record.v1.json`` (or ``<record_id>.rph_p_record.v1.json`` per record).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from rph_core.v5.mechanism.minimal.models import (
    MODES,
    REACTION_TYPES,
    validate_record,
)

from rph_e.contracts import HASH_ALGORITHM, canonical_json, sha256_hex
from rph_e.literature_graph import (
    SCHEMA_LITERATURE_GRAPH,
    SCHEMA_OBSERVATION_EVIDENCE,
    build_literature_graph_from_state,
    build_observation_evidence_from_state,
    write_literature_graph,
    write_observation_evidence,
)

# Single implementation of the reported-structure SMILES reader (ledger UTL-07: the local
# copy was an exact clone); the E-layer graph module owns it.
from rph_e.literature_graph import _structure_smiles

__all__ = [
    "ROLE_MAP",
    "RphPRecordError",
    "SCHEMA_RPH_P_RECORD",
    "export_e_to_p_handoff",
    "reaction_to_rph_p_record",
    "validate_rph_p_record",
    "write_rph_p_record",
]

#: Frozen P record schema id (``rph_core.v5.mechanism.minimal.models``).
SCHEMA_RPH_P_RECORD = "rph_p_record.v1"

VERIFIED_STATUS = "verified"

#: ChemEx V2 participant role -> frozen RPH-P ``SPECIES_ROLES``.
#: ``substrate`` is the E-layer's generic starting material; ``reagent`` and the
#: auxiliary roles are spectators from P's point of view. R3-2's whitelist
#: builder may override this mapping at the projection boundary.
ROLE_MAP: dict[str, str] = {
    "substrate": "precursor",
    "reagent": "spectator",
    "catalyst": "spectator",
    "additive": "spectator",
    "product": "product",
    "byproduct": "byproduct",
    "other": "spectator",
}

_MEASURE_KEYS = ("raw", "operator", "value", "range", "unit")


class RphPRecordError(ValueError):
    """A reaction cannot become a ``rph_p_record.v1`` without violating a rule."""

    def __init__(self, message: str, *, code: str = "invalid_reaction", path: str = "$") -> None:
        super().__init__(f"{code}: {message} (at {path})")
        self.code = code
        self.message = message
        self.path = path


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _reported_field(field: object) -> Mapping[str, Any] | None:
    if not isinstance(field, Mapping) or field.get("state") != "reported":
        return None
    return field


def _condition_qty(conditions: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    field = _reported_field(conditions.get(key))
    if field is None:
        return None
    value = field.get("value")
    return value if isinstance(value, Mapping) else None


def _numeric(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _conditions(reaction: Mapping[str, Any]) -> dict[str, Any]:
    conditions = reaction.get("conditions")
    source = dict(conditions) if isinstance(conditions, Mapping) else {}
    temperature = _condition_qty(source, "temperature")
    temperature_c: float | None = None
    if temperature is not None and temperature.get("unit") in ("°C", "℃", "degC"):
        temperature_c = _numeric(temperature.get("value"))
    time_qty = _condition_qty(source, "time")
    time_h: float | None = None
    if time_qty is not None and time_qty.get("unit") == "h":
        time_h = _numeric(time_qty.get("value"))
    solvent: str | None = None
    solvents = _reported_field(source.get("solvents"))
    if solvents is not None and isinstance(solvents.get("value"), list):
        names = [
            str(item.get("name"))
            for item in solvents["value"]
            if isinstance(item, Mapping) and item.get("name")
        ]
        solvent = ", ".join(names) if names else None
    atmosphere_field = _reported_field(source.get("atmosphere"))
    atmosphere = atmosphere_field.get("value") if atmosphere_field is not None else None
    return {
        "temperature_c": temperature_c,
        "solvent": solvent,
        "time_h": time_h,
        "atmosphere": atmosphere if isinstance(atmosphere, str) else None,
        "source": source,
    }


def _compound_key(compound: Mapping[str, Any]) -> tuple[str, str]:
    return str(compound.get("role")), str(compound.get("smiles"))


def _compounds(reaction: Mapping[str, Any], *, mode: str) -> list[dict[str, Any]]:
    groups: tuple[str, ...] = ("reactants", "reagents")
    if mode == "explain":
        groups = groups + ("products",)
    compounds: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        for participant in reaction.get(group) or []:
            if not isinstance(participant, Mapping):
                continue
            smiles = _structure_smiles(participant)
            if smiles is None:
                continue
            source_role = participant.get("role")
            compound = {
                "role": ROLE_MAP.get(str(source_role), "spectator"),
                "smiles": smiles,
                "label": participant.get("label"),
                "participant_id": participant.get("participant_id"),
                "source_role": source_role,
            }
            key = _compound_key(compound)
            if key in seen:
                continue
            seen.add(key)
            compounds.append(compound)
    return compounds


def _source_rows(reaction: Mapping[str, Any]) -> list[str]:
    legacy = reaction.get("legacy")
    if isinstance(legacy, Mapping):
        parts = [
            str(legacy.get(key))
            for key in ("paper_id", "run_id", "experiment_id")
            if legacy.get(key)
        ]
        if parts:
            return ["|".join(parts)]
    reaction_id = reaction.get("reaction_id")
    return [str(reaction_id)] if reaction_id else []


def _evidence_ids(reaction: Mapping[str, Any]) -> list[str]:
    return sorted(
        str(item.get("evidence_id"))
        for item in reaction.get("evidence") or []
        if isinstance(item, Mapping) and item.get("evidence_id")
    )


def _observed(reaction: Mapping[str, Any], *, digest: Mapping[str, Any]) -> dict[str, Any]:
    products = [
        participant
        for participant in reaction.get("products") or []
        if isinstance(participant, Mapping)
    ]
    product_smiles = [
        smiles
        for participant in products
        if (smiles := _structure_smiles(participant)) is not None
    ]
    outcome = (reaction.get("outcomes") or [{}])[0]
    if not isinstance(outcome, Mapping):
        outcome = {}
    yield_field = outcome.get("yield")
    selectivity_field = outcome.get("selectivity")
    observed: dict[str, Any] = {
        "product_smiles": product_smiles[0] if product_smiles else None,
        "product_smiles_all": product_smiles,
        "product_ids": [
            participant.get("participant_id")
            for participant in products
            if participant.get("participant_id")
        ],
        "reaction_id": reaction.get("reaction_id"),
        "evidence_ids": _evidence_ids(reaction),
        "literature_graph_sha256": digest.get("literature_graph_sha256"),
        "observation_evidence_sha256": digest.get("observation_evidence_sha256"),
    }
    if isinstance(yield_field, Mapping):
        value = yield_field.get("value")
        if yield_field.get("state") == "reported" and isinstance(value, Mapping):
            measure = value.get("measure")
            observed["yield"] = (
                {key: measure.get(key) for key in _MEASURE_KEYS}
                if isinstance(measure, Mapping)
                else None
            )
            observed["yield_basis"] = value.get("basis")
            observed["yield_scope"] = value.get("scope")
        else:
            observed["yield"] = None
    if isinstance(selectivity_field, Mapping) and selectivity_field.get("state") == "reported":
        observed["selectivity"] = selectivity_field.get("value")
    return observed


def _describe(reaction: Mapping[str, Any]) -> str | None:
    description = reaction.get("description")
    if isinstance(description, Mapping) and description.get("state") == "reported":
        value = description.get("value")
        if isinstance(value, str) and value:
            return value
    return None


def reaction_to_rph_p_record(
    reaction: object,
    *,
    mode: str = "explain",
    reaction_type: str = "nitrone_3_2",
    literature_graph: Mapping[str, Any] | None = None,
    observation_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert one verified Reaction into a validated ``rph_p_record.v1``."""
    if not isinstance(reaction, Mapping):
        raise RphPRecordError("reaction must be an object", path="reaction")
    if reaction.get("status") != VERIFIED_STATUS:
        raise RphPRecordError(
            f"only verified reactions may become P records, got {reaction.get('status')!r}",
            code="not_verified",
            path="reaction.status",
        )
    if mode not in MODES:
        raise RphPRecordError(f"mode must be one of {list(MODES)}", path="mode")
    if reaction_type not in REACTION_TYPES:
        raise RphPRecordError(
            f"reaction_type must be one of {list(REACTION_TYPES)}", path="reaction_type"
        )

    compounds = _compounds(reaction, mode=mode)
    if not compounds:
        raise RphPRecordError(
            "reaction has no reported structures; refusing to hand an empty compound set to P",
            code="no_structures",
            path="reaction.participants",
        )
    if mode == "predict" and any(compound["role"] == "product" for compound in compounds):
        raise RphPRecordError(
            "a predict record must not carry product participants", code="b1_leak", path="compounds"
        )

    graph_digest = (
        literature_graph.get("digest", {}).get("canonical_sha256")
        if isinstance(literature_graph, Mapping)
        else None
    )
    evidence_digest = (
        observation_evidence.get("digest", {}).get("canonical_sha256")
        if isinstance(observation_evidence, Mapping)
        else None
    )
    digest = {
        "literature_graph_sha256": graph_digest,
        "observation_evidence_sha256": evidence_digest,
    }
    identity = {
        "reaction_id": reaction.get("reaction_id"),
        "mode": mode,
        "compounds": compounds,
    }
    record: dict[str, Any] = {
        "schema_version": SCHEMA_RPH_P_RECORD,
        "record_id": "e2p_" + sha256_hex(canonical_json(identity))[:16],
        "reaction_type": reaction_type,
        "mode": mode,
        "compounds": compounds,
        "conditions": _conditions(reaction),
        "source_rows": _source_rows(reaction),
        "notes": _describe(reaction),
        "provenance": {
            "source": "chemex_v2_verified_reaction",
            "reaction_id": reaction.get("reaction_id"),
            "paper_id": reaction.get("paper_id"),
            "project_id": reaction.get("project_id"),
            "decision_event_id": (reaction.get("last_decision") or {}).get("event_id"),
            "literature_graph_sha256": graph_digest,
            "observation_evidence_sha256": evidence_digest,
            "hash_algorithm": HASH_ALGORITHM,
        },
    }
    if mode == "explain":
        record["observed"] = _observed(reaction, digest=digest)
    else:
        record["observed"] = {}
    validate_record(record)
    return record


def validate_rph_p_record(record: object) -> None:
    """Run the frozen P validator against a record (no rph_core modification)."""
    if not isinstance(record, Mapping):
        raise RphPRecordError("record must be an object", path="record")
    validate_record(record)


def write_rph_p_record(record: Mapping[str, Any], path: str | Path) -> Path:
    """Validate, then atomically write one ``rph_p_record.v1.json`` file."""
    from rph_e.workspace.store import atomic_write_json

    validate_rph_p_record(record)
    target = Path(path)
    atomic_write_json(target, dict(record))
    return target


def _verified_reactions(state) -> list[Mapping[str, Any]]:
    reactions = [
        reaction
        for reaction in state.reactions.values()
        if isinstance(reaction, Mapping) and reaction.get("status") == VERIFIED_STATUS
    ]
    return sorted(reactions, key=lambda reaction: str(reaction.get("reaction_id")))


def export_e_to_p_handoff(
    workspace,
    ref: Mapping[str, str],
    output_dir: str | Path,
    *,
    mode: str = "explain",
    reaction_type: str = "nitrone_3_2",
    created_at: str | None = None,
) -> dict[str, Any]:
    """Write the E -> P hand-off bundle for one paper and return it.

    The bundle is the minimal R3-1 exit criterion: a native V2 paper produces
    ``literature_graph.v1.json``, ``observation_evidence.v1.json`` and its
    ``rph_p_record.v1`` file(s) in process, without a ZIP.
    """
    state = workspace.paper_state(dict(ref))
    timestamp = created_at or _utc_now()
    graph = build_literature_graph_from_state(state, created_at=timestamp)
    evidence = build_observation_evidence_from_state(state, created_at=timestamp)
    verified = _verified_reactions(state)
    if not verified:
        raise RphPRecordError(
            "paper has no verified reactions; nothing to hand to P", code="not_verified"
        )
    records = [
        reaction_to_rph_p_record(
            reaction,
            mode=mode,
            reaction_type=reaction_type,
            literature_graph=graph,
            observation_evidence=evidence,
        )
        for reaction in verified
    ]
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Any] = {
        "literature_graph": write_literature_graph(
            graph, directory / f"{SCHEMA_LITERATURE_GRAPH}.json"
        ),
        "observation_evidence": write_observation_evidence(
            evidence, directory / f"{SCHEMA_OBSERVATION_EVIDENCE}.json"
        ),
    }
    if len(records) == 1:
        paths["rph_p_record"] = write_rph_p_record(
            records[0], directory / f"{SCHEMA_RPH_P_RECORD}.json"
        )
    else:
        paths["rph_p_records"] = [
            write_rph_p_record(
                record, directory / f"{record['record_id']}.{SCHEMA_RPH_P_RECORD}.json"
            )
            for record in records
        ]
    return {
        "literature_graph": graph,
        "observation_evidence": evidence,
        "rph_p_records": records,
        "paths": paths,
    }
