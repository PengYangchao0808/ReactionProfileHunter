"""Read-only access to the V5 full-table source workbook.

The import contract is fixed by the plan appendix: ``Sheet1``, empty row 1,
header row 2, data rows from row 3, columns ``A:K`` (A source DOI,
B experiment number, C substrate SMILES, D product SMILES, E temperature,
F solvent, G concentration, H reagents/conditions, I reaction time,
J yield, K dr).  Row 52 of the current table has no experiment number and
must **not** inherit ``#47``.

Only Excel-declared merged regions are expanded.  For every field the reader
keeps:

* the resolved value (anchor value for cells covered by a merged region),
* the original cell value (``None`` for non-anchor cells),
* the source anchor coordinate (e.g. ``C4``) for provenance,
* the Excel number format (needed to prove ``0%`` cells hold fractions).

The reader is read-only: it never mutates the workbook object it loads.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from rph_core.v5.contracts import ContractError, sha256_file

logger = logging.getLogger(__name__)

#: Logical field -> default worksheet column letter.
DEFAULT_COLUMN_MAP: dict[str, str] = {
    "doi": "A",
    "experiment_id": "B",
    "substrate_smiles": "C",
    "product_smiles": "D",
    "temperature": "E",
    "solvent": "F",
    "concentration": "G",
    "reagents": "H",
    "reaction_time": "I",
    "yield": "J",
    "dr": "K",
}

#: Header labels the default mapping expects, used as a guard against reading a
#: structurally different workbook by accident.
EXPECTED_HEADERS: dict[str, str] = {
    "experiment_id": "反应编号",
    "substrate_smiles": "底物结构SMILES",
    "product_smiles": "产物SMILES",
    "yield": "产率",
    "dr": "dr",
}

#: Logical fields that must be present in any column mapping.
REQUIRED_FIELDS = ("experiment_id", "substrate_smiles", "product_smiles", "yield")

_COLUMN_INDEX_CACHE: dict[str, int] = {}


def column_index(letter: str) -> int:
    """Return the 1-based worksheet index of an Excel column letter."""

    key = str(letter).strip().upper()
    if not key or not key.isalpha():
        raise ContractError(f"invalid column letter: {letter!r}")
    cached = _COLUMN_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    index = 0
    for char in key:
        index = index * 26 + (ord(char) - ord("A") + 1)
    _COLUMN_INDEX_CACHE[key] = index
    return index


def column_letter(index: int) -> str:
    """Return the Excel column letter of a 1-based worksheet index."""

    if index < 1:
        raise ContractError(f"invalid column index: {index!r}")
    letters = []
    value = int(index)
    while value:
        value, remainder = divmod(value - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def resolve_column_map(column_map: Mapping[str, Any] | None) -> dict[str, str]:
    """Merge a caller-provided mapping over :data:`DEFAULT_COLUMN_MAP`."""

    resolved = dict(DEFAULT_COLUMN_MAP)
    if column_map:
        for logical, letter in column_map.items():
            key = str(logical).strip()
            if not key:
                raise ContractError("column_map keys must be non-empty logical field names")
            resolved[key] = str(letter).strip().upper()
    for field_name in REQUIRED_FIELDS:
        if field_name not in resolved:
            raise ContractError(f"column_map is missing required field {field_name!r}")
    for logical, letter in resolved.items():
        column_index(letter)
        _ = logical
    return resolved


@dataclass(frozen=True)
class SourceCell:
    """One resolved workbook cell with its provenance."""

    field: str
    row: int
    column: int
    cell_row: int
    cell_col: int
    anchor_row: int
    anchor_col: int
    value: Any
    cell_value: Any
    number_format: str
    merged_range: str | None

    @property
    def source_cell(self) -> str:
        return f"{column_letter(self.anchor_col)}{self.anchor_row}"

    @property
    def is_merged(self) -> bool:
        return self.merged_range is not None

    @property
    def is_merge_anchor(self) -> bool:
        return self.is_merged and (self.cell_row == self.anchor_row and self.cell_col == self.anchor_col)


@dataclass
class WorkbookRow:
    """One data row of the source worksheet."""

    source_row: int
    cells: dict[str, SourceCell] = field(default_factory=dict)

    def value(self, field_name: str) -> Any:
        cell = self.cells.get(field_name)
        return None if cell is None else cell.value

    def cell(self, field_name: str) -> SourceCell | None:
        return self.cells.get(field_name)


@dataclass
class WorkbookTable:
    """The parsed, merged-region-expanded view of one worksheet."""

    path: Path
    sha256: str
    byte_size: int
    sheet: str
    header_row: int
    column_map: dict[str, str]
    headers: dict[str, Any]
    rows: list[WorkbookRow]
    merged_ranges: list[dict[str, Any]]
    max_row: int
    max_col: int
    header_check: dict[str, Any] = field(default_factory=dict)

    def values(self, field_name: str) -> list[Any]:
        return [row.value(field_name) for row in self.rows]

    def row_numbers(self) -> list[int]:
        return [row.source_row for row in self.rows]

    def by_row(self) -> dict[int, WorkbookRow]:
        return {row.source_row: row for row in self.rows}


def _merged_lookup(sheet: Any) -> dict[tuple[int, int], tuple[str, int, int, Any, str]]:
    """Return ``(row, col) -> (range, anchor_row, anchor_col, anchor_value, fmt)``."""

    lookup: dict[tuple[int, int], tuple[str, int, int, Any, str]] = {}
    for region in sorted(sheet.merged_cells.ranges, key=str):
        anchor = sheet.cell(region.min_row, region.min_col)
        entry = (
            str(region),
            region.min_row,
            region.min_col,
            anchor.value,
            anchor.number_format or "General",
        )
        for row in range(region.min_row, region.max_row + 1):
            for col in range(region.min_col, region.max_col + 1):
                lookup[(row, col)] = entry
    return lookup


def _resolve_cell(
    sheet: Any,
    merged: Mapping[tuple[int, int], tuple[str, int, int, Any, str]],
    *,
    row: int,
    col: int,
    field_name: str,
) -> SourceCell:
    cell = sheet.cell(row, col)
    info = merged.get((row, col))
    if info is None:
        number_format = cell.number_format or "General"
        return SourceCell(
            field=field_name,
            row=row,
            column=col,
            cell_row=row,
            cell_col=col,
            anchor_row=row,
            anchor_col=col,
            value=cell.value,
            cell_value=cell.value,
            number_format=number_format,
            merged_range=None,
        )
    merged_range, anchor_row, anchor_col, anchor_value, number_format = info
    return SourceCell(
        field=field_name,
        row=anchor_row,
        column=anchor_col,
        cell_row=row,
        cell_col=col,
        anchor_row=anchor_row,
        anchor_col=anchor_col,
        value=anchor_value,
        cell_value=cell.value,
        number_format=number_format,
        merged_range=merged_range,
    )


def _header_check(headers: dict[str, Any], column_map: Mapping[str, str], *, enabled: bool) -> dict[str, Any]:
    check: dict[str, Any] = {"enabled": enabled, "ok": True, "mismatches": []}
    if not enabled:
        return check
    for logical, expected in EXPECTED_HEADERS.items():
        letter = column_map.get(logical)
        if letter is None:
            check["ok"] = False
            check["mismatches"].append({"field": logical, "expected": expected, "actual": None})
            continue
        actual = headers.get(letter)
        if actual is None or str(actual).strip() != expected:
            check["ok"] = False
            check["mismatches"].append({"field": logical, "expected": expected, "actual": actual})
    return check


def read_workbook(
    workbook: Path | str,
    *,
    sheet: str = "Sheet1",
    header_row: int = 2,
    column_map: Mapping[str, Any] | None = None,
    strict_headers: bool | None = None,
) -> WorkbookTable:
    """Read one source worksheet with explicit merged-region expansion.

    ``strict_headers`` defaults to ``True`` when the default column mapping is
    used and to ``False`` when the caller supplies an explicit mapping.
    """

    from openpyxl import load_workbook

    path = Path(workbook)
    if not path.is_file():
        raise ContractError(f"workbook not found: {path}")
    if header_row < 1:
        raise ContractError(f"header_row must be >= 1, got {header_row!r}")
    resolved_map = resolve_column_map(column_map)
    enabled = (column_map is None) if strict_headers is None else bool(strict_headers)

    try:
        book = load_workbook(filename=str(path), data_only=True)
    except Exception as exc:  # pragma: no cover - openpyxl error surface
        raise ContractError(f"cannot open workbook {path}: {exc}") from exc
    try:
        if sheet not in book.sheetnames:
            raise ContractError(f"worksheet {sheet!r} not found; available: {book.sheetnames}")
        worksheet = book[sheet]
        headers: dict[str, Any] = {}
        max_col = max(int(worksheet.max_column or 0), max(column_index(letter) for letter in resolved_map.values()))
        for index in range(1, max_col + 1):
            headers[column_letter(index)] = worksheet.cell(header_row, index).value
        header_check = _header_check(headers, resolved_map, enabled=enabled)
        if enabled and not header_check["ok"]:
            raise ContractError(f"workbook header does not match the import contract: {header_check['mismatches']}")

        merged = _merged_lookup(worksheet)
        merged_ranges = [
            {
                "range": str(region),
                "min_row": region.min_row,
                "max_row": region.max_row,
                "min_col": region.min_col,
                "max_col": region.max_col,
                "anchor": f"{column_letter(region.min_col)}{region.min_row}",
            }
            for region in sorted(worksheet.merged_cells.ranges, key=str)
        ]

        rows: list[WorkbookRow] = []
        max_row = int(worksheet.max_row or header_row)
        for source_row in range(header_row + 1, max_row + 1):
            cells: dict[str, SourceCell] = {}
            any_value = False
            for logical, letter in resolved_map.items():
                col = column_index(letter)
                resolved = _resolve_cell(worksheet, merged, row=source_row, col=col, field_name=logical)
                cells[logical] = resolved
                if resolved.value is not None:
                    any_value = True
            if not any_value:
                continue
            rows.append(WorkbookRow(source_row=source_row, cells=cells))
    finally:
        book.close()

    table = WorkbookTable(
        path=path,
        sha256=sha256_file(path),
        byte_size=path.stat().st_size,
        sheet=sheet,
        header_row=header_row,
        column_map=resolved_map,
        headers=headers,
        rows=rows,
        merged_ranges=merged_ranges,
        max_row=max_row,
        max_col=max_col,
        header_check=header_check,
    )
    logger.info(
        "read workbook %s sheet=%s header_row=%d rows=%d merged_regions=%d sha256=%s",
        path.name,
        sheet,
        header_row,
        len(table.rows),
        len(table.merged_ranges),
        table.sha256[:12],
    )
    return table


def iter_values(table: WorkbookTable) -> Iterator[dict[str, Any]]:
    """Yield one ``{logical_field: resolved_value}`` dict per data row."""

    for row in table.rows:
        yield {logical: row.value(logical) for logical in table.column_map}


def provenance_payload(table: WorkbookTable) -> dict[str, Any]:
    """Return a data-free provenance summary for the import artifacts.

    Deliberately excludes all cell values (SMILES, DOI, yields) so the payload
    can be written next to the run without duplicating source data.
    """

    from rph_core.v5.contracts import utc_now_iso

    return {
        "schema_version": "workbook_import.v1",
        "created_utc": utc_now_iso(),
        "source": {
            "file_name": table.path.name,
            "sha256": table.sha256,
            "byte_size": table.byte_size,
        },
        "sheet": table.sheet,
        "header_row": table.header_row,
        "header_check": table.header_check,
        "column_map": dict(table.column_map),
        "dimensions": {
            "max_row": table.max_row,
            "max_col": table.max_col,
            "data_rows": len(table.rows),
        },
        "merged_regions": table.merged_ranges,
        "merged_region_count": len(table.merged_ranges),
        "notes": [
            "merged regions are expanded from their Excel anchor; non-anchor cells keep cell_value=None",
            "row numbers are the absolute Excel rows; unnumbered rows never inherit the previous experiment id",
        ],
    }


__all__ = [
    "DEFAULT_COLUMN_MAP",
    "EXPECTED_HEADERS",
    "REQUIRED_FIELDS",
    "SourceCell",
    "WorkbookRow",
    "WorkbookTable",
    "column_index",
    "column_letter",
    "iter_values",
    "provenance_payload",
    "read_workbook",
    "resolve_column_map",
]
