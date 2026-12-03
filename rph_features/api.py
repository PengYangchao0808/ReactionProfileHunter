"""Public API of the independent :mod:`rph_features` package.

Contract (V5 stage-1 implementation contract, section 3.3)::

    extract_features(graph, asset_index, feature_specs=None, *, work_dir=None) -> dict
    merge_asset_payloads(payloads, *, source_dirs=None) -> dict
    write_feature_bundle(bundle, out_dir) -> dict
    read_feature_bundle(out_dir) -> dict
    default_feature_specs() -> dict

The package is intentionally standalone: it only imports the frozen contract
module (:mod:`rph_core.v5.contracts`) plus read-only utility parsers.  It never
executes QC jobs, so re-extracting an already-computed asset set costs zero QC
calls.
"""

from __future__ import annotations

from rph_features.extract import extract_features, merge_asset_payloads
from rph_features.io import (
    build_feature_index,
    read_feature_bundle,
    write_feature_bundle,
)
from rph_features.specs import (
    FEATURE_VERSION,
    MISSING_REASONS,
    SPEC_VERSION,
    default_feature_specs,
    resolve_feature_specs,
)

__all__ = [
    "FEATURE_VERSION",
    "MISSING_REASONS",
    "SPEC_VERSION",
    "build_feature_index",
    "default_feature_specs",
    "extract_features",
    "merge_asset_payloads",
    "read_feature_bundle",
    "resolve_feature_specs",
    "write_feature_bundle",
]
