"""Legacy label conversion records (J-3/J-4, D-007) on the workbook-import path.

The authoritative Qty -> percentage-point conversion lives in
``rph_e.observations``; the legacy workbook import is the only path allowed to
apply the 0-1 x100 heuristic, and it must write a ``qty_conversion.v1`` record
for every cell (``label_conversions.v1.json``).  Ranges keep their bounds and
never become midpoints.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import Workbook

from rph_core.v5.contracts import ContractError
from rph_ml.api import import_workbook
from rph_ml.labels import classify_yield


def _write_workbook(path: Path) -> Path:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    headers = [
        "文章、来源 (DOI，原始文献)",
        "反应编号",
        "底物结构SMILES",
        "产物SMILES",
        "温度（°C）",
        "溶剂",
        "浓度",
        "试剂/条件",
        "反应时间",
        "产率",
        "dr",
    ]
    sheet.append([])
    sheet.append(headers)
    rows = [
        ("10.0000/labels.1", 1, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", 0.41),
        ("10.0000/labels.1", 2, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", "50-60%"),
        ("10.0000/labels.1", 3, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", "n.r."),
    ]
    for row in rows:
        sheet.append(list(row) + [None])
    sheet["J3"].number_format = "0%"
    workbook.save(path)
    return path


def test_legacy_import_writes_conversion_records(tmp_path: Path) -> None:
    workbook = _write_workbook(tmp_path / "labels.xlsx")
    result = import_workbook(workbook, tmp_path / "import")
    conversions_path = Path(result["artifacts"]["label_conversions"])
    assert conversions_path.name == "label_conversions.v1.json"
    payload = json.loads(conversions_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "label_conversions.v1"
    by_row = {record["source_row_id"]: record for record in payload["records"]}
    assert by_row["row_003"]["conversion"]["rule"] == "fraction_times_100"
    assert by_row["row_003"]["conversion"]["schema_version"] == "qty_conversion.v1"
    assert by_row["row_003"]["label"]["value"] == pytest.approx(41.0)
    # J-3: a range keeps both bounds and never records a midpoint value.
    range_row = by_row["row_004"]
    assert range_row["label"]["value"] is None
    assert range_row["label"]["lower"] == pytest.approx(50.0)
    assert range_row["label"]["upper"] == pytest.approx(60.0)
    assert range_row["label"]["value_kind"] == "missing"
    # Unreported stays null, never 0.
    assert by_row["row_005"]["label"]["value"] is None
    assert by_row["row_005"]["conversion"]["rule"] == "not_reported_kept_null"

    observations = result["observations"].set_index("source_row_id")
    assert observations.loc["row_003", "value"] == pytest.approx(41.0)
    assert observations.loc["row_004", "value_kind"] == "missing"
    assert float(observations.loc["row_004", "lower"]) == pytest.approx(50.0)
    assert float(observations.loc["row_004", "upper"]) == pytest.approx(60.0)


def test_new_label_path_refuses_unrecorded_scale_heuristic() -> None:
    with pytest.raises(ContractError, match="yield_scale_undocumented"):
        classify_yield(0.41, "0%")
    with pytest.raises(ContractError, match="yield_scale_undocumented"):
        classify_yield("0.28")


def test_legacy_scale_heuristic_records_its_rule() -> None:
    label = classify_yield(0.41, "0%", legacy_import=True)
    assert label.value == pytest.approx(41.0)
    assert label.conversion_record["rule"] == "fraction_times_100"
    assert label.conversion_record["factor"] == pytest.approx(100.0)
    percent = classify_yield(55, "General", legacy_import=True)
    assert percent.value == pytest.approx(55.0)
    assert percent.conversion_record["rule"] == "percent_passthrough"
