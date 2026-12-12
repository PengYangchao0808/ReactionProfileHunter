"""Independent V5 feature-extraction package (Agent F).

``rph_features`` turns a compiled ``reaction_graph.v1.json`` plus a
``qc_asset.v1.json`` index into the three long/tidy parquet tables consumed by
Agent T (``species_features``, ``path_features``, ``pair_features``) and a
``features.v1.json`` index.  It implements the F1--F4 intrinsic feature families
of the V5 stage-1 plan and is strictly read-only: no QC job is ever launched.

Round 3 adds the additive, deterministic projections of the design document:
``feature_provenance.v1`` (per-row source provenance, section 8.4),
``energy_profile.v1`` (relative energies, section 8.5) and
``field_asset_manifest.v1`` (large-file index, section 8.2).  The read boundary
of rule A5 applies to all of them: only ``real``, integrity-verified assets may
back a value; historical assets adapt to ``unknown`` (D-016) and never enter real
training data (A8).

Public entry points are re-exported from :mod:`rph_features.api`.
"""

from __future__ import annotations

from rph_features.api import (
    FEATURE_VERSION,
    FIELD_KINDS,
    MISSING_REASONS,
    SPEC_VERSION,
    build_descriptor_table,
    build_energy_profile,
    build_feature_index,
    build_feature_provenance,
    build_field_asset_manifest,
    default_feature_specs,
    extract_features,
    merge_asset_payloads,
    read_feature_bundle,
    read_feature_provenance,
    resolve_feature_specs,
    write_energy_profile,
    write_feature_bundle,
    write_field_asset_manifest,
)

__version__ = FEATURE_VERSION

__all__ = [
    "FEATURE_VERSION",
    "FIELD_KINDS",
    "MISSING_REASONS",
    "SPEC_VERSION",
    "__version__",
    "build_descriptor_table",
    "build_energy_profile",
    "build_feature_index",
    "build_feature_provenance",
    "build_field_asset_manifest",
    "default_feature_specs",
    "extract_features",
    "merge_asset_payloads",
    "read_feature_bundle",
    "read_feature_provenance",
    "resolve_feature_specs",
    "write_energy_profile",
    "write_feature_bundle",
    "write_field_asset_manifest",
]
