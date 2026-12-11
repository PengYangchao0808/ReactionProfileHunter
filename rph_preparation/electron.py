"""Validate and atomically expand conditional electron-flow hypotheses."""

from collections import Counter
from copy import deepcopy

from pydantic import ValidationError
from rdkit import Chem

from acp_contracts.models import ElectronFlowProposalV1

from rph_preparation.graph import Transitions, finalize_graph
from rph_preparation.molecule import ChemistryError, normalize_edits, replay
from rph_preparation.network import enabled, fire, get_reachable_markings, stable_id
from rph_preparation.validate import validate_graph


def _cell(endpoint, atoms):
    references = endpoint["atoms"]
    if endpoint["kind"] not in {"atom", "bond"}:
        raise ChemistryError("Unknown electron endpoint kind", "ATOM_MAP_INVALID")
    if any(type(ref[1]) is not int or not isinstance(ref[0], str) for ref in references):
        raise ChemistryError("Electron endpoint must address [slot, atom_id]", "ATOM_MAP_INVALID")
    keys = tuple(sorted(tuple(ref) for ref in references))
    size = 1 if endpoint["kind"] == "atom" else 2
    if len(set(keys)) != size or len(keys) != size or any(key not in atoms for key in keys):
        raise ChemistryError("Electron endpoint has invalid instance atoms", "ATOM_MAP_INVALID")
    return keys


