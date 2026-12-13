# -*- coding: utf-8 -*-
"""P13 v3 · 四张大型科学图 + 右下「倒金字塔 + 真实结构」SVG（全部取自项目真实数据与真实结构）。

用法：python _p13v3_figs.py      （依赖 _p13v3_extract.py 的输出 p13v3_figure_data.json）
输出：assets/literature/p13v3_svgs.json
真实性：
  * 图 01：8 条几何来源无缺陷的 [3+2] 实测反应能垒/反应能（r2SCAN-3c//B97-3c），R/TS/P 三点为实测值，曲线为连线
  * 图 02：数据集真实提取产物（RDKit 由真实 SMILES 渲染）
  * 图 03：7 条验真反应 xTB(L3) 与 DFT(L2) 能垒对照，MAD / 最大偏差为实测
  * 图 04 与右下：real_nitrone_001 真实底物/产物（DOI 10.1039/b800840j）+ 既有 Phorbol 5/7/6/3 骨架
  * 不绘制任何尚不存在的 Phorbol 环化前体结构（工作区内无该素材，页面如实标注“前体设计中”）
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from rdkit import Chem
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D

HERE = Path(__file__).resolve().parent
LIT = HERE / "assets" / "literature"
D = json.loads((LIT / "p13v3_figure_data.json").read_text(encoding="utf-8"))

INK, TEAL, TEAL_DK = "#142F39", "#0F766E", "#0B5F58"
BLUE, INDIGO, AMBER = "#2563EB", "#3B5FA3", "#B45309"
PURPLE, PURPLE_BG, AMBER_BG = "#6D28D9", "#F3EEFC", "#FDF1DF"
BORDER, MUTE, WHITE, BLACK = "#CBDDD9", "#4B5F6B", "#FFFFFF", "#1A1A1A"
FONT = "'Microsoft YaHei','Noto Sans SC','PingFang SC','Segoe UI',sans-serif"
NUM = "Arial,'Segoe UI',sans-serif"


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def tx(x, y, s, size=18, fill=INK, weight=700, anchor="start", family=FONT, italic=False):
    st = ' font-style="italic"' if italic else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}" font-family="{family}"{st}>{esc(s)}</text>')


def rect(x, y, w, h, fill=WHITE, stroke=BORDER, rx=8, sw=1.3, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'


def ln(x1, y1, x2, y2, stroke=TEAL, sw=2.0, dash=None, op=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    o = f' opacity="{op}"' if op else ""
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{d}{o}/>'


def arrow_def(mid, color):
    return (f'<marker id="{mid}" markerWidth="8" markerHeight="8" refX="6.5" refY="4" orient="auto" '
            f'markerUnits="userSpaceOnUse"><path d="M0 0.8L7.2 4L0 7.2Z" fill="{color}"/></marker>')


def arrow(mid, x1, y1, x2, y2, color=TEAL, sw=2.2, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{sw}" stroke-linecap="round" marker-end="url(#{mid})"{d}/>'


def wrap(inner, w, h, defs=""):
    d = f"<defs>{defs}</defs>" if defs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" fill="none" font-family="{FONT}" aria-hidden="true">{d}{inner}</svg>'


def rdkit_fragment(smiles, bond_len=30, hl_atoms=(), hl_atom_colors=None, hl_bonds=(), bond_colors=None, lw=2.4, color=(0.10, 0.10, 0.10)):
    mol = Chem.MolFromSmiles(smiles)
    assert mol is not None, smiles
    rdDepictor.SetPreferCoordGen(True)
    rdDepictor.Compute2DCoords(mol)
    conf = mol.GetConformer()
    xs = [conf.GetAtomPosition(i).x for i in range(mol.GetNumAtoms())]
    ys = [conf.GetAtomPosition(i).y for i in range(mol.GetNumAtoms())]
    w = int((max(xs) - min(xs)) * bond_len + bond_len * 2.6)
    h = int((max(ys) - min(ys)) * bond_len + bond_len * 2.6)
    d = rdMolDraw2D.MolDraw2DSVG(w, h)
    o = d.drawOptions()
    o.bondLineWidth = lw
    o.fixedBondLength = bond_len
    o.padding = 0.04
    o.setBackgroundColour((1, 1, 1))
    o.useBWAtomPalette()
    o.setAtomPalette({6: color, 7: color, 8: color, 16: color})
    o.baseFontSize = 0.66
    o.minFontSize = 15
    rdMolDraw2D.PrepareAndDrawMolecule(
        d, mol, highlightAtoms=list(hl_atoms), highlightAtomColors=hl_atom_colors or {},
        highlightBonds=list(hl_bonds), highlightBondColors=bond_colors or {},
        highlightAtomRadii={i: 0.30 for i in hl_atoms})
    svg_txt = ""
    return mol, d, svg_txt, w, h


def fragment(smiles, bond_len=30, hl_atoms=(), hl_atom_colors=None, hl_bonds=(), bond_colors=None, lw=2.4, overlay=None):
    """overlay: {'atoms':[idx...], 'edges':[(a,b,color,dash,label)]} 在底物上叠画新形成的化学键（虚线）。"""
    mol, d, _, w, h = rdkit_fragment(smiles, bond_len, hl_atoms, hl_atom_colors, hl_bonds, bond_colors, lw)
    d.FinishDrawing()
    svg = d.GetDrawingText()
    vb = re.search(r"viewBox='0 0 ([\d.]+) ([\d.]+)'", svg)
    inner = svg.split("<!-- END OF HEADER -->", 1)[1].rsplit("</svg>", 1)[0]
    inner = re.sub(r"<rect[^>]*>\s*</rect>", "", inner, count=1)
    if overlay:
        lines = []
        pts = {i: d.GetDrawCoords(i) for i in overlay["atoms"]}
        for a, b, col, dash, label in overlay["edges"]:
            pa, pb = pts[a], pts[b]
            dx, dy = pb.x - pa.x, pb.y - pa.y
            L = (dx * dx + dy * dy) ** 0.5 or 1
            sx, sy = pa.x + dx / L * 15, pa.y + dy / L * 15
            ex, ey = pb.x - dx / L * 15, pb.y - dy / L * 15
            dd = f' stroke-dasharray="{dash}"' if dash else ""
            lines.append(f'<path class="new-bond" d="M{sx:.1f},{sy:.1f} L{ex:.1f},{ey:.1f}" stroke="{col}" stroke-width="4.4"{dd} stroke-linecap="round" fill="none"/>')
            if label:
                mx, my = (sx + ex) / 2, (sy + ey) / 2
                lines.append(f'<text x="{mx:.1f}" y="{my - 8:.1f}" font-size="{bond_len * 0.62:.1f}" font-weight="800" fill="{col}" text-anchor="middle" font-family="Arial,sans-serif">{label}</text>')
        inner = inner + "".join(lines)   # 新键虚线压在原有键之上
    return inner, float(vb.group(1)), float(vb.group(2))


def nest(frag, x, y, w, h):
    inner, vw, vh = frag
    return f'<svg x="{x}" y="{y}" width="{w}" height="{h}" viewBox="0 0 {vw:g} {vh:g}" preserveAspectRatio="xMidYMid meet">{inner}</svg>'


# ====================================================================== 图 01：真实能垒谱
def fig_profiles():
    en = D["energetics"]
    y = lambda e: 168.0 - (e + 32.0) * (152.0 / 74.0)
    xR, xT, xP = 84, 218, 352
    s = []
    for tick in (40, 20, 0, -20):
        yy = y(tick)
        s.append(ln(44, yy, 392, yy, "#E3ECEE" if tick else "#AFC5C9", 1, None if tick else "5 4"))
        s.append(tx(38, yy + 5, ("−" if tick < 0 else "") + str(abs(tick)), 15, MUTE, 600, "end", NUM))
    s.append(ln(44, 14, 44, 168, "#9DB3B8", 1.4))
    s.append(tx(392, 13, "kcal/mol", 14, MUTE, 600, "end", NUM))
    for r in en["profile_rows"]:
        v = en["rows"][r]
        hero = r == "row_003"
        yr, yt, yp = y(0), y(v["dE_ddagger_r2scan"]), y(v["dE_rxn_r2scan"])
        s.append(f'<path d="M46,{yr:.1f} H{xR} C{xR + 68},{yr:.1f} {xT - 68},{yt:.1f} {xT},{yt:.1f} '
                 f'C{xT + 68},{yt:.1f} {xP - 68},{yp:.1f} {xP},{yp:.1f} H392" stroke="{TEAL_DK if hero else TEAL}" '
                 f'stroke-width="{3.2 if hero else 2.2}" opacity="{1 if hero else 0.42}" stroke-linejoin="round"/>')
    for x, lab in ((xR, "R"), (xT, "TS"), (xP, "P")):
        s.append(ln(x, 168, x, 172, "#9DB3B8", 1.4))
        s.append(tx(x, 187, lab, 18, INK, 800, "middle", NUM))
    lo, hi = en["barrier_range"]
    rl, rh = en["rxn_range"]
    s.append(tx(58, 31, f"{len(en['profile_rows'])} 条验真反应", 18, INK, 800))
    s.append(tx(58, 55, f"ΔE‡ {lo:.1f}–{hi:.1f}", 17, TEAL_DK, 800, "start", NUM))
    s.append(tx(58, 78, "r2SCAN-3c", 14, MUTE, 600, "start", NUM))
    s.append(tx(58, 162, f"ΔE_rxn {rl:.0f} ~ {rh:.0f}", 16, TEAL_DK, 800, "start", NUM))
    return wrap("".join(s), 404, 199)


# ====================================================================== 图 02：已报道真实产物 → 未报道设计目标
def fig_space():
    prods = {p["no"]: p for p in D["dataset"]["products"]}
    picks = [1, 10, 29, 3]
    s = [tx(4, 18, "已报道 · 真实提取产物", 17, INK, 800)]
    for i, no in enumerate(picks):
        x, y = 4 + (i % 2) * 124, 26 + (i // 2) * 84
        s.append(rect(x, y, 118, 80, "#FBFDFD", "#E3ECEE", rx=7, sw=1))
        s.append(nest(fragment(prods[no]["product_smiles"], 30, lw=2.6)[0:1] and fragment(prods[no]["product_smiles"], 30, lw=2.6), x + 3, y + 3, 112, 74))
    s.append(arrow("p3a", 250, 110, 278, 110, PURPLE, 2.4, "5 4"))
    s.append(rect(284, 26, 116, 164, PURPLE_BG, "#A78BFA", rx=8, sw=1.5, dash="5 4"))
    s.append(tx(342, 50, "文献未报道", 17, PURPLE, 800, "middle"))
    s.append(tx(342, 77, "设计目标", 17, PURPLE, 800, "middle"))
    for i, lab in enumerate(["复杂中环", "多环骨架", "多官能团"]):
        yy = 90 + i * 33
        s.append(rect(292, yy, 100, 28, WHITE, "#C4B5FD", rx=6, sw=1))
        s.append(tx(342, yy + 20, lab, 17, INK, 700, "middle"))
    return wrap("".join(s), 404, 199, arrow_def("p3a", PURPLE))


# ====================================================================== 图 03：xTB 能垒 vs DFT 能垒（实测）
def fig_parity():
    en = D["energetics"]
    px = lambda e: 50 + (e - 10) * (342 / 32)
    py = lambda e: 176 - (e - 10) * (160 / 32)
    s = [ln(50, 176, 392, 176, "#9DB3B8", 1.4), ln(50, 176, 50, 16, "#9DB3B8", 1.4),
         ln(px(10), py(10), px(42), py(42), "#9DB3B8", 1.4, "6 4")]
    for tick in (10, 20, 30, 40):
        s.append(tx(px(tick), 189, str(tick), 15, MUTE, 600, "middle", NUM))
        s.append(tx(42, py(tick) + 5, str(tick), 15, MUTE, 600, "end", NUM))
    s.append(tx(221, 14, "xTB 能垒 → DFT 验真能垒（kcal/mol）", 17, INK, 800, "middle"))
    for r in en["parity_rows"]:
        v = en["rows"][r]
        a, b = v["l3_dE_ddagger"], v["dE_ddagger_r2scan"]
        s.append(ln(px(a), py(a), px(a), py(b), AMBER, 2.2))
        s.append(f'<circle cx="{px(a):.1f}" cy="{py(b):.1f}" r="5.6" fill="{TEAL}" stroke="{WHITE}" stroke-width="2"/>')
    s.append(tx(392, 150, f"{len(en['parity_rows'])} 条验真反应 · MAD {en['parity_mad']:.1f}", 17, INK, 800, "end"))
    s.append(tx(392, 171, f"最大偏差 {en['parity_max_abs']:.1f} kcal/mol", 16, TEAL_DK, 800, "end", NUM))
    return wrap("".join(s), 404, 199)


# ====================================================================== 图 04：真实验证对象 + 闭环
def fig_loop():
    rec = json.loads((LIT / "rphp_real_nitrone_001" / "real_nitrone_001.rph_p_record.v1.json").read_text(encoding="utf-8"))
    net = json.loads((LIT / "rphp_real_nitrone_001_network.json").read_text(encoding="utf-8"))
    m = Chem.MolFromSmiles(net["active_species"]["smiles"])
    dip, alk = net["active_species"]["dipole"], net["active_species"]["dipolarophile"]
    b1 = m.GetBondBetweenAtoms(dip["N"], dip["Calpha"]).GetIdx()
    b2 = m.GetBondBetweenAtoms(alk[0], alk[1]).GetIdx()
    ident = [tuple(e) for e in net["active_species"]["forming_identity"]]
    TE, PU = (0.06, 0.46, 0.43), (0.43, 0.16, 0.85)
    sub = fragment(net["active_species"]["smiles"], 30, [dip["O"], dip["N"], dip["Calpha"]] + alk,
                   {dip["O"]: (0.70, 0.36, 0.26), dip["N"]: TE, dip["Calpha"]: TE, alk[0]: (0.15, 0.35, 0.75), alk[1]: (0.15, 0.35, 0.75)},
                   [b1, b2], {b1: TE, b2: (0.15, 0.35, 0.75)},
                   overlay={"atoms": sorted({a for e in ident for a in e}), "edges": [(a, b, TEAL_DK, "9 6", "") for a, b in ident]})
    pm = Chem.MolFromSmiles(net["products"][0]["smiles"])
    ring = next(r for r in pm.GetRingInfo().AtomRings() if len(r) == 5 and {"N", "O"} <= {pm.GetAtomWithIdx(i).GetSymbol() for i in r})
    rb = [b.GetIdx() for b in pm.GetBonds() if b.GetBeginAtomIdx() in ring and b.GetEndAtomIdx() in ring]
    prod = fragment(net["products"][0]["smiles"], 30, ring, {i: (*PU, 0.34) for i in ring}, rb, {b: PU for b in rb})
    s = [tx(4, 16, "首批验证对象 · real_nitrone_001", 16, INK, 800),
         rect(4, 22, 158, 84, "#FBFDFD", "#E3ECEE", rx=7, sw=1), nest(sub, 7, 25, 152, 78),
         rect(242, 22, 158, 84, "#FBFDFD", "#E3ECEE", rx=7, sw=1), nest(prod, 245, 25, 152, 78),
         tx(202, 52, "分子内", 17, TEAL_DK, 800, "middle"), tx(202, 79, "[3+2]", 17, TEAL_DK, 800, "middle", NUM),
         arrow("p3l", 166, 90, 238, 90, TEAL_DK, 2.4)]
    steps = [("① RPH 预测", TEAL, WHITE, None), ("② 湿实验验证", AMBER, AMBER, "5 4"), ("③ 数据回流", AMBER, AMBER, "5 4")]
    for i, (lab, col, fg, dash) in enumerate(steps):
        x = 4 + i * 139
        s.append(rect(x, 124, 122, 34, col if not dash else AMBER_BG, col, rx=8, sw=1.6, dash=dash))
        s.append(tx(x + 61, 147, lab, 17, fg, 800, "middle"))
        if i < 2:
            s.append(arrow(f"p3s{i}", x + 124, 141, x + 136, 141, INK, 2))
    # 回流闭环箭头：③ → ①
    s.append(f'<path d="M345,158 V174 H65 V162" stroke="{PURPLE}" stroke-width="2.2" stroke-dasharray="6 4" marker-end="url(#p3b)" fill="none"/>')
    s.append(rect(152, 164, 104, 20, "#F6F2FC", "none", rx=10, sw=0))
    s.append(tx(204, 179, "闭环校准模型", 16, PURPLE, 800, "middle"))
    return wrap("".join(s), 404, 199, arrow_def("p3l", TEAL_DK) + arrow_def("p3s0", INK) + arrow_def("p3s1", INK) + arrow_def("p3b", PURPLE))


# ====================================================================== 右下：倒金字塔 + 真实结构
def phorbol_highlighted():
    ph = D["phorbol"]
    svg = (LIT / "phorbol_5763_skeleton.svg").read_text(encoding="utf-8")
    vb = re.search(r"viewBox='([^']+)'", svg).group(1)
    inner = svg.split("<!-- END OF HEADER -->", 1)[1].rsplit("</svg>", 1)[0]
    inner = re.sub(r"<rect[^>]*>\s*</rect>", "", inner, count=1)
    pos = {}
    for k, i, j, d in re.findall(r"<path class='bond-(\d+) atom-(\d+) atom-(\d+)' d='([^']*)'", svg):
        m1 = re.match(r"M ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+)", d)
        if m1:
            pos.setdefault(int(i), (float(m1.group(1)), float(m1.group(2))))
            pos.setdefault(int(j), (float(m1.group(3)), float(m1.group(4))))
    polyA = " ".join(f"{pos[a][0]:.1f},{pos[a][1]:.1f}" for a in ph["ring_A_atoms"])
    polyB = " ".join(f"{pos[a][0]:.1f},{pos[a][1]:.1f}" for a in ph["ring_B_atoms"])
    back = (f'<polygon points="{polyB}" fill="{TEAL}" opacity="0.13"/>'
            f'<polygon points="{polyA}" fill="{PURPLE}" opacity="0.20"/>')
    a_set, b_set, sh = set(map(str, ph["bond_classes"]["A"])), set(map(str, ph["bond_classes"]["B"])), set(map(str, ph["bond_classes"]["shared"]))

    def recolor(line):
        m = re.search(r"class='bond-(\d+) ", line)
        if m:
            k = m.group(1)
            if k in a_set or k in sh:
                line = line.replace("stroke:#1b3a4b", f"stroke:{PURPLE}").replace("stroke-width:3.6px", "stroke-width:5.4px")
            elif k in b_set:
                line = line.replace("stroke:#1b3a4b", f"stroke:{TEAL_DK}").replace("stroke-width:3.6px", "stroke-width:4.8px")
            else:
                line = line.replace("stroke:#1b3a4b", f"stroke:{BLACK}")
            return line
        if "class='atom-" in line:
            return line.replace("fill:#1b3a4b", f"fill:{BLACK}").replace("stroke:#1b3a4b", f"stroke:{BLACK}")
        return line

    inner = back + "\n".join(recolor(l) for l in inner.splitlines())
    return inner, vb


def fig_value():
    """右下：左 45% 三级倒金字塔 + 右 55% 真实结构（已实测方法验证例 + 既有 Phorbol 骨架）。不绘制尚不存在的 Phorbol 环化前体。"""
    W, H = 934, 330
    rec_net = json.loads((LIT / "rphp_real_nitrone_001_network.json").read_text(encoding="utf-8"))
    m = Chem.MolFromSmiles(rec_net["active_species"]["smiles"])
    dip, alk = rec_net["active_species"]["dipole"], rec_net["active_species"]["dipolarophile"]
    b1 = m.GetBondBetweenAtoms(dip["N"], dip["Calpha"]).GetIdx()
    b2 = m.GetBondBetweenAtoms(alk[0], alk[1]).GetIdx()
    ident = [tuple(e) for e in rec_net["active_species"]["forming_identity"]]
    TE, PU = (0.06, 0.46, 0.43), (0.43, 0.16, 0.85)
    sub = fragment(rec_net["active_species"]["smiles"], 30, [dip["O"], dip["N"], dip["Calpha"]] + alk,
                   {dip["O"]: (0.70, 0.36, 0.26), dip["N"]: TE, dip["Calpha"]: TE, alk[0]: (0.15, 0.35, 0.75), alk[1]: (0.15, 0.35, 0.75)},
                   [b1, b2], {b1: TE, b2: (0.15, 0.35, 0.75)},
                   overlay={"atoms": sorted({a for e in ident for a in e}), "edges": [(a, b, TEAL_DK, "10 6", "") for a, b in ident]})
    pm = Chem.MolFromSmiles(rec_net["products"][0]["smiles"])
    ring = next(r for r in pm.GetRingInfo().AtomRings() if len(r) == 5 and {"N", "O"} <= {pm.GetAtomWithIdx(i).GetSymbol() for i in r})
    rb = [b.GetIdx() for b in pm.GetBonds() if b.GetBeginAtomIdx() in ring and b.GetEndAtomIdx() in ring]
    prod = fragment(rec_net["products"][0]["smiles"], 30, ring, {i: (*PU, 0.36) for i in ring}, rb, {b: PU for b in rb})

    s = []
    # ---- 左 45%：三级倒金字塔（梯形，定性示意） ----
    s.append(tx(52, 22, "已知反应丰富 → 复杂环系稀缺", 19, INK, 800))
    s.append(f'<path d="M6,44 V300" stroke="{PURPLE}" stroke-width="3" marker-end="url(#p3py)"/>')
    s.append(f'<text x="38" y="172" font-size="17" font-weight="700" fill="{PURPLE}" text-anchor="middle" font-family="{FONT}" transform="rotate(-90 38 172)">文献覆盖递减</text>')
    tiers = [("分子间 [3+2]", "文献丰富", 374, "#DFF1EC", "#075C54"),
             ("5–6 元并环", "研究相对较多", 299, "#E3ECF6", "#1D4ED8"),
             ("7–11 元复杂中环", "研究稀缺", 240, PURPLE, WHITE)]
    y = 40
    for name, note, w, bg, fg in tiers:
        x = 52 + (372 - w) / 2
        pts = f"{x:.1f},{y} {x + w:.1f},{y} {x + w - 17:.1f},{y + 78} {x + 17:.1f},{y + 78}"
        s.append(f'<polygon points="{pts}" fill="{bg}"/>')
        s.append(tx(238, y + 36, name, 27, fg, 800, "middle"))
        s.append(tx(238, y + 66, note, 20, fg, 700, "middle"))
        y += 86
    s.append(rect(52, 296, 372, 28, "#FBF4EF", "#E4CBBE", rx=6, sw=1))
    s.append(tx(238, 316, "定性示意 · 非实际数量比例", 17, "#A35D43", 800, "middle"))
    # ---- 右 55%：真实结构 ----
    s.append(rect(428, 2, 502, 326, "#FBFDFD", BORDER, rx=10, sw=1.3))
    s.append(tx(440, 24, "已实测的方法验证例", 17, TEAL_DK, 800))
    s.append(tx(918, 24, "real_nitrone_001 · DOI 10.1039/b800840j", 16, MUTE, 600, "end", NUM))
    s.append(rect(440, 32, 186, 84, WHITE, "#E3ECEE", rx=7, sw=1))
    s.append(nest(sub, 443, 35, 180, 78))
    s.append(rect(660, 32, 186, 84, WHITE, "#E3ECEE", rx=7, sw=1))
    s.append(nest(prod, 663, 35, 180, 78))
    s.append(arrow("p3v", 630, 60, 656, 60, TEAL_DK, 2.4))
    s.append(tx(643, 88, "分子内", 16, TEAL_DK, 800, "middle"))
    s.append(tx(643, 115, "[3+2]", 16, TEAL_DK, 800, "middle", NUM))
    s.append(tx(918, 137, "青虚线：新形成键　紫：目标五元杂环", 16, MUTE, 600, "end"))
    s.append(tx(440, 160, "攻坚目标", 19, PURPLE, 800))
    s.append(tx(440, 208, "Phorbol", 34, INK, 800, "start", NUM))
    s.append(rect(440, 226, 14, 14, PURPLE, "none", rx=3, sw=0))
    s.append(tx(462, 239, "A 环 · 五元", 18, INK, 700))
    s.append(rect(440, 252, 14, 14, TEAL_DK, "none", rx=3, sw=0))
    s.append(tx(462, 265, "B 环 · 七元", 18, INK, 700))
    s.append(rect(440, 280, 196, 46, AMBER_BG, "#E4BE86", rx=7, sw=1.2, dash="5 4"))
    s.append(tx(538, 299, "关键环化前体", 16, AMBER, 800, "middle"))
    s.append(tx(538, 322, "结构设计中 · 尚未完成", 16, AMBER, 800, "middle"))
    ph, vb = phorbol_highlighted()
    s.append(f'<svg x="640" y="146" width="284" height="182" viewBox="{vb}" preserveAspectRatio="xMidYMid meet">{ph}</svg>')
    defs = arrow_def("p3py", PURPLE) + arrow_def("p3v", TEAL_DK)
    return wrap("".join(s), W, H, defs)


def main():
    svgs = {"profiles": fig_profiles(), "space": fig_space(), "parity": fig_parity(), "loop": fig_loop(), "value": fig_value()}
    (LIT / "p13v3_svgs.json").write_text(json.dumps(svgs, ensure_ascii=False), encoding="utf-8")
    for k, v in svgs.items():
        print(k, re.search(r'viewBox="([^"]+)"', v).group(1), len(v))
    html = ('<!doctype html><meta charset="utf-8"><style>body{margin:0;padding:12px;background:#F5F8F7;font-family:"Microsoft YaHei"}'
            '.g{display:grid;grid-template-columns:repeat(2,404px);gap:12px}.c{width:404px;height:199px;background:#fff;border:1px solid #CBDDD9}'
            '.w{grid-column:1/-1;width:934px;height:330px}.c svg{width:100%;height:100%;display:block}</style><div class="g">'
            + "".join(f'<div class="c{" w" if k == "value" else ""}">{v}</div>' for k, v in svgs.items()) + '</div>')
    import os
    (Path(os.environ.get("TEMP", ".")) / "p7_figs" / "p13v3_preview.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    main()
