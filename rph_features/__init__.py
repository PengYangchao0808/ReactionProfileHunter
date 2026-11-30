"""Independent V5 feature-extraction package (Agent F).

``rph_features`` turns a compiled ``reaction_graph.v1.json`` plus a
``qc_asset.v1.json`` index into the three long/tidy parquet tables consumed by
Agent T (``species_features``, ``path_features``, ``pair_features``) and a
``features.v1.json`` index.  It implements the F1--F4 intrinsic feature families
of the V5 stage-1 plan and is strictly read-only: no QC job is ever launched.

Public entry points are re-exported from :mod:`rph_features.api`.
"""

from __future__ import annotations

from rph_features.api import (
    FEATURE_VERSION,
    MISSING_REASONS,
    SPEC_VERSION,
    build_feature_index,
    default_feature_specs,
    extract_features,
    read_feature_bundle,
    resolve_feature_specs,
    write_feature_bundle,
)

__version__ = FEATURE_VERSION

__all__ = [
    "FEATURE_VERSION",
    "MISSING_REASONS",
    "SPEC_VERSION",
    "__version__",
    "build_feature_index",
    "default_feature_specs",
    "extract_features",
    "read_feature_bundle",
    "resolve_feature_specs",
    "write_feature_bundle",
]
