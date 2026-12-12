"""Compile reviewed blind inputs through bounded rule phases."""

from collections import Counter
from copy import deepcopy

from acp_contracts import digest

from rph_preparation.grammar import RULES, RULESET_VERSION, enumerate_rewrites, find_reactive_sites
from rph_preparation.graph import GRAPH_SCHEMA, Transitions, finalize_graph
from rph_preparation.molecule import ChemistryError, prepare_species
from rph_preparation.network import enabled, fire, marking_key, stable_id, stoichiometry


DEFAULT_BOUNDS = {
    "activation_depth": 1, "reaction_depth": 1, "reachability_depth": 4, "max_markings": 2048,
    "max_candidates": 1000, "max_matches_per_site": 1000, "max_stereoisomers": 32,
}
_CONDITIONS = (
    "temperature", "time", "duration", "pressure", "solvent", "atmosphere", "light",
    "concentration", "ph", "addition_order", "environment_symmetry",
)
_ROLES = {
    "reactant", "substrate", "reagent", "catalyst", "oxidant", "base", "additive",
    "solvent", "spectator", "salt", "ligand", "precursor", "unknown",
}
_EXCLUDED_ROLES = {"solvent", "spectator"}


def _config(config):
    if config is not None and not isinstance(config, dict):
        raise ValueError("Preparation configuration must be an object")
    result = {} if config is None else config
    unknown = set(result) - set(DEFAULT_BOUNDS) - {
        "mode", "inventory_scenarios", "include_unreachable", "include_self_reaction_scenarios",
    }
    if unknown:
        raise ValueError(f"unknown Preparation configuration: {sorted(unknown)}")
    bounds = {**DEFAULT_BOUNDS, **{key: result[key] for key in DEFAULT_BOUNDS if key in result}}
    for key, value in bounds.items():
        minimum = 0 if key.endswith("_depth") else 1
        if type(value) is not int or value < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
    mode = result.get("mode", "predict")
    if mode not in {"predict", "explain"}:
        raise ValueError("mode must be predict or explain")
    include_unreachable = result.get("include_unreachable", False)
    if type(include_unreachable) is not bool:
        raise ValueError("include_unreachable must be a boolean")
    self_reactions = result.get("include_self_reaction_scenarios", True)
    if type(self_reactions) is not bool:
        raise ValueError("include_self_reaction_scenarios must be a boolean")
    requested = result.get("inventory_scenarios", [])
    if not isinstance(requested, list):
        raise ValueError("inventory_scenarios must be a list")
    return mode, bounds, requested, include_unreachable, self_reactions


def _blind_conditions(conditions):
    if conditions is None:
        return {}
    if not isinstance(conditions, dict):
        raise ValueError("conditions must be an object")
    kept = {}
    for key in _CONDITIONS:
        if key not in conditions:
            continue
        value = conditions[key]
        if isinstance(value, dict):
            quantity = {
                name: val for name, val in value.items()
                if name in {"value", "unit", "operator"} and type(val) in (str, int, float, type(None))
            }
            interval = value.get("range")
            if isinstance(interval, list) and len(interval) == 2 and all(type(x) in (int, float) for x in interval):
                quantity["range"] = interval[:]
            elif isinstance(interval, dict):
                quantity["range"] = {
                    name: val for name, val in interval.items()
                    if name in {"min", "max", "low", "high", "lower", "upper"} and type(val) in (int, float)
                }
            if quantity:
                kept[key] = quantity
        elif value is None or type(value) in (str, int, float):
            kept[key] = value
        elif isinstance(value, list) and all(type(item) in (str, int, float) for item in value):
            kept[key] = value[:]
    return kept


