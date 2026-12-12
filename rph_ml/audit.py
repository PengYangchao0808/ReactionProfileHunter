"""Reusable workbook audit (plan appendix core counts).

The audit is intentionally independent from the observation ledger: it works on
the expanded :class:`rph_ml.workbook.WorkbookTable` and reproduces the numbers
published in plan section 2 so a real import can be checked cell by cell:

* data rows, columns and the row-52 unnumbered red line,
* numbered experiments and multi-row experiments,
* unique substrate SMILES strings, dot-split substrate components and unique
  substrate/product structure pairs,
* yield classification counts (numeric / two-step / upper bound / n.r. /
  n.d. / empty),
* dr rows and their parsed kind.

Only counts and label vocabulary are reported; no SMILES/DOI/raw yield value is
written to the audit payload.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from rph_core.v5.contracts import ContractError, utc_now_iso
from rph_ml.labels import classify_dr, classify_yield
from rph_ml.workbook import WorkbookTable, read_workbook

logger = logging.getLogger(__name__)

EXPECTED_HEADER_FIELDS = {
    "B": "反应编号",
    "C": "底物结构SMILES",
    "D": "产物SMILES",
    "J": "产率",
    "K": "dr",
}


def _header_check(table: WorkbookTable) -> dict[str, Any]:
    mismatches = []
    for letter, expected in EXPECTED_HEADER_FIELDS.items():
        actual = table.headers.get(letter)
        if actual is None or str(actual).strip() != expected:
            mismatches.append({"column": letter, "expected": expected, "actual": actual})
    return {"ok": not mismatches, "mismatches": mismatches, "expected": dict(EXPECTED_HEADER_FIELDS)}


def _yield_counts(table: WorkbookTable) -> tuple[dict[str, int], dict[str, int], list[int]]:
    counts: dict[str, int] = {}
    raw_kind_counts: dict[str, int] = {}
    numeric_rows: list[int] = []
    for row in table.rows:
        cell = row.cell("yield")
        raw = None if cell is None else cell.value
        number_format = None if cell is None else cell.number_format
        label = classify_yield(raw, number_format, legacy_import=True)
        counts[label.value_kind] = counts.get(label.value_kind, 0) + 1
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            numeric_rows.append(int(row.source_row))
        elif raw is not None:
            key = str(raw).strip()
            raw_kind_counts[key] = raw_kind_counts.get(key, 0) + 1
    return counts, raw_kind_counts, numeric_rows


def audit_workbook(
    workbook: Path | str,
    *,
    sheet: str = "Sheet1",
    header_row: int = 2,
    column_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the full set of plan-appendix counts on one workbook."""

    table = read_workbook(workbook, sheet=sheet, header_row=header_row, column_map=column_map, strict_headers=False)
    header_check = _header_check(table)

    numbered_rows = [row for row in table.rows if isinstance(row.value("experiment_id"), (int, float))]
    numbered_experiments = {int(row.value("experiment_id")) for row in numbered_rows}
    experiment_row_counts: dict[int, int] = {}
    for row in numbered_rows:
        number = int(row.value("experiment_id"))
        experiment_row_counts[number] = experiment_row_counts.get(number, 0) + 1
    multi_row = sorted(number for number, count in experiment_row_counts.items() if count > 1)

    substrate_strings = {
        str(row.value("substrate_smiles")).strip()
        for row in table.rows
        if row.value("substrate_smiles") not in (None, "")
    }
    fragments = {fragment for substrate in substrate_strings for fragment in substrate.split(".") if fragment.strip()}
    structure_pairs = {
        (str(row.value("substrate_smiles")).strip(), str(row.value("product_smiles")).strip())
        for row in table.rows
        if row.value("substrate_smiles") not in (None, "") and row.value("product_smiles") not in (None, "")
    }
    dois = {
        str(row.value("doi")).strip()
        for row in table.rows
        if row.value("doi") not in (None, "") and str(row.value("doi")).strip()
    }

    yield_counts, yield_raw_kind_counts, numeric_rows = _yield_counts(table)

    dr_rows = []
    for row in table.rows:
        dr_cell = row.cell("dr")
        if dr_cell is None or dr_cell.value is None:
            continue
        label = classify_dr(dr_cell.value)
        experiment_value = row.value("experiment_id")
        dr_rows.append(
            {
                "source_row": int(row.source_row),
                "source_row_id": f"row_{int(row.source_row):03d}",
                "experiment_id": f"exp_{int(experiment_value):03d}"
                if isinstance(experiment_value, (int, float)) and float(experiment_value).is_integer()
                else None,
                "dr_raw": label.dr_raw,
                "dr_kind": label.dr_kind,
                "ratio": label.ratio,
            }
        )

    unnumbered_rows = [
        {"source_row": int(row.source_row), "source_row_id": f"row_{int(row.source_row):03d}"}
        for row in table.rows
        if not isinstance(row.value("experiment_id"), (int, float))
    ]

    payload: dict[str, Any] = {
        "schema_version": "workbook_audit.v1",
        "generated_utc": utc_now_iso(),
        "workbook": {
            "file_name": table.path.name,
            "sha256": table.sha256,
            "byte_size": table.byte_size,
        },
        "sheet": table.sheet,
        "header_row": table.header_row,
        "header_check": header_check,
        "header_labels": {str(key): value for key, value in table.headers.items() if value is not None},
        "dimensions": {
            "max_row": table.max_row,
            "max_col": table.max_col,
            "columns": table.max_col,
            "data_rows": len(table.rows),
            "first_data_row": table.rows[0].source_row if table.rows else None,
            "last_data_row": table.rows[-1].source_row if table.rows else None,
        },
        "merged_regions": {
            "count": len(table.merged_ranges),
            "ranges": table.merged_ranges,
        },
        "experiments": {
            "numbered_experiments": len(numbered_experiments),
            "numbered_rows": len(numbered_rows),
            "unnumbered_rows": unnumbered_rows,
            "multi_row_experiments": multi_row,
            "multi_row_experiment_count": len(multi_row),
        },
        "structures": {
            "substrate_strings": len(substrate_strings),
            "substrate_fragments": len(fragments),
            "structure_pairs": len(structure_pairs),
        },
        "doi": {"unique_non_empty": len(dois)},
        "yields": {
            "counts": yield_counts,
            "numeric_rows": len(numeric_rows),
            "non_numeric_raw_kind_counts": yield_raw_kind_counts,
        },
        "dr": {"rows": dr_rows, "row_count": len(dr_rows)},
    }
    logger.info(
        "audit %s: rows=%d numbered=%d substrates=%d components=%d pairs=%d yield=%s dr_rows=%d",
        table.path.name,
        len(table.rows),
        len(numbered_experiments),
        len(substrate_strings),
        len(fragments),
        len(structure_pairs),
        yield_counts,
        len(dr_rows),
    )
    return payload


