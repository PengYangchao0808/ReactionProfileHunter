"""RPH-P Minimal V1.0: deterministic reaction-centre machinery for RPH-P.

The package adds a *local-rule-first* path enumerator in front of the existing
V5 mapping pipeline:

``inspect -> transform -> identify -> dissipation -> compile -> validate``

Wave 0 freezes the contract in :mod:`.models` and :mod:`.rules`; the six tools
in :mod:`.api` are implemented by the parallel workstreams (reaction centre,
recovery, core rules, dissipation/compilation, audit).  The legacy
``reaction_graph.v1`` projection lives in :mod:`.compat`.
"""

from __future__ import annotations

from rph_core.v5.mechanism.minimal import api, compat, models, rules

__all__ = ["api", "compat", "models", "rules"]
