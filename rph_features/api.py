"""Public API of the independent :mod:`rph_features` package.

Contract (V5 stage-1 implementation contract, section 3.3)::

    extract_features(graph, asset_index, feature_specs=None, *, work_dir=None) -> dict
    merge_asset_payloads(payloads, *, source_dirs=None) -> dict
    write_feature_bundle(bundle, out_dir) -> dict
    read_feature_bundle(out_dir) -> dict
    default_feature_specs() -> dict

Round 3 (design sections 8.2/8.5, decisions D-025/D-026) adds the additive,
deterministic projections::

    build_energy_profile(graph, asset_context, specs_bundle=None) -> dict
    build_field_asset_manifest(asset_context, ...) -> dict
    build_descriptor_table(bundle, ...) -> dict

The package is intentionally standalone: it only imports the frozen contract
module (:mod:`rph_core.v5.contracts`) plus read-only utility parsers.  It never
executes QC jobs, so re-extracting an already-computed asset set costs zero QC
calls; the only launch-permit gate of the package is the *field generation*
path (the generator must hold an active ``postprocess`` permit, rule R2-2).
"""

from __future__ import annotations

from rph_features.descriptor import build_descriptor_table
from rph_features.extract import extract_features, merge_asset_payloads
from rph_features.fields import (
    FIELD_KINDS,
    build_field_asset_manifest,
    write_field_asset_manifest,
)
from rph_features.io import (
    build_feature_index,
    build_feature_provenance,
    read_feature_bundle,
    read_feature_provenance,
    write_feature_bundle,
)
from rph_features.profile import build_energy_profile, write_energy_profile
from rph_features.schema import (
    SCHEMA_ADMISSION_REPORT,
    SCHEMA_ENERGY_PROFILE,
    SCHEMA_FEATURE_PROVENANCE,
    SCHEMA_FIELD_ASSET_MANIFEST,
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
    "FIELD_KINDS",
    "MISSING_REASONS",
    "SCHEMA_ADMISSION_REPORT",
    "SCHEMA_ENERGY_PROFILE",
    "SCHEMA_FEATURE_PROVENANCE",
    "SCHEMA_FIELD_ASSET_MANIFEST",
    "SPEC_VERSION",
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