def _electron_edits(species, slots, moves):
    """Apply simultaneous moves to a sparse bond–electron matrix.

    Diagonal cells count nonbonding electrons. Off-diagonal cells here count
    twice the bond order, so each transfer conserves the sum of the cells.
    """
    atoms = {}
    occupancy = {}
    bond_orders = Counter()
    for slot, sid in slots.items():
        for atom in species[sid]["atoms"]:
            atoms[slot, atom["atom_id"]] = atom
        for bond in species[sid]["bonds"]:
            a, b = ((slot, index) for index in bond["atoms"])
            occupancy[tuple(sorted((a, b)))] = 2 * bond["order"]
            bond_orders[a] += bond["order"]
            bond_orders[b] += bond["order"]
    periodic = Chem.GetPeriodicTable()
    for key, atom in atoms.items():
        occupancy[key,] = periodic.GetNOuterElecs(atom["element"]) - atom["formal_charge"] - bond_orders[key]
    taken, gained = Counter(), Counter()
    for move in moves:
        source, target = (_cell(move[side], atoms) for side in ("source", "target"))
        electrons = move["electrons"]
        if type(electrons) is not int or electrons not in (1, 2) or source == target:
            raise ChemistryError("Electron moves require different endpoints and one or two electrons", "ELECTRON_COUNT_INVALID")
        taken[source] += electrons
        gained[target] += electrons
    edited = dict(occupancy)
    for cell in taken.keys() | gained.keys():
        if taken[cell] > occupancy.get(cell, 0):
            raise ChemistryError("Simultaneous transfers overdraw an electron source", "ELECTRON_COUNT_INVALID")
        edited[cell] = occupancy.get(cell, 0) - taken[cell] + gained[cell]
    edited_orders = bond_orders.copy()
    bonds = []
    for cell, electrons in edited.items():
        if len(cell) != 2 or electrons == occupancy.get(cell, 0):
            continue
        if electrons not in (0, 2, 4, 6) or occupancy.get(cell, 0) == 3:
            raise ChemistryError("Electron flow needs integral covalent bonds or an explicit supported Kekule state", "UNSUPPORTED_CHEMISTRY")
        order = int(electrons // 2)
        bonds.append({"atoms": [list(ref) for ref in cell], "order": order})
        delta = (electrons - occupancy.get(cell, 0)) / 2
        for key in cell:
            edited_orders[key] += delta
    charges, radicals = [], []
    involved = {key for cell in taken.keys() | gained.keys() for key in cell}
    for key in sorted(involved):
        atom = atoms[key]
        nonbonded = edited[key,]
        if nonbonded < 0 or nonbonded % 1:
            raise ChemistryError("Nonbonding electron occupancy is not a nonnegative integer", "ELECTRON_COUNT_INVALID")
        charge = periodic.GetNOuterElecs(atom["element"]) - edited_orders[key] - nonbonded
        if charge % 1:
            raise ChemistryError("Flow produces a noninteger formal charge", "ELECTRON_COUNT_INVALID")
        if charge != atom["formal_charge"]:
            charges.append({"atom": list(key), "charge": int(charge)})
        radical = atom["radical_electrons"]
        if radical > nonbonded or (nonbonded - radical) % 2:
            radicals.append({"atom": list(key), "electrons": int(nonbonded % 2)})
    return normalize_edits({"bonds": bonds, "charges": charges, "radicals": radicals})


def _step_edits(graph, slots, step, representation, max_moves):
    explicit = normalize_edits(step["net_edits"]) if "net_edits" in step else None
    moves = step.get("moves")
    if representation == "net_edits_only":
        if explicit is None or moves:
            raise ChemistryError("Net-edit proposals must include edits and omit arrow assignments")
        return explicit
    if not moves or len(moves) > max_moves:
        raise ChemistryError("Explicit electron proposals must contain a bounded list of moves")
    derived = _electron_edits(graph["species"], slots, moves)
    if explicit is not None:
        # Tetrahedral alternatives cannot be inferred from electron occupancies.
        derived["stereo"] = explicit["stereo"]
        if derived != explicit:
            raise ChemistryError("Declared net edits disagree with the supplied electron moves")
    return derived


def _simulate(graph, proposal, config):
    verification = validate_graph(graph)
    if not verification["valid"]:
        raise ChemistryError("Starting ReactionGraph does not validate", "GRAPH_INVALID")
    try:
        ElectronFlowProposalV1.model_validate(proposal)
    except ValidationError as exc:
        raise ChemistryError(f"Invalid electron proposal: {exc}", "PROPOSAL_INVALID") from exc
    if proposal["starting_graph"] != graph["graph_id"]:
        raise ChemistryError("Proposal base graph differs from the current revision", "PROPOSAL_BASE_MISMATCH")
    guided = proposal.get("observation_guided", False)
    if guided and graph["provenance"]["mode"] != "explain":
        raise ChemistryError("An observation-guided proposal requires explain mode", "OBSERVATION_LEAK")
    if set(config) - {"max_steps", "max_moves_per_step"}:
        raise ValueError("unknown electron proposal configuration")
    max_steps = config.get("max_steps", 8)
    max_moves = config.get("max_moves_per_step", 256)
    if (
        type(max_steps) is not int or type(max_moves) is not int or max_moves < 1
        or not 1 <= len(proposal["steps"]) <= max_steps
    ):
        raise ChemistryError("Proposal exceeds the configured step or move budget", "ENUMERATION_TRUNCATED")
    marking = deepcopy(proposal.get("marking", graph["initial_marking"]))
    if "marking" in proposal and not any(
        any(row["marking"] == marking for row in get_reachable_markings(graph, scenario["scenario_id"])["markings"])
        for scenario in graph["inventory_scenarios"]
    ):
        raise ChemistryError("Proposal starts outside the known reachable inventory", "MARKING_NOT_REACHED")
    candidate = deepcopy(graph)
    registry = Transitions(candidate)
    proposal_id = stable_id("proposal", proposal)
    previous_slots = {}
    items = []
    for step in proposal["steps"]:
        slots = {
            slot: previous_slots.get(sid[1:], sid) if sid.startswith("$") else sid
            for slot, sid in step["participant_slots"].items()
        }
        required = Counter(slots.values())
        if not slots or not enabled(marking, required):
            raise ChemistryError("Proposal participants exceed the current inventory", "MARKING_NOT_REACHED")
        edits = _step_edits(candidate, slots, step, proposal["representation"], max_moves)
        products, map_entries = replay(candidate["species"], slots, edits)
        previous_slots = {slot: product["species_id"] for slot, product in products.items()}
        flow = {key: proposal[key] for key in (
            "source", "representation", "model_revision", "checkpoint_id", "seed", "sampling_budget",
            "model_score", "evidence_refs", "reason",
        ) if key in proposal}
        if "moves" in step:
            flow["moves"] = step["moves"]
        path = {
            "mechanism": step.get("mechanism", "electron_flow_hypothesis"), "molecularity": len(slots),
            "proposal_id": proposal_id, "electron_flow": flow,
        }
        for key in ("region", "grouping_hypothesis"):
            if key in step:
                path[key] = step[key]
        if "moves" in step:
            path["flow_signature"] = stable_id("flow", sorted(
                (stable_id("move", move) for move in step["moves"])
            ))
        transition, added = registry.add({
            "inputs": slots, "products": products, "edits": edits, "atom_map": map_entries,
            "rule_id": "proposal.electron_flow", "path": path, "reversible": step.get("reversible", False),
        })
        marking = fire(marking, required, Counter(previous_slots.values()))
        items.append({"step_id": transition["step_id"], "added": added, "marking": marking})
    if any(item["added"] for item in items):
        candidate["provenance"].update({
            "parent_graph": graph["graph_id"], "proposal_id": proposal_id,
            "observation_guided": guided or graph["provenance"].get("observation_guided", False),
        })
        policy = {"include_unreachable": graph["coverage"]["bounds"].get("include_unreachable", False)}
        finalize_graph(candidate, policy)
        checked = validate_graph(candidate)
        if not checked["valid"]:
            raise ChemistryError(f"Expanded graph did not validate: {checked['diagnostics']}", "GRAPH_INVALID")
    original_intents = {intent["intent_id"] for intent in graph["compute_intents"]}
    return candidate, {
        "valid": True, "proposal_id": proposal_id, "steps": items, "diagnostics": [],
        "graph_id": candidate["graph_id"], "new_intent_ids": [
            intent["intent_id"] for intent in candidate["compute_intents"] if intent["intent_id"] not in original_intents
        ],
    }


def preview_electron_flow(graph, proposal, config=None):
    """Preview a complete proposal without changing the graph."""
    try:
        _, result = _simulate(graph, proposal, config or {})
        return result
    except ValueError as exc:
        return {
            "valid": False, "steps": [], "new_intent_ids": [],
            "diagnostics": [{"code": getattr(exc, "code", "PROPOSAL_INVALID"), "message": str(exc)}],
        }


def expand_graph(graph, proposal, config=None):
    """Return a candidate graph revision only after every chemical step validates."""
    candidate, _ = _simulate(graph, proposal, config or {})
    return candidate
