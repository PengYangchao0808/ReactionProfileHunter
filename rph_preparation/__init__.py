"""Deterministic chemistry compilation and candidate-network queries."""

from rph_preparation.compiler import compile_batch, compile_reaction
from rph_preparation.electron import expand_graph, preview_electron_flow
from rph_preparation.grammar import enumerate_rewrites, find_reactive_sites
from rph_preparation.molecule import prepare_species, prepare_species_with_map
from rph_preparation.network import build_reference_groups, compile_compute_intents, get_reachable_markings
from rph_preparation.validate import validate_graph

__version__ = "3.0.0"


def apply_rule(graph, rule, bindings):
    """Return the replay variants for explicitly selected rule sites."""
    rule_id = rule if isinstance(rule, str) else rule["rule_id"]
    # Site queries may preview chemistry on inventory beyond the baseline
    # marking. The proposals are still subject to reachability before commit.
    availability = dict(graph["initial_marking"])
    for site in bindings:
        sid = site["species_id"]
        availability[sid] = max(availability.get(sid, 0), 2)
    rewrites, diagnostics = enumerate_rewrites(
        graph["species"], availability, {"rule_id": rule_id, "bindings": bindings},
    )
    if any(item["code"] == "ENUMERATION_TRUNCATED" for item in diagnostics):
        raise ValueError("Explicit site rewrite reached an enumeration bound")
    return tuple(rewrites)


def enumerate_channels(graph, rule, bindings):
    """Return path hypotheses for the requested binding."""
    return tuple(rewrite["path"] for rewrite in apply_rule(graph, rule, bindings))


__all__ = [
    "apply_rule", "build_reference_groups", "compile_batch", "compile_compute_intents",
    "compile_reaction", "enumerate_channels", "expand_graph", "find_reactive_sites",
    "get_reachable_markings", "prepare_species", "prepare_species_with_map",
    "preview_electron_flow", "validate_graph",
]
