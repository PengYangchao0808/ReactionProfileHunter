"""V5 planning package: theory profiles, obligation planning and dry-run execution.

Public API: :mod:`rph_core.v5.planning.api`.  CLI::

    python -m rph_core.v5.planning.cli plan --graph g.json --level L2 --out DIR
    python -m rph_core.v5.planning.cli run  --graph g.json --obligations o.json --out DIR --dry-run
    python -m rph_core.v5.planning.cli resume --graph g.json --obligations o.json --out DIR --dry-run
"""

from __future__ import annotations

from rph_core.v5.planning.api import (
    load_profile,
    plan_jobs,
    read_assets,
    resolve_resources,
    run_pending,
    validate_assets,
)

__all__ = [
    "load_profile",
    "plan_jobs",
    "read_assets",
    "resolve_resources",
    "run_pending",
    "validate_assets",
]
