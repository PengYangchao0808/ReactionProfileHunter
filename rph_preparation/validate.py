"""Validate explicit atom identity, sparse conservation, replay and references."""

from collections import Counter

from pydantic import ValidationError

from acp_contracts.models import ReactionGraphV2

from rph_preparation.graph import _its, _path_id, identify_graph, reaction_isomorphic
from rph_preparation.molecule import ChemistryError, normalize_edits, prepare_species, replay
from rph_preparation.network import compile_compute_intents, stable_id


def _atoms(species, slots):
    return {
        (slot, atom["atom_id"]): (atom["element"], atom["isotope"])
        for slot, species_id in slots.items()
        for atom in species[species_id]["atoms"]
    }


def _verify_step(step, species):
    source_atoms = _atoms(species, step["inputs"])
    target_atoms = _atoms(species, step["outputs"])
    net_charge = sum(species[sid]["charge"] for sid in step["outputs"].values()) - sum(
        species[sid]["charge"] for sid in step["inputs"].values()
    )
    if net_charge or Counter(source_atoms.values()) != Counter(target_atoms.values()):
        raise ChemistryError("transition violates element, isotope or charge conservation", "STOICH_IMBALANCE")
    mapping = [(tuple(row["source"]), tuple(row["target"])) for row in step["atom_map"]]
    if (
        len(mapping) != len(source_atoms) or len(mapping) != len(target_atoms)
        or set(a for a, _ in mapping) != source_atoms.keys()
        or set(b for _, b in mapping) != target_atoms.keys()
        or any(source_atoms[a] != target_atoms[b] for a, b in mapping)
    ):
        raise ChemistryError("transition requires a full element- and isotope-preserving bijection", "ATOM_MAP_INVALID")
    edits = normalize_edits(step["edits"])
    products, witness = replay(species, step["inputs"], edits)
    if (
        {slot: result["species_id"] for slot, result in products.items()} != step["outputs"]
        or witness != step["atom_map"]
    ):
        raise ChemistryError("atom-labelled net replay differs from declared products or mapping")


def _failure(code, message, **details):
    return {"code": code, "message": message, **details}


def _verify_flow(path, instance, species):
    flow = path.get("electron_flow")
    if flow is None:
        return
    from rph_preparation.electron import _electron_edits

    if not isinstance(flow, dict) or flow.get("representation") not in {
        "net_edits_only", "derived_moves", "native_moves",
    }:
        raise ChemistryError("Invalid path electron-flow representation")
    moves = flow.get("moves")
    if flow["representation"] == "net_edits_only":
        if moves or "flow_signature" in path:
            raise ChemistryError("A net-edit-only path cannot claim electron moves")
        return
    if not isinstance(moves, list) or not moves:
        raise ChemistryError("Path claims electron flow without moves")
    expected = stable_id("flow", sorted(stable_id("move", move) for move in moves))
    inferred = _electron_edits(species, instance["inputs"], moves)
    declared = normalize_edits(instance["edits"])
    inferred["stereo"] = declared["stereo"]
    if expected != path.get("flow_signature") or inferred != declared:
        raise ChemistryError("Path electron moves differ from its replay instance")


def validate_graph(graph):
    """Return structured errors without treating missing physical evidence as failure."""
    try:
        ReactionGraphV2.model_validate(graph)
    except ValidationError as exc:
        return {"valid": False, "diagnostics": [
            _failure("SCHEMA_INVALID", item["msg"], location=[str(x) for x in item["loc"]])
            for item in exc.errors(include_url=False, include_context=False, include_input=False)
        ]}
    species = graph["species"]
    diagnostics = []
    for sid, entry in species.items():
        try:
            canonical = prepare_species(entry)
            if canonical["species_id"] != sid or any(entry.get(key) != value for key, value in canonical.items()):
                diagnostics.append(_failure("SPECIES_IDENTITY_INVALID", "Species table differs from canonical structure", species_id=sid))
        except ChemistryError as exc:
            diagnostics.append(_failure(exc.code, str(exc), species_id=sid))
    if diagnostics:
        return {"valid": False, "diagnostics": diagnostics}
    scenarios = graph["inventory_scenarios"]
    if (
        scenarios[0]["scenario_id"] != "declared" or scenarios[0]["marking"] != graph["initial_marking"]
        or len({scenario["scenario_id"] for scenario in scenarios}) != len(scenarios)
    ):
        diagnostics.append(_failure("INVENTORY_INVALID", "Declared scenario must match the initial marking"))
    for scenario in scenarios:
        unknown = scenario["marking"].keys() - species.keys()
        if unknown:
            diagnostics.append(_failure("UNKNOWN_REFERENCE", "Scenario contains unknown species", species_ids=sorted(unknown)))
    for step_id, step in graph["transitions"].items():
        try:
            if step["step_id"] != step_id:
                raise ChemistryError("step identity must match its graph key", "UNKNOWN_REFERENCE")
            _verify_step(step, species)
            step_key = {key: val for key, val in step.items() if key not in {"step_id", "paths", "rule_id"}}
            if stable_id("step", step_key) != step_id:
                raise ChemistryError("step ID does not match its replay instance")
            paths = step["paths"]
            if len({path["path_id"] for path in paths}) != len(paths):
                raise ChemistryError("step contains duplicate path IDs", "UNKNOWN_REFERENCE")
            for path in paths:
                if path["path_id"] != _path_id(step_id, path):
                    raise ChemistryError("path ID does not match its hypothesis", "UNKNOWN_REFERENCE")
                _verify_flow(path, path.get("instance", step), species)
                if "instance" in path:
                    instance = path["instance"]
                    _verify_step(instance, species)
                    if not reaction_isomorphic(_its(step, species), _its(instance, species)):
                        raise ChemistryError("path atom map describes a different transition")
        except (KeyError, IndexError, TypeError) as exc:
            diagnostics.append(_failure("UNKNOWN_REFERENCE", str(exc), step_id=step_id))
        except ChemistryError as exc:
            diagnostics.append(_failure(exc.code, str(exc), step_id=step_id))
    if graph["provenance"]["mode"] == "predict" and (
        "observations" in graph or graph["provenance"].get("observation_guided")
    ):
        diagnostics.append(_failure("OBSERVATION_LEAK", "Predict graphs may not carry observations or guided hypotheses"))
    if not diagnostics:
        try:
            graph_id = identify_graph(graph)
            if graph["graph_id"] != graph_id or graph["topology_id"] != graph_id:
                diagnostics.append(_failure("TOPOLOGY_ID_INVALID", "Graph IDs do not match the scientific topology"))
            policy = {"include_unreachable": graph["coverage"]["bounds"].get("include_unreachable", False)}
            if graph["compute_intents"] != list(compile_compute_intents(graph, policy)):
                diagnostics.append(_failure("COMPUTE_INTENT_INVALID", "Compute intents differ from the validated graph and firing contexts"))
        except (KeyError, TypeError, ValueError) as exc:
            diagnostics.append(_failure("GRAPH_INVALID", str(exc)))
    return {"valid": not diagnostics, "diagnostics": diagnostics}
