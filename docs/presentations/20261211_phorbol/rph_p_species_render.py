"""Render the real RPH-P species for record real_nitrone_001 with RDKit.

Every SMILES comes from the compiler output (core_graph.json of
``rph_core.v5.mechanism.minimal.api.run_record`` in predict mode). Nothing is invented.
Writes SVG (+ optional PNG previews) and a provenance JSON into the deck assets dir.

usage: python render_rphp_species.py <run_predict_dir> <assets_out_dir> [preview_dir]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D

RUN = Path(sys.argv[1])
OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
PREVIEW = Path(sys.argv[3]) if len(sys.argv) > 3 else None
if PREVIEW: PREVIEW.mkdir(parents=True, exist_ok=True)

cg = json.loads((RUN / "core_graph.json").read_text(encoding="utf-8"))
steps, pathways = cg["steps"], cg["pathways"]
act = next(s for s in cg["species"] if s["role"] == "active_species")
prods = [s for s in cg["species"] if s["role"] == "product"]
regio_of = {p["product_species_id"]: p["regio_id"] for p in pathways}

INK = "#1b3a4b"; BG = "#fbfaf7"
TEAL = (0.11, 0.46, 0.43); BLUE = (0.11, 0.31, 0.85); PURPLE = (0.43, 0.16, 0.85); CLAY = (0.71, 0.32, 0.21)
TEAL_HEX, PURPLE_HEX, BLUE_HEX, CLAY_HEX = "#0f766e", "#6d28d9", "#1d4ed8", "#b45309"


def rgb(h):
    h = h.lstrip("#"); return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def draw(mol, w, h, bond_len, hl_atoms=(), hl_atom_colors=None, hl_bonds=(), bond_colors=None, hl_radius=0.30, overlay=None, png=None):
    mol = Chem.Mol(mol)
    rdDepictor.SetPreferCoordGen(True); rdDepictor.Compute2DCoords(mol)
    ink = rgb(INK)
    svg_text = ""
    for kind in ("cairo", "svg"):          # cairo preview first (no overlay), then svg (+overlay)
        if kind == "cairo" and png is None:
            continue
        d = rdMolDraw2D.MolDraw2DSVG(w, h) if kind == "svg" else rdMolDraw2D.MolDraw2DCairo(w, h)
        o = d.drawOptions()
        o.bondLineWidth = 2.2; o.fixedBondLength = bond_len; o.padding = 0.05
        o.setBackgroundColour(rgb(BG)); o.useBWAtomPalette(); o.setAtomPalette({6: ink, 7: ink, 8: ink})
        o.baseFontSize = 0.6; o.minFontSize = 11
        rdMolDraw2D.PrepareAndDrawMolecule(
            d, mol,
            highlightAtoms=list(hl_atoms), highlightAtomColors=hl_atom_colors or {},
            highlightBonds=list(hl_bonds), highlightBondColors=bond_colors or {},
            highlightAtomRadii={i: hl_radius for i in hl_atoms},
        )
        if overlay and kind == "svg":
            pts = {i: d.GetDrawCoords(i) for i in overlay["atoms"]}
            lines = []
            for (a, b, color, dash, label) in overlay["edges"]:
                pa, pb = pts[a], pts[b]
                dx, dy = pb.x - pa.x, pb.y - pa.y; L = (dx * dx + dy * dy) ** 0.5 or 1
                sx, sy = pa.x + dx / L * 14, pa.y + dy / L * 14
                ex, ey = pb.x - dx / L * 14, pb.y - dy / L * 14
                dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
                lines.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" stroke="{color}" stroke-width="2.8"{dash_attr} stroke-linecap="round" opacity="0.92"/>')
                if label:
                    mx, my = (sx + ex) / 2, (sy + ey) / 2
                    lines.append(f'<text x="{mx:.1f}" y="{my - 7:.1f}" font-family="Arial" font-size="13" font-weight="700" fill="{color}" text-anchor="middle">{label}</text>')
            d.FinishDrawing()
            svg_text = d.GetDrawingText().replace("</svg>", "".join(lines) + "</svg>")
            continue
        d.FinishDrawing()
        if kind == "svg":
            svg_text = d.GetDrawingText()
        else:
            png.write_bytes(d.GetDrawingText())
    return svg_text


m = Chem.MolFromSmiles(act["smiles"])
chg = {int(c["atom"].split(":")[1]) for st in steps for c in st["charge_changes"]}
N_idx = next(i for i in chg if m.GetAtomWithIdx(i).GetSymbol() == "N")
O_idx = next(i for i in chg if m.GetAtomWithIdx(i).GetSymbol() == "O")
Calpha_idx = next(n.GetIdx() for n in m.GetAtomWithIdx(N_idx).GetNeighbors() if m.GetBondBetweenAtoms(N_idx, n.GetIdx()).GetBondTypeAsDouble() == 2)
forming = sorted({int(x.split(":")[1]) for st in steps for bc in st["bond_changes"] if bc["op"] == "form" for x in (bc["a"], bc["b"])})
alkene = sorted(i for i in forming if i not in (N_idx, O_idx, Calpha_idx))
# real regio orientation per step: identity -> O-W / Ca-X ; swapped -> O-X / Ca-W  (from bond_changes)
def regio_edges(regio):
    st = next(s for s in steps if s["regio_id"] == regio)
    return [(int(bc["a"].split(":")[1]), int(bc["b"].split(":")[1])) for bc in st["bond_changes"] if bc["op"] == "form"]
ident_edges = regio_edges("identity"); swap_edges = regio_edges("swapped")
print("dipole O/N/Ca =", O_idx, N_idx, Calpha_idx, "| alkene W,X =", alkene)
print("identity forming bonds:", ident_edges, "| swapped forming bonds:", swap_edges)

# ---- active species (large, for the compilation panel) with BOTH regio orientations overlaid ----
hl_atoms = [O_idx, N_idx, Calpha_idx] + alkene
hl_colors = {O_idx: (*CLAY, 0.45), N_idx: (*TEAL, 0.45), Calpha_idx: (*TEAL, 0.45), alkene[0]: (*BLUE, 0.40), alkene[1]: (*BLUE, 0.40)}
dip = m.GetBondBetweenAtoms(N_idx, Calpha_idx).GetIdx(); alk = m.GetBondBetweenAtoms(alkene[0], alkene[1]).GetIdx()
overlay = {"atoms": forming, "edges": [(a, b, TEAL_HEX, "7 5", "") for a, b in ident_edges] + [(a, b, PURPLE_HEX, "3 5", "") for a, b in swap_edges]}
svg_act = draw(m, 1040, 420, 38, hl_atoms, hl_colors, [dip, alk], {dip: (*TEAL, 0.9), alk: (*BLUE, 0.9)}, 0.36, overlay, PREVIEW / "active.png" if PREVIEW else None)
(OUT / "rphp_real_nitrone_001_active_species.svg").write_text(svg_act, encoding="utf-8")

# ---- products: color the newly formed isoxazolidine ring bonds; light atom tint ----
meta_products = []
style = {"identity": (TEAL, TEAL_HEX, "p_identity"), "swapped": (PURPLE, PURPLE_HEX, "p_swapped")}
for prod in prods:
    regio = regio_of[prod["species_id"]]
    col, hexc, key = style[regio]
    pm = Chem.MolFromSmiles(prod["smiles"])
    ring = next((list(r) for r in pm.GetRingInfo().AtomRings() if len(r) == 5 and {"N", "O"} <= {pm.GetAtomWithIdx(i).GetSymbol() for i in r}), [])
    rb = [b.GetIdx() for b in pm.GetBonds() if b.GetBeginAtomIdx() in ring and b.GetEndAtomIdx() in ring]
    svg = draw(pm, 620, 330, 30, ring, {i: (*col, 0.26) for i in ring}, rb, {b: (*col, 0.95) for b in rb}, 0.26, None, PREVIEW / f"{key}.png" if PREVIEW else None)
    (OUT / f"rphp_real_nitrone_001_{key}.svg").write_text(svg, encoding="utf-8")
    meta_products.append({"species_id": prod["species_id"], "regio": regio, "smiles": prod["smiles"], "file": f"rphp_real_nitrone_001_{key}.svg", "ring_atoms": ring})
    print(key, regio, prod["species_id"], "ring:", ring)

meta = {
    "record_id": "real_nitrone_001", "rule": cg["rules"][0]["rule_id"], "core_graph_hash": cg["core_graph_hash"],
    "source": "rph_core.v5.mechanism.minimal.api.run_record(record, mode='predict'); record built by scripts/v5/build_rph_p_real_dataset.py from 40_data/datasets/[3+2]dataset-20261130.xlsx (DOI 10.1039/b800840j)",
    "active_species": {"species_id": act["species_id"], "smiles": act["smiles"], "file": "rphp_real_nitrone_001_active_species.svg",
                       "dipole": {"O": O_idx, "N": N_idx, "Calpha": Calpha_idx}, "dipolarophile": alkene,
                       "forming_identity": ident_edges, "forming_swapped": swap_edges},
    "products": meta_products,
    "steps": [{"step_id": s["step_id"], "pathway_id": s["pathway_id"], "regio": s["regio_id"], "face": s["stereo_id"],
               "reactants": s["reactants"], "products": s["products"], "description": s["description"],
               "bond_changes": [(bc["op"], bc["a"], bc["b"], bc["order"]) for bc in s["bond_changes"]]} for s in steps],
    "pathways": [{"path_id": p["path_id"], "kind": p["kind"], "regio": p["regio_id"], "face": p["stereo_id"], "degeneracy": p["degeneracy"],
                  "product": p["product_species_id"], "step": p["step_ids"][0]} for p in pathways],
    "coverage": cg["coverage"],
}
(OUT / "rphp_real_nitrone_001_network.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
print("wrote provenance json")


# ---- compact renders (tight bounding box) for the Petri-net places -------------------------
def draw_compact(mol, bond_len, name, hl_atoms=(), hl_atom_colors=None, hl_bonds=(), bond_colors=None, hl_radius=0.30):
    mol = Chem.Mol(mol)
    rdDepictor.SetPreferCoordGen(True); rdDepictor.Compute2DCoords(mol)
    conf = mol.GetConformer()
    xs = [conf.GetAtomPosition(i).x for i in range(mol.GetNumAtoms())]; ys = [conf.GetAtomPosition(i).y for i in range(mol.GetNumAtoms())]
    w = int((max(xs) - min(xs)) * bond_len + bond_len * 2.6); h = int((max(ys) - min(ys)) * bond_len + bond_len * 2.6)
    ink = rgb(INK)
    d = rdMolDraw2D.MolDraw2DSVG(w, h)
    o = d.drawOptions()
    o.bondLineWidth = 2.2; o.fixedBondLength = bond_len; o.padding = 0.04
    o.setBackgroundColour(rgb(BG)); o.useBWAtomPalette(); o.setAtomPalette({6: ink, 7: ink, 8: ink})
    o.baseFontSize = 0.6; o.minFontSize = 12
    rdMolDraw2D.PrepareAndDrawMolecule(d, mol, highlightAtoms=list(hl_atoms), highlightAtomColors=hl_atom_colors or {},
                                       highlightBonds=list(hl_bonds), highlightBondColors=bond_colors or {},
                                       highlightAtomRadii={i: hl_radius for i in hl_atoms})
    d.FinishDrawing()
    (OUT / name).write_text(d.GetDrawingText(), encoding="utf-8")
    print("compact:", name, f"{w}x{h}")

draw_compact(m, 30, "rphp_real_nitrone_001_active_species_compact.svg", hl_atoms, hl_colors, [dip, alk], {dip: (*TEAL, 0.9), alk: (*BLUE, 0.9)}, 0.34)
for prod in prods:
    regio = regio_of[prod["species_id"]]; col, hexc, key = style[regio]
    pm = Chem.MolFromSmiles(prod["smiles"])
    ring = next((list(r) for r in pm.GetRingInfo().AtomRings() if len(r) == 5 and {"N", "O"} <= {pm.GetAtomWithIdx(i).GetSymbol() for i in r}), [])
    rb = [b.GetIdx() for b in pm.GetBonds() if b.GetBeginAtomIdx() in ring and b.GetEndAtomIdx() in ring]
    draw_compact(pm, 30, f"rphp_real_nitrone_001_{key}_compact.svg", ring, {i: (*col, 0.26) for i in ring}, rb, {b: (*col, 0.95) for b in rb}, 0.26)