def _inventory(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("reviewed record must contain a nonempty reactants list")
    inventory = Counter()
    roles = {}
    species = {}
    diagnostics = []
    for entry in rows:
        row = {"smiles": entry} if isinstance(entry, str) else entry
        if not isinstance(row, dict):
            raise ValueError("each reactant must be a structure or object")
        role = row.get("role", "reactant")
        if role not in _ROLES:
            raise ValueError(f"unsupported input role {role!r}")
        count = row.get("count", 1)
        if type(count) is not int or count < 1:
            raise ValueError("inventory counts must be positive integers")
        smiles = row.get("smiles")
        if smiles is None:
            diagnostics.append({
                "code": "UNRESOLVED_INVENTORY", "message": "A reviewed participant lacks a molecular structure",
                "role": role, "participant": str(row.get("id", "")),
            })
            continue
        if not isinstance(smiles, str) or not smiles or not smiles.strip():
            raise ValueError("reactant smiles must be a nonempty string")
        if "." in smiles and (row.get("multiplicity") is not None or row.get("complex")):
            diagnostics.append({
                "code": "UNSUPPORTED_CHEMISTRY", "message": "Explicit multicomponent complex requires a supported graph type",
                "role": role, "participant": str(row.get("id", "")),
            })
            continue
        for component in smiles.split("."):
            try:
                molecule = prepare_species({
                    "smiles": component,
                    **{key: row[key] for key in ("charge", "multiplicity") if key in row and "." not in smiles},
                })
            except ChemistryError as exc:
                if exc.code != "UNSUPPORTED_CHEMISTRY":
                    raise
                diagnostics.append({
                    "code": exc.code, "message": str(exc), "role": role,
                    "participant": str(row.get("id", "")),
                })
                continue
            sid = molecule["species_id"]
            species[sid] = molecule
            roles.setdefault(sid, set()).add(role)
            inventory[sid] += count
    return species, dict(marking_key(inventory)), {sid: sorted(items) for sid, items in roles.items()}, diagnostics


def _self_reaction_scenarios(species, marking, roles):
    scenarios = []
    for sid in sorted(species):
        if marking[sid] != 1 or not set(roles[sid]) & {"reactant", "substrate", "precursor"}:
            continue
        sites = find_reactive_sites({"species": species}, sid)
        site_roles = {(site["rule_id"], site["role"]) for site in sites}
        if any(
            2 in rule["molecularity"] and all((rule["rule_id"], role) in site_roles for role in rule["roles"])
            for rule in RULES
        ):
            scenarios.append({"marking": {sid: 2}, "assumption": "one additional copy of a bifunctional substrate"})
    return scenarios


def _scenarios(marking, requested):
    scenarios = [{"scenario_id": "declared", "marking": marking, "assumption": "declared inventory"}]
    for scenario in requested:
        if not isinstance(scenario, dict) or set(scenario) - {"marking", "assumption"}:
            raise ValueError("each scenario must contain a marking and assumption")
        stock, assumption = scenario.get("marking"), scenario.get("assumption")
        if not isinstance(stock, dict) or not isinstance(assumption, str) or not assumption:
            raise ValueError("scenario marking and assumption are required")
        if any(sid not in marking or type(count) is not int or count < 1 for sid, count in stock.items()):
            raise ValueError("scenario counts must refer to declared species")
        scenario_marking = {**marking, **stock}
        scenario_id = stable_id("inv", [scenario_marking, assumption])
        if any(item["scenario_id"] == scenario_id for item in scenarios):
            continue
        scenarios.append({"scenario_id": scenario_id, "marking": scenario_marking, "assumption": assumption})
    return [scenarios[0], *sorted(scenarios[1:], key=lambda item: item["scenario_id"])]


def _enumerate(graph):
    registry = Transitions(graph)
    coverage = graph["coverage"]
    bounds = coverage["bounds"]
    excluded = {
        sid for sid, roles in graph["context"]["inventory_roles"].items()
        if set(roles) <= _EXCLUDED_ROLES
    }
    diagnostics = graph["diagnostics"]
    current = {marking_key(scenario["marking"]) for scenario in graph["inventory_scenarios"]}
    for phase, depth in (("activation", bounds["activation_depth"]), ("reaction", bounds["reaction_depth"])):
        seen = set(current)
        queue = set(current)
        for _ in range(depth):
            following = set()
            for key in sorted(queue):
                marking = dict(key)
                available = {sid: count for sid, count in key if sid not in excluded}
                remaining = bounds["max_candidates"] - coverage["candidates"]
                if remaining <= 0:
                    coverage["frontier"].append({"phase": phase, "marking": marking, "reason": "candidate_limit"})
                    coverage["truncated"] = True
                    continue
                drafts, notes = enumerate_rewrites(
                    graph["species"], available, {**bounds, "rule_phase": phase, "max_candidates": remaining},
                )
                for note in notes:
                    if note not in diagnostics:
                        diagnostics.append(note)
                    if note["code"] == "ENUMERATION_TRUNCATED":
                        coverage["truncated"] = True
                        coverage["frontier"].append({"phase": phase, "marking": marking, "reason": note["message"]})
                for draft in drafts:
                    coverage["candidates"] += 1
                    step, added = registry.add(draft)
                    coverage["deduplicated"] += int(not added)
                    required, produced = stoichiometry(step)
                    if enabled(marking, required):
                        following.add(marking_key(fire(marking, required, produced)))
            queue = following - seen
            spare = max(0, bounds["max_markings"] - len(seen))
            if len(queue) > spare:
                omitted = sorted(queue)[spare:]
                coverage["truncated"] = True
                coverage["frontier"].extend(
                    {"phase": phase, "marking": dict(item), "reason": "marking_limit"} for item in omitted
                )
                queue = set(sorted(queue)[:spare])
            seen.update(queue)
            if not queue:
                break
        current = seen
    if coverage["truncated"] and not any(note["code"] == "ENUMERATION_TRUNCATED" for note in diagnostics):
        diagnostics.append({"code": "ENUMERATION_TRUNCATED", "message": "Chemical enumeration reached an explicit bound"})
    if not graph["transitions"]:
        diagnostics.append({"code": "UNSUPPORTED_CHEMISTRY", "message": "No supported rule matched the declared active inventory"})
    elif all(step["rule_id"].startswith("activation.") for step in graph["transitions"].values()):
        diagnostics.append({"code": "NO_REACTION_CHANNEL", "message": "Activation was compiled without a complete reaction channel"})


def compile_reaction(record, config=None):
    """Compile a reviewed record. The reaction search only sees its blind fields."""
    if not isinstance(record, dict) or record.get("reviewed") is not True:
        raise ValueError("Preparation requires a reviewed reaction record")
    reaction_id = record.get("reaction_id")
    if not isinstance(reaction_id, str) or not reaction_id.strip():
        raise ValueError("reviewed record requires a reaction_id")
    mode, bounds, scenarios, include_unreachable, self_reactions = _config(config)
    species, marking, roles, diagnostics = _inventory(record.get("reactants"))
    context = {
        "conditions": _blind_conditions(record.get("conditions")),
        "inventory_roles": roles,
    }
    inferred_scenarios = _self_reaction_scenarios(species, marking, roles) if self_reactions else []
    inventory_scenarios = _scenarios(marking, [*scenarios, *inferred_scenarios])
    graph = {
        "schema_version": GRAPH_SCHEMA, "context": context, "species": species, "transitions": {},
        "initial_marking": marking, "inventory_scenarios": inventory_scenarios, "effective_channels": [],
        "coverage": {
            "status": "ready", "ruleset_version": RULESET_VERSION, "candidates": 0, "deduplicated": 0,
            "truncated": False, "bounds": {**bounds, "include_unreachable": include_unreachable},
            "scope": ["declared structures", "registered rules", "bounded activation and reaction depth"],
            "rules": [{key: rule[key] for key in ("rule_id", "phase", "source")} for rule in RULES],
            "frontier": [],
        },
        "diagnostics": diagnostics,
        "provenance": {
            "reaction_id": reaction_id, "mode": mode,
            "input_sha256": digest([species, context, marking, inventory_scenarios, bounds])["sha256"],
        },
    }
    _enumerate(graph)
    if diagnostics or graph["coverage"]["truncated"]:
        graph["coverage"]["status"] = "partial"
    if mode == "explain" and record.get("observations") is not None:
        if not isinstance(record["observations"], dict):
            raise ValueError("observations must be an object in explain mode")
        graph["observations"] = deepcopy(record["observations"])
    return finalize_graph(graph, {"include_unreachable": include_unreachable})


def compile_batch(records, config=None):
    """Compile each record independently and retain failures and partial results."""
    from rph_preparation.validate import validate_graph

    _config(config)
    rows = []
    for index, record in enumerate(records, 1):
        reaction_id = record.get("reaction_id") if isinstance(record, dict) else None
        row = {"index": index, "reaction_id": reaction_id if isinstance(reaction_id, str) else None}
        try:
            graph = compile_reaction(record, config)
            verification = validate_graph(graph)
        except ValueError as exc:
            rows.append({
                **row, "status": "failed",
                "diagnostics": [{"code": getattr(exc, "code", "INVALID_INPUT"), "message": str(exc)}],
            })
            continue
        if not verification["valid"]:
            rows.append({**row, "status": "failed", "diagnostics": verification["diagnostics"]})
        else:
            rows.append({**row, "status": graph["coverage"]["status"], "graph": graph})
    return {"records": rows, "counts": {state: sum(row["status"] == state for row in rows)
                                       for state in ("ready", "partial", "failed")}}
