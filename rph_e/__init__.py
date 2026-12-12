"""RPH-E: the literature/experiment (E) layer of ReactionProfileHunter.

This package owns the ChemEx V2 review workspace and its native, ZIP-free
in-process pipeline (workspace -> review -> literature graph / observation
evidence -> RPH-P record). It is deliberately light: importing ``rph_e`` must
never pull in an HTTP framework, a server or any optional third-party package.

Layering (one-way, no cycles)::

    rph_e.contracts        frozen ChemEx V2 JSON/JCS contract (vendored, D-002)
    rph_e.workspace        journal, projection, single-writer store, native ingest
    rph_e.review           review commands, claims, frozen operations
    rph_e.literature_graph verified-only literature graph + observation evidence
    rph_e.mapping          E -> P hand-off (``rph_p_record.v1``)
    rph_e.observations     the single Qty -> percentage-point label conversion

Only the standard library and ``rph_e.*`` are imported at package import time;
``rph_core.v5.mechanism.minimal.models.validate_record`` is imported lazily by
the E -> P mapper (task card R3-1a permits that single pure consumer).
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
