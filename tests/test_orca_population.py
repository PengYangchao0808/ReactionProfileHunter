"""ORCA population printing and parsing (F1 charge / bond-order inputs).

The route renderer used to append ``nopop`` (and ``miniprint``), which
suppressed every population table; F1 could therefore never recover charges or
Mayer bond orders from a real ORCA asset.  These tests lock both halves: the
rendered route keeps the population tables on, and the parsers read the exact
ORCA 6 layout (``   0 O :   -0.610371`` and ``B(  0-O ,  1-H ) :   0.9113``).
"""

from __future__ import annotations

from pathlib import Path

from rph_core.utils.orca_interface import ORCAInterface
from rph_features import charge, sources

WATER_OUTPUT = """\
                    ********************************
                    * MULLIKEN POPULATION ANALYSIS *
                    ********************************

-----------------------
MULLIKEN ATOMIC CHARGES
-----------------------
   0 O :   -0.610371
   1 H :    0.305185
   2 H :    0.305185
Sum of atomic charges:    0.0000000

                     *******************************
                     * LOEWDIN POPULATION ANALYSIS *
                     *******************************

----------------------
LOEWDIN ATOMIC CHARGES
----------------------
   0 O :   -0.504331
   1 H :    0.252166
   2 H :    0.252166

----------------------
MAYER POPULATION ANALYSIS
----------------------

  ATOM       NA         ZA         QA         VA         BVA        FA
  0 O      8.6104     8.0000    -0.6104     1.8226     1.8226     0.0000
  1 H      0.6948     1.0000     0.3052     0.9148     0.9148     0.0000
  2 H      0.6948     1.0000     0.3052     0.9148     0.9148     0.0000

  Mayer bond orders larger than 0.100000
B(  0-O ,  1-H ) :   0.9113 B(  0-O ,  2-H ) :   0.9113
"""


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_route_keeps_population_tables_on() -> None:
    orca = ORCAInterface(method="r2SCAN-3c")
    for task_type in ("sp", "opt", "ts", "freq"):
        route = orca._render_route(task_type=task_type).lower()
        assert "nopop" not in route
        assert "miniprint" not in route


def test_reads_orca_mulliken_loewdin_and_mayer(tmp_path: Path) -> None:
    path = _write(tmp_path, "water.out", WATER_OUTPUT)

    assert charge.read_orca_mulliken_charges(path) == [
        -0.610371,
        0.305185,
        0.305185,
    ]
    assert charge.read_orca_loewdin_charges(path) == [
        -0.504331,
        0.252166,
        0.252166,
    ]
    assert charge.read_orca_mayer_charges(path) == [-0.6104, 0.3052, 0.3052]
    # ORCA's B( i-Elem , j-Elem ) indices are already 0-based.
    assert charge.read_mayer_bond_orders(path) == {(0, 1): 0.9113, (0, 2): 0.9113}


def test_resolve_charges_falls_back_from_nbo_to_mulliken(tmp_path: Path) -> None:
    path = _write(tmp_path, "water.out", WATER_OUTPUT)
    ctx = sources.normalize_asset_index(
        {
            "schema_version": "qc_asset.v1",
            "assets": [
                {
                    "asset_id": "qc_w",
                    "job_type": "single_point",
                    "status": "done",
                    "files": [{"kind": "sp_out", "path": "water.out"}],
                }
            ],
        },
        work_dir=tmp_path,
    )
    asset = ctx.assets[0]

    charges, model, source = charge.resolve_charges(
        ctx, asset, ["NBO", "CM5", "MULLIKEN", "Hirshfeld", "Mayer"]
    )
    assert charges == [-0.610371, 0.305185, 0.305185]
    assert model == "MULLIKEN"
    assert source.endswith("water.out")


def test_resolve_charges_reports_loewdin_when_mulliken_is_absent(tmp_path: Path) -> None:
    text = WATER_OUTPUT.replace("MULLIKEN ATOMIC CHARGES", "REMOVED ATOMIC CHARGES")
    text = text.replace("-0.610371", "0.000000")
    path = _write(tmp_path, "loewdin_only.out", text)
    ctx = sources.normalize_asset_index(
        {
            "schema_version": "qc_asset.v1",
            "assets": [
                {
                    "asset_id": "qc_l",
                    "job_type": "single_point",
                    "status": "done",
                    "files": [{"kind": "sp_out", "path": "loewdin_only.out"}],
                }
            ],
        },
        work_dir=tmp_path,
    )

    charges, model, _source = charge.resolve_charges(
        ctx, ctx.assets[0], ["MULLIKEN"]
    )
    assert model == "Loewdin"
    assert charges == [-0.504331, 0.252166, 0.252166]


def test_resolve_bond_orders_reads_orca_mayer_table(tmp_path: Path) -> None:
    path = _write(tmp_path, "water.out", WATER_OUTPUT)
    ctx = sources.normalize_asset_index(
        {
            "schema_version": "qc_asset.v1",
            "assets": [
                {
                    "asset_id": "qc_w",
                    "job_type": "ts_opt",
                    "status": "done",
                    "files": [{"kind": "ts_out", "path": "water.out"}],
                }
            ],
        },
        work_dir=tmp_path,
    )
    orders, model, _source = charge.resolve_bond_orders(
        ctx, ctx.assets[0], ["evidence", "NBO_Wiberg", "Mayer"]
    )
    assert model == "Mayer"
    assert orders == {(0, 1): 0.9113, (0, 2): 0.9113}
    assert charge.mean_bond_order(orders, [(0, 1), (0, 2)]) == 0.9113
