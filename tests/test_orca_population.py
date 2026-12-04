"""Unit tests for the ORCA population reader (synthetic output text only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rph_core.utils import orca_population

_ORCA_TEXT = """\
-----------------
ORBITAL ENERGIES
-----------------

  NO   OCC          E(Eh)            E(eV)
   0   2.0000     -19.283746      -524.7
   1   2.0000     -19.276111      -524.5
   2   2.0000      -1.020000       -27.7
   3   2.0000      -0.610000       -16.6
   4   2.0000      -0.340000        -9.2
   5   2.0000      -0.220000        -6.0
   6   0.0000      -0.040000        -1.1
   7   0.0000       0.030000         0.8


MULLIKEN ATOMIC CHARGES AND SPIN POPULATIONS

   0 O :   -0.610371   0.000000
   1 H :    0.305186   0.000000
   2 H :    0.305185   0.000000
   3 C :   -0.121000   0.000000
   4 N :    0.121000   0.000000

Sum of atomic charges:  0.0000000


Mayer bond orders larger than 0.100000

B(  0-O ,  1-H ) :   0.9113
B(  0-O ,  2-H ) :   0.9021
B(  3-C ,  4-N ) :   1.8324
"""

_LOEWDIN_ONLY = """\
LOEWDIN ATOMIC CHARGES

   0 O :   -0.500000
   1 H :    0.250000
"""


def test_read_population_parses_orbitals_charges_and_bond_orders(tmp_path: Path) -> None:
    path = tmp_path / "sp.out"
    path.write_text(_ORCA_TEXT, encoding="utf-8")

    payload = orca_population.read_population(path)

    # HOMO is the highest occupied (orbitals 2-5 are occupied), LUMO the first
    # virtual one; the later table wins when an optimization prints several.
    assert payload["homo_hartree"] == pytest.approx(-0.220000)
    assert payload["lumo_hartree"] == pytest.approx(-0.040000)
    assert payload["charge_model"] == "Mulliken"
    assert payload["charges"] == pytest.approx([-0.610371, 0.305186, 0.305185, -0.121000, 0.121000])
    assert payload["bond_order_model"] == "Mayer"
    assert payload["bond_order_index_space"] == "output_atom_order_0_based"
    assert [row[:2] for row in payload["bond_orders"]] == [[0, 1], [0, 2], [3, 4]]
    assert [row[2] for row in payload["bond_orders"]] == pytest.approx([0.9113, 0.9021, 1.8324])


def test_read_population_falls_back_to_loewdin(tmp_path: Path) -> None:
    path = tmp_path / "sp.out"
    path.write_text(_LOEWDIN_ONLY, encoding="utf-8")

    payload = orca_population.read_population(path)

    assert payload["charge_model"] == "Loewdin"
    assert payload["charges"] == pytest.approx([-0.5, 0.25])
    assert "homo_hartree" not in payload
    assert "bond_orders" not in payload


def test_read_population_returns_empty_when_nothing_was_printed(tmp_path: Path) -> None:
    path = tmp_path / "sp.out"
    path.write_text("FINAL SINGLE POINT ENERGY -76.4\n", encoding="utf-8")

    assert orca_population.read_population(path) == {}


def test_read_orbitals_uses_the_last_table(tmp_path: Path) -> None:
    first = _ORCA_TEXT
    second = _ORCA_TEXT.replace("  NO   OCC", "  NO   OCC")  # identical first pass
    later = _ORCA_TEXT.replace("-0.220000", "-0.150000").replace("-0.040000", "-0.010000")
    path = tmp_path / "opt.out"
    path.write_text(first + "\n" + second + "\n" + later, encoding="utf-8")

    homo, lumo = orca_population.read_orbitals(path)

    assert homo == pytest.approx(-0.150000)
    assert lumo == pytest.approx(-0.010000)
