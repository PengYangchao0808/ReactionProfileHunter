"""ReactionProfileHunter V5 (stage 1) package.

V5 stage 1 implements the nitrone ``[3+2]`` full-table mechanism and training
workstreams described in ``docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md``:

- :mod:`rph_core.v5.mechanism` -- Agent P: chemistry definition, S0 and the
  versioned ``reaction_graph.v1.json`` exchange format.
- :mod:`rph_core.v5.planning` -- Agent C: V5 theory profiles, obligation
  planning/execution and the ``qc_asset.v1.json`` exchange format.

The feature (:mod:`rph_features`) and training (:mod:`rph_ml`) packages are
independent top-level packages, matching the external ``RPH_Postprocess``
boundary of the V4 code base.
"""

from __future__ import annotations

from rph_core.v5.contracts import V5_VERSION

__all__ = ["V5_VERSION"]
