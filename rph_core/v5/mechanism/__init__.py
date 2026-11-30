"""Agent P: chemistry definition, S0 and the ``reaction_graph.v1`` contract.

This package compiles the curated chemical decisions of a reaction table into
the versioned reaction graph consumed by the other V5 stage-1 workstreams:

* :mod:`rph_core.v5.mechanism.api` -- stable public API
  (``compile_graph``, ``load_candidates``, ``load_approved_edits``,
  ``write_graph``, ``read_graph``, ``graph_content_hash``).
* :mod:`rph_core.v5.mechanism.compile` -- role-chain compilation
  (precursor -> active species -> elementary steps -> product) with
  conservation/mapping checks and the review reports.
* :mod:`rph_core.v5.mechanism.checks` -- RDKit chemistry checks.
* :mod:`rph_core.v5.mechanism.templates` -- reads
  ``config/mechanism_templates.yaml`` and attaches the [3+2] local rule
  (exactly two new sigma bonds per classic concerted cycloaddition step).
* :mod:`rph_core.v5.mechanism.provenance` -- content hash / graph id rules.
* :mod:`rph_core.v5.mechanism.peb_inputs` -- binds forming bonds through
  :func:`rph_core.utils.atom_mapping.resolve_peb_forming_bonds` before PEB input
  generation.
* :mod:`rph_core.v5.mechanism.cli` -- ``rph-p compile``.
"""

from __future__ import annotations

from rph_core.v5.mechanism.api import (
    SCHEMA_APPROVED_EDITS,
    SCHEMA_STRUCTURE_CANDIDATES,
    BondEdit,
    CompiledPathway,
    CompiledSpecies,
    CompiledStep,
    MechanismTemplate,
    PebInputError,
    build_peb_inputs,
    compile_graph,
    graph_content_hash,
    load_approved_edits,
    load_candidates,
    load_template,
    load_templates,
    read_graph,
    write_graph,
    write_peb_inputs,
)

__all__ = [
    "BondEdit",
    "CompiledPathway",
    "CompiledSpecies",
    "CompiledStep",
    "MechanismTemplate",
    "PebInputError",
    "SCHEMA_APPROVED_EDITS",
    "SCHEMA_STRUCTURE_CANDIDATES",
    "build_peb_inputs",
    "compile_graph",
    "graph_content_hash",
    "load_approved_edits",
    "load_candidates",
    "load_template",
    "load_templates",
    "read_graph",
    "write_graph",
    "write_peb_inputs",
]
