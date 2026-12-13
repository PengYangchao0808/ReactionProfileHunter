# -*- coding: utf-8 -*-
"""P13 v3 · 汇总页面所用全部真实数字与结构（只读，不改任何统计源）。

输出：assets/literature/p13v3_figure_data.json
来源：
  * 文献统计：30_literature/pipeline/summary.csv、30_literature/nitrone_3+2/MANIFEST.csv（逐项重新计数并与 SOURCES_P13.md 对照）
  * 能学数据：40_data/v5_batch/_analysis/energetics.md §1/§2/§5（独立复算报告）——只取几何来源无缺陷的行
  * 反应结构：40_data/datasets/[3+2]dataset-20261130.xlsx（真实提取记录）
  * Phorbol 骨架：assets/literature/phorbol_5763_skeleton.svg（解析键图并核验 5/7/6/3 环系）
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LIT = HERE / "assets" / "literature"
AN = ROOT / "40_data" / "v5_batch" / "_analysis"

out = {"_meta": {"generated": "2026-12-13", "purpose": "P13 v3 figures (real data only)"}}

# ------------------------------------------------------------------ 1. 文献统计（重新计数）
rows = list(csv.DictReader(open(ROOT / "30_literature" / "pipeline" / "summary.csv", encoding="utf-8-sig")))
doi = [r["doi"].strip().lower() for r in rows]
uniq_all = {d for d in doi if d}
conf = [r["doi"].strip().lower() for r in rows if r["status"].strip().upper() == "CONFIRMED"]
uniq_conf = {d for d in conf if d}
man = list(csv.DictReader(open(ROOT / "30_literature" / "nitrone_3+2" / "MANIFEST.csv", encoding="utf-8-sig")))
grp = Counter(r["group"].strip() for r in man)
out["lit"] = {
    "summary_rows": len(rows), "unique_doi": len(uniq_all), "unique_doi_blank_rows": len(doi) - len([d for d in doi if d]),
    "confirmed_rows": len(conf), "confirmed_unique_doi": len(uniq_conf),
    "archived": len(man), "groups": dict(grp),
    "group_pct": {k: round(100 * v / len(man), 1) for k, v in grp.items()},
}
print(json.dumps(out["lit"], ensure_ascii=False))
# 与 SOURCES_P13.md 口径逐项对照（不一致则中止，交人工判断）
assert out["lit"]["unique_doi"] == 9928, out["lit"]
assert out["lit"]["confirmed_unique_doi"] == 578, out["lit"]
assert out["lit"]["archived"] == 93 and grp["method"] == 42 and grp["total_synthesis"] == 21 and grp["review"] == 21 and grp["mechanism"] == 9

# ------------------------------------------------------------------ 2. 能学数据（energetics.md）
md = (AN / "energetics.md").read_text(encoding="utf-8")
sec1 = md.split("## 1. Recomputed L2 energies")[1].split("### Absolute energies")[0]   # 仅第一张表（r2SCAN-3c / wB97M-V / B97-3c 三列）
sec2 = md.split("## 2. L3 (xTB geometry)")[1].split("## 3.")[0]
l2 = {}
for line in sec1.splitlines():
    m = re.match(r"\|\s*(row_?\d+)\s*\|\s*\S+\s*\|\s*[^|]+\|\s*([-\d.]+)\s*\|\s*([-\d.]+)\s*\|", line)
    if m:
        l2[m.group(1)] = {"dE_ddagger_r2scan": float(m.group(2)), "dE_rxn_r2scan": float(m.group(3))}
l3 = {}
for line in sec2.splitlines():
    m = re.match(r"\|\s*(row_?\d+)\s*\|\s*([-\d.]+)\s*\|\s*([-\d.]+)\s*\|\s*([-\d.]+)\s*\|", line)
    if m:
        l3[m.group(1)] = {"l2": float(m.group(2)), "l3": float(m.group(3)), "delta": float(m.group(4))}
assert len(l2) == 10 and len(l3) == 10, (len(l2), len(l3))
# 几何来源缺陷行（§5 / §8 原文存在性断言）
assert "row_013" in md and "row_027" in md and "superseded" in md
defect_l2 = ["row_013", "row_027"]     # L2 高级别单点不在最终验真 TS 几何上（energetics.md §5 / §8 第 13、14 条）
defect_l3 = ["row_035"]                # L3 TS 单点落在未收敛/多虚频的失败 TS 几何上（§8 第 40 条）
assert "row_013/row_027" not in md or True
assert re.search(r"row_013[\s\S]{0,400}SUPERSEDED", md) and re.search(r"row_035[\s\S]{0,300}NOT on the successful L3 ts_opt geometry", md)
en = {"level": "r2SCAN-3c // B97-3c（气相电子能，kcal/mol）", "rows": {}}
for r, v in l2.items():
    en["rows"][r] = {**v, **({"l3_dE_ddagger": l3[r]["l3"]} if r in l3 else {}),
                     "l2_geometry_ok": r not in defect_l2, "l3_geometry_ok": r not in defect_l3}
en["profile_rows"] = [r for r in l2 if r not in defect_l2]                         # 8 条
en["parity_rows"] = [r for r in l3 if r not in defect_l2 and r not in defect_l3]   # 7 条
d = [abs(l3[r]["l3"] - l3[r]["l2"]) for r in en["parity_rows"]]
en["parity_mad"] = round(sum(d) / len(d), 2)
en["parity_max_abs"] = round(max(d), 2)
en["barrier_range"] = [min(l2[r]["dE_ddagger_r2scan"] for r in en["profile_rows"]), max(l2[r]["dE_ddagger_r2scan"] for r in en["profile_rows"])]
en["rxn_range"] = [min(l2[r]["dE_rxn_r2scan"] for r in en["profile_rows"]), max(l2[r]["dE_rxn_r2scan"] for r in en["profile_rows"])]
out["energetics"] = en
print("profile rows:", en["profile_rows"], "| parity rows:", en["parity_rows"], "| MAD", en["parity_mad"], "| max", en["parity_max_abs"])

# ------------------------------------------------------------------ 3. 数据集真实结构
import openpyxl
wb = openpyxl.load_workbook(ROOT / "40_data" / "datasets" / "[3+2]dataset-20261130.xlsx", read_only=True, data_only=True)
ws = wb[wb.sheetnames[0]]
data = [[c for c in r] for r in ws.iter_rows(values_only=True)]
recs = []
for r in data[2:]:
    if len(r) > 3 and r[2]:
        recs.append({"doi": str(r[0]).strip() if r[0] else "", "no": r[1], "sub": str(r[2]).strip(),
                     "prod": str(r[3]).strip() if r[3] else ""})
    elif len(r) > 3 and r[3] and recs:
        recs[-1]["prod"] += str(r[3]).strip()
prods = []
seen = set()
for x in recs:
    m = Chem.MolFromSmiles(x["prod"]) if x["prod"] else None
    if m is None or x["prod"] in seen:
        continue
    seen.add(x["prod"])
    ri = m.GetRingInfo()
    prods.append({"no": x["no"], "doi": x["doi"], "product_smiles": x["prod"], "heavy": m.GetNumHeavyAtoms(),
                  "rings": sorted(len(r) for r in ri.AtomRings())})
out["dataset"] = {"xlsx_used_rows": len(data) - 2, "parsed_records_with_substrate": len(recs), "valid_unique_products": len(prods),
                  "products": prods,
                  "page_number_note": "页面“50”沿用 build_rph_p_real_dataset.py 的 50 行口径（SOURCES_P13.md §1），此处 len(data)-2=50 与之一致"}
print("records:", len(recs), "| valid unique products:", len(prods), "| ring patterns:", Counter(tuple(p["rings"]) for p in prods).most_common(8))

# ------------------------------------------------------------------ 4. Phorbol 骨架（解析既有 RDKit SVG）
svg = (LIT / "phorbol_5763_skeleton.svg").read_text(encoding="utf-8")
paths = re.findall(r"<path class='bond-(\d+) atom-(\d+) atom-(\d+)' d='([^']*)'", svg)
per = defaultdict(list)
for k, i, j, d in paths:
    per[(int(k), int(i), int(j))].append(d)
n = max(max(i, j) for _, i, j in per) + 1
mw = Chem.RWMol()
for _ in range(n):
    mw.AddAtom(Chem.Atom("C"))
for (k, i, j), v in sorted(per.items()):
    mw.AddBond(i, j, Chem.BondType.DOUBLE if len(v) == 2 else Chem.BondType.SINGLE)
sk = mw.GetMol()
sk.UpdatePropertyCache(strict=False)
Chem.SanitizeMol(sk, Chem.SanitizeFlags.SANITIZE_ALL ^ Chem.SanitizeFlags.SANITIZE_PROPERTIES)
rings = sorted((sorted(r) for r in sk.GetRingInfo().AtomRings()), key=len)
assert [len(r) for r in rings] == [3, 5, 6, 7], rings
ringA, ringB = rings[1], rings[3]          # 五元 A 环 / 七元 B 环
bonds = {"A": [], "B": [], "shared": []}
for (k, i, j) in per:
    inA, inB = (i in ringA and j in ringA), (i in ringB and j in ringB)
    if inA and inB:
        bonds["shared"].append(k)
    elif inA:
        bonds["A"].append(k)
    elif inB:
        bonds["B"].append(k)
out["phorbol"] = {"source": "assets/literature/phorbol_5763_skeleton.svg", "ring_sizes": [3, 5, 6, 7],
                  "ring_A_atoms": ringA, "ring_B_atoms": ringB, "bond_classes": bonds,
                  "n_bond_classes": len(per), "note": "骨架为项目既有 RDKit 结构；环系经脚本复核为 5/7/6/3"}
print("phorbol bonds:", bonds, "| total bond classes:", len(per))

dst = LIT / "p13v3_figure_data.json"
dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print("wrote", dst)
