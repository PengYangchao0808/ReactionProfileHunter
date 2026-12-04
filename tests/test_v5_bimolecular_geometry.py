"""Bimolecular starting-geometry tests for the V5 real executor.

Synthetic fixtures only -- no QC is launched.  These tests pin the fragment
placement that keeps a two-reactant PEB scan startable (both forming bonds at
the target distance, no inter-fragment heavy-atom clash) and the executor
wiring that uses it.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from rph_core.utils.config_loader import load_config
from rph_core.v5.planning import geometry
from rph_core.v5.planning.executor import RealExecutor

FIXTURE = Path(__file__).resolve().parent / "v5_fixtures" / "planning" / "synthetic_graph.json"


def _parse_xyz(text: str) -> list[list[float]]:
    lines = text.strip().splitlines()
    count = int(lines[0])
    return [[float(value) for value in line.split()[1:4]] for line in lines[2 : 2 + count]]


def _distance(a: list[float], b: list[float]) -> float:
    return math.dist(a, b)


def test_ladder_placement_keeps_forming_bonds_and_clearance() -> None:
    nitrone = "[CH2:1]=[N+:2]([O-:3])[CH3:4]"
    ethene = "[CH2:5]=[CH2:6]"

    embedded = geometry.embed_multi_species([nitrone, ethene], [(2, 5), (3, 6)])
    coords = _parse_xyz(embedded.xyz_text)

    assert set(embedded.map_to_xyz) == {1, 2, 3, 4, 5, 6}
    assert embedded.atom_count() == len(coords) == 15

    first = _distance(coords[embedded.map_to_xyz[2]], coords[embedded.map_to_xyz[5]])
    second = _distance(coords[embedded.map_to_xyz[3]], coords[embedded.map_to_xyz[6]])
    assert 3.2 <= first <= 3.6
    assert 3.2 <= second <= 3.6

    heavy_a = [coords[embedded.map_to_xyz[number]] for number in (1, 2, 3, 4)]
    heavy_b = [coords[embedded.map_to_xyz[number]] for number in (5, 6)]
    clearance = min(_distance(a, b) for a in heavy_a for b in heavy_b)
    assert clearance >= 2.5

    again = geometry.embed_multi_species([nitrone, ethene], [(2, 5), (3, 6)])
    assert again.xyz_text == embedded.xyz_text


def test_without_cross_pairs_falls_back_to_dot_embed() -> None:
    fallback = geometry.embed_multi_species(["[CH3:1][OH:2]", "[CH3:3][CH3:4]"], [])
    direct = geometry.embed_species("[CH3:1][OH:2].[CH3:3][CH3:4]")
    assert fallback.xyz_text == direct.xyz_text
    assert fallback.map_to_xyz == direct.map_to_xyz


def test_step_complex_geometry_places_both_reactants(tmp_path: Path) -> None:
    graph = json.loads(FIXTURE.read_text(encoding="utf-8"))
    executor = RealExecutor(graph=graph, config=load_config(None), run_dir=tmp_path)

    path, map_table = executor._step_complex_geometry("st_cycle_a")
    coords = _parse_xyz(path.read_text(encoding="utf-8"))

    # ``sp_active`` maps 5-8 and ``sp_dipole`` maps 9-11; both must be present.
    assert {5, 6, 7, 8, 9, 10, 11} <= set(map_table)
    first = _distance(coords[map_table[6]], coords[map_table[10]])
    second = _distance(coords[map_table[8]], coords[map_table[9]])
    assert 3.2 <= first <= 3.6
    assert 3.2 <= second <= 3.6

    reactant_a = [coords[map_table[number]] for number in (5, 6, 7, 8)]
    reactant_b = [coords[map_table[number]] for number in (9, 10, 11)]
    clearance = min(_distance(a, b) for a in reactant_a for b in reactant_b)
    assert clearance >= 2.5
