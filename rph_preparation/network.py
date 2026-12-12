"""Sparse Petri-net operations and scientific computation intents."""

from collections import Counter, deque

from acp_contracts import digest


def stable_id(prefix, value):
    return f"{prefix}_{digest(value)['sha256']}"


def marking_key(marking):
    return tuple(sorted((sid, count) for sid, count in marking.items() if count))


def stoichiometry(step, reverse=False):
    reactants = Counter(step["inputs"].values())
    products = Counter(step["outputs"].values())
    return (products, reactants) if reverse else (reactants, products)


def enabled(marking, required):
    return all(marking.get(sid, 0) >= count for sid, count in required.items())


def fire(marking, required, produced):
    remaining = Counter(marking)
    remaining.subtract(required)
    remaining.update(produced)
    return dict(marking_key(remaining))


def _search(graph, initial, depth, max_markings):
    steps = []
    for sid, step in sorted(graph["transitions"].items()):
        steps.append((sid, "forward", *stoichiometry(step)))
        if step["reversible"]:
            steps.append((sid, "reverse", *stoichiometry(step, reverse=True)))
    starting_key = marking_key(initial)
    seen = {starting_key: []}
    pending = deque([starting_key])
    frontier = set()
    firings = set()
    references = []
    while pending:
        current = pending.popleft()
        marking, witness = dict(current), seen[current]
        for step_id, direction, required, produced in steps:
            if not enabled(marking, required):
                continue
            firings.add((step_id, direction))
            references.append((step_id, direction, marking, dict(Counter(marking) - required), witness))
            target = marking_key(fire(marking, required, produced))
            if target in seen:
                continue
            if len(witness) >= depth or len(seen) >= max_markings:
                frontier.add(target)
                continue
            token = step_id if direction == "forward" else f"{step_id}:reverse"
            seen[target] = [*witness, token]
            pending.append(target)
    return seen, firings, references, frontier.difference(seen)


def _scenario(graph, scenario):
    if scenario is None:
        return graph["inventory_scenarios"][0]
    if isinstance(scenario, str):
        for item in graph["inventory_scenarios"]:
            if item["scenario_id"] == scenario:
                return item
        raise ValueError(f"unknown inventory scenario {scenario!r}")
    if not isinstance(scenario, dict):
        raise ValueError("scenario must be a scenario ID or marking object")
    marking = scenario.get("marking", scenario)
    if not isinstance(marking, dict) or any(
        sid not in graph["species"] or type(count) is not int or count < 1
        for sid, count in marking.items()
    ):
        raise ValueError("invalid inventory marking")
    return {"scenario_id": stable_id("inv", marking), "marking": marking}


def _search_bounds(graph, bounds):
    config = graph["coverage"]["bounds"] if bounds is None else bounds
    depth = config.get("reachability_depth", 4)
    max_markings = config.get("max_markings", 2048)
    if type(depth) is not int or depth < 0 or type(max_markings) is not int or max_markings < 1:
        raise ValueError("reachability depth must be nonnegative and max_markings positive")
    return depth, max_markings


def get_reachable_markings(graph, scenario=None, bounds=None):
    """Enumerate bounded markings with shortest witnesses and explicit search frontier."""
    inventory = _scenario(graph, scenario)
    depth, max_markings = _search_bounds(graph, bounds)
    seen, firings, _, frontier = _search(graph, inventory["marking"], depth, max_markings)
    unresolved = bool(frontier or graph["coverage"]["status"] == "partial")
    missing = "NOT_REACHED_WITHIN_BOUND" if unresolved else "PROVEN_UNREACHABLE"
    results = {}
    for step_id, step in graph["transitions"].items():
        directions = ["forward", "reverse"] if step["reversible"] else ["forward"]
        results[step_id] = {
            direction: "REACHABLE" if (step_id, direction) in firings else missing
            for direction in directions
        }
    return {
        "scenario_id": inventory["scenario_id"],
        "bounds": {"reachability_depth": depth, "max_markings": max_markings},
        "markings": [{"marking": dict(item), "witness": witness} for item, witness in seen.items()],
        "frontier": [dict(item) for item in sorted(frontier)],
        "exhaustive_for_graph": not frontier,
        "transitions": results,
    }


def build_reference_groups(graph):
    """Record local participants and bystanders for every reachable firing context."""
    depth, max_markings = _search_bounds(graph, None)
    groups = []
    for scenario in graph["inventory_scenarios"]:
        _, _, references, _ = _search(graph, scenario["marking"], depth, max_markings)
        for step_id, direction, marking, bystanders, witness in references:
            payload = {
                "scenario_id": scenario["scenario_id"], "step_id": step_id,
                "direction": direction, "marking": marking, "bystanders": bystanders,
                "witness": witness,
            }
            groups.append({"reference_id": stable_id("ref", payload), **payload})
    return tuple(groups)


def compile_compute_intents(graph, policy=None):
    """Compile provider-neutral requests. Each hypothesis is still unverified."""
    policy = {} if policy is None else policy
    if set(policy) - {"include_unreachable"} or (
        "include_unreachable" in policy and type(policy["include_unreachable"]) is not bool
    ):
        raise ValueError("invalid compute intent policy")
    references = {}
    for group in build_reference_groups(graph):
        references.setdefault(group["step_id"], []).append(group)
    minimums = {}
    paths = []
    environment = graph["context"].get("conditions", {})
    for step_id, step in sorted(graph["transitions"].items()):
        groups = references.get(step_id, [])
        if not groups and not policy.get("include_unreachable", False):
            continue
        participants = sorted(set(step["inputs"].values()) | set(step["outputs"].values()))
        for sid in participants:
            key = stable_id("equiv", ["species_minimum", sid, environment])
            minimums[sid] = {
                "intent_id": stable_id("intent", key), "kind": "species_minimum",
                "compute_equivalence_key": key, "species_id": sid, "dependencies": [],
            }
        for path in step["paths"]:
            if path["mechanism"].startswith("activation_net_"):
                continue
            key = stable_id("equiv", ["ts_search", step_id, path["path_id"], environment])
            instance = path.get("instance", step)
            paths.append({
                "intent_id": stable_id("intent", key), "kind": "ts_search",
                "compute_equivalence_key": key, "step_id": step_id, "path_id": path["path_id"],
                "dependencies": sorted(minimums[sid]["intent_id"] for sid in participants),
                "reference_groups": groups, "coordinates": instance["edits"], "inputs": instance["inputs"],
                "outputs": instance["outputs"], "atom_map": instance["atom_map"],
            })
    return tuple(minimums[sid] for sid in sorted(minimums)) + tuple(paths)
