#!/usr/bin/env python3
"""Audit a V5 source workbook against the plan-appendix core counts.

Local-only helper for the T workstream: the real workbook is unpublished
research data, so its audit products go to ``.v5_local/`` (gitignored) and
nothing here is imported by tests.

Usage (from the repository root)::

    .\\.venv\\Scripts\\python.exe scripts/v5/audit_workbook.py "path\\to\\workbook.xlsx"
    .\\.venv\\Scripts\\python.exe scripts/v5/audit_workbook.py "path\\to\\workbook.xlsx" --out .v5_local/audit --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rph_core.v5.contracts import ContractError  # noqa: E402
from rph_ml.audit import audit_workbook, format_audit_summary, write_audit  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit a V5 source workbook (local-only products)")
    parser.add_argument("workbook", help="path to the .xlsx workbook")
    parser.add_argument("--out", default=".v5_local/audit", help="output directory for the audit JSON")
    parser.add_argument("--sheet", default="Sheet1")
    parser.add_argument("--header-row", type=int, default=2)
    parser.add_argument("--json", action="store_true", help="print the full audit payload as JSON")
    parser.add_argument("--quiet", action="store_true", help="write the report without printing a summary")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = audit_workbook(Path(args.workbook), sheet=args.sheet, header_row=args.header_row)
    except ContractError as exc:
        print(f"contract error: {exc}", file=sys.stderr)
        return 2
    path = write_audit(report, Path(args.out))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    elif not args.quiet:
        print(format_audit_summary(report))
        print(f"report            : {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