def format_audit_summary(report: dict[str, Any]) -> str:
    """Render a compact human-readable summary for the CLI layer."""

    dimensions = report.get("dimensions", {})
    experiments = report.get("experiments", {})
    structures = report.get("structures", {})
    yields = report.get("yields", {})
    lines = [
        f"workbook          : {report.get('workbook', {}).get('file_name')}",
        f"sha256            : {report.get('workbook', {}).get('sha256')}",
        f"sheet/header      : {report.get('sheet')} / row {report.get('header_row')}",
        f"data area         : rows {dimensions.get('first_data_row')}-{dimensions.get('last_data_row')} "
        f"({dimensions.get('data_rows')} rows x {dimensions.get('columns')} columns)",
        f"header check      : {'ok' if report.get('header_check', {}).get('ok') else 'MISMATCH'}",
        f"merged regions    : {report.get('merged_regions', {}).get('count')}",
        f"experiments       : {experiments.get('numbered_experiments')} numbered, "
        f"{len(experiments.get('unnumbered_rows', []))} unnumbered row(s), "
        f"{experiments.get('multi_row_experiment_count')} multi-row experiment(s)",
        f"structures        : {structures.get('substrate_strings')} substrate strings, "
        f"{structures.get('substrate_fragments')} dot-split components, "
        f"{structures.get('structure_pairs')} structure pairs",
        f"DOI values        : {report.get('doi', {}).get('unique_non_empty')}",
        f"yields            : {yields.get('counts')}",
        f"dr rows           : {report.get('dr', {}).get('row_count')}",
    ]
    return "\n".join(lines)


def write_audit(report: dict[str, Any], out_dir: Path, *, file_name: str = "audit_report.v1.json") -> Path:
    from rph_core.v5.contracts import write_json

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / file_name
    write_json(path, report)
    logger.info("wrote audit report %s", path)
    return path


__all__ = ["EXPECTED_HEADER_FIELDS", "audit_workbook", "format_audit_summary", "write_audit"]
