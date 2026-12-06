"""L4 conformer-role configuration tests.

Single-reactant steps only need the active species + product ensembles; a
bimolecular step must also search every partner, otherwise the partner's
reference energy comes from a single RDKit embedding.  The role list is
configurable through ``v5.levels.L4.conformer_roles``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rph_core.utils.config_loader import load_config
from rph_core.v5 import contracts
from rph_core.v5.planning import api, profiles

FIXTURE = Path(__file__).resolve().parent / "v5_fixtures" / "planning" / "synthetic_graph.json"


def _conformer_species(profile: dict[str, object]) -> set[str]:
    graph = json.loads(FIXTURE.read_text(encoding="utf-8"))
    obligations = api.plan_jobs(graph, profile)
    return {
        str(item.get("species_id"))
        for item in obligations
        if item["job_type"] == "conformer_search"
    }


def test_default_l4_roles_are_the_single_reactant_set() -> None:
    profile = profiles.load_profile("L4", config=load_config())
    searched = _conformer_species(profile)
    assert "sp_active" in searched
    assert "sp_product" in searched
    assert "sp_dipole" not in searched


def test_configured_l4_roles_include_the_bimolecular_partner() -> None:
    config = load_config()
    config["v5"]["levels"]["L4"]["conformer_roles"] = [
        "active_species",
        "dipolarophile",
        "product",
    ]
    profile = profiles.load_profile("L4", config=config)
    searched = _conformer_species(profile)
    assert {"sp_active", "sp_dipole", "sp_product"} <= searched


def test_empty_l4_conformer_roles_are_rejected() -> None:
    config = load_config()
    config["v5"]["levels"]["L4"]["conformer_roles"] = []
    with pytest.raises(contracts.ContractError):
        profiles.load_profile("L4", config=config)
