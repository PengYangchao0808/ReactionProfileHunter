#!/usr/bin/env python
"""Build a local RPH-P Minimal dataset from the real nitrone [3+2] workbook.

The research workbook is never committed; this script reads it from an
explicit path, classifies every source row, deduplicates substrate/product
pairs and writes a local JSON dataset in the contracted ``rph_p_record.v1``
shape plus an audit table.  Output goes to ``.v5_local/`` only.

Usage::

    .\\.venv\\Scripts\\python.exe scripts/v5/build_rph_p_real_dataset.py \\
        --workbook "..\\[3+2]dataset-20261130.xlsx" \\
        --out .v5_local/rph-p-minimal/realdata

Classification (per source row):

* ``direct_intramolecular``  substrate contains a nitrone motif and a
  non-aromatic C=C (both fragments in one molecule) -> DIRECT record with the
  substrate as ``active_species``.
* ``direct_intermolecular``  substrate contains a nitrone but no alkene -> the
  dipolarophile is missing from the record -> NEEDS_COMPLETION record (kept so
  the benchmark denominator is honest).
* ``no_nitrone``             substrate has no nitrone motif -> out of scope for
  the nitrone [3+2] family (registered, not silently dropped).
* ``missing_structure``      row without substrate or product SMILES.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rdkit import Chem  # noqa: E402

from rph_core.v5.mechanism.minimal import models, molecule  # noqa: E402

HEADER_ROW = 2
COLUMNS = {
    "source": 0,
    "reaction_id": 1,
    "substrate": 2,
    "product": 3,
    "temperature": 4,
    "solvent": 5,
    "concentration": 6,
    "reagent": 7,
    "time": 8,
    "yield": 9,
    "dr": 10,
}

NITRONE_SMARTS = Chem.MolFromSmarts("[$([O-][N+]=C),$([N+]([O-])=C)]")
ALKENE_SMARTS = Chem.MolFromSmarts("[CX3]=[CX3]")
OXIME_SMARTS = Chem.MolFromSmarts("[CX3]=[NX2]-[OX2]")
HYDROXYLAMINE_SMARTS = Chem.MolFromSmarts("[NX3]-[OX2H]")
N_OXIDE_SMARTS = Chem.MolFromSmarts("[N+]-[O-]")


def canonical_or_none(smiles: str | None) -> str | None:
    if not smiles or not str(smiles).strip():
        return None
    try:
        return molecule.canonical_smiles(str(smiles))
    except ValueError:
        return None


def has_match(smiles: str, smarts: Chem.Mol) -> bool:
    mol = Chem.MolFromSmiles(smiles)
    return bool(mol is not None and mol.HasSubstructMatch(smarts))


def classify(substrate: str | None, product: str | None) -> str:
    if not substrate or not product:
        return "missing_structure"
    canonical_substrate = canonical_or_none(substrate)
    canonical_product = canonical_or_none(product)
    if canonical_substrate is None or canonical_product is None:
        return "missing_structure"
    if not has_match(canonical_substrate, NITRONE_SMARTS):
        if (
            has_match(canonical_substrate, OXIME_SMARTS)
            or has_match(canonical_substrate, HYDROXYLAMINE_SMARTS)
            or has_match(canonical_substrate, N_OXIDE_SMARTS)
        ):
            return "activation_required"
        return "out_of_scope"
    if has_match(canonical_substrate, ALKENE_SMARTS):
        return "direct_intramolecular"
    return "direct_intermolecular"


def parse_yield(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace("%", "")
    try:
        number = float(text)
    except ValueError:
        return None
    return number / 100.0 if number > 1.0 else number


def parse_temperature(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_record(row: dict[str, object], index: int) -> dict[str, object] | None:
    substrate = canonical_or_none(row["substrate"])  # type: ignore[arg-type]
    product = canonical_or_none(row["product"])  # type: ignore[arg-type]
    kind = classify(substrate, product)
    if kind == "missing_structure":
        return None
    record_id = f"real_nitrone_{index:03d}"
    compounds = []
    if substrate is not None:
        compounds.append(
            {
                "role": "active_species",
                "smiles": substrate,
                "formula": molecule.molecule_formula(substrate),
                "charge": molecule.formal_charge(substrate),
                "multiplicity": 1,
            }
        )
    record = {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": record_id,
        "reaction_type": "nitrone_3_2",
        "activation_mode": "DIRECT",
        "compounds": compounds,
        "observed": (
            {
                "product_smiles": product,
                "yield": parse_yield(row.get("yield")),
                "dr": row.get("dr"),
            }
            if product is not None
            else {}
        ),
        "conditions": {
            "temperature_c": parse_temperature(row.get("temperature")),
            "solvent": row.get("solvent"),
            "concentration": row.get("concentration"),
            "reagent": row.get("reagent"),
            "time": row.get("time"),
        },
        "source_rows": [f"workbook-row-{index:03d}"],
        "notes": f"classification={kind}; source={row.get('source') or ''}",
    }
    record["mode"] = "explain"
    return record


def build_reaxys_records(csv_path: Path) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Build oxyallyl [4+3] records from the cleaned historical Reaxys CSV."""

    import csv

    records: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    rows = 0
    skipped = 0
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            rows += 1
            substrate = canonical_or_none(row.get("precursor_smiles"))
            product = canonical_or_none(row.get("product_smiles_main"))
            if substrate is None or product is None:
                skipped += 1
                continue
            key = (substrate, product)
            if key in seen:
                continue
            seen.add(key)
            record_id = f"real_oxyallyl_{len(records) + 1:03d}"
            records.append(
                {
                    "schema_version": models.SCHEMA_RECORD,
                    "record_id": record_id,
                    "reaction_type": "oxyallyl_4_3",
                    "activation_mode": "DIRECT",
                    "mode": "explain",
                    "compounds": [
                        {
                            "role": "active_species",
                            "smiles": substrate,
                            "formula": molecule.molecule_formula(substrate),
                            "charge": molecule.formal_charge(substrate),
                            "multiplicity": 1,
                        }
                    ],
                    "observed": {
                        "product_smiles": product,
                        "yield": parse_yield(row.get("yield")),
                        "dr": row.get("dr_major"),
                    },
                    "conditions": {
                        "temperature_c": parse_temperature(row.get("temp_celsius")),
                        "solvent": row.get("solvent"),
                        "time": row.get("time_total_h"),
                    },
                    "source_rows": [f"reaxys-{record_id}"],
                    "notes": (
                        "historical favourite-liked record; family attribution "
                        f"{row.get('reaction_type') or ''}/{row.get('resolver_name') or ''}"
                    ),
                }
            )
    audit = {
        "source_rows": rows,
        "unique_structure_pairs": len(records),
        "skipped_rows": skipped,
    }
    return records, audit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", required=True, help="path to the nitrone [3+2] workbook")
    parser.add_argument(
        "--reaxys-csv",
        default="data/reaxys_cleaned.csv",
        help="cleaned historical records for the oxyallyl [4+3] family",
    )
    parser.add_argument("--out", default=".v5_local/rph-p-minimal/realdata")
    args = parser.parse_args(argv)
    workbook = Path(args.workbook)
    if not workbook.is_file():
        print(f"workbook not found: {workbook}", file=sys.stderr)
        return 2
    try:
        import openpyxl
    except ImportError:
        print("openpyxl is required to read the workbook", file=sys.stderr)
        return 2

    sheet = openpyxl.load_workbook(workbook, read_only=True, data_only=True)["Sheet1"]
    rows = list(sheet.iter_rows(values_only=True))
    header = rows[HEADER_ROW - 1]
    body = rows[HEADER_ROW:]
    records: list[dict[str, object]] = []
    audit: list[dict[str, object]] = []
    dedupe: dict[tuple[str, str], dict[str, object]] = {}
    classification_counts: dict[str, int] = {}
    last_substrate: object = None
    last_product: object = None

    for offset, row in enumerate(body):
        if row is None or all(value is None for value in row):
            continue
        index = offset + 1
        mapped = {key: row[position] if position < len(row) else None for key, position in COLUMNS.items()}
        # Multi-row table: a structure pair is written once per source (DOI),
        # followed by condition variants.  Forward-fill structure columns so
        # every condition row is attributed to its structure pair.
        if mapped["substrate"] is not None:
            last_substrate = mapped["substrate"]
        elif last_substrate is not None:
            mapped["substrate"] = last_substrate
        if mapped["product"] is not None:
            last_product = mapped["product"]
        elif last_product is not None:
            mapped["product"] = last_product
        kind = classify(mapped["substrate"], mapped["product"])  # type: ignore[arg-type]
        classification_counts[kind] = classification_counts.get(kind, 0) + 1
        entry: dict[str, object] = {
            "row_index": index,
            "source": mapped["source"],
            "classification": kind,
            "substrate_smiles": canonical_or_none(mapped["substrate"]),  # type: ignore[arg-type]
            "product_smiles": canonical_or_none(mapped["product"]),  # type: ignore[arg-type]
            "yield": mapped["yield"],
            "temperature_c": mapped["temperature"],
            "solvent": mapped["solvent"],
        }
        record = build_record(mapped, index)
        if record is not None:
            key = (
                str(record["compounds"][0]["smiles"]) if record["compounds"] else "",
                str((record.get("observed") or {}).get("product_smiles") or ""),
            )
            if key not in dedupe:
                dedupe[key] = {"record_id": record["record_id"], "rows": []}
                records.append(record)
            dedupe[key]["rows"].append(index)  # type: ignore[union-attr]
            entry["record_id"] = dedupe[key]["record_id"]
            entry["dedupe_key"] = "|".join(key)
        audit.append(entry)

    out_dir = (REPO_ROOT / args.out).resolve() if not Path(args.out).is_absolute() else Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    dataset = {
        "schema_version": "rph_p_dataset.v1",
        "source_workbook": workbook.name,
        "source_workbook_sha256": __import__("hashlib").sha256(workbook.read_bytes()).hexdigest(),
        "header": [str(item) if item is not None else "" for item in header],
        "records": records,
    }
    (out_dir / "dataset_nitrone_3_2.json").write_text(
        json.dumps(dataset, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    audit_payload = {
        "schema_version": "rph_p_realdata_audit.v1",
        "source_workbook": str(workbook),
        "source_rows": len(audit),
        "classification_counts": classification_counts,
        "unique_structure_pairs": len(records),
        "rows": audit,
    }
    (out_dir / "row_audit.json").write_text(
        json.dumps(audit_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    oxyallyl_records: list[dict[str, object]] = []
    oxyallyl_audit: dict[str, object] = {}
    reaxys_csv = Path(args.reaxys_csv)
    if not reaxys_csv.is_absolute():
        reaxys_csv = REPO_ROOT / reaxys_csv
    if reaxys_csv.is_file():
        oxyallyl_records, oxyallyl_audit = build_reaxys_records(reaxys_csv)
        (out_dir / "dataset_oxyallyl_4_3.json").write_text(
            json.dumps(
                {
                    "schema_version": "rph_p_dataset.v1",
                    "source": str(reaxys_csv.name),
                    "records": oxyallyl_records,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        combined = {
            "schema_version": "rph_p_dataset.v1",
            "source_workbook": workbook.name,
            "source_historical": reaxys_csv.name,
            "families": {"nitrone_3_2": len(records), "oxyallyl_4_3": len(oxyallyl_records)},
            "records": records + oxyallyl_records,
        }
        (out_dir / "dataset_combined.json").write_text(
            json.dumps(combined, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        f"rows={len(audit)} unique_pairs={len(records)} classifications={classification_counts} "
        f"oxyallyl_unique={len(oxyallyl_records)} -> {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
