"""Narrow adapter from published Preparation minima to the existing RPH-C planner."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

from rph_service.errors import CommandError, invalid_payload
from rph_service.preparation import PreparationScope, read_projection
from rph_service.util import payload_digest

if TYPE_CHECKING:
    from rph_service.application import ServiceRuntime

CAPABILITY_ID = "qc.single_point@L3"
RUN_PREFIX = "prep_min_"
_PROJECTION_KIND = "preparation_species_minimum"


def admissible_intents(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Select initial species participating in bounded reachable chemistry."""
    from rph_preparation import build_reference_groups

    reached = {item["step_id"] for item in build_reference_groups(graph)}
    participants = {
        sid
        for step_id in reached
        for side in ("inputs", "outputs")
        for sid in graph["transitions"][step_id][side].values()
    }
    return {
        item["intent_id"]: item for item in graph["compute_intents"]
        if item["kind"] == "species_minimum"
        and item["species_id"] in graph["initial_marking"]
        and item["species_id"] in participants
    }


@dataclass(frozen=True)
class PreparationMinimum:
    scope: PreparationScope
    artifact_id: str
    intent_id: str

    @classmethod
    def from_payload(cls, value: Any) -> PreparationMinimum:
        keys = {"project_id", "paper_id", "reaction_id", "mode", "artifact_id", "intent_id"}
        if not isinstance(value, Mapping) or set(value) - keys:
            raise invalid_payload("payload.preparation must contain only the reaction scope, artifact_id and intent_id")
        for key in ("artifact_id", "intent_id"):
            if not isinstance(value.get(key), str) or not value[key]:
                raise invalid_payload(f"payload.preparation.{key} is required")
        return cls(PreparationScope.from_payload(value), value["artifact_id"], value["intent_id"])

    @property
    def run_id(self) -> str:
        return RUN_PREFIX + payload_digest([
            self.scope.aggregate_id, self.artifact_id, self.intent_id, CAPABILITY_ID,
        ])

    def project(self, runtime: ServiceRuntime) -> tuple[dict[str, Any], dict[str, Any]]:
        from rdkit import Chem
        from rdkit.Chem import rdMolDescriptors

        from rph_core.v5.contracts import SCHEMA_REACTION_GRAPH
        from rph_preparation.molecule import molecule

        graph = read_projection(runtime, self.scope, artifact_id=self.artifact_id)["graph"]
        intent = next((item for item in graph["compute_intents"] if item["intent_id"] == self.intent_id), None)
        if intent is None:
            raise CommandError("not_found", "Preparation compute intent does not exist in the selected artifact")
        if self.intent_id not in admissible_intents(graph):
            raise invalid_payload(
                "the RPH-C dry-run projection supports only species_minimum intents for initial species participating in a reachable transition"
            )
        species_id = intent["species_id"]
        species = graph["species"][species_id]
        structure = molecule(species["smiles"])
        atom_map = []
        for atom in structure.GetAtoms():
            atom_id = atom.GetIdx()
            number = atom_id + 1
            atom.SetAtomMapNum(number)
            atom_map.append({"atom_id": atom_id, "atom_map_number": number})
        provenance = {
            "kind": _PROJECTION_KIND, "source_schema_version": graph["schema_version"],
            "source_graph_id": graph["graph_id"], "artifact_id": self.artifact_id,
            "intent_id": self.intent_id, "compute_equivalence_key": intent["compute_equivalence_key"],
            "species_id": species_id, "atom_map": atom_map, "evidence_kind": "synthetic_dry_run",
        }
        # This is an input to a species-only calculation. The canonical V2 graph
        # remains the only source of chemical hypotheses and their acceptance.
        projected = {
            "schema_version": SCHEMA_REACTION_GRAPH,
            "graph_id": self.run_id, "revision": 1, "reaction_type": _PROJECTION_KIND,
            "species": [{
                "species_id": species_id, "role": "active_species", "smiles": species["smiles"],
                "mapped_smiles": Chem.MolToSmiles(structure, canonical=False),
                "formula": rdMolDescriptors.CalcMolFormula(structure),
                "charge": species["charge"], "multiplicity": species["multiplicity"],
            }],
            "steps": [], "pathways": [], "preparation": provenance,
        }
        return projected, provenance
